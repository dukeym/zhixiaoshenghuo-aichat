import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

import bot
import simulate
from database import Database
from message_assembler import MessageAssembler
from message_processor import MessageProcessor
from recall import handle_recall


class FakeAPI:
    def __init__(self):
        self.history = []
        self.sent = []
        self.deleted = []
        self.sent_student = []
        self.refreshed = 0

    def get_history(self, page_num=1, page_size=20):
        return list(self.history)

    def send_message(self, content, track=True):
        self.sent.append((content, track))
        return {"messageCode": 200, "messageContent": {"messageGuid": "sent-guid"}}

    def send_student_message(self, content, guardian_guid="", relation="", device_code=""):
        self.sent_student.append({
            "content": content,
            "guardian_guid": guardian_guid,
            "relation": relation,
        })
        return {"messageCode": 200}

    def delete_messages(self, guids, delete_type=2):
        self.deleted.append((list(guids), delete_type))
        return {"messageCode": 200}

    def refresh_cookie_if_needed(self, force=False):
        self.refreshed += 1
        return False


def msg(guid, content, place=1, time_text="2026-01-01 10:00:00", **extra):
    data = {
        "messageGuid": guid,
        "messageContent": content,
        "place": place,
        "insertTime": time_text,
    }
    data.update(extra)
    return data


class OptimizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_non_text_messages_are_filtered(self):
        api = FakeAPI()
        api.history = [
            msg("voice-1", "", place=1, messageVoice="oss-key", messageVoiceTime=5),
            msg("empty-1", "   ", place=1),
            msg("recall-1", "消息已撤回", place=1),
            msg("guardian-1", "家长发的", place=2),
            msg("text-1", " /today ", place=1, time_text="2026-01-01 10:00:05"),
        ]
        self.db.save_setting("poll_seeded:default", "1")
        processor = MessageProcessor(
            account={"id": "default", "name": "测试账号"},
            db=self.db,
            api=api,
        )
        result = processor.poll()
        self.assertEqual([m["messageGuid"] for m in result], ["text-1"])
        self.assertTrue(self.db.message_exists("voice-1", "default"))
        self.assertFalse(self.db.message_pending("voice-1", "default"))

    def test_first_poll_seeds_history_and_does_not_reply_old_messages(self):
        api = FakeAPI()
        api.history = [
            msg("old-1", "/today", place=1, time_text="2026-01-01 09:00:00"),
            msg("old-2", "早上好", place=1, time_text="2026-01-01 09:01:00"),
        ]
        processor = MessageProcessor(
            account={"id": "default", "name": "测试账号"},
            db=self.db,
            api=api,
        )
        self.assertEqual(processor.poll(), [])
        self.assertTrue(self.db.message_exists("old-1", "default"))
        self.assertFalse(self.db.message_pending("old-1", "default"))
        self.assertEqual(self.db.get_setting("poll_seeded:default"), "1")

        api.history.insert(0, msg("new-1", "新消息", place=1, time_text="2026-01-01 09:05:00"))
        result = processor.poll()
        self.assertEqual([m["messageGuid"] for m in result], ["new-1"])

    def test_existing_account_with_messages_is_not_skipped_by_seed(self):
        self.db.save_message(msg("old-1", "历史消息", place=1), "default", processed=1)
        api = FakeAPI()
        api.history = [msg("old-2", "新消息", place=1, time_text="2026-01-01 09:05:00")]
        processor = MessageProcessor(
            account={"id": "default", "name": "测试账号"},
            db=self.db,
            api=api,
        )
        result = processor.poll()
        self.assertEqual([m["messageGuid"] for m in result], ["old-2"])

    def test_recall_last_messages(self):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.db.save_sent_message("default", "你好", "")
        self.db.save_sent_message("default", "第二条", "")
        api = FakeAPI()
        api.history = [
            msg("g2", "第二条", place=2, time_text=now),
            msg("g1", "你好", place=2, time_text=now),
            msg("h1", "家长手动发的", place=2, time_text=now),
        ]

        self.assertEqual(handle_recall(api, self.db, "default", "/撤回"), "已撤回 1 条消息。")
        self.assertEqual(api.deleted[-1], (["g2"], 2))

        self.assertEqual(handle_recall(api, self.db, "default", "/撤回"), "已撤回 1 条消息。")
        self.assertEqual(api.deleted[-1], (["g1"], 2))

        self.assertIn("没有可撤回", handle_recall(api, self.db, "default", "/撤回"))
        # 家长自己发的那条不在机器人发送记录里，不能被误撤回。
        self.assertTrue(all("h1" not in guids for guids, _ in api.deleted))

    def test_recall_does_not_touch_manual_guardian_message(self):
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.db.save_sent_message("default", "机器人消息", "")
        api = FakeAPI()
        api.history = [
            msg("manual", "机器人消息", place=2, time_text="2020-01-01 00:00:00"),
        ]
        # 时间差太大，不匹配，避免撤回家长手动发的同内容消息。
        result = handle_recall(api, self.db, "default", "/撤回")
        self.assertIn("没有找到", result)
        self.assertEqual(api.deleted, [])

    def test_simulate_both_directions(self):
        api = FakeAPI()
        student = simulate.send_simulated(
            api, "student_to_guardian", "你好", {"guardian_guid": "gg", "relation": "家长"},
        )
        self.assertEqual(student["direction_label"], "学生 → 家长")
        self.assertEqual(api.sent_student[-1]["guardian_guid"], "gg")
        self.assertEqual(api.sent_student[-1]["content"], "你好")

        guardian = simulate.send_simulated(api, "guardian_to_student", "家长消息")
        self.assertEqual(guardian["direction_label"], "家长 → 学生")
        self.assertEqual(api.sent[-1], ("家长消息", False))

        with self.assertRaises(simulate.SimulateError):
            simulate.send_simulated(api, "unknown", "x")

    def test_account_worker_does_not_block_enqueue(self):
        started = threading.Event()
        release = threading.Event()

        class SlowAI:
            def reply_to(self, message, account_id=None):
                started.set()
                release.wait(2)
                return "后台回复"

        class FakeProcessor:
            account_id = "default"
            account_name = "测试账号"

            def __init__(self, db, api):
                self.db = db
                self.api = api

        api = FakeAPI()
        processor = FakeProcessor(self.db, api)
        poller = {"processor": processor, "assembler": MessageAssembler()}
        worker = bot.AccountWorker(poller, SlowAI(), None)
        worker.start()
        try:
            item = msg("m1", "hello", place=1)
            t0 = time.time()
            self.assertTrue(worker.enqueue(item, True))
            self.assertLess(time.time() - t0, 0.2)
            self.assertTrue(started.wait(1))
            # 同一条消息还在处理时不会重复入队
            self.assertFalse(worker.enqueue(item, True))
            release.set()
            worker.tasks.join()
            self.assertEqual(api.sent[-1][0], "后台回复")
        finally:
            release.set()
            worker.stop()
            worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()