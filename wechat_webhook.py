"""接收手机短信转发器的微信通知。"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime
from threading import Thread
from urllib.parse import parse_qs


class WeChatWebhook:
    def __init__(self, send_func, logger, host, port, secret, keyword="班主任"):
        self.send_func = send_func
        self.logger = logger
        self.host = host
        self.port = port
        self.secret = secret.strip("/")
        self.keyword = keyword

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
                    received_at = datetime.now().strftime("%Y-%m-%d %H:%M")
                    owner.send_func(
                        f"[微信] {received_at}\n{message}"
                    )
                    owner.logger.info("已转发班主任微信通知，长度=%s", len(message))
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
