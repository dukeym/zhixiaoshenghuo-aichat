"""班牌互聊（board_relay）的单元测试：指令解析、配对、去重、回环、限速。"""

import tempfile
import unittest
from pathlib import Path

import board_relay
from chat_accounts import AccountStore


class FakeSender:
    def __init__(self):
        self.sent: list[str] = []

    def send_message(self, content: str):
        self.sent.append(content)
        return {"code": 0}


def make_account(store: AccountStore, account_id: str, alias: str, **extra) -> None:
    base = {
        "id": account_id,
        "name": f"{alias}家长",
        "alias": alias,
        "role": "家长账号",
        "owner": "admin",
        "enabled": True,
        "authorization": "auth-ok",
        "cookie": "cookie-ok",
        "guardian_id": f"g-{account_id}",
        "student_id": f"s-{account_id}",
        "student_guid": f"sg-{account_id}",
        "login_guid": f"l-{account_id}",
    }
    base.update(extra)
    store.upsert_account(base)


class RelayTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.accounts = AccountStore(self.db_path)
        make_account(self.accounts, "acc_dym", "dym")
        make_account(self.accounts, "acc_jbx", "jbx")
        self.store = board_relay.RelayStore(self.db_path)
        self.sender_dym = FakeSender()
        self.sender_jbx = FakeSender()
        self.service = board_relay.RelayService(
            store=self.store,
            account_store=self.accounts,
            senders={"acc_dym": self.sender_dym, "acc_jbx": self.sender_jbx},
        )

    def tearDown(self):
        self.tmp.cleanup()

    def assert_relayed(self, sender: FakeSender, name: str, text: str):
        """转发出去的东西应该是「【名字】月-日 时:分」换行再接正文。"""
        self.assertEqual(len(sender.sent), 1, sender.sent)
        header, sep, body = sender.sent[0].partition("\n")
        self.assertEqual(sep, "\n")
        self.assertTrue(header.startswith(f"【{name}】"), header)
        self.assertRegex(header, r"】\d{2}-\d{2} \d{2}:\d{2}$")
        self.assertEqual(body, text)


