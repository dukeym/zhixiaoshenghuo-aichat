"""班牌账号存储（`chat_accounts` 表）。

一个控制台登录账号（`web_users`）名下可以绑定多个班牌聊天账号，
每个班牌账号有自己的 authorization / cookie / guardianId / loginGuid 等
抓包参数。`owner` 字段记录它归属于哪个登录账号：管理员能看到全部，
访客只能看到自己名下的。

首次启动时如果表是空的，会把 `.env` 里原来的单账号配置写成
`id='default'` 的默认账号，老部署升级后行为不变；之后 cookie 由
`ChatAPI` 通过登录接口刷新后回写到这里（重启也不用再手工改 `.env`）。
"""

import sqlite3
from pathlib import Path

import config


DEFAULT_DB = Path("chat_bot.db")
DEFAULT_ACCOUNT_ID = "default"
DEFAULT_ACCOUNT_ROLE = "家长账号"

COLUMNS = (
    "id",
    "name",
    "role",
    "owner",
    "enabled",
    "authorization",
    "cookie",
    "unit_guid",
    "guardian_id",
    "student_id",
    "student_guid",
    "login_guid",
    "ding_corp_id",
    "cookie_refreshed_at",
)


class AccountStore:
    """`chat_accounts` 表：每个班牌账号一行。"""

    def __init__(self, db_path: Path | str = DEFAULT_DB):
        self.db_path = Path(db_path)
        self.init_db()
        self.ensure_default_from_env()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_accounts (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT '',
                    owner TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    authorization TEXT NOT NULL DEFAULT '',
                    cookie TEXT NOT NULL DEFAULT '',
                    unit_guid TEXT NOT NULL DEFAULT '',
                    guardian_id TEXT NOT NULL DEFAULT '',
                    student_id TEXT NOT NULL DEFAULT '',
                    student_guid TEXT NOT NULL DEFAULT '',
                    login_guid TEXT NOT NULL DEFAULT '',
                    ding_corp_id TEXT NOT NULL DEFAULT '',
                    cookie_refreshed_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        data = {key: row[key] for key in row.keys()}
        data["enabled"] = bool(data.get("enabled", 1))
        return data

    def ensure_default_from_env(self) -> bool:
        """表里还没有默认账号时，用 `.env` 的老配置创建一条。"""
        if self.get(DEFAULT_ACCOUNT_ID):
            return False
        self.upsert_account(
            {
                "id": DEFAULT_ACCOUNT_ID,
                "name": config.WEB_ACCOUNT_NAME or DEFAULT_ACCOUNT_ROLE,
                "role": DEFAULT_ACCOUNT_ROLE,
                "owner": config.WEB_ADMIN_USER or "admin",
                "enabled": True,
                "authorization": config.CHAT_AUTHORIZATION,
                "cookie": config.CHAT_COOKIE,
                "unit_guid": config.UNIT_GUID,
                "guardian_id": config.GUARDIAN_ID,
                "student_id": config.STUDENT_ID,
                "student_guid": config.STUDENT_GUID,
                "login_guid": config.LOGIN_GUID,
                "ding_corp_id": config.DING_CORP_ID,
            }
        )
        return True

    def get(self, account_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM chat_accounts WHERE id = ?",
                (account_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_accounts(self, enabled_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM chat_accounts"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY rowid"
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def upsert_account(self, account: dict) -> dict:
        """新增或整体更新一个班牌账号（不改动未提供的字段）。"""
        account_id = str(account.get("id") or "").strip()
        if not account_id:
            raise ValueError("班牌账号缺少 id")
        fields = [
            "id",
            "name",
            "role",
            "owner",
            "enabled",
            "authorization",
            "cookie",
            "unit_guid",
            "guardian_id",
            "student_id",
            "student_guid",
            "login_guid",
            "ding_corp_id",
        ]
        values = []
        for field in fields:
            if field == "id":
                values.append(account_id)
            elif field == "enabled":
                values.append(1 if account.get(field, True) else 0)
            else:
                values.append(str(account.get(field, "") or ""))
        placeholders = ", ".join("?" for _ in fields)
        updates = ", ".join(
            f"{field}=excluded.{field}" for field in fields if field != "id"
        )
        with self._connect() as conn:
            conn.execute(
                f"INSERT INTO chat_accounts ({', '.join(fields)}) VALUES ({placeholders}) "
                f"ON CONFLICT(id) DO UPDATE SET {updates}",
                values,
            )
            conn.commit()
        return self.get(account_id)

    def update_credentials(
        self,
        account_id: str,
        cookie: str = "",
        authorization: str = "",
    ) -> bool:
        """保存登录接口刷新回来的 cookie / authorization。"""
        sets = []
        params = []
        if cookie:
            sets.append("cookie = ?")
            params.append(cookie)
        if authorization:
            sets.append("authorization = ?")
            params.append(authorization)
        if not sets:
            return False
        sets.append(
            "cookie_refreshed_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')"
        )
        sets.append(
            "updated_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')"
        )
        params.append(account_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE chat_accounts SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            conn.commit()
        return True