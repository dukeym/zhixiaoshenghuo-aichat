import sqlite3
from datetime import datetime
from pathlib import Path

from app_logging import safe_text


DB_PATH = Path("chat_bot.db")


DEFAULT_ACCOUNT_ID = "default"


class Database:
    """SQLite 数据库。"""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _connect(self):
        return sqlite3.connect(self.db_path, timeout=10)

    def _init_db(self):
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    message_guid TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL DEFAULT 'default',
                    message_content TEXT NOT NULL,
                    place INTEGER NOT NULL,
                    insert_time TEXT NOT NULL,
                    processed INTEGER NOT NULL DEFAULT 0,
                    replied INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            # 老库升级：补上 account_id 列（老消息都属于默认账号）。
            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            if "account_id" not in columns:
                conn.execute(
                    "ALTER TABLE messages ADD COLUMN account_id TEXT NOT NULL DEFAULT 'default'"
                )
                conn.execute(
                    "UPDATE messages SET account_id = 'default' WHERE account_id = ''"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_account_time "
                "ON messages(account_id, insert_time)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_memory (
                    memory_key TEXT PRIMARY KEY,
                    summary TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                )
                """
            )
            # 机器人自己发出的消息记录，供 /撤回 找回最近几条消息的 messageGuid。
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_sent_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL DEFAULT 'default',
                    message_guid TEXT NOT NULL DEFAULT '',
                    message_content TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    recalled INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_sent_messages_account "
                "ON bot_sent_messages(account_id, recalled, id)"
            )
            conn.commit()

    def message_exists(self, message_guid: str, account_id: str | None = None) -> bool:
        sql = "SELECT 1 FROM messages WHERE message_guid = ?"
        params = [message_guid]
        if account_id:
            sql += " AND account_id = ?"
            params.append(account_id)
        sql += " LIMIT 1"
        with self._connect() as conn:
            cursor = conn.execute(sql, params)
            return cursor.fetchone() is not None

    def message_pending(self, message_guid: str, account_id: str | None = None) -> bool:
        """判断消息是否已保存但尚未成功处理。"""
        sql = "SELECT processed FROM messages WHERE message_guid = ?"
        params = [message_guid]
        if account_id:
            sql += " AND account_id = ?"
            params.append(account_id)
        with self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return row is not None and int(row[0]) == 0

    def save_message(self, message: dict, account_id: str = DEFAULT_ACCOUNT_ID,
                     processed: int = 0):
        content = message.get("messageContent")
        if content is None:
            content = ""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO messages (
                    message_guid,
                    account_id,
                    message_content,
                    place,
                    insert_time,
                    processed,
                    replied
                )
                VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    message["messageGuid"],
                    account_id or DEFAULT_ACCOUNT_ID,
                    safe_text(str(content).strip()),
                    int(message.get("place") or 0),
                    message.get("insertTime") or "",
                    int(processed),
                ),
            )
            conn.commit()

    def mark_processed(self, message_guid: str, account_id: str | None = None):
        sql = "UPDATE messages SET processed = 1 WHERE message_guid = ?"
        params = [message_guid]
        if account_id:
            sql += " AND account_id = ?"
            params.append(account_id)
        with self._connect() as conn:
            conn.execute(sql, params)
            conn.commit()

    def mark_replied(self, message_guid: str, account_id: str | None = None):
        sql = "UPDATE messages SET replied = 1 WHERE message_guid = ?"
        params = [message_guid]
        if account_id:
            sql += " AND account_id = ?"
            params.append(account_id)
        with self._connect() as conn:
            conn.execute(sql, params)
            conn.commit()

    def save_sent_message(self, account_id: str, content: str,
                          message_guid: str = "") -> int:
        """记录一条机器人发出的消息，返回记录 id。"""
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO bot_sent_messages
                    (account_id, message_guid, message_content, sent_at, recalled)
                VALUES (?, ?, ?, ?, 0)
                """,
                (
                    account_id or DEFAULT_ACCOUNT_ID,
                    message_guid or "",
                    safe_text(str(content or "").strip()),
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid)

    def get_recent_sent_messages(self, account_id: str, limit: int = 10) -> list[dict]:
        """最近未撤回的机器人消息，按发送先后倒序（最新在前）。"""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, message_guid, message_content, sent_at
                FROM bot_sent_messages
                WHERE account_id = ? AND recalled = 0
                ORDER BY id DESC LIMIT ?
                """,
                (account_id or DEFAULT_ACCOUNT_ID, int(limit)),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_sent_message_guid(self, record_id: int, message_guid: str):
        with self._connect() as conn:
            conn.execute(
                "UPDATE bot_sent_messages SET message_guid = ? WHERE id = ?",
                (message_guid or "", int(record_id)),
            )
            conn.commit()

    def mark_sent_recalled(self, record_id: int):
        with self._connect() as conn:
            conn.execute(
                "UPDATE bot_sent_messages SET recalled = 1 WHERE id = ?",
                (int(record_id),),
            )
            conn.commit()

    def get_recent_messages(
        self,
        limit: int = 20,
        account_id: str | None = None,
    ) -> list[dict]:
        """获取最近的聊天记录；传 account_id 时只看该班牌账号。"""

        sql = (
            "SELECT message_guid, account_id, message_content, place, insert_time "
            "FROM messages WHERE message_guid NOT LIKE 'terminal-%'"
        )
        params: list = []
        if account_id:
            sql += " AND account_id = ?"
            params.append(account_id)
        sql += " ORDER BY insert_time DESC, rowid DESC LIMIT ?"
        params.append(limit)

        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()

        return [dict(row) for row in reversed(rows)]

    def get_message_count(self, account_id: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM messages WHERE message_guid NOT LIKE 'terminal-%'"
        params: list = []
        if account_id:
            sql += " AND account_id = ?"
            params.append(account_id)
        with self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row[0])

    def count_messages_on(self, date_prefix: str, account_id: str | None = None) -> int:
        """统计某一天（insert_time 以 YYYY-MM-DD 开头）的消息数。"""
        sql = (
            "SELECT COUNT(*) FROM messages "
            "WHERE message_guid NOT LIKE 'terminal-%' "
            "AND insert_time LIKE ?"
        )
        params: list = [f"{date_prefix}%"]
        if account_id:
            sql += " AND account_id = ?"
            params.append(account_id)
        with self._connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row[0])

    def get_summary(self, account_id: str | None = None) -> str:
        memory_key = account_id or DEFAULT_ACCOUNT_ID
        with self._connect() as conn:
            row = conn.execute(
                "SELECT summary FROM conversation_memory WHERE memory_key = ?",
                (memory_key,),
            ).fetchone()
        return row[0] if row else ""

    def save_summary(self, summary: str, account_id: str | None = None):
        memory_key = account_id or DEFAULT_ACCOUNT_ID
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO conversation_memory
                    (memory_key, summary, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(memory_key) DO UPDATE SET
                    summary = excluded.summary,
                    updated_at = excluded.updated_at
                """,
                (memory_key, summary.strip()),
            )
            conn.commit()

    def clear_summary(self, account_id: str | None = None):
        memory_key = account_id or DEFAULT_ACCOUNT_ID
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM conversation_memory WHERE memory_key = ?",
                (memory_key,),
            )
            conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT setting_value
                FROM bot_settings
                WHERE setting_key = ?
                """,
                (key,),
            ).fetchone()
        return row[0] if row else default

    def save_setting(self, key: str, value: str):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bot_settings (setting_key, setting_value)
                VALUES (?, ?)
                ON CONFLICT(setting_key) DO UPDATE SET
                    setting_value = excluded.setting_value
                """,
                (key, value),
            )
            conn.commit()