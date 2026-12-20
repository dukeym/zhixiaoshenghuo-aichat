"""/ipconfig 命令的单元测试。"""

import unittest
from unittest import mock

import ai_service
import ddns


class IpconfigTest(unittest.TestCase):
    def _service(self):
        # 跳过 __init__（会起数据库、轮询线程），只测回复组装。
        return ai_service.AIService.__new__(ai_service.AIService)

    def test_reply_with_ddns_record(self):
        service = self._service()

        with mock.patch.object(ddns, "current_public_ip", return_value="1.2.3.4"), \
                mock.patch.object(ddns, "ddns_record_name", return_value="home.example.com"):
            reply = service._ipconfig_reply()

        self.assertIn("1.2.3.4", reply)
        self.assertIn("home.example.com", reply)
        self.assertIn(":8081", reply)

    def test_reply_without_record(self):
        service = self._service()

        with mock.patch.object(ddns, "current_public_ip", return_value="1.2.3.4"), \
                mock.patch.object(ddns, "ddns_record_name", return_value=""):
            reply = service._ipconfig_reply()

        self.assertEqual(reply, "当前公网 IP：1.2.3.4")

    def test_reply_when_lookup_fails(self):
        service = self._service()

        with mock.patch.object(
            ddns, "current_public_ip", side_effect=RuntimeError("网络不可用")
        ):
            reply = service._ipconfig_reply()

        self.assertIn("查询失败", reply)
        self.assertIn("网络不可用", reply)

    def test_current_public_ip_cached(self):
        ddns._ip_cache.update(ip="", at=0.0)

        with mock.patch.object(ddns, "public_ip", return_value="9.9.9.9") as probe:
            first = ddns.current_public_ip()
            second = ddns.current_public_ip()

        self.assertEqual(first, "9.9.9.9")
        self.assertEqual(second, "9.9.9.9")
        self.assertEqual(probe.call_count, 1)


if __name__ == "__main__":
    unittest.main()
