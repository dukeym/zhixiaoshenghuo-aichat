import json
import pathlib
import tempfile
import unittest
from unittest import mock

from message_bridge import MessageBridge


class FakeResponse:
    def __init__(self, lines):
        self.lines = lines

    def raise_for_status(self):
        return None

    def iter_lines(self, decode_unicode=True):
        return iter(self.lines)


class MessageBridgeTest(unittest.TestCase):
    def test_parse_contact_args_supports_flags_before_or_after_name(self):
        self.assertEqual(
            MessageBridge.parse_contact_args("abc -history"),
            ("abc", True, False),
        )
        self.assertEqual(
            MessageBridge.parse_contact_args("-H abc"),
            ("abc", True, False),
        )
        self.assertEqual(
            MessageBridge.parse_contact_args("-hist abc --help"),
            ("abc", True, True),
        )
        self.assertEqual(
            MessageBridge.parse_contact_args("abc"),
            ("abc", False, False),
        )

    def test_parse_contact_args_rejects_unknown_option(self):
        with self.assertRaises(ValueError):
            MessageBridge.parse_contact_args("-x abc")
        with self.assertRaises(ValueError):
            MessageBridge.parse_contact_args("abc def")

    def test_history_forward_filters_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as directory:
            bridge = MessageBridge(pathlib.Path(directory) / "bridge.db")
            forwarded = []
            bridge.set_forwarder(forwarded.append)
            lines = [
                json.dumps({"event": "message", "id": "m1", "message": "上午第一条"}),
                json.dumps({"event": "message", "id": "m2", "title": "[SCHOOL]", "message": "自己发的"}),
                json.dumps({"event": "message", "id": "m3", "message": "【学校】系统消息"}),
                json.dumps({"event": "message", "id": "m4", "message": "上午第二条"}),
                "",
            ]
            with mock.patch(
                "message_bridge.requests.get",
                return_value=FakeResponse(lines),
            ) as get_mock:
                count = bridge._forward_history("abc", "topic")
                again = bridge._forward_history("abc", "topic")
            self.assertEqual(count, 2)
            self.assertEqual(again, 0)
            self.assertEqual(forwarded, ["[abc] 上午第一条", "[abc] 上午第二条"])
            params = get_mock.call_args.kwargs["params"]
            self.assertEqual(params["poll"], "1")
            self.assertIn("since", params)


if __name__ == "__main__":
    unittest.main()
