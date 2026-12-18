import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

import chat_accounts
import config
import web_admin
from chat_accounts import AccountStore
from chat_api import ChatAPI
from database import Database
from message_processor import MessageProcessor


USER = "admin"
PASSWORD = "test-pass"
CLIENT_HEADER = {"X-Web-Client": "1"}

GEGE_ACCOUNT = {
    "id": "duyoumo_gege",
    "name": "杜酉莫哥哥",
    "role": "亲属账号",
    "owner": "admin",
    "authorization": "AUTH_GEGE",
    "cookie": "",
    "unit_guid": "UNIT-1",
    "guardian_id": "1797790823794",
    "student_id": "3000000001201143962",
    "student_guid": "STUDENT-GUID-1",
    "login_guid": "LOGIN-GUID-GEGE",
    "ding_corp_id": "CORP-1",
}


class FakeResponse:
    def __init__(self, payload=None, status_code=200, set_cookie="", not_json=False):
        self.payload = payload
        self.status_code = status_code
        self.set_cookie = set_cookie
        self.not_json = not_json

    def raise_for_status(self):
        if self.status_code >= 400:
            exc = requests.HTTPError(f"{self.status_code} Error")
            exc.response = self
            raise exc

    def json(self):
        if self.not_json:
            raise ValueError("not json")
        return self.payload


