import time

from app_logging import safe_text


MAX_MESSAGE_LENGTH = 150


def split_message(content: str, prefix: str = "", max_length: int = MAX_MESSAGE_LENGTH):
    """按最终发送内容长度拆分，前缀会计入 150 字限制。"""
    content = safe_text(str(content))
    prefix = safe_text(prefix)
    available = max_length - len(prefix)
    if available <= 0:
        raise ValueError("消息前缀已经达到或超过长度限制")
    return [prefix + content[index:index + available] for index in range(0, len(content), available)] or [prefix]


def send_parts(send_func, content: str, prefix: str = "", delay: float = 1):
    parts = split_message(content, prefix)
    for index, part in enumerate(parts):
        send_func(part)
        if index + 1 < len(parts):
            time.sleep(delay)
    return parts
