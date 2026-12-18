import sqlite3
from pathlib import Path

from app_logging import safe_text


DB_PATH = Path("chat_bot.db")


class Database:
    """SQLite 数据库。"""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _connect(self):
        return sqlite3.connect(self.db_path)

    def _init_db(self):
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    message_guid TEXT PRIMARY KEY,
                    message_content TEXT NOT NULL,
                    place INTEGER NOT NULL,
                    insert_time TEXT NOT NULL,
                    processed INTEGER NOT NULL DEFAULT 0,
                    replied INTEGER NOT NULL DEFAULT 0
                )
                """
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
            conn.commit()

    def message_exists(self, message_guid: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                SELECT 1
                FROM messages
                WHERE message_guid = ?
                LIMIT 1
                """,
                (message_guid,),
            )

            return cursor.fetchone() is not None

    def message_pending(self, message_guid: str) -> bool:
        """判断消息是否已保存但尚未成功处理。"""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT processed
                FROM messages
                WHERE message_guid = ?
                """,
                (message_guid,),
            ).fetchone()
        return row is not None and int(row[0]) == 0

    def save_message(self, message: dict):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO messages (
                    message_guid,
                    message_content,
                    place,
                    insert_time,
                    processed,
                    replied
                )
                VALUES (?, ?, ?, ?, 0, 0)
                """,
                (
                    message["messageGuid"],
                    safe_text(message["messageContent"].strip()),
                    int(message["place"]),
                    message["insertTime"],
                ),
            )
            conn.commit()

    def mark_processed(self, message_guid: str):
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE messages
                SET processed = 1
                WHERE message_guid = ?
                """,
                (message_guid,),
            )
            conn.commit()

    def mark_replied(self, message_guid: str):
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE messages
                SET replied = 1
                WHERE message_guid = ?
                """,
                (message_guid,),
            )
            conn.commit()
    def get_recent_messages(
        self,
        limit: int = 20,
    ) -> list[dict]:
        """获取最近的聊天记录。"""

        with self._connect() as conn:
            conn.row_factory = sqlite3.Row

            cursor = conn.execute(
                """
                SELECT
                    message_guid,
                    message_content,
                    place,
                    insert_time
                FROM messages
                WHERE message_guid NOT LIKE 'terminal-%'
                ORDER BY insert_time DESC, rowid DESC
                LIMIT ?
                """,
                (limit,),
            )

            rows = cursor.fetchall()

        return [dict(row) for row in reversed(rows)]

    def get_message_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM messages "
                "WHERE message_guid NOT LIKE 'terminal-%'"
            ).fetchone()
        return int(row[0])

    def count_messages_on(self, date_prefix: str) -> int:
        """统计某一天（insert_time 以 YYYY-MM-DD 开头）的消息数。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM messages "
                "WHERE message_guid NOT LIKE 'terminal-%' "
                "AND insert_time LIKE ?",
                (f"{date_prefix}%",),
            ).fetchone()
        return int(row[0])

    def get_summary(self) -> str:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT summary
                FROM conversation_memory
                WHERE memory_key = 'default'
                """
            ).fetchone()
        return row[0] if row else ""

    def save_summary(self, summary: str):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO conversation_memory
                    (memory_key, summary, updated_at)
                VALUES ('default', ?, CURRENT_TIMESTAMP)
                ON CONFLICT(memory_key) DO UPDATE SET
                    summary = excluded.summary,
                    updated_at = excluded.updated_at
                """,
                (summary.strip(),),
            )
            conn.commit()

    def clear_summary(self):
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM conversation_memory WHERE memory_key = 'default'"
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
