import base64
import os
import tempfile
import time
import unittest
from pathlib import Path

import runtime_switches
import web_admin
import web_auth
import web_terminal
from database import Database


USER = "admin"
PASSWORD = "test-pass"
GUEST = "jbx"
GUEST_PASS = "guest-pass"
CLIENT_HEADER = {"X-Web-Client": "1"}


class WebTerminalTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Database(Path(self.temp.name) / "test.db")
        runtime_switches.setup(self.db)
        self.users = web_auth.UserStore(self.db.db_path)
        self.users.ensure(GUEST, GUEST_PASS, role=web_auth.ROLE_GUEST, display_name="访客")
        self.manager = web_terminal.TerminalManager(shell="/bin/sh", cwd=self.temp.name, max_sessions=2)
        self.addCleanup(self.manager.close_all)
        self.app = web_admin.create_app(
            service=None,
            database=self.db,
            username=USER,
            password=PASSWORD,
            terminal_manager=self.manager,
        )
        self.client = self.app.test_client()

    def login(self, username=USER, password=PASSWORD):
        return self.client.post(
            "/api/login", json={"username": username, "password": password}
        )

    def post(self, path, payload):
        return self.client.post(path, json=payload, headers=CLIENT_HEADER)

    def create_session(self, cols=90, rows=24):
        response = self.post("/api/ssh/session", {"cols": cols, "rows": rows})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()["id"]

    def read_stream_until(self, session_id, marker, offset=0, timeout=6.0, min_count=1):
        """读取 SSE 流直到 marker 出现 min_count 次，返回 (解码后的文本, 最后事件 id)。

        终端会先把命令本身回显一遍再输出结果，只看「出现过一次」会在结果还没落库时就断开，
        所以这个用例要求看到 2 次（回显 + 输出）再停。
        """
        response = self.client.get(
            f"/api/ssh/stream?id={session_id}&offset={offset}", buffered=False
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.content_type)
        self.assertIn("no-transform", response.headers.get("Cache-Control", ""))
        iterator = iter(response.response)
        buffer = b""
        text = ""
        last_id = str(offset)
        deadline = time.time() + timeout
        try:
            while time.time() < deadline:
                try:
                    chunk = next(iterator)
                except StopIteration:
                    break
                buffer += chunk
                while b"\n\n" in buffer:
                    block, buffer = buffer.split(b"\n\n", 1)
                    lines = block.decode("utf-8", "replace").splitlines()
                    event_id = None
                    data = None
                    for line in lines:
                        if line.startswith("id: "):
                            event_id = line[4:].strip()
                        elif line.startswith("data: "):
                            data = line[6:].strip()
                    if event_id:
                        last_id = event_id
                    if data:
                        text += base64.b64decode(data).decode("utf-8", "replace")
                if text.count(marker) >= min_count:
                    break
        finally:
            try:
                response.close()
            except Exception:
                pass
        return text, last_id

    def test_page_has_terminal_entry_and_assets(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('data-view="terminal"', html)
        self.assertIn("网页终端", html)
        self.assertIn('/assets/terminal/xterm.min.js', html)
        self.assertIn('/assets/terminal/addon-fit.min.js', html)
        for name in ("xterm.min.js", "xterm.min.css", "addon-fit.min.js"):
            response = self.client.get(f"/assets/terminal/{name}")
            self.assertEqual(response.status_code, 200, name)
            response.close()
        self.assertEqual(self.client.get("/assets/terminal/not-exists.js").status_code, 404)

    def test_terminal_requires_login(self):
        response = self.post("/api/ssh/session", {"cols": 80, "rows": 24})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.client.get("/api/ssh/stream?id=x").status_code, 401)

    def test_terminal_blocked_for_guest(self):
        self.assertEqual(self.login(GUEST, GUEST_PASS).status_code, 200)
        response = self.post("/api/ssh/session", {"cols": 80, "rows": 24})
        self.assertEqual(response.status_code, 403)
        self.assertIn("管理员", response.get_json()["error"])
        self.assertEqual(self.client.get("/api/ssh/stream?id=x").status_code, 403)

    def test_shell_input_stream_resize_and_close(self):
        self.login()
        session_id = self.create_session(cols=88, rows=22)
        session = self.manager.get(session_id)
        self.assertIsNotNone(session)

        self.assertEqual(
            self.post("/api/ssh/input", {"id": session_id, "data": "echo __TERM_HELLO__\r"}).status_code,
            200,
        )
        text, first_offset = self.read_stream_until(session_id, "__TERM_HELLO__", min_count=2)
        self.assertIn("__TERM_HELLO__", text)
        self.assertTrue(first_offset.isdigit())

        # 断线重连：带偏移拉流，不重复旧输出，并能收到后续输出
        self.assertEqual(
            self.post("/api/ssh/input", {"id": session_id, "data": "echo __TERM_SECOND__\r"}).status_code,
            200,
        )
        text2, _ = self.read_stream_until(session_id, "__TERM_SECOND__", offset=int(first_offset))
        self.assertIn("__TERM_SECOND__", text2)
        self.assertNotIn("__TERM_HELLO__", text2)

        self.assertEqual(
            self.post("/api/ssh/resize", {"id": session_id, "cols": 120, "rows": 40}).status_code,
            200,
        )
        self.assertEqual(session.proc.poll(), None)

        self.assertEqual(self.post("/api/ssh/close", {"id": session_id}).status_code, 200)
        time.sleep(0.2)
        self.assertIsNotNone(session.proc.poll())
        self.assertEqual(self.post("/api/ssh/input", {"id": session_id, "data": "x"}).status_code, 404)
        self.assertEqual(self.client.get(f"/api/ssh/stream?id={session_id}").status_code, 404)

    def test_bad_input_rejected_and_unknown_session(self):
        self.login()
        session_id = self.create_session()
        self.assertEqual(
            self.post("/api/ssh/input", {"id": "not-exist", "data": "ls"}).status_code, 404
        )
        self.assertEqual(
            self.post("/api/ssh/input", {"id": session_id, "data": 123}).status_code, 400
        )
        self.assertEqual(
            self.post("/api/ssh/input", {"id": session_id, "data": "x" * (web_terminal.MAX_INPUT_BYTES + 1)}).status_code,
            400,
        )

    def test_disconnected_session_reclaimed_at_limit(self):
        self.login()
        first = self.create_session()
        session = self.manager.get(first)
        stream = session.iter_sse(0)
        next(stream)  # 模拟浏览器连上 SSE
        self.assertEqual(session.detached_for(), 0.0)
        stream.close()  # 模拟浏览器刷新/关闭导致 SSE 断开
        self.assertGreater(session.detached_for(), 0.0)
        second = self.create_session()
        third = self.create_session()  # 第 3 个顶到上限，应回收已断开的旧会话
        self.assertNotEqual(first, third)
        self.assertIn(second, (second, third))
        self.assertIsNone(self.manager.get(first))
        self.assertIsNotNone(session.proc.poll())

    def test_session_limit(self):
        self.login()
        first = self.create_session()
        second = self.create_session()
        response = self.post("/api/ssh/session", {"cols": 80, "rows": 24})
        self.assertEqual(response.status_code, 409)
        self.assertIn("上限", response.get_json()["error"])
        self.assertEqual(self.post("/api/ssh/close", {"id": first}).status_code, 200)
        third = self.create_session()
        self.assertNotIn(third, (first, second))

    def test_shell_exit_notifies_stream(self):
        self.login()
        session_id = self.create_session()
        self.post("/api/ssh/input", {"id": session_id, "data": "exit\r"})
        response = self.client.get(f"/api/ssh/stream?id={session_id}", buffered=False)
        iterator = iter(response.response)
        found_closed = False
        deadline = time.time() + 5
        buffer = b""
        try:
            while time.time() < deadline:
                try:
                    chunk = next(iterator)
                except StopIteration:
                    break
                buffer += chunk
                if b"event: closed" in buffer:
                    found_closed = True
                    break
        finally:
            try:
                response.close()
            except Exception:
                pass
        self.assertTrue(found_closed, "shell 退出后应推送 closed 事件")
        self.assertIsNotNone(self.manager.get(session_id).proc.poll())


