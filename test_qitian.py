"""成绩查询 /qitian：权限隔离（只有本人账号可看）与二级帮助的测试。"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import board_relay
import config
import qitian_score
from chat_accounts import AccountStore


class PermissionTest(unittest.TestCase):
    def test_default_account_allowed(self):
        self.assertTrue(qitian_score._is_allowed("default", ""))

    def test_dym_allowed_by_alias(self):
        self.assertTrue(qitian_score._is_allowed("duyoumo_gege", "dym"))

    def test_dym_allowed_by_id(self):
        self.assertTrue(qitian_score._is_allowed("duyoumo_gege", ""))

    def test_jbx_denied(self):
        self.assertFalse(qitian_score._is_allowed("jbx", "jbx"))

    def test_empty_account_denied(self):
        self.assertFalse(qitian_score._is_allowed("", ""))

    def test_whitelist_comes_from_config(self):
        self.assertIn("default", config.QITIAN_ALLOWED_ACCOUNTS)
        self.assertNotIn("jbx", config.QITIAN_ALLOWED_ACCOUNTS)


class HandleTest(unittest.TestCase):
    SAMPLE = {
        "ok": True,
        "count": 1,
        "total": 1,
        "updatedAt": "2026-12-19 22:50:00",
        "list": [{"examDate": "20261201", "examName": "月考", "score": 600, "originalScore": 600}],
    }

    def test_jbx_denied_without_touching_service(self):
        with mock.patch.object(qitian_score, "refresh_sync") as fake:
            out = qitian_score.handle("list", account_id="jbx", account_alias="jbx")
        fake.assert_not_called()
        self.assertEqual(out, qitian_score.NO_PERMISSION)

    def test_jbx_denied_even_for_help(self):
        out = qitian_score.handle("help", account_id="jbx", account_alias="jbx")
        self.assertEqual(out, qitian_score.NO_PERMISSION)

    def test_owner_gets_help(self):
        out = qitian_score.handle("help", account_id="default", account_alias="")
        self.assertIn("/qitian list all", out)
        self.assertIn("/qitian now", out)

    def test_owner_gets_scores(self):
        with mock.patch.object(qitian_score, "refresh_sync", return_value=self.SAMPLE):
            out = qitian_score.handle("", account_id="duyoumo_gege", account_alias="dym")
        self.assertIn("七天成绩 1/1 场", out)
        self.assertIn("12-01 600 月考", out)


class FakeSender:
    def send_message(self, content):
        return {"code": 0}


class RelayQitianTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db = Path(self.tmp.name) / "t.db"
        self.accounts = AccountStore(db)
        self.accounts.upsert_account({
            "id": "duyoumo_gege", "name": "杜酉莫哥哥", "alias": "dym",
            "enabled": True, "authorization": "a", "cookie": "c",
        })
        self.accounts.upsert_account({
            "id": "jbx", "name": "冀秉轩家长", "alias": "jbx",
            "enabled": True, "authorization": "a", "cookie": "c",
        })
        self.service = board_relay.RelayService(
            store=board_relay.RelayStore(db),
            account_store=self.accounts,
            senders={"duyoumo_gege": FakeSender(), "jbx": FakeSender()},
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_relay_passes_account_to_qitian(self):
        with mock.patch.object(qitian_score, "handle", return_value="ok") as fake:
            self.service.handle("duyoumo_gege", "/qitian list", "u1")
        fake.assert_called_once_with("list", account_id="duyoumo_gege", account_alias="dym")

    def test_jbx_blocked_through_relay(self):
        with mock.patch.object(qitian_score, "refresh_sync") as fake:
            out = self.service.handle("jbx", "/qitian", "u2")
        fake.assert_not_called()
        self.assertEqual(out.reply, qitian_score.NO_PERMISSION)

    def test_jbx_blocked_with_hash_prefix(self):
        out = self.service.handle("jbx", "##qitian list", "u3")
        self.assertEqual(out.reply, qitian_score.NO_PERMISSION)


if __name__ == "__main__":
    unittest.main()