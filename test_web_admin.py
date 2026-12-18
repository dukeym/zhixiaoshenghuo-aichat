import tempfile
import unittest
from pathlib import Path

import config
import runtime_switches
import web_admin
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

    def test_no_password_means_open_access(self):
        app = web_admin.create_app(
            service=None, database=self.db, username=USER, password=""
        )
        client = app.test_client()
        self.assertEqual(client.get("/api/status").status_code, 200)
        self.assertFalse(client.get("/api/session").get_json()["login_required"])


if __name__ == "__main__":
    unittest.main()
