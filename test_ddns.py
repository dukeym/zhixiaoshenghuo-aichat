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


if __name__ == "__main__":
    unittest.main()
