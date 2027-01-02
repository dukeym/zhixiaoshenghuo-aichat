from datetime import datetime

from app_logging import get_logger


logger = get_logger("recall")

MAX_RECALL_COUNT = 10
RECALL_MATCH_WINDOW_SECONDS = 300


def parse_recall_command(text: str):
    """解析 `/撤回` 或 `/撤回 N`，返回 (数量, 错误提示)。"""
    parts = str(text or "").strip().split()
    if not parts:
        return None, "用法：/撤回 或 /撤回 N（N 为 1-10）"
    command = parts[0].lower()
    if command not in {"/撤回", "/recall"}:
        return None, "不是撤回指令"
    if len(parts) == 1:
        return 1, None
    if len(parts) == 2:
        try:
            count = int(parts[1])
        except (TypeError, ValueError):
            return None, "用法：/撤回 或 /撤回 N（N 为 1-10）"
        if count < 1:
            return None, "撤回数量至少是 1。"
        if count > MAX_RECALL_COUNT:
            return None, f"一次最多撤回 {MAX_RECALL_COUNT} 条消息。"
        return count, None
    return None, "用法：/撤回 或 /撤回 N（N 为 1-10）"


def _parse_time(value: str):
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None


def _time_close(record: dict, message: dict) -> bool:
    sent_at = _parse_time(record.get("sent_at"))
    insert_time = _parse_time(message.get("insertTime"))
    if sent_at is None or insert_time is None:
        return True
    return abs((sent_at - insert_time).total_seconds()) <= RECALL_MATCH_WINDOW_SECONDS


def handle_recall(api, db, account_id: str, text: str) -> str:
    """撤回当前账号下机器人最近发送的若干条消息。

    只撤回 `bot_sent_messages` 里记录过的机器人消息：先用发送记录里的
    messageGuid，没有 guid 时再按内容和时间到平台历史里匹配，避免误撤回
    家长自己手动发的消息。
    """
    count, error = parse_recall_command(text)
    if error:
        return error

    records = db.get_recent_sent_messages(account_id, limit=count + 5)
    if not records:
        return "没有可撤回的机器人消息。"

    try:
        history = api.get_history(page_size=max(50, count * 8)) or []
    except Exception as exc:
        logger.warning("[%s] 撤回时读取历史失败：%s", account_id, exc)
        return f"撤回失败：读取聊天记录出错（{exc}）"

    candidates = []
    for message in history:
        try:
            place = int(message.get("place") or 0)
        except (TypeError, ValueError):
            place = 0
        content = (message.get("messageContent") or "").strip()
        if place != 2 or not content:
            continue
        if content in {"消息已撤回", "该消息已撤回"}:
            continue
        candidates.append(message)

    used_guids = set()
    matches = []
    for record in records:
        if len(matches) >= count:
            break
        record_guid = (record.get("message_guid") or "").strip()
        matched = None
        if record_guid:
            for message in candidates:
                if message.get("messageGuid") == record_guid:
                    matched = message
                    break
        if matched is None:
            content = (record.get("message_content") or "").strip()
            for message in candidates:
                guid = message.get("messageGuid") or ""
                if not guid or guid in used_guids:
                    continue
                if (message.get("messageContent") or "").strip() != content:
                    continue
                if not _time_close(record, message):
                    continue
                matched = message
                break
        if matched is None:
            continue
        guid = matched.get("messageGuid") or record_guid
        if not guid or guid in used_guids:
            continue
        used_guids.add(guid)
        matches.append((record, guid))

    if not matches:
        return "没有找到可撤回的消息（可能已被撤回或超出最近记录范围）。"

    try:
        result = api.delete_messages([guid for _, guid in matches], delete_type=2)
    except Exception as exc:
        logger.warning("[%s] 撤回接口调用失败：%s", account_id, exc)
        return f"撤回失败：{exc}"

    if not isinstance(result, dict) or result.get("messageCode") != 200:
        message = "平台返回异常"
        if isinstance(result, dict):
            message = (
                result.get("errorMessage")
                or result.get("message")
                or f"messageCode={result.get('messageCode')}"
            )
        return f"撤回失败：{message}"

    for record, guid in matches:
        if guid and not (record.get("message_guid") or ""):
            db.update_sent_message_guid(record["id"], guid)
        db.mark_sent_recalled(record["id"])

    if len(matches) < count:
        return f"已撤回 {len(matches)} 条消息（请求 {count} 条，其余未找到）。"
    return f"已撤回 {len(matches)} 条消息。"