class FakeSession:
    """够 ChatAPI 用的假 Session：记录请求，按队列返回响应。"""

    def __init__(self, responses=None):
        self.headers = {}
        self.cookies = requests.cookies.RequestsCookieJar()
        self.responses = list(responses or [])
        self.calls = []

    def _handle(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        response = self.responses.pop(0)
        if response.set_cookie:
            from http.cookies import SimpleCookie
            parsed = SimpleCookie()
            parsed.load(response.set_cookie)
            for name, morsel in parsed.items():
                self.cookies.set(name, morsel.value)
        return response

    def post(self, url, **kwargs):
        return self._handle("POST", url, **kwargs)

    def get(self, url, **kwargs):
        return self._handle("GET", url, **kwargs)


class ChatAPITest(unittest.TestCase):
    def test_bare_cookie_value_is_loaded_as_acw_tc(self):
        api = ChatAPI({"id": "x", "authorization": "A", "cookie": "BARE123"})
        self.assertEqual(api.session.cookies.get("acw_tc"), "BARE123")
        self.assertEqual(api.session.headers["authorization"], "A")

    def test_full_cookie_string_is_loaded(self):
        api = ChatAPI({"id": "x", "cookie": "acw_tc=FULL123"})
        self.assertEqual(api.session.cookies.get("acw_tc"), "FULL123")

    def test_preloaded_cookie_matches_server_domain_so_set_cookie_replaces_it(self):
        api = ChatAPI({"id": "x", "cookie": "OLDVALUE"})
        cookies = list(api.session.cookies)
        self.assertEqual(len(cookies), 1)
        self.assertEqual(cookies[0].domain, "zhixiaoshenghuo.com")
        self.assertEqual(cookies[0].path, "/")
        # 服务端下发同一 domain/path 的 Set-Cookie 时会替换，而不是并存。
        api.session.cookies.set("acw_tc", "NEWVALUE", domain="zhixiaoshenghuo.com", path="/")
        self.assertEqual(api.current_cookie(), "acw_tc=NEWVALUE")
        self.assertEqual(len(list(api.session.cookies)), 1)

    def test_history_uses_account_params_and_persists_new_cookie(self):
        changes = []
        api = ChatAPI(GEGE_ACCOUNT, on_credentials_change=lambda **kw: changes.append(kw))
        fake = FakeSession([
            FakeResponse(
                {"messageCode": 200, "messageContent": {"data": [{"messageGuid": "m1"}]}},
                set_cookie="acw_tc=NEW_COOKIE;path=/;HttpOnly",
            )
        ])
        api.session = fake
        api._last_cookie = api.current_cookie()
        # 替换 session 后需要重新把请求头带上（真实场景不会替换 session）
        fake.headers.update({"authorization": "AUTH_GEGE"})

        messages = api.get_history()
        self.assertEqual(messages, [{"messageGuid": "m1"}])
        call = fake.calls[0]
        self.assertEqual(call["params"], {"unitGuid": "UNIT-1"})
        search = call["json"]["messageContent"]["searchInfo"]
        self.assertEqual(search["guardianId"], "1797790823794")
        self.assertEqual(search["loginGuid"], "LOGIN-GUID-GEGE")
        self.assertIn("acw_tc=NEW_COOKIE", changes[-1]["cookie"])
        self.assertEqual(api.session.cookies.get("acw_tc"), "NEW_COOKIE")

    def test_103_refreshes_via_login_and_retries(self):
        changes = []
        api = ChatAPI(GEGE_ACCOUNT, on_credentials_change=lambda **kw: changes.append(kw))
        fake = FakeSession([
            FakeResponse({"messageCode": 103}),
            FakeResponse(
                {"messageCode": 200, "messageContent": {"token": "AUTH_GEGE_2"}},
                set_cookie="acw_tc=AFTER_LOGIN;path=/",
            ),
            FakeResponse({"messageCode": 200, "messageContent": {"data": []}}),
        ])
        api.session = fake
        api._last_cookie = api.current_cookie()
        fake.headers.update({"authorization": "AUTH_GEGE"})

        self.assertEqual(api.get_history(), [])
        self.assertTrue(api.last_auto_refresh)
        self.assertEqual(len(fake.calls), 3)
        login_call = fake.calls[1]
        self.assertIn(ChatAPI.LOGIN_BY_DING_PATH, login_call["url"])
        self.assertEqual(login_call["params"], {"unitGuid": "UNIT-1"})
        self.assertEqual(
            login_call["json"],
            {"messageContent": {"dingUserId": "1797790823794", "corpId": "CORP-1"}},
        )
        self.assertEqual(fake.headers["authorization"], "AUTH_GEGE_2")
        self.assertEqual(fake.cookies.get("acw_tc"), "AFTER_LOGIN")
        self.assertTrue(any("AUTH_GEGE_2" == c.get("authorization") for c in changes))

    def test_403_refreshes_cookie_and_retries(self):
        api = ChatAPI(GEGE_ACCOUNT)
        fake = FakeSession([
            FakeResponse({}, status_code=403),
            FakeResponse(
                {"messageCode": 200, "messageContent": {"token": "AUTH_GEGE"}},
                set_cookie="acw_tc=FRESH_FROM_403;path=/",
            ),
            FakeResponse({"messageCode": 200, "messageContent": {"data": []}}),
        ])
        api.session = fake
        self.assertEqual(api.get_history(), [])
        self.assertEqual(len(fake.calls), 3)
        self.assertEqual(fake.cookies.get("acw_tc"), "FRESH_FROM_403")

    def test_non_json_login_page_refreshes_and_retries(self):
        api = ChatAPI(GEGE_ACCOUNT)
        fake = FakeSession([
            FakeResponse(not_json=True),
            FakeResponse(
                {"messageCode": 200, "messageContent": {"token": "AUTH_GEGE"}},
                set_cookie="acw_tc=AFTER_HTML;path=/",
            ),
            FakeResponse({"messageCode": 200, "messageContent": {"data": []}}),
        ])
        api.session = fake
        self.assertEqual(api.get_history(), [])
        self.assertEqual(len(fake.calls), 3)

    def test_refresh_cookie_if_needed_is_throttled(self):
        api = ChatAPI(GEGE_ACCOUNT)
        fake = FakeSession([
            FakeResponse(
                {"messageCode": 200, "messageContent": {"token": "AUTH_GEGE"}},
                set_cookie="acw_tc=ONE;path=/",
            )
        ])
        api.session = fake
        self.assertTrue(api.refresh_cookie_if_needed())
        self.assertFalse(api.refresh_cookie_if_needed())
        self.assertEqual(len(fake.calls), 1)


class AccountStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.db"
        self.db = Database(self.path)
        self.store = AccountStore(self.path)

    def test_default_account_seeded_from_env(self):
        account = self.store.get("default")
        self.assertIsNotNone(account)
        self.assertEqual(account["authorization"], config.CHAT_AUTHORIZATION)
        self.assertEqual(account["guardian_id"], config.GUARDIAN_ID)
        self.assertEqual(account["owner"], config.WEB_ADMIN_USER or "admin")
        self.assertTrue(account["enabled"])

    def test_upsert_and_update_credentials(self):
        self.store.upsert_account(GEGE_ACCOUNT)
        gege = self.store.get("duyoumo_gege")
        self.assertEqual(gege["name"], "杜酉莫哥哥")
        self.assertEqual(gege["guardian_id"], "1797790823794")
        self.assertEqual(gege["owner"], "admin")

        self.store.update_credentials(
            "duyoumo_gege", cookie="acw_tc=NEW", authorization="AUTH_NEW"
        )
        gege = self.store.get("duyoumo_gege")
        self.assertEqual(gege["cookie"], "acw_tc=NEW")
        self.assertEqual(gege["authorization"], "AUTH_NEW")
        self.assertTrue(gege["cookie_refreshed_at"])

        accounts = self.store.list_accounts(enabled_only=True)
        self.assertEqual([a["id"] for a in accounts], ["default", "duyoumo_gege"])

        self.store.upsert_account(dict(GEGE_ACCOUNT, enabled=False))
        accounts = self.store.list_accounts(enabled_only=True)
        self.assertEqual([a["id"] for a in accounts], ["default"])

    def test_processor_persists_credentials_after_refresh(self):
        self.store.upsert_account(GEGE_ACCOUNT)
        account = self.store.get("duyoumo_gege")
        processor = MessageProcessor(account=account, db=self.db, account_store=self.store)
        processor._on_credentials_change(cookie="acw_tc=SAVED", authorization="AUTH_SAVED")
        gege = self.store.get("duyoumo_gege")
        self.assertEqual(gege["cookie"], "acw_tc=SAVED")
        self.assertEqual(gege["authorization"], "AUTH_SAVED")
        self.assertEqual(processor.account["cookie"], "acw_tc=SAVED")


class MultiAccountDatabaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "test.db")

    @staticmethod
    def _msg(guid, content, place=1, time="2026-12-18 10:00:00"):
        return {
            "messageGuid": guid,
            "messageContent": content,
            "place": place,
            "insertTime": time,
        }

    def test_messages_isolated_by_account(self):
        self.db.save_message(self._msg("m1", "家长消息"), "default")
        self.db.save_message(self._msg("m2", "哥哥消息"), "duyoumo_gege")
        self.assertEqual(self.db.get_message_count("default"), 1)
        self.assertEqual(self.db.get_message_count("duyoumo_gege"), 1)
        self.assertEqual(self.db.get_message_count(), 2)
        self.assertEqual(
            [m["message_guid"] for m in self.db.get_recent_messages(account_id="duyoumo_gege")],
            ["m2"],
        )
        self.assertEqual(
            self.db.count_messages_on("2026-12-18", "default"), 1
        )
        self.assertFalse(self.db.message_exists("m1", "duyoumo_gege"))
        self.assertTrue(self.db.message_exists("m2", "duyoumo_gege"))

        self.db.mark_processed("m2", "duyoumo_gege")
        self.assertFalse(self.db.message_pending("m2", "duyoumo_gege"))
        self.assertTrue(self.db.message_pending("m1", "default"))

    def test_summary_isolated_by_account(self):
        self.db.save_summary("家长的长期记忆", "default")
        self.db.save_summary("哥哥的长期记忆", "duyoumo_gege")
        self.assertEqual(self.db.get_summary("default"), "家长的长期记忆")
        self.assertEqual(self.db.get_summary("duyoumo_gege"), "哥哥的长期记忆")
        self.db.clear_summary("duyoumo_gege")
        self.assertEqual(self.db.get_summary("duyoumo_gege"), "")
        self.assertEqual(self.db.get_summary("default"), "家长的长期记忆")

    def test_old_database_migrates_account_id(self):
        path = Path(self.temp.name) / "old.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE messages (message_guid TEXT PRIMARY KEY, message_content TEXT NOT NULL, "
            "place INTEGER NOT NULL, insert_time TEXT NOT NULL, processed INTEGER NOT NULL DEFAULT 0, "
            "replied INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO messages VALUES ('old1', '旧消息', 1, '2026-12-01 08:00:00', 1, 1)"
        )
        conn.execute(
            "CREATE TABLE conversation_memory (memory_key TEXT PRIMARY KEY, summary TEXT NOT NULL DEFAULT '', "
            "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        conn.commit()
        conn.close()

        db = Database(path)
        rows = db.get_recent_messages(account_id="default")
        self.assertEqual([r["message_guid"] for r in rows], ["old1"])
        self.assertEqual(rows[0]["account_id"], "default")

    def test_processor_poll_uses_account_scope(self):
        self.db.save_message(self._msg("same-guid", "哥哥消息"), "duyoumo_gege")
        self.db.mark_processed("same-guid", "duyoumo_gege")

        class FakeAPI:
            def get_history(self):
                return [self._m]

            def __init__(self):
                self._m = {
                    "messageGuid": "same-guid",
                    "messageContent": "哥哥消息",
                    "place": 1,
                    "insertTime": "2026-12-18 10:00:00",
                }

        processor = MessageProcessor(
            account={"id": "duyoumo_gege", "name": "杜酉莫哥哥"},
            db=self.db,
            api=FakeAPI(),
        )
        self.assertEqual(processor.poll(), [])


class WebAdminMultiAccountTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.db"
        self.db = Database(self.path)
        self.store = AccountStore(self.path)
        self.store.upsert_account(GEGE_ACCOUNT)
        self.app = web_admin.create_app(
            service=None, database=self.db, username=USER, password=PASSWORD
        )
        self.client = self.app.test_client()
        self.client.post("/api/login", json={"username": USER, "password": PASSWORD})

    def guest_login(self):
        return self.client.post(
            "/api/login",
            json={
                "username": config.WEB_GUEST_USER,
                "password": config.WEB_GUEST_PASSWORD,
            },
        )

    def test_admin_sees_both_accounts(self):
        data = self.client.get("/api/accounts").get_json()
        ids = [item["id"] for item in data["accounts"]]
        self.assertEqual(ids, ["default", "duyoumo_gege"])
        names = [item["name"] for item in data["accounts"]]
        self.assertIn("杜酉莫哥哥", names)

    def test_guest_sees_no_accounts(self):
        self.guest_login()
        data = self.client.get("/api/accounts").get_json()
        self.assertEqual(data["accounts"], [])
        self.assertEqual(data["current"], "")

    def test_account_owned_by_guest_is_visible_to_guest_only(self):
        self.store.upsert_account(
            dict(GEGE_ACCOUNT, id="jbx_account", name="jbx 的班牌", owner=config.WEB_GUEST_USER)
        )
        self.guest_login()
        data = self.client.get("/api/accounts").get_json()
        self.assertEqual([a["id"] for a in data["accounts"]], ["jbx_account"])
        self.client.post("/api/logout", headers=CLIENT_HEADER)
        self.client.post("/api/login", json={"username": USER, "password": PASSWORD})
        ids = [a["id"] for a in self.client.get("/api/accounts").get_json()["accounts"]]
        self.assertIn("jbx_account", ids)

    def test_switch_account_filters_messages_and_stats(self):
        self.db.save_message(
            {"messageGuid": "a1", "messageContent": "家长消息", "place": 1,
             "insertTime": "2026-12-18 10:00:00"}, "default"
        )
        self.db.save_message(
            {"messageGuid": "b1", "messageContent": "哥哥消息", "place": 1,
             "insertTime": "2026-12-18 11:00:00"}, "duyoumo_gege"
        )
        data = self.client.get("/api/status").get_json()
        self.assertEqual(data["account"]["id"], "default")
        self.assertEqual(data["stats"]["messages"], 1)
        messages = self.client.get("/api/messages").get_json()["messages"]
        self.assertEqual([m["content"] for m in messages], ["家长消息"])

        response = self.client.post(
            "/api/accounts/select", json={"id": "duyoumo_gege"}, headers=CLIENT_HEADER
        )
        self.assertEqual(response.status_code, 200)
        data = self.client.get("/api/status").get_json()
        self.assertEqual(data["account"]["id"], "duyoumo_gege")
        self.assertEqual(data["account"]["name"], "杜酉莫哥哥")
        self.assertEqual(data["stats"]["messages"], 1)
        messages = self.client.get("/api/messages").get_json()["messages"]
        self.assertEqual([m["content"] for m in messages], ["哥哥消息"])


class BotPollAccountTest(unittest.TestCase):
    def test_poll_account_marks_and_replies_with_account_id(self):
        import bot
        from message_assembler import MessageAssembler

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        db = Database(Path(temp.name) / "test.db")

        class FakeAPI:
            def __init__(self):
                self.refreshed = 0
                self.sent = []

            def refresh_cookie_if_needed(self):
                self.refreshed += 1

            def send_message(self, part):
                self.sent.append(part)
                return {}

        class FakeProcessor:
            account_id = "duyoumo_gege"
            account_name = "杜酉莫哥哥"

            def __init__(self):
                self.api = FakeAPI()
                self.db = db

            def poll(self):
                message = {
                    "messageGuid": "g1",
                    "messageContent": "你好",
                    "place": 1,
                    "insertTime": "2026-12-18 12:00:00",
                }
                self.db.save_message(message, self.account_id)
                return [message]

        class FakeAI:
            def __init__(self):
                self.account_ids = []

            def reply_to(self, message, account_id=None):
                self.account_ids.append(account_id)
                return "你好呀"

        processor = FakeProcessor()
        ai = FakeAI()
        bot.poll_account(
            {"processor": processor, "assembler": MessageAssembler()},
            ai,
            ai_send=True,
        )
        self.assertEqual(processor.api.refreshed, 1)
        self.assertEqual(ai.account_ids, ["duyoumo_gege"])
        self.assertEqual(processor.api.sent, ["你好呀"])
        self.assertEqual(db.get_message_count("duyoumo_gege"), 1)
        self.assertFalse(db.message_pending("g1", "duyoumo_gege"))


if __name__ == "__main__":
    unittest.main()