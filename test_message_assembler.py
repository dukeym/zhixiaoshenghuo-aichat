import unittest

from message_assembler import NOTICE_COMMAND, NOTICE_TIMEOUT, MessageAssembler


class MessageAssemblerTest(unittest.TestCase):
    def setUp(self):
        self.assembler = MessageAssembler(timeout=120, max_chars=2000)

    def test_plain_message_passes_through(self):
        result = self.assembler.feed("今天天气怎么样")
        self.assertEqual(result.text, "今天天气怎么样")
        self.assertIsNone(result.notice)

    def test_single_continuation_waits(self):
        result = self.assembler.feed("第一段\\")
        self.assertIsNone(result.text)
        self.assertIsNone(result.notice)
        self.assertEqual(self.assembler.pending_chars(), 3)

    def test_three_segments_joined(self):
        self.assertIsNone(self.assembler.feed("请总结下面这段\\").text)
        self.assertIsNone(self.assembler.feed("周五下午三点开会，地点报告厅\\").text)
        result = self.assembler.feed("请准时参加。")
        self.assertEqual(result.text, "请总结下面这段\n周五下午三点开会，地点报告厅\n请准时参加。")
        self.assertEqual(self.assembler.pending_chars(), 0)

    def test_full_width_backslash_supported(self):
        self.assertIsNone(self.assembler.feed("中文输入法打的反斜杠＼").text)
        result = self.assembler.feed("结尾")
        self.assertEqual(result.text, "中文输入法打的反斜杠\n结尾")

    def test_timeout_discards_pending(self):
        self.assembler.feed("没说完的一段\\")
        self.assembler._started_at -= 300
        result = self.assembler.feed("新的一条")
        self.assertEqual(result.text, "新的一条")
        self.assertEqual(result.notice, NOTICE_TIMEOUT)
        self.assertEqual(self.assembler.pending_chars(), 0)

    def test_timeout_notice_when_still_continuing(self):
        self.assembler.feed("旧的一段\\")
        self.assembler._started_at -= 300
        result = self.assembler.feed("重新开始\\")
        self.assertIsNone(result.text)
        self.assertEqual(result.notice, NOTICE_TIMEOUT)
        self.assertEqual(self.assembler.pending_chars(), 4)

    def test_oversize_discarded(self):
        assembler = MessageAssembler(timeout=120, max_chars=10)
        self.assertIn("上限", assembler.feed("一二三四五六七八九十甲乙丙\\").notice)
        self.assertEqual(assembler.pending_chars(), 0)

    def test_command_clears_pending(self):
        self.assembler.feed("没拼完的一段\\")
        result = self.assembler.feed("/stats")
        self.assertEqual(result.text, "/stats")
        self.assertEqual(result.notice, NOTICE_COMMAND)
        self.assertEqual(self.assembler.pending_chars(), 0)

    def test_command_without_pending_is_silent(self):
        result = self.assembler.feed("/weather")
        self.assertEqual(result.text, "/weather")
        self.assertIsNone(result.notice)

    def test_empty_text_ignored(self):
        result = self.assembler.feed("   ")
        self.assertIsNone(result.text)
        self.assertIsNone(result.notice)


if __name__ == "__main__":
    unittest.main()
