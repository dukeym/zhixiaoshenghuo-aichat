import json
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

import requests

import config
from app_logging import get_logger, safe_text
from message_sender import send_parts


logger = get_logger("message_bridge")
BRIDGE_DB_PATH = Path("message_bridge.db")
HISTORY_FLAGS = {"-H", "-hist", "-history", "--history", "--hist"}
HELP_FLAGS = {"-h", "--help"}


class MessageBridge:
    """通过 ntfy 为联系人建立当天有效的网页消息通道。"""

    def __init__(self, db_path=BRIDGE_DB_PATH):
        self.db_path = db_path
        self.forwarder = None
        self._threads = {}
        self._stop_events = {}
        self._init_db()

    def _connect(self):
        return sqlite3.connect(self.db_path)

    def _init_db(self):
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS channels (
                    name TEXT PRIMARY KEY,
                    topic TEXT NOT NULL UNIQUE,
                    active_date TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS received_messages (
                    message_id TEXT PRIMARY KEY,
                    channel TEXT NOT NULL,
                    received_at TEXT NOT NULL
                )
            """)
            conn.commit()

    @staticmethod
    def parse_contact_args(argument):
        """解析 /mset 参数，返回 (名称, 是否补发历史, 是否查看帮助)。

        选项可以放在名称前后，与常见命令行习惯一致。
        """
        name_tokens = []
        include_history = False
        want_help = False
        for token in argument.split():
            if token in HISTORY_FLAGS:
                include_history = True
            elif token in HELP_FLAGS:
                want_help = True
            elif token.startswith("-"):
                raise ValueError(
                    f"不支持的选项：{token}。可用：-H、-hist、-history，或 -h 查看帮助。"
                )
            else:
                name_tokens.append(token)
        if len(name_tokens) > 1:
            raise ValueError("联系人名称只能有一个，且不能包含空格。")
        name = name_tokens[0] if name_tokens else ""
        return name, include_history, want_help

    def set_forwarder(self, send_func):
        self.forwarder = send_func

    def set_contact(self, name, include_history=False):
        name = safe_text(name.strip())
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            return "主题名称只能包含字母、数字、短横线和下划线，长度 1 到 64。"
        self.close_all()
        topic = name
        today = datetime.now().date().isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO channels(name, topic, active_date, enabled) VALUES (?, ?, ?, 1) "
                "ON CONFLICT(name) DO UPDATE SET topic=excluded.topic, active_date=excluded.active_date, enabled=1",
                (name, topic, today),
            )
            conn.commit()
        if include_history:
            self._forward_history(name, topic)
        self._start_listener(name, topic)
        suffix = "（已补发当天缓存消息）" if include_history else ""
        return f"已绑定 {name}。网页/ntfy 主题：{config.NTFY_BASE_URL}/{topic}\n有效期：今天。{suffix}"

    def _message_seen(self, message_id):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM received_messages WHERE message_id = ? LIMIT 1",
                (message_id,),
            ).fetchone()
        return row is not None

    def _mark_message_seen(self, message_id, channel):
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO received_messages(message_id, channel, received_at) "
                "VALUES (?, ?, ?)",
                (message_id, channel, datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()

    def _forward_event(self, name, event):
        """转发一条 ntfy 消息，过滤机器人自己发出的消息并去重。"""
        content = safe_text(event.get("message", ""))
        if not content:
            return False
        if event.get("title") == "[SCHOOL]" or content.startswith("【学校】"):
            return False
        message_id = str(event.get("id") or event.get("sequence_id") or "")
        if message_id and self._message_seen(message_id):
            return False
        if not self.forwarder:
            logger.error("ntfy 消息无法转发：班牌发送器尚未设置")
            return False
        send_parts(self.forwarder, content, f"[{name}] ")
        if message_id:
            self._mark_message_seen(message_id, name)
        return True

    def _forward_history(self, name, topic):
        """补发今天 0 点以来 ntfy 服务器缓存的消息。"""
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        since = int(midnight.timestamp())
        url = f"{config.NTFY_BASE_URL}/{topic}/json"
        try:
            response = requests.get(
                url,
                params={"poll": "1", "since": since},
                timeout=15,
            )
            response.raise_for_status()
        except Exception as exc:
            logger.warning("拉取 ntfy 历史消息失败：%s", exc)
            return 0
        count = 0
        for line in response.iter_lines(decode_unicode=True):
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("event") not in {None, "message"}:
                continue
            if self._forward_event(name, event):
                count += 1
        logger.info("已检查 ntfy 历史缓存：主题=%s，补发=%s 条", topic, count)
        return count

    def current(self):
        today = datetime.now().date().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT name, topic, active_date FROM channels "
                "WHERE enabled=1 AND active_date=? ORDER BY rowid DESC LIMIT 1",
                (today,),
            ).fetchone()
            conn.execute(
                "UPDATE channels SET enabled=0 WHERE enabled=1 AND active_date<>?",
                (today,),
            )
            conn.commit()
        if row is None:
            self.close_all()
        return row

    def disable(self):
        self.close_all()
        with self._connect() as conn:
            conn.execute("UPDATE channels SET enabled=0")
            conn.commit()
        return "已关闭当前消息通道。"

    def send(self, content):
        current = self.current()
        if not current:
            return "当前没有绑定联系人，请先使用 /mset 名称。"
        name, topic, _ = current
        try:
            def publish(part):
                response = requests.post(
                    f"{config.NTFY_BASE_URL}/{topic}",
                    data=part.encode("utf-8"),
                    headers={"Title": "[SCHOOL]"},
                    timeout=15,
                )
                response.raise_for_status()

            send_parts(publish, content, "", delay=1)
            return f"已发送给 {name}。"
        except Exception as exc:
            logger.exception("ntfy 消息发送失败：%s", exc)
            return f"发送失败：{safe_text(str(exc))}"

    def _start_listener(self, name, topic):
        try:
            import websocket
        except ImportError:
            logger.warning("未安装 websocket-client，使用 ntfy JSON 长连接监听联系人消息")
            websocket = None
        stop_event = threading.Event()
        self._stop_events[name] = stop_event
        thread = threading.Thread(
            target=self._listen,
            args=(name, topic, stop_event, websocket),
            daemon=True,
            name=f"ntfy-{name}",
        )
        self._threads[name] = thread
        thread.start()

    def _listen(self, name, topic, stop_event, websocket):
        websocket_base = config.NTFY_BASE_URL
        if websocket_base.startswith("https://"):
            websocket_base = "wss://" + websocket_base[len("https://"):]
        elif websocket_base.startswith("http://"):
            websocket_base = "ws://" + websocket_base[len("http://"):]
        url = f"{websocket_base}/{topic}/ws"
        while not stop_event.is_set():
            if datetime.now().date().isoformat() != self._active_date(name):
                stop_event.set()
                break
            if websocket is None:
                if not self._listen_json(name, topic, stop_event):
                    stop_event.wait(5)
                continue
            try:
                socket = websocket.create_connection(url, timeout=30)
                logger.info("ntfy WebSocket 已连接：%s", topic)
                socket.settimeout(5)
                while not stop_event.is_set():
                    try:
                        raw = socket.recv()
                    except Exception as exc:
                        if "timed out" in str(exc).lower():
                            continue
                        raise
                    if not raw:
                        break
                    if stop_event.is_set():
                        break
                    event = json.loads(raw)
                    if event.get("event") != "message":
                        continue
                    content = safe_text(event.get("message", ""))
                    logger.info("收到 ntfy 消息：主题=%s，长度=%s", topic, len(content))
                    if self._forward_event(name, event):
                        logger.info("ntfy 消息已转发到班牌：%s", name)
                socket.close()
            except Exception as exc:
                logger.warning("ntfy 监听 %s 断开：%s，稍后重连", name, exc)
                if not self._listen_json(name, topic, stop_event):
                    stop_event.wait(5)

    def _listen_json(self, name, topic, stop_event):
        """WebSocket 失败时使用 ntfy JSON 长连接作为备用通道。"""
        url = f"{config.NTFY_BASE_URL}/{topic}/json"
        try:
            response = requests.get(url, stream=True, timeout=(15, 60))
            response.raise_for_status()
            logger.info("ntfy JSON 长连接已连接：%s", topic)
            for line in response.iter_lines(decode_unicode=True):
                if stop_event.is_set():
                    break
                if datetime.now().date().isoformat() != self._active_date(name):
                    stop_event.set()
                    break
                if not line:
                    continue
                event = json.loads(line)
                if event.get("event") != "message":
                    continue
                content = safe_text(event.get("message", ""))
                logger.info("收到 ntfy JSON 消息：主题=%s，长度=%s", topic, len(content))
                if self._forward_event(name, event):
                    logger.info("ntfy JSON 消息已转发到班牌：%s", name)
            return True
        except Exception as exc:
            logger.warning("ntfy JSON 长连接失败：%s", exc)
            return False

    def _active_date(self, name):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT active_date FROM channels WHERE name=? AND enabled=1",
                (name,),
            ).fetchone()
        return row[0] if row else ""

    def restore_active(self):
        """恢复今天仍有效的联系人监听（服务重启后调用）。"""
        current = self.current()
        if not current:
            return None
        name, topic, _ = current
        thread = self._threads.get(name)
        if thread and thread.is_alive():
            return name
        self._start_listener(name, topic)
        logger.info("已恢复联系人消息监听：%s", name)
        return name

    def close_all(self):
        for event in self._stop_events.values():
            event.set()
        self._threads.clear()
        self._stop_events.clear()
