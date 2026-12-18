import config
from chat_api import ChatAPI
from database import Database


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

    def poll(self):
        """轮询一次聊天记录，返回新的对方消息。"""

        messages = self.api.get_history()

        new_messages = []

        for message in messages:
            message_guid = message["messageGuid"]

            if self.db.message_exists(message_guid, self.account_id):
                # 已成功处理的消息去重；之前处理失败的消息允许重试。
                if not self.db.message_pending(message_guid, self.account_id):
                    continue
                if int(message["place"]) != 1:
                    continue
                new_messages.append(message)
                continue

            # 先保存所有新消息
            self.db.save_message(message, self.account_id)

            # 只有 place=1 才交给 AI
            if int(message["place"]) == 1:
                new_messages.append(message)

        return new_messages