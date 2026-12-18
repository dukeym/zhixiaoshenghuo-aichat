import tempfile
import unittest
from pathlib import Path

import runtime_switches
import web_admin
from database import Database


TOKEN = "test-token"


class WebAdminTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "test.db")
        runtime_switches.setup(self.db)
        self.app = web_admin.create_app(service=None, database=self.db, token=TOKEN)
        self.client = self.app.test_client()
        self.auth = {"X-Web-Token": TOKEN}

    def test_requires_token(self):
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 401)

    def test_wrong_token_rejected(self):
        response = self.client.get("/api/status", headers={"X-Web-Token": "bad"})
        self.assertEqual(response.status_code, 401)

    def test_status_lists_switches(self):
        response = self.client.get("/api/status", headers=self.auth)
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        keys = {item["key"] for item in data["switches"]}
        self.assertIn("ai_send", keys)
        self.assertIn("search", keys)
        self.assertFalse(data["live"])

    def test_switch_persists(self):
        response = self.client.post(
            "/api/switch",
            json={"name": "ai_send", "value": False},
            headers=self.auth,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["value"])
        self.assertEqual(self.db.get_setting("switch_ai_send"), "0")
        self.assertFalse(runtime_switches.is_on("ai_send"))

    def test_unknown_switch_rejected(self):
        response = self.client.post(
            "/api/switch",
            json={"name": "not_exists", "value": True},
            headers=self.auth,
        )
        self.assertEqual(response.status_code, 400)

    def test_model_switch_needs_bot_process(self):
        response = self.client.post(
            "/api/model",
            json={"provider": "deepseek"},
            headers=self.auth,
        )
        self.assertEqual(response.status_code, 503)

    def test_page_served(self):
        response = self.client.get(f"/?token={TOKEN}")
        self.assertEqual(response.status_code, 200)
        self.assertIn("班牌助手控制台", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
