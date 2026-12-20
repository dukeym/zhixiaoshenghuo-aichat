import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ddns


class StubCloudflare:
    """记录调用，不碰真实 API。"""

    def __init__(self, token, session):
        self.calls = []
        self.record = None

    def zone_id(self, zone_name):
        return "zone-1"

    def find_record(self, zone_id, name):
        return self.record

    def create_record(self, zone_id, name, ip, proxied, ttl):
        self.calls.append(("create", name, ip))

    def update_record(self, zone_id, record_id, name, ip, proxied, ttl):
        self.calls.append(("update", name, ip))


class DdnsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = mock.patch.object(
            ddns, "STATE_PATH", Path(self.temp.name) / "state.json"
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stub = StubCloudflare("token", None)
        for name, value in {
            "CLOUDFLARE_API_TOKEN": "token",
            "CLOUDFLARE_ZONE": "example.com",
            "DDNS_RECORD": "home.example.com",
        }.items():
            os.environ[name] = value

    def run_main(self, *argv):
        ip_patch = mock.patch.object(ddns, "public_ip", return_value="1.2.3.4")
        cf_patch = mock.patch.object(ddns, "Cloudflare", return_value=self.stub)
        ip_patch.start()
        cf_patch.start()
        self.addCleanup(ip_patch.stop)
        self.addCleanup(cf_patch.stop)
        with mock.patch.object(ddns.sys, "argv", ["ddns.py", *argv]):
            return ddns.main()

    def test_updates_changed_record(self):
        self.stub.record = {"id": "r1", "content": "9.9.9.9"}
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.stub.calls, [("update", "home.example.com", "1.2.3.4")])

    def test_skips_unchanged_record(self):
        self.stub.record = {"id": "r1", "content": "1.2.3.4"}
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.stub.calls, [])

    def test_dry_run_writes_nothing(self):
        self.stub.record = {"id": "r1", "content": "9.9.9.9"}
        self.assertEqual(self.run_main("--dry-run"), 0)
        self.assertEqual(self.stub.calls, [])

    def test_creates_missing_record(self):
        self.stub.record = None
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.stub.calls, [("create", "home.example.com", "1.2.3.4")])

    def test_updates_multiple_records(self):
        """DDNS_RECORD 支持逗号分隔多条，home 和 web 一起维护。"""

        os.environ["DDNS_RECORD"] = "home.example.com, web.example.com"
        self.stub.record = {"id": "r1", "content": "9.9.9.9"}
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(
            self.stub.calls,
            [
                ("update", "home.example.com", "1.2.3.4"),
                ("update", "web.example.com", "1.2.3.4"),
            ],
        )

    def test_record_names_parsing(self):
        os.environ["DDNS_RECORD"] = " home.example.com , ,web.example.com "
        self.assertEqual(
            ddns.ddns_record_names(), ["home.example.com", "web.example.com"]
        )
        self.assertEqual(ddns.ddns_record_name(), "home.example.com")


class CloudflareCallTest(unittest.TestCase):
    """回归测试：正常响应用的是 success 字段，不能被误判成失败。"""

    class FakeSession:
        def __init__(self, payload, status=200):
            self.payload = payload
            self.status_code = status
            self.headers = {}

        def request(self, method, url, **kwargs):
            class Resp:
                status_code = self.status_code

                def json(inner):
                    return self.payload

            return Resp()

    def test_success_payload(self):
        client = ddns.Cloudflare(
            "token", self.FakeSession({"success": True, "result": [{"id": "1"}]})
        )

        self.assertEqual(client.call("GET", "/zones"), [{"id": "1"}])

    def test_error_payload(self):
        client = ddns.Cloudflare(
            "token",
            self.FakeSession({"success": False, "errors": [{"message": "no"}]}, 403),
        )

        with self.assertRaises(RuntimeError) as ctx:
            client.call("GET", "/zones")

        self.assertIn("no", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
