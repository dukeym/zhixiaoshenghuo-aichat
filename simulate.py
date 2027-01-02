from app_logging import get_logger
from chat_api import ChatAPI


logger = get_logger("simulate")

MAX_CONTENT_LENGTH = 150
DIRECTIONS = {
    "student_to_guardian": "学生 → 家长",
    "guardian_to_student": "家长 → 学生",
}


class SimulateError(Exception):
    """模拟发送时的参数或平台错误。"""


def build_api(account: dict, on_credentials_change=None) -> ChatAPI:
    return ChatAPI(account, on_credentials_change=on_credentials_change)


def send_simulated(api: ChatAPI, direction: str, content: str,
                   account: dict | None = None) -> dict:
    """按方向发送一条模拟消息，返回发送结果摘要。"""
    account = account or {}
    content = str(content or "").strip()
    if not content:
        raise SimulateError("请输入要模拟发送的内容")
    if len(content) > MAX_CONTENT_LENGTH:
        raise SimulateError(f"单条模拟消息最多 {MAX_CONTENT_LENGTH} 字")

    if direction == "guardian_to_student":
        # 家长端 → 学生班牌：等同家长在手机端发消息，不触发机器人回复。
        result = api.send_message(content, track=False)
    elif direction == "student_to_guardian":
        # 学生/班牌端 → 家长：会出现在聊天记录里并触发机器人回复。
        result = api.send_student_message(
            content,
            guardian_guid=account.get("guardian_guid", ""),
            relation=account.get("relation") or "家长",
        )
    else:
        raise SimulateError("不支持的模拟发送方向")

    if not isinstance(result, dict) or result.get("messageCode") != 200:
        detail = "平台返回异常"
        if isinstance(result, dict):
            detail = (
                result.get("errorMessage")
                or result.get("message")
                or f"messageCode={result.get('messageCode')}"
            )
        raise SimulateError(f"平台返回错误：{detail}")

    return {
        "direction": direction,
        "direction_label": DIRECTIONS.get(direction, direction),
        "content": content,
        "messageGuid": ChatAPI.extract_message_guid(result),
        "messageCode": result.get("messageCode"),
    }


def fetch_recent_messages(api: ChatAPI, limit: int = 30) -> list[dict]:
    """从平台读取最近聊天记录，供网页“模拟消息”页预览。"""
    history = api.get_history(page_size=max(1, min(int(limit), 50))) or []
    items = []
    for message in history:
        try:
            place = int(message.get("place") or 0)
        except (TypeError, ValueError):
            place = 0
        if place == 1:
            direction = "student_to_guardian"
        elif place == 2:
            direction = "guardian_to_student"
        else:
            direction = "system"
        content = message.get("messageContent")
        if not isinstance(content, str):
            content = ""
        content = content.strip()
        try:
            voice_time = int(message.get("messageVoiceTime") or 0)
        except (TypeError, ValueError):
            voice_time = 0
        if message.get("messageVoice") or voice_time > 0:
            if not content:
                content = "[语音消息]"
        if not content:
            content = "[空消息]"
        items.append({
            "messageGuid": message.get("messageGuid") or "",
            "direction": direction,
            "direction_label": DIRECTIONS.get(direction, "系统消息"),
            "content": content,
            "time": message.get("insertTime") or "",
            "place": place,
        })
    # 平台接口一般新消息在前，翻成旧 → 新方便网页展示。
    items.reverse()
    return items