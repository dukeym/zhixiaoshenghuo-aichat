import config
from app_logging import get_logger
from chat_api import ChatAPI
from database import Database


logger = get_logger("message_processor")


class MessageProcessor:
    """负责获取、去重和筛选某个班牌账号的聊天消息。"""

    def __init__(self, account: dict | None = None, db: Database | None = None,
                 account_store=None, api=None):
        self.db = db or Database()
        self.account_store = account_store
        self.account = dict(account or {})
        self.account_id = self.account.get("id") or "default"
        self.account_name = (
            self.account.get("name")
            or config.WEB_ACCOUNT_NAME
            or self.account_id
        )
        self.account.setdefault("id", self.account_id)
        self.account.setdefault("name", self.account_name)

        if api is not None:
            self.api = api
        else:
            self.api = ChatAPI(
                self.account,
                on_credentials_change=self._on_credentials_change,
                on_message_sent=self._on_message_sent,
            )

    def _on_credentials_change(self, cookie: str = "", authorization: str = ""):
        """ChatAPI 刷新 Cookie / authorization 后同步到内存和数据库。"""
        if cookie:
            self.account["cookie"] = cookie
        if authorization:
            self.account["authorization"] = authorization
        if self.account_store is not None:
            self.account_store.update_credentials(
                self.account_id,
                cookie=cookie,
                authorization=authorization,
            )

    def _on_message_sent(self, content: str, message_guid: str = ""):
        """记录机器人发出的消息，供 /撤回 使用。"""
        self.db.save_sent_message(self.account_id, content, message_guid)

    @staticmethod
    def is_text_message(message: dict) -> bool:
        """判断消息是否是可以交给 AI 的普通文本。

        班牌/家长端历史里除了文本，还可能出现语音（messageVoice）、
        已撤回占位文本、空内容或系统消息；这些不能交给 AI，也不能在
        `messageContent` 上直接 strip，否则会报错或把空消息送给模型。
        """
        content = message.get("messageContent")
        if not isinstance(content, str) or not content.strip():
            return False
        if message.get("messageVoice"):
            return False
        try:
            if int(message.get("messageVoiceTime") or 0) > 0:
                return False
        except (TypeError, ValueError):
            pass
        if content.strip() in {"消息已撤回", "该消息已撤回"}:
            return False
        return True

    def _seed_existing_history(self, messages: list[dict]) -> bool:
        """新账号第一次轮询时，把已有历史记为已处理，避免回复旧消息。

        只有这个账号在数据库里一条消息都没有时才会触发。已有历史数据的
        老账号不会被跳过，消息照常处理。返回 True 表示本次已完成播种。
        """
        seed_key = f"poll_seeded:{self.account_id}"
        if self.db.get_setting(seed_key) == "1":
            return False
        if self.db.get_message_count(self.account_id) > 0:
            # 老账号：已有历史，直接标记为已登记，不影响后续处理。
            self.db.save_setting(seed_key, "1")
            return False

        for message in messages:
            if not message.get("messageGuid"):
                continue
            try:
                self.db.save_message(message, self.account_id, processed=1)
            except Exception as exc:
                logger.warning(
                    "[%s] 播种历史消息失败 id=%s: %s",
                    self.account_name, message.get("messageGuid"), exc,
                )
        latest = max(
            (str(message.get("insertTime") or "") for message in messages),
            default="",
        )
        self.db.save_setting(seed_key, "1")
        self.db.save_setting(f"poll_seeded_at:{self.account_id}", latest)
        logger.info(
            "[%s] 首次轮询：记录 %s 条历史消息水位线（最新 %s），不回复旧消息",
            self.account_name, len(messages), latest or "无",
        )
        return True

    def poll(self):
        """轮询一次聊天记录，返回新的对方文本消息。"""

        messages = self.api.get_history() or []

        if self._seed_existing_history(messages):
            return []

        new_messages = []

        for message in messages:
            message_guid = message.get("messageGuid")
            if not message_guid:
                continue
            try:
                place = int(message.get("place") or 0)
            except (TypeError, ValueError):
                place = 0
            text_ok = self.is_text_message(message)

            if self.db.message_exists(message_guid, self.account_id):
                # 已成功处理的消息去重；之前处理失败的消息允许重试。
                if not self.db.message_pending(message_guid, self.account_id):
                    continue
                if place != 1:
                    continue
                if not text_ok:
                    self.db.mark_processed(message_guid, self.account_id)
                    continue
                new_messages.append(message)
                continue

            # 先保存所有新消息
            self.db.save_message(message, self.account_id)

            # 只有 place=1 的普通文本才交给 AI；语音/空消息/撤回占位直接标记跳过。
            if place == 1:
                if text_ok:
                    new_messages.append(message)
                else:
                    self.db.mark_processed(message_guid, self.account_id)
                    logger.info(
                        "[%s] 跳过非文本或空消息 id=%s voiceTime=%s",
                        self.account_name, message_guid,
                        message.get("messageVoiceTime"),
                    )

        # 历史接口默认新消息在前，按时间升序处理，保证分段和对话顺序正确。
        new_messages.sort(
            key=lambda item: (
                str(item.get("insertTime") or ""),
                str(item.get("messageGuid") or ""),
            )
        )
        return new_messages