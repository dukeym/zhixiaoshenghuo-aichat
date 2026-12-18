"""控制台登录账号存储。

一个控制台可以有多个登录账号：管理员（`admin`）和访客（例如 `jbx`）。
账号只解决"谁能进后台"，与"绑定哪个班牌账号"是两件事，后者由
`web_admin.account_list()` 负责。

密码只存 PBKDF2 哈希，允许用户自己在「账号」页改密码，改完写库，
因此 `WEB_ADMIN_PASSWORD` / `WEB_GUEST_PASSWORD` 只用于首次建号。
"""

import hashlib
import hmac
import secrets
import sqlite3
from pathlib import Path


DEFAULT_DB = Path("chat_bot.db")
ITERATIONS = 120_000
MIN_PASSWORD_LENGTH = 6

ROLE_ADMIN = "admin"
ROLE_GUEST = "guest"


def hash_password(password: str, salt: str = "", iterations: int = ITERATIONS) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
    ).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, digest = str(stored).split("$")
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iterations)
        ).hex()
    except (ValueError, AttributeError):
        return False
    return hmac.compare_digest(calc, digest)


class UserStore:
    """`web_users` 表：登录账号、密码哈希、角色。"""

    def __init__(self, db_path: Path | str = DEFAULT_DB):
        self.db_path = Path(db_path)
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS web_users (
                    username TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'guest',
                    display_name TEXT NOT NULL DEFAULT '',
                    must_change INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT ''
                )
                """
            )

    def ensure(
        self,
        username: str,
        password: str,
        role: str = ROLE_GUEST,
        display_name: str = "",
        must_change: int = 0,
    ) -> bool:
        """账号不存在才创建；已存在不覆盖（否则每次重启会重置用户改过的密码）。"""
        username = (username or "").strip()
        if not username or not password:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT username, display_name FROM web_users WHERE username=?",
                (username,),
            ).fetchone()
            if row:
                if display_name and not row["display_name"]:
                    conn.execute(
                        "UPDATE web_users SET display_name=? WHERE username=?",
                        (display_name, username),
                    )
                return False
            conn.execute(
                """
                INSERT INTO web_users
                    (username, password_hash, role, display_name, must_change, created_at)
                VALUES (?, ?, ?, ?, ?, datetime('now', 'localtime'))
                """,
                (
                    username,
                    hash_password(password),
                    role,
                    display_name or username,
                    1 if must_change else 0,
                ),
            )
        return True

    def get(self, username: str) -> dict | None:
        username = (username or "").strip()
        if not username:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM web_users WHERE username=?", (username,)
            ).fetchone()
        return dict(row) if row else None

    def list(self) -> list[dict]:
        """账号列表，不含密码哈希。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT username, role, display_name, must_change, created_at "
                "FROM web_users ORDER BY role='guest', username"
            ).fetchall()
        return [dict(row) for row in rows]

    def set_password(self, username: str, password: str) -> bool:
        if len(password or "") < MIN_PASSWORD_LENGTH:
            return False
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE web_users SET password_hash=?, must_change=0 WHERE username=?",
                (hash_password(password), (username or "").strip()),
            )
        return cur.rowcount > 0

    def check(self, username: str, password: str) -> dict | None:
        record = self.get(username)
        if not record:
            return None
        if not verify_password(password, record["password_hash"]):
            return None
        return record
