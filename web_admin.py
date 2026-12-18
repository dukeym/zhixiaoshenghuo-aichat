"""Web 控制台：查看运行状态、切换开关和模型。

默认只监听 127.0.0.1，靠 Cloudflare Tunnel 或反向代理对外提供服务。
设置 WEB_ADMIN_TOKEN 后所有请求都要带令牌，否则拒绝访问。
"""

import logging
import os
import secrets
from datetime import datetime
from pathlib import Path
from threading import Thread

from flask import Flask, jsonify, make_response, request, send_file

import config
import runtime_switches
from database import Database


LOG_PATH = Path("bot.log")
PAGE_PATH = Path(__file__).with_name("web_admin.html")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

CHAT_PROVIDERS = {
    "deepseek": "DeepSeek",
    "xiaomimimo": "小米 MiMo",
    "kimi": "Kimi",
}
SEARCH_PROVIDERS = {
    "kimi_basic": "Kimi Basic",
    "kimi_pro": "Kimi Pro",
}


def _tail(path: Path, lines: int) -> list[str]:
    """从文件末尾倒着读取，避免把大日志整体读进内存。"""
    if not path.exists():
        return []

    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        block = 8192
        chunk = b""

        while size > 0 and chunk.count(b"\n") <= lines:
            step = min(block, size)
            size -= step
            handle.seek(size)
            chunk = handle.read(step) + chunk

    return chunk.decode("utf-8", "replace").splitlines()[-lines:]


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "on", "yes"}


def create_app(service=None, database=None, token=None) -> Flask:
    """构建 Flask 应用。service 为 None 时表示没有跟随 bot 进程启动。"""
    app = Flask(__name__)
    db = database or Database()
    runtime_switches.setup(db)

    expected = (config.WEB_ADMIN_TOKEN if token is None else token) or ""
    app.config["WEB_ADMIN_TOKEN"] = expected

    def supplied_token() -> str:
        value = request.headers.get("X-Web-Token", "")
        if value:
            return value
        authorization = request.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            return authorization[7:].strip()
        return request.args.get("token", "") or request.cookies.get(
            "web_admin_token", ""
        )

    @app.before_request
    def check_token():
        if not expected:
            return None
        value = supplied_token()
        if value and secrets.compare_digest(value, expected):
            return None
        return jsonify({"ok": False, "error": "未授权，请带上正确的 token"}), 401

    def build_status() -> dict:
        provider = (
            service.deepseek.current_provider()
            if service is not None
            else db.get_setting("active_provider", "deepseek")
        )
        models = {
            "deepseek": config.DEEPSEEK_MODEL,
            "xiaomimimo": config.MIMO_MODEL,
            "kimi": config.KIMI_MODEL,
        }
        recent = db.get_recent_messages(limit=1)
        now = datetime.now()

        return {
            "ok": True,
            "server_time": now.strftime("%Y-%m-%d %H:%M:%S"),
            "pid": os.getpid(),
            "live": service is not None,
            "chat": {
                "provider": provider,
                "label": CHAT_PROVIDERS.get(provider, provider),
                "model": models.get(provider, provider),
                "options": [
                    {
                        "key": key,
                        "label": label,
                        "model": models[key],
                        "active": key == provider,
                    }
                    for key, label in CHAT_PROVIDERS.items()
                ],
            },
            "search": {
                "provider": config.SEARCH_PROVIDER,
                "options": [
                    {
                        "key": key,
                        "label": label,
                        "active": key == config.SEARCH_PROVIDER,
                    }
                    for key, label in SEARCH_PROVIDERS.items()
                ],
            },
            "switches": runtime_switches.describe(),
            "poll": {
                "interval": config.POLL_INTERVAL,
                "fast_interval": config.FAST_POLL_INTERVAL,
            },
            "stats": {
                "messages": db.get_message_count(),
                "today": db.count_messages_on(now.strftime("%Y-%m-%d")),
                "last_message_at": recent[0]["insert_time"] if recent else "",
            },
            "keys": {
                "DeepSeek": bool(config.DEEPSEEK_API_KEY),
                "MiMo": bool(config.MIMO_API_KEY),
                "Moonshot": bool(config.MOONSHOT_API_KEY),
                "RapidAPI NBA": bool(config.RAPIDAPI_NBA_KEY),
            },
        }

    @app.get("/")
    def index():
        response = make_response(send_file(PAGE_PATH, mimetype="text/html"))
        if request.args.get("token"):
            response.set_cookie(
                "web_admin_token",
                request.args["token"],
                max_age=30 * 24 * 3600,
                httponly=True,
                samesite="Lax",
            )
        return response

    @app.get("/api/status")
    def status():
        return jsonify(build_status())

    @app.post("/api/switch")
    def switch():
        payload = request.get_json(silent=True) or {}
        name = str(payload.get("name", "")).strip()
        if name not in runtime_switches.SWITCH_META:
            return jsonify({"ok": False, "error": "未知开关"}), 400
        value = runtime_switches.set_on(name, _as_bool(payload.get("value")))
        return jsonify({"ok": True, "name": name, "value": value})

    @app.post("/api/model")
    def switch_model():
        payload = request.get_json(silent=True) or {}
        provider = str(payload.get("provider", "")).strip()
        if provider not in CHAT_PROVIDERS:
            return jsonify({"ok": False, "error": "可选：deepseek、xiaomimimo、kimi"}), 400
        if service is None:
            return jsonify(
                {"ok": False, "error": "控制台没有跟随 bot.py 启动，无法切换聊天模型"}
            ), 503
        if provider == "kimi" and not config.MOONSHOT_API_KEY:
            return jsonify({"ok": False, "error": "缺少 MOONSHOT_API_KEY"}), 400
        try:
            selected = service.deepseek.switch(provider)
        except Exception as exc:
            return jsonify({"ok": False, "error": f"切换失败：{exc}"}), 500
        db.save_setting("active_provider", selected)
        return jsonify({"ok": True, "provider": selected})

    @app.post("/api/search-provider")
    def switch_search_provider():
        payload = request.get_json(silent=True) or {}
        provider = str(payload.get("provider", "")).strip()
        if provider not in SEARCH_PROVIDERS:
            return jsonify({"ok": False, "error": "可选：kimi_basic、kimi_pro"}), 400
        if not config.MOONSHOT_API_KEY:
            return jsonify({"ok": False, "error": "缺少 MOONSHOT_API_KEY"}), 400
        config.SEARCH_PROVIDER = provider
        db.save_setting("active_search_provider", provider)
        return jsonify({"ok": True, "provider": provider})

    @app.get("/api/messages")
    def messages():
        try:
            limit = min(max(int(request.args.get("limit", "20")), 1), 100)
        except ValueError:
            limit = 20
        rows = db.get_recent_messages(limit=limit)
        return jsonify(
            {
                "ok": True,
                "messages": [
                    {
                        "content": row["message_content"],
                        "direction": "收到" if int(row["place"]) == 1 else "回复",
                        "time": row["insert_time"],
                    }
                    for row in rows
                ],
            }
        )

    @app.get("/api/log")
    def log():
        try:
            lines = min(max(int(request.args.get("lines", "120")), 10), 500)
        except ValueError:
            lines = 120
        return jsonify({"ok": True, "lines": _tail(LOG_PATH, lines)})

    return app


