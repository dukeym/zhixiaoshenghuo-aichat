"""Web 控制台：查看运行状态、切换开关和模型。

默认只监听 127.0.0.1，靠 Cloudflare Tunnel 或反向代理对外提供服务。
对外监听时必须设置 WEB_ADMIN_PASSWORD，用 WEB_ADMIN_USER 登录，
登录态保存在签名 Cookie（Flask session）里，退出即失效。

登录账号存在 `web_users` 表（见 web_auth.py）：管理员能看全部功能和班牌账号，
访客只能看服务状态和自己的账号页，绑上他自己的班牌后再单独开权限。
"""

import logging
import base64
import html
import os
import re
import secrets
import uuid
import time
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock, Thread

from flask import Flask, Response, jsonify, request, send_file, send_from_directory, session, stream_with_context
from werkzeug.utils import secure_filename

import board_relay
import chat_accounts
import config
import runtime_switches
import simulate
import web_auth
import web_terminal
from database import Database


LOG_PATH = Path("bot.log")
PAGE_PATH = Path(__file__).with_name("web_admin.html")
UPLOAD_ROOT = Path(__file__).with_name("uploads")
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024

# 站点图标：主色圆角方块 + 白色对话气泡（内联 SVG，见 docs/03-前端样式规范.md）
FAVICON_SVG = (
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
    "<rect width='32' height='32' rx='7' fill='#2f6feb'/>"
    "<g fill='#ffffff'>"
    "<rect x='8' y='9' width='16' height='11' rx='3'/>"
    "<path d='M10 19.5h5L10 24.5z'/>"
    "</g></svg>"
)
TERMINAL_ASSET_DIR = Path(__file__).with_name("web_terminal")
TERMINAL_ASSETS = {"xterm.min.js", "xterm.min.css", "addon-fit.min.js"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

CHAT_PROVIDERS = {
    "deepseek": "DeepSeek",
    "xiaomimimo": "小米 MiMo",
    "kimi": "Kimi",
    "maas": "蚂蚁 MaaS",
}
SEARCH_PROVIDERS = {
    "kimi_basic": "Kimi Basic",
    "kimi_pro": "Kimi Pro",
    "exa": "Exa",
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


LOGIN_FAIL_LIMIT = 5
LOGIN_FAIL_WINDOW = 300
PUBLIC_PATHS = {"/", "/api/login", "/api/session", "/favicon.ico"}
DEFAULT_ACCOUNT = "default"
# 访客不能碰的接口：开关、模型、消息、日志、跳机器班牌账号
GUEST_BLOCKED_PATHS = {
    "/api/switch",
    "/api/model",
    "/api/search-provider",
    "/api/messages",
    "/api/log",
    "/api/accounts/select",
    "/api/accounts/alias",
    "/api/pairs",
    "/api/pairs/toggle",
    "/api/pairs/delete",
    "/api/relay-log",
    "/api/pet",
    "/api/pet/action",
    "/api/simulate/send",
    "/api/simulate/messages",
}
UNBOUND_ACCOUNT = {"id": "", "name": "未绑定班牌", "role": "访客账号"}


def create_app(service=None, database=None, username=None, password=None, terminal_manager=None) -> Flask:
    """构建 Flask 应用。service 为 None 时表示没有跟随 bot 进程启动。"""
    app = Flask(__name__)
    terminal_manager = terminal_manager or web_terminal.TerminalManager()
    db = database or Database()
    runtime_switches.setup(db)

    admin_user = (config.WEB_ADMIN_USER if username is None else username) or "admin"
    admin_password = (config.WEB_ADMIN_PASSWORD if password is None else password) or ""

    # 登录账号（多用户）：首次启动按配置建号，之后密码以库里的哈希为准
    users = web_auth.UserStore(getattr(db, "db_path", web_auth.DEFAULT_DB))
    if admin_password:
        users.ensure(admin_user, admin_password, role=web_auth.ROLE_ADMIN, display_name="管理员")
    guest_user = (config.WEB_GUEST_USER or "").strip()
    if config.WEB_GUEST_PASSWORD:
        users.ensure(
            guest_user,
            config.WEB_GUEST_PASSWORD,
            role=web_auth.ROLE_GUEST,
            display_name=config.WEB_GUEST_NAME or guest_user,
            must_change=1,
        )

    def current_role() -> str:
        """当前登录身份的角色。

        老版本登录过的 session 里没有 role（升级前只存了用户名），这里按库里
        的角色回填一次，避免把管理员当成访客、把班牌显示成"未绑定"。
        """
        role = session.get("role") or ""
        if role:
            return role
        record = users.get(session.get("user") or "")
        role = (record or {}).get("role", "")
        if role:
            session["role"] = role
        return role

    def is_admin() -> bool:
        return current_role() == web_auth.ROLE_ADMIN

    # 班牌账号存在 chat_accounts 表：管理员能看全部，访客只能看自己名下的。
    account_store = chat_accounts.AccountStore(
        getattr(db, "db_path", chat_accounts.DEFAULT_DB)
    )

    def account_list() -> list[dict]:
        """当前登录身份能看到的班牌账号（按 owner 归属过滤）。"""
        items = account_store.list_accounts()
        if not is_admin():
            username = session.get("user") or ""
            items = [item for item in items if item.get("owner") == username]
        return [
            {
                "id": item["id"],
                "name": item["name"] or item["id"],
                "alias": item.get("alias") or "",
                "role": item.get("role") or "班牌账号",
            }
            for item in items
        ]

    def current_account() -> dict:
        items = account_list()
        if not items:
            return dict(UNBOUND_ACCOUNT)
        wanted = session.get("account") or DEFAULT_ACCOUNT
        for item in items:
            if item["id"] == wanted:
                return item
        return items[0]

    app.secret_key = config.WEB_ADMIN_SECRET or secrets.token_hex(32)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    )

    failures: dict[str, list[float]] = {}
    failures_lock = Lock()

    def client_key() -> str:
        """Tunnel 后面 remote_addr 都是 127.0.0.1，优先用 Cloudflare 带的真实 IP。"""
        forwarded = request.headers.get("CF-Connecting-IP", "").strip()
        if not forwarded:
            forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        return forwarded or request.remote_addr or "unknown"

    def lock_seconds(key: str) -> int:
        now = time.time()
        with failures_lock:
            stamps = [t for t in failures.get(key, []) if now - t < LOGIN_FAIL_WINDOW]
            failures[key] = stamps
            if len(stamps) < LOGIN_FAIL_LIMIT:
                return 0
            return int(LOGIN_FAIL_WINDOW - (now - stamps[0])) + 1

    def record_failure(key: str) -> int:
        now = time.time()
        with failures_lock:
            stamps = [t for t in failures.get(key, []) if now - t < LOGIN_FAIL_WINDOW]
            stamps.append(now)
            failures[key] = stamps
            return max(LOGIN_FAIL_LIMIT - len(stamps), 0)

    @app.before_request
    def require_login():
        # 页面里的写操作都带这个头，用来挡住跨站表单提交（配合 SameSite=Lax）。
        if request.method == "POST" and request.path != "/api/login":
            if request.headers.get("X-Web-Client") != "1":
                return jsonify({"ok": False, "error": "缺少 X-Web-Client 头"}), 403
        if not admin_password:
            return None
        # WebDAV performs its own HTTP Basic authentication; it cannot use the
        # browser session cookie, so let the request reach the WebDAV handler.
        if request.path in PUBLIC_PATHS or request.path.startswith("/assets/terminal/") or request.path == "/webdav" or request.path.startswith("/webdav/"):
            return None
        record = users.get(session.get("user") or "")
        if record:
            # 角色以库里为准，并顺手补回 session（老 cookie 没有 role 字段）
            if session.get("role") != record["role"]:
                session["role"] = record["role"]
            if record["role"] != web_auth.ROLE_ADMIN and request.path in GUEST_BLOCKED_PATHS:
                return jsonify({"ok": False, "error": "当前账号没有这项权限"}), 403
            return None
        return jsonify({"ok": False, "error": "未登录", "login": True}), 401

    @app.get("/api/session")
    def session_info():
        record = users.get(session.get("user") or "")
        authed = bool(record)
        return jsonify(
            {
                "ok": True,
                "login_required": bool(admin_password),
                "authenticated": authed or not admin_password,
                "user": session.get("user", ""),
                "role": (record or {}).get("role", ""),
                "display_name": (record or {}).get("display_name", ""),
                "must_change_password": bool((record or {}).get("must_change")),
                "login_at": session.get("login_at", ""),
            }
        )

    @app.post("/api/login")
    def login():
        if not admin_password:
            return jsonify({"ok": False, "error": "服务端没有设置 WEB_ADMIN_PASSWORD"}), 400
        key = client_key()
        remaining = lock_seconds(key)
        if remaining:
            return jsonify(
                {"ok": False, "error": f"密码错误次数过多，{remaining} 秒后再试"}
            ), 429
        payload = request.get_json(silent=True) or {}
        username = str(payload.get("username", "")).strip()
        password = str(payload.get("password", ""))
        record = users.get(username) if username else None
        matched: dict | None = None
        if record:
            # 账号已经落库，密码只认库里的哈希（改过密码后 .env 的旧密码不再生效）
            if web_auth.verify_password(password, record["password_hash"]):
                matched = record
        elif (
            username
            and secrets.compare_digest(username, admin_user)
            and secrets.compare_digest(password, admin_password)
        ):
            # 兼容老部署：账号记录还没建时，仍认 .env 里的管理员密码
            matched = {"role": web_auth.ROLE_ADMIN, "must_change": 0}
        if not matched:
            left = record_failure(key)
            hint = f"，还可尝试 {left} 次" if left else "，已锁定 5 分钟"
            return jsonify({"ok": False, "error": "用户名或密码不正确" + hint}), 401
        session.clear()
        session.permanent = True
        session["user"] = username
        session["role"] = matched.get("role", web_auth.ROLE_ADMIN)
        session["account"] = DEFAULT_ACCOUNT
        session["login_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return jsonify(
            {
                "ok": True,
                "user": username,
                "role": session["role"],
                "display_name": matched.get("display_name") or username,
                "login_at": session["login_at"],
                "must_change_password": bool(matched.get("must_change")),
            }
        )

    @app.post("/api/password")
    def change_password():
        """登录账号自己改密码（旧的必须对，新的至少 6 位）。"""
        current_user = session.get("user") or ""
        record = users.get(current_user)
        if not record:
            return jsonify({"ok": False, "error": "未登录"}), 401
        payload = request.get_json(silent=True) or {}
        old_password = str(payload.get("old_password", ""))
        new_password = str(payload.get("new_password", ""))
        if not web_auth.verify_password(old_password, record["password_hash"]):
            return jsonify({"ok": False, "error": "原密码不正确"}), 400
        if len(new_password) < web_auth.MIN_PASSWORD_LENGTH:
            return jsonify(
                {"ok": False, "error": f"新密码至少 {web_auth.MIN_PASSWORD_LENGTH} 位"}
            ), 400
        if new_password == old_password:
            return jsonify({"ok": False, "error": "新密码不能和原密码相同"}), 400
        if not users.set_password(current_user, new_password):
            return jsonify({"ok": False, "error": "密码更新失败"}), 500
        return jsonify({"ok": True, "message": "密码已更新，下次登录用新密码"})

    @app.get("/api/accounts")
    def accounts():
        current = current_account()
        return jsonify(
            {
                "ok": True,
                "current": current["id"],
                "accounts": [
                    dict(item, current=item["id"] == current["id"])
                    for item in account_list()
                ],
            }
        )

    @app.post("/api/accounts/select")
    def select_account():
        payload = request.get_json(silent=True) or {}
        target = str(payload.get("id", "")).strip()
        items = account_list()
        if not items:
            return jsonify({"ok": False, "error": "当前身份还没有绑定班牌账号"}), 403
        if target not in {item["id"] for item in items}:
            return jsonify({"ok": False, "error": "未知账号"}), 400
        session["account"] = target
        return jsonify({"ok": True, "id": target})

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify({"ok": True})

    # ---------- 班牌互聊（#dym 内容 / ##pair dym） ----------

    relay_store = board_relay.RelayStore(
        getattr(db, "db_path", chat_accounts.DEFAULT_DB)
    )

    def relay_accounts() -> list[dict]:
        return [
            dict(item, ready=bool(item.get("alias")))
            for item in account_list()
        ]

    def relay_label(account_id: str) -> str:
        item = account_store.get(account_id) or {}
        return item.get("alias") or item.get("name") or account_id

    @app.get("/api/pairs")
    def pairs_list():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能管理互聊配对"}), 403
        pairs = []
        for pair in relay_store.list_pairs():
            pairs.append(
                dict(
                    pair,
                    label_a=relay_label(pair["account_a"]),
                    label_b=relay_label(pair["account_b"]),
                )
            )
        return jsonify(
            {
                "ok": True,
                "pairs": pairs,
                "accounts": relay_accounts(),
                "relay_log": relay_store.list_relay_recent(30),
            }
        )

    @app.post("/api/pairs")
    def pairs_add():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能管理互聊配对"}), 403
        payload = request.get_json(silent=True) or {}
        a = str(payload.get("account_a", "")).strip()
        b = str(payload.get("account_b", "")).strip()
        allowed = {item["id"] for item in account_list()}
        if a not in allowed or b not in allowed:
            return jsonify({"ok": False, "error": "账号不存在或不属于当前身份"}), 400
        try:
            pair = relay_store.add_pair(a, b)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "pair": pair})

    @app.post("/api/pairs/toggle")
    def pairs_toggle():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能管理互聊配对"}), 403
        payload = request.get_json(silent=True) or {}
        try:
            pair_id = int(payload.get("id", 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "配对 id 不合法"}), 400
        if not relay_store.set_pair_enabled(pair_id, bool(payload.get("enabled", True))):
            return jsonify({"ok": False, "error": "没有这个配对"}), 404
        return jsonify({"ok": True})

    @app.post("/api/pairs/delete")
    def pairs_delete():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能管理互聊配对"}), 403
        payload = request.get_json(silent=True) or {}
        try:
            pair_id = int(payload.get("id", 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "配对 id 不合法"}), 400
        if not relay_store.delete_pair(pair_id):
            return jsonify({"ok": False, "error": "没有这个配对"}), 404
        return jsonify({"ok": True})

    @app.post("/api/accounts/alias")
    def accounts_alias():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能设置短名"}), 403
        payload = request.get_json(silent=True) or {}
        account_id = str(payload.get("id", "")).strip()
        alias = str(payload.get("alias", "")).strip().lower()
        if account_id not in {item["id"] for item in account_list()}:
            return jsonify({"ok": False, "error": "账号不存在"}), 400
        if alias and not re.fullmatch(r"[a-z0-9_]{1,10}", alias):
            return jsonify({"ok": False, "error": "短名只能用字母、数字、下划线，最多 10 位"}), 400
        try:
            account_store.set_alias(account_id, alias)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        return jsonify({"ok": True, "alias": alias})

    @app.get("/api/relay-log")
    def relay_log():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能看转发记录"}), 403
        return jsonify({"ok": True, "items": relay_store.list_relay_recent(100)})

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
            "maas": config.MAAS_MODEL,
        }
        account = current_account()
        account_id = account["id"] or None
        recent = (
            db.get_recent_messages(limit=1, account_id=account_id)
            if account_id
            else []
        )
        now = datetime.now()

        return {
            "ok": True,
            "server_time": now.strftime("%Y-%m-%d %H:%M:%S"),
            "pid": os.getpid(),
            "live": service is not None,
            "role": current_role() or web_auth.ROLE_ADMIN,
            "restricted": not is_admin(),
            "account": account,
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
                "messages": (
                    db.get_message_count(account_id) if account_id else 0
                ),
                "today": (
                    db.count_messages_on(now.strftime("%Y-%m-%d"), account_id)
                    if account_id
                    else 0
                ),
                "last_message_at": recent[0]["insert_time"] if recent else "",
            },
            "keys": {
                "DeepSeek": bool(config.DEEPSEEK_API_KEY),
                "MiMo": bool(config.MIMO_API_KEY),
                "Moonshot": bool(config.MOONSHOT_API_KEY),
                "MaaS": bool(config.MAAS_API_KEY),
                "RapidAPI NBA": bool(config.RAPIDAPI_NBA_KEY),
            },
        }

    @app.get("/")
    def index():
        return send_file(PAGE_PATH, mimetype="text/html")

    @app.get("/favicon.ico")
    def favicon():
        return Response(FAVICON_SVG, mimetype="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=604800"})

    def safe_display_name(name: str) -> str:
        """保留中文等 Unicode 文件名，只去掉路径分隔与控制/非法字符。"""
        import unicodedata
        name = unicodedata.normalize("NFC", (name or "").strip())
        name = name.replace("\\", "/").split("/")[-1]
        name = "".join(ch for ch in name if ch.isprintable() and ch not in '<>:"|?*')
        name = name.strip().strip(".")
        if not name:
            return "unnamed"
        if len(name) > 160:
            head, dot, ext = name.rpartition(".")
            name = (head[:150] + "." + ext) if (dot and len(ext) <= 10) else name[:160]
        return name

    def file_owner() -> str:
        return session.get("user") or "local"

    def file_dir_for_user(username: str) -> Path:
        # 用户名只作逻辑标识，目录名用不可碰撞的哈希，避免路径穿越。
        import hashlib
        name = hashlib.sha256(username.encode("utf-8")).hexdigest()[:24]
        path = UPLOAD_ROOT / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def file_dir() -> Path:
        return file_dir_for_user(file_owner())

    @app.get("/api/files")
    def files_list():
        items = []
        for path in file_dir().iterdir():
            if not path.is_file():
                continue
            stat = path.stat()
            items.append({"id": path.name, "name": path.name.split("__", 1)[-1],
                          "size": stat.st_size, "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")})
        items.sort(key=lambda item: item["mtime"], reverse=True)
        return jsonify({"ok": True, "files": items})

    @app.post("/api/files/upload")
    def files_upload():
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            return jsonify({"ok": False, "error": "请选择要上传的文件"}), 400
        filename = safe_display_name(upload.filename)
        if not filename:
            return jsonify({"ok": False, "error": "文件名不合法"}), 400
        if request.content_length and request.content_length > MAX_UPLOAD_BYTES:
            return jsonify({"ok": False, "error": "单个文件不能超过 2 GB"}), 413
        stored = f"{uuid.uuid4().hex}__{filename}"
        target = file_dir() / stored
        upload.save(target)
        if target.stat().st_size > MAX_UPLOAD_BYTES:
            target.unlink(missing_ok=True)
            return jsonify({"ok": False, "error": "单个文件不能超过 2 GB"}), 413
        return jsonify({"ok": True, "message": "上传成功"})

    @app.get("/api/files/<path:file_id>/download")
    def files_download(file_id):
        if "/" in file_id or "\\" in file_id or "__" not in file_id:
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        path = file_dir() / file_id
        if not path.is_file():
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        return send_file(path, as_attachment=True, download_name=path.name.split("__", 1)[1])

    @app.post("/api/files/delete")
    def files_delete():
        file_id = str((request.get_json(silent=True) or {}).get("id", ""))
        if "/" in file_id or "\\" in file_id or "__" not in file_id:
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        path = file_dir() / file_id
        if not path.is_file():
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        path.unlink()
        return jsonify({"ok": True})

    # A small WebDAV endpoint for file-manager clients (e.g. MT 管理器).
    # It intentionally exposes the same per-user flat directory as the web UI;
    # no server filesystem path is ever accepted from the client.
    def webdav_user():
        header = request.headers.get("Authorization", "")
        if not header.lower().startswith("basic "):
            return None
        try:
            raw = base64.b64decode(header.split(None, 1)[1]).decode("utf-8")
            username, password = raw.split(":", 1)
        except (ValueError, UnicodeError, TypeError):
            return None
        record = users.check(username, password)
        return record

    def webdav_auth_required():
        record = webdav_user()
        if record:
            return record
        return Response(
            "需要 WebDAV 账号密码",
            401,
            headers={"WWW-Authenticate": 'Basic realm="aichat-webdav"'},
            mimetype="text/plain",
        )

    def webdav_path_parts(resource: str) -> list[str] | None:
        resource = (resource or "").strip("/")
        if not resource:
            return []
        parts = resource.split("/")
        if len(parts) != 1 or parts[0] in {".", ".."} or "\\" in parts[0]:
            return None
        return parts

    def webdav_find_file(directory: Path, display_name: str) -> Path | None:
        for path in directory.iterdir():
            if path.is_file() and "__" in path.name and path.name.split("__", 1)[1] == display_name:
                return path
        return None

    def webdav_href(resource: str, collection: bool = False) -> str:
        from urllib.parse import quote
        value = "/webdav/" + quote(resource, safe="/")
        return value if collection else value.rstrip("/")

    @app.route("/webdav", defaults={"resource": ""}, methods=["OPTIONS", "PROPFIND", "GET", "PUT", "DELETE", "MKCOL"])
    @app.route("/webdav/", defaults={"resource": ""}, methods=["OPTIONS", "PROPFIND", "GET", "PUT", "DELETE", "MKCOL"])
    @app.route("/webdav/<path:resource>", methods=["OPTIONS", "PROPFIND", "GET", "PUT", "DELETE", "MKCOL"])
    def webdav(resource):
        auth = webdav_auth_required()
        if not isinstance(auth, dict):
            return auth
        parts = webdav_path_parts(resource)
        if parts is None:
            return Response("非法路径", 400)
        directory = file_dir_for_user(auth["username"])

        if request.method == "OPTIONS":
            return Response("", 204, headers={
                "Allow": "OPTIONS, PROPFIND, GET, PUT, DELETE, MKCOL",
                "DAV": "1",
            })

        if not parts:
            target = None
        else:
            target = webdav_find_file(directory, parts[0])

        if request.method == "PROPFIND":
            if resource and target is None:
                return Response("不存在", 404)
            depth = request.headers.get("Depth", "1")
            items = [("", None)] if not resource else [(parts[0], target)]
            if not resource and depth != "0":
                items += [(p.name.split("__", 1)[1], p) for p in directory.iterdir()
                          if p.is_file() and "__" in p.name]
            body = [
                '<?xml version="1.0" encoding="utf-8"?>',
                '<D:multistatus xmlns:D="DAV:">',
            ]
            for name, path in items:
                collection = path is None
                href = webdav_href(name, collection=collection)
                if path is not None:
                    href = webdav_href(name)
                    length = path.stat().st_size
                    modified = datetime.fromtimestamp(path.stat().st_mtime).strftime("%a, %d %b %Y %H:%M:%S GMT")
                    body.append(
                        f'<D:response><D:href>{html.escape(href)}</D:href>'
                        f'<D:propstat><D:prop><D:resourcetype/>'
                        f'<D:getcontentlength>{length}</D:getcontentlength>'
                        f'<D:getlastmodified>{modified}</D:getlastmodified>'
                        f'</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>'
                    )
                else:
                    body.append(
                        f'<D:response><D:href>{html.escape(href)}</D:href>'
                        f'<D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype>'
                        f'</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>'
                    )
            body.append("</D:multistatus>")
            return Response("".join(body), 207, mimetype="application/xml")

        if request.method == "GET":
            if target is None:
                return Response("不存在", 404)
            return send_file(target, as_attachment=True, download_name=parts[0])

        if request.method == "PUT":
            filename = safe_display_name(parts[0]) if parts else ""
            if not filename or request.content_length and request.content_length > MAX_UPLOAD_BYTES:
                return Response("文件名或大小不合法", 413)
            stored = target or (directory / f"{uuid.uuid4().hex}__{filename}")
            with stored.open("wb") as output:
                total = 0
                while True:
                    chunk = request.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        stored.unlink(missing_ok=True)
                        return Response("单个文件不能超过 2 GB", 413)
                    output.write(chunk)
            return Response("", 204 if target else 201)

        if request.method == "DELETE":
            if target is None:
                return Response("不存在", 404)
            target.unlink()
            return Response("", 204)

        if request.method == "MKCOL":
            return Response("此 WebDAV 云盘暂不支持文件夹", 405)

        return Response("不支持的方法", 405)


    @app.get("/assets/terminal/<path:filename>")
    def terminal_asset(filename):
        if filename not in TERMINAL_ASSETS:
            return jsonify({"ok": False, "error": "资源不存在"}), 404
        return send_from_directory(TERMINAL_ASSET_DIR, filename)

    def terminal_allowed() -> bool:
        # 没设密码时只监听回环地址（见 start()），本机等同于管理员；
        # 设置了密码时只有管理员角色能用，访客（如 jbx）一律拒绝。
        return (not admin_password) or is_admin()

    def terminal_denied():
        return jsonify({"ok": False, "error": "只有管理员可以使用网页终端"}), 403

    @app.post("/api/ssh/session")
    def ssh_session_create():
        if not terminal_allowed():
            return terminal_denied()
        payload = request.get_json(silent=True) or {}
        try:
            cols = int(payload.get("cols", 100))
            rows = int(payload.get("rows", 30))
        except (TypeError, ValueError):
            cols, rows = 100, 30
        try:
            term = terminal_manager.create(cols=cols, rows=rows)
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 409
        except Exception as exc:
            logging.getLogger("web_admin").exception("创建网页终端会话失败")
            return jsonify({"ok": False, "error": f"创建终端失败：{exc}"}), 500
        return jsonify({"ok": True, "id": term.id, "shell": term.shell, "cwd": term.cwd})

    @app.post("/api/ssh/input")
    def ssh_session_input():
        if not terminal_allowed():
            return terminal_denied()
        payload = request.get_json(silent=True) or {}
        term = terminal_manager.get(str(payload.get("id", "")))
        if term is None or term.closed:
            return jsonify({"ok": False, "error": "终端会话不存在或已结束"}), 404
        data = payload.get("data", "")
        if not isinstance(data, str):
            return jsonify({"ok": False, "error": "输入格式不对"}), 400
        try:
            term.write(data)
        except ValueError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except RuntimeError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 410
        return jsonify({"ok": True})

    @app.post("/api/ssh/resize")
    def ssh_session_resize():
        if not terminal_allowed():
            return terminal_denied()
        payload = request.get_json(silent=True) or {}
        term = terminal_manager.get(str(payload.get("id", "")))
        if term is None or term.closed:
            return jsonify({"ok": False, "error": "终端会话不存在或已结束"}), 404
        try:
            term.resize(int(payload.get("cols", 100)), int(payload.get("rows", 30)))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "窗口尺寸不对"}), 400
        return jsonify({"ok": True})

    @app.post("/api/ssh/close")
    def ssh_session_close():
        if not terminal_allowed():
            return terminal_denied()
        payload = request.get_json(silent=True) or {}
        terminal_manager.close(str(payload.get("id", "")), "已手动断开")
        return jsonify({"ok": True})

    @app.get("/api/ssh/stream")
    def ssh_session_stream():
        if not terminal_allowed():
            return terminal_denied()
        session_id = request.args.get("id", "")
        term = terminal_manager.get(session_id)
        if term is None:
            return jsonify({"ok": False, "error": "终端会话不存在或已结束"}), 404
        try:
            offset = int(request.headers.get("Last-Event-ID") or request.args.get("offset") or 0)
        except (TypeError, ValueError):
            offset = 0
        headers = {
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        }
        return Response(
            stream_with_context(term.iter_sse(offset)),
            mimetype="text/event-stream",
            headers=headers,
        )

    @app.get("/api/status")
    def status():
        data = build_status()
        if not is_admin():
            # 访客还没绑班牌：只给运行状态，抹掉别的账号的开关、模型、消息量
            data.update(
                {
                    "switches": [],
                    "chat": {"provider": "", "label": "—", "model": "", "options": []},
                    "search": {"provider": "", "options": []},
                    "stats": {"messages": 0, "today": 0, "last_message_at": ""},
                    "keys": {},
                }
            )
        return jsonify(data)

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
            return jsonify({"ok": False, "error": "可选：deepseek、xiaomimimo、kimi、maas"}), 400
        if service is None:
            return jsonify(
                {"ok": False, "error": "控制台没有跟随 bot.py 启动，无法切换聊天模型"}
            ), 503
        if provider == "kimi" and not config.MOONSHOT_API_KEY:
            return jsonify({"ok": False, "error": "缺少 MOONSHOT_API_KEY"}), 400
        if provider == "maas" and not config.MAAS_API_KEY:
            return jsonify({"ok": False, "error": "缺少 MAAS_API_KEY"}), 400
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

    def _simulate_api(account_id: str):
        """按账号配置新建一个临时 ChatAPI（模拟发送和读取历史用）。"""
        row = account_store.get(account_id)
        if not row:
            return None, None

        def on_credentials_change(cookie: str = "", authorization: str = ""):
            account_store.update_credentials(
                account_id, cookie=cookie, authorization=authorization,
            )

        return row, simulate.build_api(row, on_credentials_change=on_credentials_change)

    @app.post("/api/simulate/send")
    def simulate_send():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能模拟发送消息"}), 403
        payload = request.get_json(silent=True) or {}
        account_id = str(payload.get("account_id") or "").strip() or current_account()["id"]
        allowed = {item["id"] for item in account_list()}
        if not account_id or account_id not in allowed:
            return jsonify({"ok": False, "error": "账号不存在或不属于当前身份"}), 400
        direction = str(payload.get("direction") or "").strip()
        content = str(payload.get("content") or "").strip()
        if not content:
            return jsonify({"ok": False, "error": "请输入要模拟发送的内容"}), 400
        if len(content) > simulate.MAX_CONTENT_LENGTH:
            return jsonify({
                "ok": False,
                "error": f"单条模拟消息最多 {simulate.MAX_CONTENT_LENGTH} 字",
            }), 400
        row, chat_api = _simulate_api(account_id)
        if not row:
            return jsonify({"ok": False, "error": "找不到这个班牌账号"}), 404
        try:
            result = simulate.send_simulated(chat_api, direction, content, row)
        except simulate.SimulateError as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"ok": False, "error": f"发送失败：{exc}"}), 502
        try:
            db.save_setting(
                f"last_simulate:{account_id}",
                f"{result['direction_label']} {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} "
                f"{result['messageGuid'] or ''}".strip(),
            )
        except Exception:
            pass
        return jsonify({"ok": True, "result": result})

    @app.get("/api/simulate/messages")
    def simulate_messages():
        if not is_admin():
            return jsonify({"ok": False, "error": "只有管理员能查看模拟消息"}), 403
        account_id = str(request.args.get("account_id") or "").strip() or current_account()["id"]
        allowed = {item["id"] for item in account_list()}
        if not account_id or account_id not in allowed:
            return jsonify({"ok": False, "error": "账号不存在或不属于当前身份"}), 400
        try:
            limit = min(max(int(request.args.get("limit", "30")), 1), 50)
        except ValueError:
            limit = 30
        row, chat_api = _simulate_api(account_id)
        if not row:
            return jsonify({"ok": False, "error": "找不到这个班牌账号"}), 404
        try:
            items = simulate.fetch_recent_messages(chat_api, limit=limit)
        except Exception as exc:
            return jsonify({"ok": False, "error": f"读取聊天记录失败：{exc}"}), 502
        return jsonify({"ok": True, "messages": items})

    @app.get("/api/messages")
    def messages():
        try:
            limit = min(max(int(request.args.get("limit", "20")), 1), 100)
        except ValueError:
            limit = 20
        account_id = current_account()["id"]
        rows = (
            db.get_recent_messages(limit=limit, account_id=account_id)
            if account_id
            else []
        )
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

    _pet_cache: dict = {}

    def pet_service():
        """宠物服务按需建一次，避免每个请求都去建表。"""
        if "svc" not in _pet_cache:
            import pet as pet_module

            _pet_cache["svc"] = pet_module.PetService()
        return _pet_cache["svc"]

    @app.get("/api/pet")
    def pet_status():
        try:
            return jsonify({"ok": True, "pet": pet_service().snapshot()})
        except Exception as exc:  # noqa: BLE001 - 读库失败要把原因显示在页面上
            return jsonify({"ok": False, "error": f"读取宠物数据失败：{exc}"}), 500

    PET_ACTIONS = {
        "feed": "/pet feed",
        "play": "/pet play",
        "work": "/pet work",
        "sign": "/pet sign",
    }

    @app.post("/api/pet/action")
    def pet_action():
        payload = request.get_json(silent=True) or {}
        action = str(payload.get("action", "")).strip().lower()
        command = PET_ACTIONS.get(action)
        if not command:
            return jsonify({"ok": False, "error": "不支持的宠物操作"}), 400
        try:
            service = pet_service()
            # 直接复用班牌上的同一套命令逻辑，网页和班牌玩的是同一只宠物
            message = service.handle(command) or "操作完成"
            return jsonify({"ok": True, "message": message, "pet": service.snapshot()})
        except Exception as exc:  # noqa: BLE001
            return jsonify({"ok": False, "error": f"操作失败：{exc}"}), 500

    return app


def start(service=None, database=None, logger=None) -> Thread | None:
    """在后台线程启动控制台，不阻塞 bot 主循环。"""
    logger = logger or logging.getLogger("web_admin")

    if not config.WEB_ADMIN_ENABLED:
        logger.info("Web 控制台未启用（WEB_ADMIN_ENABLED=false）")
        return None

    if not config.WEB_ADMIN_PASSWORD and config.WEB_ADMIN_HOST not in LOOPBACK_HOSTS:
        logger.error(
            "Web 控制台拒绝启动：监听 %s 时必须设置 WEB_ADMIN_PASSWORD",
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
    if config.WEB_ADMIN_PASSWORD:
        logger.info("控制台登录用户：%s", config.WEB_ADMIN_USER or "admin")
    else:
        logger.warning("未设置 WEB_ADMIN_PASSWORD，控制台没有登录鉴权")
    return thread
