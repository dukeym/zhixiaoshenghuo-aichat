import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import config
import pet
import runtime_switches
import web_admin
import web_auth
from database import Database


USER = "admin"
PASSWORD = "test-pass"
CLIENT_HEADER = {"X-Web-Client": "1"}

class WebAdminTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "test.db")
        runtime_switches.setup(self.db)
        self.app = web_admin.create_app(
            service=None, database=self.db, username=USER, password=PASSWORD
        )
        self.client = self.app.test_client()

    def login(self, password=PASSWORD):
        return self.client.post(
            "/api/login", json={"username": USER, "password": password}
        )

    def test_requires_login(self):
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 401)
        self.assertTrue(response.get_json()["login"])

    def test_session_endpoint_reports_state(self):
        data = self.client.get("/api/session").get_json()
        self.assertTrue(data["login_required"])
        self.assertFalse(data["authenticated"])
        self.login()
        data = self.client.get("/api/session").get_json()
        self.assertTrue(data["authenticated"])
        self.assertEqual(data["user"], USER)

    def test_messages_endpoint_returns_newest_last(self):
        """/api/messages 按时间正序返回，前端靠"取尾部"拿到最新几条。"""

        for index in range(5):
            self.db.save_message(
                {
                    "messageGuid": f"g{index}",
                    "messageContent": f"第{index}条",
                    "place": 1,
                    "insertTime": f"2026-12-20 10:0{index}:00",
                }
            )

        self.login()
        messages = self.client.get("/api/messages?limit=3").get_json()["messages"]

        self.assertEqual(
            [item["content"] for item in messages],
            ["第2条", "第3条", "第4条"],
        )


    def test_simulate_page_and_send_route(self):
        from unittest.mock import patch

        self.login()
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn('data-view="simulate"', body)
        self.assertIn("模拟消息", body)

        class FakeSimAPI:
            def __init__(self):
                self.sent = []

            def send_message(self, content, track=True):
                self.sent.append((content, track))
                return {"messageCode": 200}

            def get_history(self, page_num=1, page_size=30):
                return [{
                    "messageGuid": "g1",
                    "messageContent": "测试消息",
                    "place": 1,
                    "insertTime": "2026-12-20 10:00:00",
                }]

        fake = FakeSimAPI()
        with patch.object(web_admin.simulate, "build_api", return_value=fake):
            res = self.client.post(
                "/api/simulate/send",
                json={
                    "account_id": "default",
                    "direction": "guardian_to_student",
                    "content": "模拟家长消息",
                },
                headers=CLIENT_HEADER,
            )
            self.assertEqual(res.status_code, 200, res.get_json())
            data = res.get_json()
            self.assertTrue(data["ok"])
            self.assertEqual(data["result"]["direction_label"], "家长 → 学生")
            self.assertEqual(fake.sent[-1], ("模拟家长消息", False))

            res = self.client.get("/api/simulate/messages?account_id=default&limit=10")
            self.assertEqual(res.status_code, 200, res.get_json())
            messages = res.get_json()["messages"]
            self.assertEqual(messages[-1]["direction_label"], "学生 → 家长")
            self.assertEqual(messages[-1]["content"], "测试消息")

        # 空内容在进入 API 前就被拒绝
        res = self.client.post(
            "/api/simulate/send",
            json={"account_id": "default", "direction": "guardian_to_student", "content": "  "},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(res.status_code, 400)

    def test_wrong_password_rejected(self):
        response = self.login("bad")
        self.assertEqual(response.status_code, 401)
        self.assertIn("还可尝试", response.get_json()["error"])

    def test_lockout_after_repeated_failures(self):
        for _ in range(web_admin.LOGIN_FAIL_LIMIT):
            self.login("bad")
        response = self.login("bad")
        self.assertEqual(response.status_code, 429)
        # 锁定期间即使密码正确也不放行
        self.assertEqual(self.login().status_code, 429)

    def test_login_then_status(self):
        self.assertEqual(self.login().status_code, 200)
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        keys = {item["key"] for item in data["switches"]}
        self.assertIn("ai_send", keys)
        self.assertIn("search", keys)
        self.assertFalse(data["live"])

    def test_logout_clears_session(self):
        self.login()
        response = self.client.post("/api/logout", headers=CLIENT_HEADER)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/status").status_code, 401)

    def test_post_needs_client_header(self):
        self.login()
        response = self.client.post("/api/switch", json={"name": "ai_send", "value": False})
        self.assertEqual(response.status_code, 403)

    def test_switch_persists(self):
        self.login()
        response = self.client.post(
            "/api/switch",
            json={"name": "ai_send", "value": False},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["value"])
        self.assertEqual(self.db.get_setting("switch_ai_send"), "0")
        self.assertFalse(runtime_switches.is_on("ai_send"))

    def test_unknown_switch_rejected(self):
        self.login()
        response = self.client.post(
            "/api/switch",
            json={"name": "not_exists", "value": True},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(response.status_code, 400)

    def test_model_switch_needs_bot_process(self):
        self.login()
        response = self.client.post(
            "/api/model", json={"provider": "deepseek"}, headers=CLIENT_HEADER
        )
        self.assertEqual(response.status_code, 503)

    def test_page_served_without_token(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("班牌助手控制台", body)
        self.assertIn("login-form", body)
        # 新布局：侧边栏 + 顶部账号栏 + 多视图
        self.assertIn('class="sidebar"', body)
        self.assertIn('id="account-toggle"', body)
        self.assertIn('class="side-bottom"', body)
        # 顶栏不再有 logo 图标，功能都在侧边栏
        self.assertNotIn('class="logo"', body)
        self.assertIn('data-view="overview"', body)
        self.assertIn('data-view="log"', body)

    def test_accounts_list_has_default(self):
        self.login()
        data = self.client.get("/api/accounts").get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["current"], "default")
        self.assertEqual(len(data["accounts"]), 1)
        self.assertTrue(data["accounts"][0]["current"])
        self.assertEqual(data["accounts"][0]["name"], config.WEB_ACCOUNT_NAME)
        self.assertIn("家长", data["accounts"][0]["role"])

    def test_select_unknown_account_rejected(self):
        self.login()
        response = self.client.post(
            "/api/accounts/select", json={"id": "nobody"}, headers=CLIENT_HEADER
        )
        self.assertEqual(response.status_code, 400)

    def test_select_account_persists_in_session(self):
        self.login()
        response = self.client.post(
            "/api/accounts/select", json={"id": "default"}, headers=CLIENT_HEADER
        )
        self.assertEqual(response.status_code, 200)
        data = self.client.get("/api/status").get_json()
        self.assertEqual(data["account"]["id"], "default")

    def test_legacy_admin_session_without_role_recovers(self):
        """升级前登录的 cookie 里没有 role，不能被当成访客。"""
        self.login()
        with self.client.session_transaction() as sess:
            sess.pop("role", None)
            self.assertEqual(sess.get("user"), USER)
        data = self.client.get("/api/status").get_json()
        self.assertFalse(data["restricted"])
        self.assertEqual(data["account"]["id"], "default")
        self.assertEqual(data["account"]["name"], config.WEB_ACCOUNT_NAME)
        accounts = self.client.get("/api/accounts").get_json()
        self.assertEqual(len(accounts["accounts"]), 1)
        # 角色已经回填进 session
        with self.client.session_transaction() as sess:
            self.assertEqual(sess.get("role"), "admin")

    def test_legacy_guest_session_without_role_stays_guest(self):
        self.guest_login()
        with self.client.session_transaction() as sess:
            sess.pop("role", None)
        data = self.client.get("/api/status").get_json()
        self.assertTrue(data["restricted"])
        self.assertEqual(self.client.get("/api/messages").status_code, 403)
        with self.client.session_transaction() as sess:
            self.assertEqual(sess.get("role"), "guest")

    def test_no_password_means_open_access(self):
        app = web_admin.create_app(
            service=None, database=self.db, username=USER, password=""
        )
        client = app.test_client()
        self.assertEqual(client.get("/api/status").status_code, 200)
        self.assertFalse(client.get("/api/session").get_json()["login_required"])

    # ---------- 访客账号 ----------

    def guest_login(self, password=None):
        return self.client.post(
            "/api/login",
            json={
                "username": config.WEB_GUEST_USER,
                "password": config.WEB_GUEST_PASSWORD if password is None else password,
            },
        )

    def test_guest_seeded_and_can_login(self):
        response = self.guest_login()
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data["role"], "guest")
        self.assertTrue(data["must_change_password"])
        info = self.client.get("/api/session").get_json()
        self.assertTrue(info["authenticated"])
        self.assertEqual(info["role"], "guest")

    def test_guest_wrong_password_rejected(self):
        response = self.guest_login("bad-pass")
        self.assertEqual(response.status_code, 401)

    def test_guest_has_no_board_accounts(self):
        self.guest_login()
        data = self.client.get("/api/accounts").get_json()
        self.assertEqual(data["accounts"], [])
        self.assertEqual(data["current"], "")
        response = self.client.post(
            "/api/accounts/select", json={"id": "default"}, headers=CLIENT_HEADER
        )
        self.assertEqual(response.status_code, 403)

    def test_guest_status_is_restricted(self):
        self.guest_login()
        data = self.client.get("/api/status").get_json()
        self.assertTrue(data["restricted"])
        self.assertEqual(data["switches"], [])
        self.assertEqual(data["keys"], {})
        self.assertEqual(data["account"]["id"], "")
        self.assertEqual(data["account"]["name"], "未绑定班牌")

    def test_guest_cannot_touch_switches_or_logs(self):
        self.guest_login()
        for path, payload in (
            ("/api/switch", {"name": "ai_send", "value": False}),
            ("/api/model", {"provider": "deepseek"}),
            ("/api/search-provider", {"provider": "kimi_basic"}),
        ):
            response = self.client.post(path, json=payload, headers=CLIENT_HEADER)
            self.assertEqual(response.status_code, 403, path)
        self.assertEqual(self.client.get("/api/messages").status_code, 403)
        self.assertEqual(self.client.get("/api/log").status_code, 403)

    def test_guest_can_change_own_password(self):
        self.guest_login()
        response = self.client.post(
            "/api/password",
            json={"old_password": config.WEB_GUEST_PASSWORD, "new_password": "jbx-2026"},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(response.status_code, 200)
        self.client.post("/api/logout", headers=CLIENT_HEADER)
        self.assertEqual(self.guest_login(config.WEB_GUEST_PASSWORD).status_code, 401)
        self.assertEqual(self.guest_login("jbx-2026").status_code, 200)
        info = self.client.get("/api/session").get_json()
        self.assertFalse(info["must_change_password"])

    def test_password_change_checks_old_password(self):
        self.login()
        response = self.client.post(
            "/api/password",
            json={"old_password": "wrong", "new_password": "abcd1234"},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("原密码", response.get_json()["error"])

    def test_password_change_rejects_short_new_password(self):
        self.login()
        response = self.client.post(
            "/api/password",
            json={"old_password": PASSWORD, "new_password": "123"},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(response.status_code, 400)

    def test_admin_password_change_persists(self):
        self.login()
        response = self.client.post(
            "/api/password",
            json={"old_password": PASSWORD, "new_password": "admin-2026"},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(response.status_code, 200)
        self.client.post("/api/logout", headers=CLIENT_HEADER)
        self.assertEqual(self.login().status_code, 401)
        self.assertEqual(self.login("admin-2026").status_code, 200)

    def test_password_change_needs_login(self):
        response = self.client.post(
            "/api/password",
            json={"old_password": "x", "new_password": "123456"},
            headers=CLIENT_HEADER,
        )
        self.assertEqual(response.status_code, 401)

    def test_page_has_password_form_and_guest_hooks(self):
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="pw-form"', body)
        self.assertIn('id="pw-old"', body)
        self.assertIn('id="pw-new"', body)
        self.assertIn("body.guest", body)
        self.assertIn('id="acc-board"', body)



class PetStatusPageTest(unittest.TestCase):
    """宠物状态页：管理员能看，访客看不到，没宠物时给引导。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "test.db")
        runtime_switches.setup(self.db)
        # 宠物库指到临时目录，别写进仓库根目录
        self._old_pet_db = pet.PET_DB_PATH
        pet.PET_DB_PATH = Path(self.temp.name) / "pet.db"
        self.addCleanup(lambda: setattr(pet, "PET_DB_PATH", self._old_pet_db))
        self.pet_service = pet.PetService()
        self.app = web_admin.create_app(
            service=None, database=self.db, username=USER, password=PASSWORD
        )
        self.client = self.app.test_client()

    def login(self, username=USER, password=PASSWORD):
        return self.client.post(
            "/api/login", json={"username": username, "password": password}
        )

    def test_requires_login(self):
        response = self.client.get("/api/pet")
        self.assertEqual(response.status_code, 401)
        self.assertTrue(response.get_json()["login"])

    def test_guest_forbidden(self):
        web_auth.UserStore(self.db.db_path).ensure(
            "guest2", "guest-pass", role=web_auth.ROLE_GUEST
        )
        self.assertEqual(self.login("guest2", "guest-pass").status_code, 200)
        self.assertEqual(self.client.get("/api/pet").status_code, 403)

    def test_empty_state(self):
        self.login()
        data = self.client.get("/api/pet").get_json()
        self.assertTrue(data["ok"])
        self.assertFalse(data["pet"]["has_pet"])

    def test_snapshot_with_pet(self):
        self.pet_service.handle("/pet 猫")
        self.pet_service.add_reminder("18:30 记得喂宠物")
        self.login()
        data = self.client.get("/api/pet").get_json()["pet"]
        self.assertTrue(data["has_pet"])
        self.assertEqual(data["name"], "猫")
        self.assertEqual(data["kind"], "猫咪")
        self.assertEqual(data["level"], 1)
        self.assertEqual(data["exp_next"], 50)
        self.assertEqual(data["coins"], 50)
        self.assertEqual(data["hunger"], 80)
        self.assertEqual(len(data["tasks"]), 1)
        self.assertEqual(data["tasks"][0]["task_type"], "提醒")

    def _pin_daily_event(self):
        """把今天的每日随机事件标记掉，免得 +12 金币之类干扰断言。"""
        with sqlite3.connect(pet.PET_DB_PATH) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO pet_meta(key, value) VALUES('event_date', ?)",
                (datetime.now().date().isoformat(),),
            )

    def test_action_rejects_unknown(self):
        self.login()
        response = self.client.post(
            "/api/pet/action", json={"action": "dance"}, headers=CLIENT_HEADER
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["ok"])

    def test_action_guest_forbidden(self):
        web_auth.UserStore(self.db.db_path).ensure(
            "guest3", "guest-pass", role=web_auth.ROLE_GUEST
        )
        self.assertEqual(self.login("guest3", "guest-pass").status_code, 200)
        response = self.client.post(
            "/api/pet/action", json={"action": "feed"}, headers=CLIENT_HEADER
        )
        self.assertEqual(response.status_code, 403)

    def test_action_feed_updates_state(self):
        self.pet_service.handle("/pet 猫")
        self._pin_daily_event()
        self.login()
        data = self.client.post(
            "/api/pet/action", json={"action": "feed"}, headers=CLIENT_HEADER
        ).get_json()
        self.assertTrue(data["ok"])
        self.assertIn("金币", data["message"])
        self.assertEqual(data["pet"]["coins"], 45)
        self.assertEqual(data["pet"]["hunger"], 100)

    def test_action_sign_gives_coins(self):
        self.pet_service.handle("/pet 猫")
        self._pin_daily_event()
        self.login()
        data = self.client.post(
            "/api/pet/action", json={"action": "sign"}, headers=CLIENT_HEADER
        ).get_json()
        self.assertTrue(data["ok"])
        self.assertIn("签到", data["message"])
        self.assertEqual(data["pet"]["coins"], 60)

    def test_page_has_pet_view(self):
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn('data-view="pet"', body)
        self.assertIn('id="pet-body"', body)
        self.assertIn("async function loadPet", body)


if __name__ == "__main__":
    unittest.main()