def start(service=None, database=None, logger=None) -> Thread | None:
    """在后台线程启动控制台，不阻塞 bot 主循环。"""
    logger = logger or logging.getLogger("web_admin")

    if not config.WEB_ADMIN_ENABLED:
        logger.info("Web 控制台未启用（WEB_ADMIN_ENABLED=false）")
        return None

    if not config.WEB_ADMIN_TOKEN and config.WEB_ADMIN_HOST not in LOOPBACK_HOSTS:
        logger.error(
            "Web 控制台拒绝启动：监听 %s 时必须设置 WEB_ADMIN_TOKEN",
            config.WEB_ADMIN_HOST,
        )
        return None

    app = create_app(service=service, database=database)

    # Flask 自带的请求日志会刷屏，只保留错误。
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    def serve():
        try:
            app.run(
                host=config.WEB_ADMIN_HOST,
                port=config.WEB_ADMIN_PORT,
                threaded=True,
                use_reloader=False,
            )
        except Exception as exc:
            logger.exception("Web 控制台启动失败：%s", exc)

    thread = Thread(target=serve, name="web-admin", daemon=True)
    thread.start()
    logger.info(
        "Web 控制台已启动：http://%s:%s",
        config.WEB_ADMIN_HOST,
        config.WEB_ADMIN_PORT,
    )
    if not config.WEB_ADMIN_TOKEN:
        logger.warning("未设置 WEB_ADMIN_TOKEN，控制台仅本机可访问且没有鉴权")
    return thread
