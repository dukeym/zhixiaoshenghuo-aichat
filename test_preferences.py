"""preferences.py 的单元测试。"""

import os
import tempfile
import time
import unittest
from pathlib import Path

import preferences


class PreferencesTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "preferences.md"

    def tearDown(self):
        self.dir.cleanup()

    def test_missing_file_returns_empty(self):
        self.assertEqual(preferences.get_preferences(self.path), "")
        self.assertEqual(preferences.preferences_block(self.path), "")

    def test_reads_content(self):
        self.path.write_text("直接给结论\n", encoding="utf-8")

        self.assertIn("直接给结论", preferences.get_preferences(self.path))

    def test_reload_after_mtime_change(self):
        self.path.write_text("旧规矩", encoding="utf-8")
        first = preferences.get_preferences(self.path)
        self.assertIn("旧规矩", first)

        time.sleep(0.01)
        self.path.write_text("新规矩", encoding="utf-8")
        os.utime(self.path, (time.time() + 5, time.time() + 5))

        second = preferences.get_preferences(self.path)

        self.assertIn("新规矩", second)
        self.assertNotIn("旧规矩", second)

    def test_size_capped(self):
        self.path.write_text("很长" * 5000, encoding="utf-8")

        text = preferences.get_preferences(self.path)

        self.assertLessEqual(len(text), preferences.MAX_CHARS)

    def test_block_has_instruction_prefix(self):
        self.path.write_text("不要客套", encoding="utf-8")

        block = preferences.preferences_block(self.path)

        self.assertIn("长期偏好", block)
        self.assertIn("不要客套", block)

    def test_undecodable_file_returns_empty(self):
        self.path.write_bytes(b"\xff\xfe\x00\x00")

        self.assertEqual(preferences.get_preferences(self.path), "")


if __name__ == "__main__":
    unittest.main()
