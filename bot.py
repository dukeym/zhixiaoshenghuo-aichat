import fcntl
import os
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import config
import runtime_switches
import web_admin
from ai_service import AIService
from board_relay import RelayService
from chat_accounts import AccountStore, DEFAULT_ACCOUNT_ID
from database import Database
from message_assembler import MessageAssembler
from message_processor import MessageProcessor
from recall import handle_recall
from app_logging import get_logger
from wechat_webhook import WeChatWebhook


logger = get_logger("bot")


def split_message(content: str, max_length: int = 150) -> list[str]:
    """尽量按换行拆分，避免比赛或天气信息被截断。"""
    if len(content) <= max_length:
        return [content]

    parts = []
    current = ""
    for line in content.splitlines():
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= max_length:
            current = candidate
            continue
        if current:
            parts.append(current)
        while len(line) > max_length:
            parts.append(line[:max_length])
            line = line[max_length:]
        current = line
    if current:
        parts.append(current)
    return parts


def get_poll_interval() -> float:
    """高频时间段使用 FAST_POLL_INTERVAL，其余时间使用 POLL_INTERVAL。"""
    now = datetime.now().time()
    current_minutes = now.hour * 60 + now.minute

    for window in config.FAST_POLL_WINDOWS.split(","):
        start_text, end_text = window.strip().split("-", 1)
        start_hour, start_minute = map(int, start_text.split(":", 1))
        end_hour, end_minute = map(int, end_text.split(":", 1))
        start = start_hour * 60 + start_minute
        end = end_hour * 60 + end_minute

        if start <= current_minutes < end:
            return config.FAST_POLL_INTERVAL

    return config.POLL_INTERVAL


def send_daily_weather(processor, ai):
    """每天 21:00 后发送一次今天和明天天气。"""
    now = datetime.now()
    if now.hour < 21:
        return
    today = now.date().isoformat()
    if processor.db.get_setting("weather_last_sent") == today:
        return
    try:
        parts = split_message(ai.weather.forecast(), 150)
        for index, part in enumerate(parts, start=1):
            processor.api.send_message(part)
            if index < len(parts):
                time.sleep(1)
        processor.db.save_setting("weather_last_sent", today)
        logger.info("每日天气已发送：%s", today)
    except Exception as exc:
        logger.exception("每日天气发送失败：%s", exc)


def slow_command_ack(text: str) -> str:
    """慢命令先回一句“正在查询”，结果出来再补发，避免用户以为没反应。"""
    stripped = str(text or "").strip()
    lower = stripped.lower()
    if lower == "/xuekao" or lower.startswith("/xuekao "):
        rest = lower[len("/xuekao"):].strip()
        if rest and rest.split()[0] in {"list", "new", "help"}:
            return ""
        return "正在查询学考成绩，请稍等…"
    if lower.startswith("/search "):
        if lower[8:].strip() in {"help", "-h"}:
            return ""
        return "正在联网搜索，请稍等…"
    if lower.startswith("/price "):
        if lower[7:].strip() in {"help", "-h"}:
            return ""
        return "正在查询价格，请稍等…"
    return ""


def is_recall_command(text: str) -> bool:
    command = str(text or "").strip().lower()
    return (
        command in {"/撤回", "/recall"}
        or command.startswith("/撤回 ")
        or command.startswith("/recall ")
    )


def build_pollers(db):
    """按 chat_accounts 表为每个启用的班牌账号建一套 processor + assembler。"""
    store = AccountStore(db.db_path)
    accounts = store.list_accounts(enabled_only=True)
    pollers = []
    for account in accounts:
        processor = MessageProcessor(
            account=account,
            db=db,
            account_store=store,
        )
        pollers.append(
            {
                "processor": processor,
                "assembler": MessageAssembler(),
            }
        )
    return pollers