class SingleRelayTest(RelayTestBase):
    def test_hash_alias_sends_once(self):
        outcome = self.service.handle("acc_dym", "#jbx 你好", "m1")
        self.assertTrue(outcome.handled)
        self.assert_relayed(self.sender_jbx, "dym", "你好")

    def _only_two_enabled(self):
        # AccountStore 初始化会从 .env 建 default 账号，测试双人模式时先停用它
        default_acc = self.accounts.get("default")
        if default_acc:
            self.accounts.upsert_account({"id": "default", "enabled": False})

    def test_hash_direct_single_when_two_accounts(self):
        self._only_two_enabled()
        outcome = self.service.handle("acc_dym", "#你好", "m1a")
        self.assertTrue(outcome.handled)
        self.assertTrue(outcome.ok)
        self.assert_relayed(self.sender_jbx, "dym", "你好")

    def test_hash_direct_with_spaces_when_two_accounts(self):
        self._only_two_enabled()
        outcome = self.service.handle("acc_dym", "#hello world 你好", "m1b")
        self.assertTrue(outcome.handled)
        self.assertTrue(outcome.ok)
        self.assert_relayed(self.sender_jbx, "dym", "hello world 你好")

    def test_hash_direct_when_paired_even_with_extra_accounts(self):
        # 线上场景：default 账号还启用着，但 dym 只配了 jbx，#内容 仍应直接转给 jbx
        self.store.add_pair("acc_dym", "acc_jbx")
        outcome = self.service.handle("acc_dym", "#今天考试加油", "m1d")
        self.assertTrue(outcome.handled)
        self.assertTrue(outcome.ok)
        self.assert_relayed(self.sender_jbx, "dym", "今天考试加油")

    def test_hash_direct_both_directions_when_paired(self):
        self.store.add_pair("acc_dym", "acc_jbx")
        self.service.handle("acc_jbx", "#收到 我下课回你", "m1e")
        self.assert_relayed(self.sender_dym, "jbx", "收到 我下课回你")

    def test_hash_direct_prefers_pair_over_other_accounts(self):
        # 配了 jbx 之后，即使有多余启用账号，也不该乱投
        make_account(self.accounts, "acc_x", "xxx")
        self.store.add_pair("acc_dym", "acc_jbx")
        self.service.handle("acc_dym", "#只发给你", "m1f")
        self.assert_relayed(self.sender_jbx, "dym", "只发给你")

    def test_slash_hash_tolerated(self):
        # 学生手滑写成 /#内容 也要能转发出去
        self.store.add_pair("acc_dym", "acc_jbx")
        outcome = self.service.handle("acc_dym", "/#手滑加了斜杠", "m1g")
        self.assertTrue(outcome.handled)
        self.assertTrue(outcome.ok)
        self.assert_relayed(self.sender_jbx, "dym", "手滑加了斜杠")

    def test_slash_command_still_goes_to_ai(self):
        # /help、/switch 这类不能被误当成互聊
        outcome = self.service.handle("acc_dym", "/help", "m1h")
        self.assertFalse(outcome.handled)

    def test_hash_only_shows_help(self):
        outcome = self.service.handle("acc_dym", "#", "m1c")
        self.assertTrue(outcome.handled)
        self.assertIn("互聊用法", outcome.reply)
        self.assertEqual(self.sender_jbx.sent, [])

    def test_hash_without_content_prompts(self):
        outcome = self.service.handle("acc_dym", "#jbx", "m2")
        self.assertTrue(outcome.handled)
        self.assertIn("要发什么", outcome.reply)
        self.assertEqual(self.sender_jbx.sent, [])

    def test_unknown_alias_with_multiple_others(self):
        make_account(self.accounts, "acc_x", "xxx")
        outcome = self.service.handle("acc_dym", "#nobody 嗨", "m3")
        self.assertTrue(outcome.handled)
        self.assertFalse(outcome.ok)
        self.assertIn("没有找到账号", outcome.reply)

    def test_cannot_send_to_self(self):
        outcome = self.service.handle("acc_dym", "#dym 嗨", "m4")
        self.assertTrue(outcome.handled)
        self.assertEqual(outcome.reply, "不能发给自己")

    def test_normal_message_goes_to_ai(self):
        outcome = self.service.handle("acc_dym", "今天天气怎么样", "m5")
        self.assertFalse(outcome.handled)

    def test_slash_command_goes_to_ai(self):
        outcome = self.service.handle("acc_dym", "/weather", "m6")
        self.assertFalse(outcome.handled)


class PairModeTest(RelayTestBase):
    def test_pair_then_plain_message_relays(self):
        start = self.service.handle("acc_dym", "##pair jbx", "p1")
        self.assertTrue(start.handled)
        self.assertIn("已开启", start.reply)

        outcome = self.service.handle("acc_dym", "在吗", "p2")
        self.assertTrue(outcome.handled)
        self.assert_relayed(self.sender_jbx, "dym", "在吗")

    def test_off_stops_relay(self):
        self.service.handle("acc_dym", "##pair jbx", "p1")
        off = self.service.handle("acc_dym", "##off", "p2")
        self.assertIn("已退出", off.reply)
        outcome = self.service.handle("acc_dym", "在吗", "p3")
        self.assertFalse(outcome.handled)

    def test_status_reports_target(self):
        self.service.handle("acc_dym", "##pair jbx", "p1")
        status = self.service.handle("acc_dym", "##status", "p2")
        self.assertIn("jbx", status.reply)

    def test_pair_idle_expires(self):
        self.service.handle("acc_dym", "##pair jbx", "p1")
        # 手工把时间拨回 31 分钟前
        import time as _time

        self.store.set_mode("acc_dym", "acc_jbx")
        with self.store._connect() as conn:
            conn.execute(
                "UPDATE relay_modes SET updated_at = ? WHERE account_id = ?",
                (_time.time() - board_relay.PAIR_IDLE_SECONDS - 60, "acc_dym"),
            )
            conn.commit()
        outcome = self.service.handle("acc_dym", "在吗", "p2")
        self.assertFalse(outcome.handled)
        self.assertEqual(self.sender_jbx.sent, [])


