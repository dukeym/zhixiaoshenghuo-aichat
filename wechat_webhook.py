"""接收手机短信转发器的微信通知。"""

import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
from threading import Thread
from urllib.parse import parse_qs

from message_sender import send_parts


class WeChatWebhook:
    def __init__(self, send_func, logger, host, port, secret, keyword="班主任"):
        self.send_func = send_func
        self.logger = logger
        self.host = host
        self.port = port
        self.secret = secret.strip("/")
        self.keyword = keyword

    def _clean_message(self, message):
        """从短信转发器附带的通知元数据中提取微信正文。"""
        text = " ".join(str(message).split())
        keyword_position = text.find(self.keyword)
        sender = ""
        if keyword_position >= 0:
            sender_match = re.search(
                r"([\u4e00-\u9fffA-Za-z0-9_]{1,20})\s*:\s*$",
                text[:keyword_position],
            )
            if sender_match:
                sender = sender_match.group(1)
            text = text[keyword_position:]

        # 去掉发送者 UID、通知时间等短信转发器附加字段。
        sender_pattern = re.escape(sender) if sender else r"[\u4e00-\u9fffA-Za-z0-9_]{1,20}"
        text = re.sub(
            sender_pattern + r"\s*UI\s*D\s*:\s*\d+"
            r"(?:\s+\d{4}-\d{2}-\d{2}.*)?$",
            "",
            text,
            flags=re.IGNORECASE,
        )
        return text.strip(" ：:,-")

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
                    if owner.keyword not in message:
                        owner.logger.info("微信通知未匹配关键词，已忽略")
                        self._reply(200, "ignored")
                        return
                    message = owner._clean_message(message)
                    received_at = datetime.now().strftime("%Y-%m-%d %H:%M")
                    parts = send_parts(
                        owner.send_func,
                        message,
                        prefix=f"[微信] {received_at}\n",
                    )
                    owner.logger.info(
                        "已转发班主任微信通知，长度=%s，分成=%s段",
                        len(message),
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
