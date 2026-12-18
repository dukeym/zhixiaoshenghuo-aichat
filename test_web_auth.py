import tempfile
import unittest
from pathlib import Path

import web_auth


class WebAuthTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = web_auth.UserStore(Path(self.temp.name) / "users.db")

    def test_hash_roundtrip(self):
        stored = web_auth.hash_password("123456")
        self.assertTrue(web_auth.verify_password("123456", stored))
        self.assertFalse(web_auth.verify_password("1234567", stored))
        self.assertNotIn("123456", stored)

    def test_verify_rejects_garbage(self):
        self.assertFalse(web_auth.verify_password("x", ""))
        self.assertFalse(web_auth.verify_password("x", "plain-text"))
        self.assertFalse(web_auth.verify_password("x", "md5$1$a$b"))

    def test_ensure_only_creates_once(self):
        self.assertTrue(self.store.ensure("jbx", "123456", role=web_auth.ROLE_GUEST, must_change=1))
        self.assertFalse(self.store.ensure("jbx", "other"))
        record = self.store.get("jbx")
        self.assertEqual(record["role"], web_auth.ROLE_GUEST)
        self.assertEqual(record["must_change"], 1)
        self.assertTrue(web_auth.verify_password("123456", record["password_hash"]))

    def test_ensure_requires_name_and_password(self):
        self.assertFalse(self.store.ensure("", "123456"))
        self.assertFalse(self.store.ensure("jbx", ""))

    def test_set_password(self):
        self.store.ensure("jbx", "123456")
        self.assertTrue(self.store.set_password("jbx", "newpass123"))
        self.assertIsNone(self.store.check("jbx", "123456"))
        self.assertIsNotNone(self.store.check("jbx", "newpass123"))
        self.assertEqual(self.store.get("jbx")["must_change"], 0)

    def test_set_password_rejects_short(self):
        self.store.ensure("jbx", "123456")
        self.assertFalse(self.store.set_password("jbx", "123"))
        self.assertIsNotNone(self.store.check("jbx", "123456"))

    def test_list_hides_hash_and_puts_admin_first(self):
        self.store.ensure("jbx", "123456", role=web_auth.ROLE_GUEST)
        self.store.ensure("admin", "secret", role=web_auth.ROLE_ADMIN)
        rows = self.store.list()
        self.assertEqual([row["username"] for row in rows], ["admin", "jbx"])
        self.assertNotIn("password_hash", rows[0])

    def test_check_unknown_user(self):
        self.assertIsNone(self.store.check("nobody", "123456"))


if __name__ == "__main__":
    unittest.main()
