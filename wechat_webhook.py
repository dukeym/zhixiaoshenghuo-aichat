"""接收手机短信转发器的微信通知。"""

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
from threading import Thread
from urllib.parse import parse_qs

from message_sender import send_parts


class WeChatWebhook:
    # 短信转发器附加在末尾的 UID/通知时间字段。
    _UID_SUFFIX_RE = re.compile(
        r"\s*U\s*I\s*D\s*[:：]\s*\d+(?:\s+\d{4}[-/]\d{1,2}[-/]\d{1,2}.*)?\s*$",
        re.IGNORECASE,
    )
    # 开头的应用名/条数标记，例如「微信(2条)」「[微信]」「[3条]」。
    _PREFIX_RE = re.compile(
        r"^(?:\[\s*\d+\s*条\s*\]\s*)?"
        r"(?:\[?\s*(?:微信(?:通知)?|WeChat)\s*\]?\s*)?"
        r"(?:[（(]\s*\d+\s*条?\s*[)）]\s*)?"
        r"(?:\[\s*\d+\s*条\s*\]\s*)?",
        re.IGNORECASE,
    )
    # 发送者/联系人名 + 冒号 + 正文。
    _SENDER_RE = re.compile(
        r"^([\u4e00-\u9fffA-Za-z0-9_·+@()（）\-]{1,24})\s*[:：]\s*(.+)$"
    )

    def __init__(self, send_func, logger, host, port, secret, keyword=""):
        self.send_func = send_func
        self.logger = logger
        self.host = host
        self.port = port
        self.secret = secret.strip("/")
        # 留空时不按内容过滤，转发器发来的通知全部转发。
        self.keyword = (keyword or "").strip()

    def _parse_message(self, message):
        """清理转发器元数据，返回 (发送者用户名, 正文)。"""
        text = " ".join(str(message).split())
        if not text:
            return "", ""

        # 先去掉末尾 UID/时间，例如「张三 UID: 12345 2026-12-28 08:43:07」。
        text = self._UID_SUFFIX_RE.sub("", text).strip()
        # 去掉开头的应用名和消息条数，例如「微信(2条) 」。
        for _ in range(3):
            cleaned = self._PREFIX_RE.sub("", text, count=1).strip()
            if cleaned == text:
                break
            text = cleaned

        sender = ""
        content = text.strip(" ：:,-")
        sender_match = self._SENDER_RE.match(content)
        if sender_match:
            sender = sender_match.group(1).strip(" ：:,-")
            content = sender_match.group(2).strip()

        # UID 前通常会重复一次发送者名字，去掉这个尾巴。
        if sender and content:
            content = re.sub(
                r"\s+" + re.escape(sender) + r"\s*$",
                "",
                content,
            ).strip()

        return sender, content

    def _clean_message(self, message):
        """兼容旧调用：返回清理后的正文。"""
        return self._parse_message(message)[1]

    def start(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                expected = "/wechat-webhook"
                if owner.secret:
                    expected += "/" + owner.secret
                if self.path.split("?", 1)[0].rstrip("/") != expected:
                    self._reply(404, "not found")
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    raw = self.rfile.read(length).decode("utf-8", "replace")
                    content_type = self.headers.get("Content-Type", "")
                    if "json" in content_type:
                        payload = json.loads(raw or "{}")
                        message = payload.get("text") or payload.get("msg") or payload.get("message") or ""
                    else:
                        message = parse_qs(raw).get("msg", [raw])[0]
                    message = str(message).strip()
                    if not message:
                        owner.logger.info("微信通知内容为空，已忽略")
                        self._reply(200, "ignored")
                        return

                    if owner.keyword and owner.keyword not in message:
                        owner.logger.info("微信通知未匹配关键词，已忽略")
                        self._reply(200, "ignored")
                        return

                    sender, content = owner._parse_message(message)
                    if not content:
                        owner.logger.info("微信通知正文为空，已忽略")
                        self._reply(200, "ignored")
                        return

                    received_at = datetime.now().strftime("%Y-%m-%d %H:%M")
                    header = (
                        f"[微信] {sender} {received_at}\n"
                        if sender
                        else f"[微信] {received_at}\n"
                    )
                    parts = send_parts(owner.send_func, content, prefix=header)
                    owner.logger.info(
                        "已转发微信通知，发送者=%s，长度=%s，分成=%s段",
                        sender or "-",
                        len(content),
                        len(parts),
                    )
                    self._reply(200, "ok")
                except Exception as exc:
                    owner.logger.exception("微信 Webhook 处理失败：%s", exc)
                    self._reply(500, "error")

            def _reply(self, status, body):
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args):
                return

        server = ThreadingHTTPServer((self.host, self.port), Handler)
        Thread(target=server.serve_forever, name="wechat-webhook", daemon=True).start()
        self.logger.info("微信 Webhook 已启动：端口=%s", self.port)
        return server