def process_message(poller, ai, ai_send: bool, relay, message):
    """处理一条消息：分段拼接、互聊指令、慢命令提示、AI 回复与发送。"""
    processor = poller["processor"]
    assembler = poller["assembler"]
    account_id = processor.account_id
    message = dict(message)

    logger.info("[%s] 收到新消息 时间=%s 内容=%s ID=%s",
                processor.account_name,
                message.get("insertTime"),
                message.get("messageContent"),
                message.get("messageGuid"))

    try:
        assembled = assembler.feed(message.get("messageContent", ""))
        if assembled.notice and ai_send:
            for part in split_message(assembled.notice, 150):
                processor.api.send_message(part)
        if assembled.text is None:
            # 这一段只是续行，等后续分段，先标记免得重复轮询。
            processor.db.mark_processed(message["messageGuid"], account_id)
            processor.db.mark_replied(message["messageGuid"], account_id)
            logger.info("[%s] 已缓存分段，累计 %s 字",
                        processor.account_name, assembler.pending_chars())
            return
        message = dict(message, messageContent=assembled.text)

        # 班牌互聊：#dym 内容 / ##pair dym / ##off，命中就不进 AI
        if relay is not None:
            outcome = relay.handle(
                account_id,
                assembled.text,
                message["messageGuid"],
                send_enabled=ai_send,
            )
            if outcome.handled:
                if outcome.reply and ai_send:
                    for part in split_message(outcome.reply, 150):
                        processor.api.send_message(part)
                processor.db.mark_processed(message["messageGuid"], account_id)
                processor.db.mark_replied(message["messageGuid"], account_id)
                logger.info(
                    "[%s] 互聊指令已处理：%s",
                    processor.account_name,
                    outcome.reply or "已转发",
                )
                return

        recall_command = is_recall_command(assembled.text)

        # 慢命令先回执，让对面知道已经收到、正在查。
        if ai_send and not recall_command:
            ack = slow_command_ack(assembled.text)
            if ack:
                try:
                    processor.api.send_message(ack)
                except Exception as exc:
                    logger.warning("[%s] 发送慢命令回执失败：%s",
                                   processor.account_name, exc)

        reply = ai.reply_to(message, account_id=account_id)

        logger.info("[%s] AI 回复: %s", processor.account_name, reply)

        if ai_send:
            replies = reply if isinstance(reply, list) else [reply]
            parts = []
            for item in replies:
                parts.extend(split_message(item, 150))

            for index, part in enumerate(parts, start=1):
                logger.info("[%s] 发送第 %s/%s 条，共 %s 字",
                            processor.account_name,
                            index, len(parts), len(part))

                # “已撤回 N 条”这种反馈不再记入待撤回列表，避免下次撤回撤到自己。
                if recall_command:
                    processor.api.send_message(part, track=False)
                else:
                    processor.api.send_message(part)

                if index < len(parts):
                    time.sleep(1)

            processor.db.mark_processed(message["messageGuid"], account_id)
            processor.db.mark_replied(message["messageGuid"], account_id)

            logger.info("[%s] AI 回复已发送", processor.account_name)
        else:
            # 发送开关关闭时也标记已处理，避免这条消息每次轮询都重新进 AI。
            processor.db.mark_processed(message["messageGuid"], account_id)
            processor.db.mark_replied(message["messageGuid"], account_id)
            logger.info("[%s] AI 发送开关已关闭，本次不会实际发送",
                        processor.account_name)

    except Exception as exc:
        logger.exception("[%s] 处理消息失败: %s", processor.account_name, exc)


class AccountWorker(threading.Thread):
    """每个班牌账号一个后台回复线程，慢命令不会卡住主轮询和其他账号。"""

    def __init__(self, poller, ai, relay):
        super().__init__(
            name=f"reply-{poller['processor'].account_id}",
            daemon=True,
        )
        self.poller = poller
        self.ai = ai
        self.relay = relay
        self.tasks = queue.Queue()
        self._inflight = set()
        self._lock = threading.Lock()

    def enqueue(self, message: dict, ai_send: bool) -> bool:
        guid = message["messageGuid"]
        with self._lock:
            if guid in self._inflight:
                return False
            self._inflight.add(guid)
        self.tasks.put((message, bool(ai_send)))
        return True

    def stop(self):
        self.tasks.put(None)

    def run(self):
        while True:
            item = self.tasks.get()
            if item is None:
                self.tasks.task_done()
                break
            message, ai_send = item
            guid = message["messageGuid"]
            try:
                process_message(self.poller, self.ai, ai_send, self.relay, message)
            except Exception as exc:
                logger.exception(
                    "[%s] 后台处理消息异常: %s",
                    self.poller["processor"].account_name, exc,
                )
            finally:
                with self._lock:
                    self._inflight.discard(guid)
                self.tasks.task_done()


def poll_account(poller, ai, ai_send: bool, relay=None):
    """轮询一个班牌账号，把新消息交给它自己的后台回复线程。"""
    processor = poller["processor"]

    # 定时用 authorization 调登录接口换新 Cookie，过期也能自动续上。
    processor.api.refresh_cookie_if_needed()

    messages = processor.poll()
    worker = poller.get("worker")
    for message in messages:
        if worker is not None:
            worker.enqueue(message, ai_send)
        else:
            process_message(poller, ai, ai_send, relay, message)