class GuardTest(RelayTestBase):
    def test_duplicate_msg_uid_skipped(self):
        self.service.handle("acc_dym", "#jbx 第一条", "same-uid")
        self.service.handle("acc_dym", "#jbx 第一条", "same-uid")
        self.assert_relayed(self.sender_jbx, "dym", "第一条")

    def test_same_content_within_window_is_dropped(self):
        self.service.handle("acc_dym", "#jbx 一模一样", "u1")
        self.service.handle("acc_dym", "#jbx 一模一样", "u2")
        self.assertEqual(len(self.sender_jbx.sent), 1)

    def test_pair_restriction_when_pairs_configured(self):
        # 只给另外两个账号配对，dym → jbx 就应当被拒
        make_account(self.accounts, "acc_x", "xxx")
        self.store.add_pair("acc_dym", "acc_x")
        outcome = self.service.handle("acc_dym", "#jbx 试试", "g1")
        self.assertTrue(outcome.handled)
        self.assertFalse(outcome.ok)
        self.assertIn("还没有配对", outcome.reply)

    def test_allowed_pair_passes(self):
        self.store.add_pair("acc_dym", "acc_jbx")
        outcome = self.service.handle("acc_dym", "#jbx 走一个", "g2")
        self.assertTrue(outcome.ok)
        self.assert_relayed(self.sender_jbx, "dym", "走一个")

    def test_target_without_auth_blocked(self):
        self.accounts.upsert_account({
            "id": "acc_jbx", "name": "jbx家长", "alias": "jbx",
            "authorization": "", "cookie": "", "guardian_id": "",
        })
        outcome = self.service.handle("acc_dym", "#jbx 在吗", "g3")
        self.assertTrue(outcome.handled)
        self.assertFalse(outcome.ok)
        self.assertIn("还没登录", outcome.reply)
        self.assertEqual(self.sender_jbx.sent, [])

    def test_rate_limit(self):
        for i in range(board_relay.RATE_LIMIT_PER_MINUTE):
            self.service.handle("acc_dym", f"#jbx 第{i}条", f"r{i}")
        before = len(self.sender_jbx.sent)
        outcome = self.service.handle("acc_dym", "#jbx 超了", "r-over")
        self.assertFalse(outcome.ok)
        self.assertIn("太快", outcome.reply)
        self.assertEqual(len(self.sender_jbx.sent), before)

    def test_send_disabled_keeps_message_quiet(self):
        outcome = self.service.handle("acc_dym", "#jbx 在吗", "d1", send_enabled=False)
        self.assertTrue(outcome.handled)
        self.assertIn("开关已关闭", outcome.reply)
        self.assertEqual(self.sender_jbx.sent, [])


class PairStoreTest(RelayTestBase):
    def test_add_pair_is_bidirectional_and_idempotent(self):
        self.store.add_pair("acc_dym", "acc_jbx")
        self.store.add_pair("acc_jbx", "acc_dym")
        pairs = self.store.list_pairs()
        self.assertEqual(len(pairs), 1)
        self.assertTrue(self.store.has_pair("acc_jbx", "acc_dym"))

    def test_toggle_and_delete(self):
        pair = self.store.add_pair("acc_dym", "acc_jbx")
        self.assertTrue(self.store.set_pair_enabled(pair["id"], False))
        self.assertFalse(self.store.has_pair("acc_dym", "acc_jbx"))
        self.assertTrue(self.store.delete_pair(pair["id"]))
        self.assertEqual(self.store.list_pairs(), [])


class AliasTest(RelayTestBase):
    def test_alias_must_be_unique(self):
        with self.assertRaises(ValueError):
            self.accounts.set_alias("acc_jbx", "dym")

    def test_find_by_alias_is_case_insensitive(self):
        found = self.accounts.find_by_alias("DYM")
        self.assertIsNotNone(found)
        self.assertEqual(found["id"], "acc_dym")


if __name__ == "__main__":
    unittest.main()