class TerminalEnvTest(unittest.TestCase):
    """网页终端子 shell 的环境兜底。

    Termux + proot 里 bot 由 service 拉起，环境常常没有 HOME，
    旧实现直接 os.environ.copy() 就往下传，导致终端里 cd 报 HOME not set。
    """

    def test_home_filled_when_missing(self):
        env = web_terminal.build_child_env("/bin/sh", base={})
        self.assertTrue(env["HOME"])
        self.assertTrue(os.path.isdir(env["HOME"]))

    def test_dead_home_replaced(self):
        env = web_terminal.build_child_env(
            "/bin/sh", base={"HOME": "/definitely/not/here"}
        )
        self.assertNotEqual(env["HOME"], "/definitely/not/here")
        self.assertTrue(os.path.isdir(env["HOME"]))

    def test_valid_home_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = web_terminal.build_child_env("/bin/sh", base={"HOME": tmp})
            self.assertEqual(env["HOME"], tmp)

    def test_basic_vars_present(self):
        env = web_terminal.build_child_env("/bin/bash", base={"HOME": "/tmp"})
        self.assertEqual(env["TERM"], "xterm-256color")
        self.assertTrue(env["HOME"])
        self.assertTrue(env["SHELL"].endswith("bash"))
        self.assertIn("PATH", env)

if __name__ == "__main__":
    unittest.main()