LOCK_PATH = Path(__file__).with_name("bot.lock")


def acquire_single_instance_lock():
    """保证同时只有一个 bot 在跑。

    重复启动会两个进程同时轮询同一个班牌，学生收到两条一样的回复，
    端口还会撞 Address already in use。这里用文件锁兜住：拿不到就返回 None。
    """
    handle = open(LOCK_PATH, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def main():
    lock = acquire_single_instance_lock()
    if lock is None:
        logger.error(
            "检测到已有 bot 实例在运行（锁文件 %s），本次启动退出，避免重复轮询", LOCK_PATH
        )
        # 退慢一点，免得 supervisor 每 5 秒重启一次刷日志
        time.sleep(30)
        return

    db = Database()
    pollers = build_pollers(db)
    if not pollers:
        # 理论上 AccountStore 会用 .env 建默认账号，这里兜底。
        pollers = [
            {
                "processor": MessageProcessor(db=db),
                "assembler": MessageAssembler(),
            }
        ]
    primary = next(
        (
            poller
            for poller in pollers
            if poller["processor"].account_id == DEFAULT_ACCOUNT_ID
        ),
        pollers[0],
    )
    primary_processor = primary["processor"]

    runtime_switches.setup(db)
    ai = AIService(db=db)
    relay = RelayService(
        account_store=AccountStore(db.db_path),
        senders={
            poller["processor"].account_id: poller["processor"].api
            for poller in pollers
        },
        db_path=db.db_path,
    )
    pollers_by_id = {
        poller["processor"].account_id: poller for poller in pollers
    }

    def recall_handler(account_id: str, text: str) -> str:
        poller = pollers_by_id.get(account_id) or primary
        return handle_recall(
            poller["processor"].api, db, account_id, text,
        )

    ai.recall_handler = recall_handler

    # 每个账号启动独立的后台回复线程：主线程只负责轮询和定时任务，
    # 慢查询（如 /xuekao 50~90 秒）不会阻塞其他账号或推送。
    for poller in pollers:
        worker = AccountWorker(poller, ai, relay)
        poller["worker"] = worker
        worker.start()

    ai.bridge.set_forwarder(primary_processor.api.send_message)
    ai.bridge.restore_active()
    WeChatWebhook(
        primary_processor.api.send_message,
        logger,
        config.WECHAT_WEBHOOK_HOST,
        config.WECHAT_WEBHOOK_PORT,
        config.WECHAT_WEBHOOK_SECRET,
        config.WECHAT_WEBHOOK_KEYWORD,
        config.SMS_WEBHOOK_SECRET,
        config.SMS_WEBHOOK_KEYWORD,
    ).start()
    web_admin.start(ai, db, logger)

    logger.info("AI Chat Bot 已启动")
    logger.info(
        "轮询班牌账号：%s",
        "、".join(poller["processor"].account_name for poller in pollers),
    )
    logger.info("轮询间隔: %s 秒", config.POLL_INTERVAL)
    logger.info("AI 发送开关: %s", runtime_switches.is_on("ai_send"))

    while True:
        try:
            ai_send = runtime_switches.is_on("ai_send")

            if ai_send and runtime_switches.is_on("daily_weather"):
                send_daily_weather(primary_processor, ai)

            if ai_send and runtime_switches.is_on("scheduled_tasks"):
                for task in ai.pet.due_tasks():
                    if task["task_type"] == "weather":
                        content = ai.weather.forecast()
                    elif task["task_type"] == "english":
                        content = ai.deepseek.chat([
                            {"role": "system", "content": "只输出一条适合学生学习的英文好句，附中文翻译和一句简短词汇解释。只用普通文本，不要 Markdown。"},
                            {"role": "user", "content": "请给我今天的一条英文学习好句。"},
                        ])
                    else:
                        content = f"提醒：{task['remind_at']}，{task['content']}"
                    for part in split_message(content, 150):
                        primary_processor.api.send_message(part)

            for poller in pollers:
                try:
                    poll_account(poller, ai, ai_send, relay)
                except Exception as exc:
                    logger.exception(
                        "[%s] 轮询发生错误: %s；稍后继续尝试",
                        poller["processor"].account_name, exc,
                    )

            time.sleep(get_poll_interval())

        except KeyboardInterrupt:
            logger.info("AI Chat Bot 已停止")
            for poller in pollers:
                worker = poller.get("worker")
                if worker is not None:
                    worker.stop()
            break

        except Exception as exc:
            logger.exception("轮询发生错误: %s；稍后继续尝试", exc)
            time.sleep(get_poll_interval())


if __name__ == "__main__":
    main()