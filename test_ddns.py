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

    def run_main(self, *argv, tunnels=None):
        ip_patch = mock.patch.object(ddns, "public_ip", return_value="1.2.3.4")
        cf_patch = mock.patch.object(ddns, "Cloudflare", return_value=self.stub)
        tun_patch = mock.patch.object(
            ddns, "tunnel_interfaces", return_value=tunnels or []
        )
        ip_patch.start()
        cf_patch.start()
        tun_patch.start()
        self.addCleanup(ip_patch.stop)
        self.addCleanup(cf_patch.stop)
        self.addCleanup(tun_patch.stop)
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

    def test_tunnel_guard_skips_update(self):
        """开着 Clash 这类 TUN 代理时，探测到的是代理出口 IP，不能写进解析。"""

        self.stub.record = {"id": "r1", "content": "9.9.9.9"}
        self.assertEqual(self.run_main(tunnels=["tun0"]), 0)
        self.assertEqual(self.stub.calls, [])

    def test_tunnel_guard_can_be_disabled(self):
        os.environ["DDNS_IGNORE_TUN"] = "true"
        self.addCleanup(os.environ.pop, "DDNS_IGNORE_TUN", None)
        self.stub.record = {"id": "r1", "content": "9.9.9.9"}
        self.assertEqual(self.run_main(tunnels=["tun0"]), 0)
        self.assertEqual(self.stub.calls, [("update", "home.example.com", "1.2.3.4")])

    def test_tunnel_interfaces_ignores_placeholder_devices(self):
        """tunl0 / ip6tnl0 是内核占位设备，不能当成用户开了代理。"""

        with tempfile.TemporaryDirectory() as root:
            net = Path(root)
            for name, state in [
                ("tun0", "up"),
                ("tunl0", "down"),
                ("ip6tnl0", "down"),
                ("eth0", "up"),
                ("wg0", "unknown"),
            ]:
                (net / name).mkdir()
                (net / name / "operstate").write_text(state, encoding="utf-8")
            with mock.patch.object(ddns, "NET_SYSFS", net):
                self.assertEqual(ddns.tunnel_interfaces(), ["tun0", "wg0"])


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
