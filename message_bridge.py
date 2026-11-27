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
            conn.commit()

    def set_forwarder(self, send_func):
        self.forwarder = send_func

    def set_contact(self, name):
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
        self._start_listener(name, topic)
        return f"已绑定 {name}。网页/ntfy 主题：{config.NTFY_BASE_URL}/{topic}\n有效期：今天。"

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
            logger.warning("未安装 websocket-client，联系人消息监听暂未启动")
            return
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
                    event = json.loads(raw)
                    if event.get("event") != "message":
                        continue
                    content = safe_text(event.get("message", ""))
                    logger.info("收到 ntfy 消息：主题=%s，长度=%s", topic, len(content))
                    if event.get("title") == "[SCHOOL]" or content.startswith("【学校】"):
                        continue
                    if not self.forwarder:
                        logger.error("ntfy 消息无法转发：班牌发送器尚未设置")
                        continue
                    send_parts(self.forwarder, content, f"[{name}] ")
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
                if not line:
                    continue
                event = json.loads(line)
                if event.get("event") != "message":
                    continue
                content = safe_text(event.get("message", ""))
                logger.info("收到 ntfy JSON 消息：主题=%s，长度=%s", topic, len(content))
                if event.get("title") == "[SCHOOL]" or content.startswith("【学校】"):
                    continue
                if self.forwarder:
                    send_parts(self.forwarder, content, f"[{name}] ")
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

    def close_all(self):
        for event in self._stop_events.values():
            event.set()
        self._threads.clear()
        self._stop_events.clear()
