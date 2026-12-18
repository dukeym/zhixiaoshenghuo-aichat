import time
from datetime import datetime

import config
import runtime_switches
import web_admin
from ai_service import AIService
from message_assembler import MessageAssembler
from message_processor import MessageProcessor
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


def main():
    processor = MessageProcessor()
    runtime_switches.setup(processor.db)
    ai = AIService()
    assembler = MessageAssembler()
    ai.bridge.set_forwarder(processor.api.send_message)
    ai.bridge.restore_active()
    WeChatWebhook(
        processor.api.send_message,
        logger,
        config.WECHAT_WEBHOOK_HOST,
        config.WECHAT_WEBHOOK_PORT,
        config.WECHAT_WEBHOOK_SECRET,
        config.WECHAT_WEBHOOK_KEYWORD,
    ).start()
    web_admin.start(ai, processor.db, logger)

    logger.info("AI Chat Bot 已启动")
    logger.info("轮询间隔: %s 秒", config.POLL_INTERVAL)
    logger.info("AI 发送开关: %s", runtime_switches.is_on("ai_send"))

    while True:
        try:
            ai_send = runtime_switches.is_on("ai_send")

            if ai_send and runtime_switches.is_on("daily_weather"):
                send_daily_weather(processor, ai)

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
                        processor.api.send_message(part)
            messages = processor.poll()

            for message in messages:
                logger.info("收到新消息 时间=%s 内容=%s ID=%s",
                            message["insertTime"],
                            message["messageContent"],
                            message["messageGuid"])

                try:
                    assembled = assembler.feed(message.get("messageContent", ""))
                    if assembled.notice and ai_send:
                        for part in split_message(assembled.notice, 150):
                            processor.api.send_message(part)
                    if assembled.text is None:
                        # 这一段只是续行，等后续分段，先标记免得重复轮询。
                        processor.db.mark_processed(message["messageGuid"])
                        processor.db.mark_replied(message["messageGuid"])
                        logger.info("已缓存分段，累计 %s 字", assembler.pending_chars())
                        continue
                    message = dict(message, messageContent=assembled.text)

                    reply = ai.reply_to(message)

                    logger.info("AI 回复: %s", reply)

                    if ai_send:
                        replies = reply if isinstance(reply, list) else [reply]
                        parts = []
                        for item in replies:
                            parts.extend(split_message(item, 150))

                        for index, part in enumerate(parts, start=1):
                            logger.info("发送第 %s/%s 条，共 %s 字",
                                        index, len(parts), len(part))

                            processor.api.send_message(part)

                            if index < len(parts):
                                time.sleep(1)

                        processor.db.mark_processed(
                            message["messageGuid"]
                        )
                        processor.db.mark_replied(
                            message["messageGuid"]
                        )

                        logger.info("AI 回复已发送")
                    else:
                        logger.info("AI 发送开关已关闭，本次不会实际发送")

                except Exception as exc:
                    logger.exception("处理消息失败: %s", exc)

            time.sleep(get_poll_interval())

        except KeyboardInterrupt:
            logger.info("AI Chat Bot 已停止")
            break

        except Exception as exc:
            logger.exception("轮询发生错误: %s；稍后继续尝试", exc)
            time.sleep(get_poll_interval())


if __name__ == "__main__":
    main()
