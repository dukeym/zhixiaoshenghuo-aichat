"""网页里的服务器交互终端（Web SSH）。

控制台运行在服务器本机，所以这里直接为管理员启动一个本地登录 shell 的 PTY，
效果等同于在网页里 ssh 到这台服务器，不需要额外暴露 22 端口，也不用再维护一套
SSH 密码。只有管理员能创建会话，访客账号会被 Web 路由拦截。

前端用 xterm.js，输出通过 SSE（EventSource）以 base64 分块推送，输入和窗口大小
调整走普通 POST 接口，因此不依赖 WebSocket，能直接穿过 Flask 开发服务器和
Cloudflare Tunnel。
"""

from __future__ import annotations

import base64
import fcntl
import json
import logging
import os
import pty
import secrets
import select
import shutil
import signal
import struct
import subprocess
import termios
import threading
import time

logger = logging.getLogger("web_terminal")

MAX_SESSIONS = 2
IDLE_TIMEOUT = 30 * 60  # 30 分钟无输入自动结束（手机内存紧，别让 shell 常驻）
HISTORY_LIMIT = 128 * 1024  # 断线重连时最多回放最近 128KB 输出
KEEPALIVE_SECONDS = 15
DISCONNECT_GRACE = 90  # 浏览器断开 SSE 后保留 90 秒等自动重连，超时自动清理
MAX_INPUT_BYTES = 64 * 1024
MIN_COLS, MAX_COLS = 20, 400
MIN_ROWS, MAX_ROWS = 5, 200


def _default_shell() -> str:
    for candidate in ("/bin/bash", "/usr/bin/bash"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("bash") or shutil.which("sh")
    return found or "/bin/sh"


def build_child_env(shell: str, base: dict | None = None) -> dict:
    """构造子 shell 的环境变量。

    Termux + proot 里用 `service` 拉起 bot 时，父进程环境经常没有 HOME，
    于是网页终端里 `cd`、`~`、`$HOME` 全部失效（报 cd: HOME not set）。
    这里统一兜底：HOME 缺失或指向不存在的目录时，依次退到真实家目录和 /tmp。
    """

    env = dict(os.environ if base is None else base)
    env["TERM"] = "xterm-256color"
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("LC_ALL", "C.UTF-8")
    env["PYTHONUNBUFFERED"] = "1"

    fallback = "/root" if os.geteuid() == 0 else "/tmp"
    candidates = [env.get("HOME", ""), os.path.expanduser("~"), fallback]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate) and os.access(candidate, os.W_OK):
            env["HOME"] = candidate
            break
    else:
        env["HOME"] = env.get("HOME") or fallback

    env.setdefault("USER", "root" if os.geteuid() == 0 else "user")
    env.setdefault("LOGNAME", env["USER"])
    env.setdefault("SHELL", shell)
    env.setdefault(
        "PATH",
        "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    )
    return env


class TerminalSession:
    """一个本地交互式 shell 会话。"""

    def __init__(
        self,
        shell: str | None = None,
        cwd: str | None = None,
        cols: int = 100,
        rows: int = 30,
    ) -> None:
        self.id = secrets.token_urlsafe(18)
        self.shell = shell or _default_shell()
        child_env = build_child_env(self.shell)
        # cwd 传进来却不存在（比如旧的部署目录）时退回 HOME，避免 Popen 直接失败
        start_cwd = cwd or os.getcwd()
        self.cwd = start_cwd if os.path.isdir(start_cwd) else child_env["HOME"]
        self.created_at = time.time()
        self.last_active = self.created_at
        self.closed = False
        self.exit_reason = ""
        self._lock = threading.Condition()
        self._history = bytearray()
        self._total = 0
        self._streams = 0
        self._disconnect_since: float | None = None

        master, slave = pty.openpty()
        self.master: int | None = master
        self._set_winsize_fd(slave, cols, rows)

        def _setup_child() -> None:
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        try:
            self.proc = subprocess.Popen(
                [self.shell, "-l"],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=self.cwd,
                env=child_env,
                close_fds=True,
                preexec_fn=_setup_child,
            )
        except Exception:
            try:
                os.close(master)
            except OSError:
                pass
            try:
                os.close(slave)
            except OSError:
                pass
            raise
        os.close(slave)

        self._reader = threading.Thread(
            target=self._read_loop, name=f"terminal-{self.id[:6]}", daemon=True
        )
        self._reader.start()

    @staticmethod
    def _set_winsize_fd(fd: int, cols: int, rows: int) -> None:
        cols = max(MIN_COLS, min(MAX_COLS, int(cols)))
        rows = max(MIN_ROWS, min(MAX_ROWS, int(rows)))
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _read_loop(self) -> None:
        reason = "终端已退出"
        try:
            while True:
                if self.closed:
                    break
                timeout = max(0.2, min(1.0, IDLE_TIMEOUT - (time.time() - self.last_active)))
                if timeout < 0.5 and time.time() - self.last_active > IDLE_TIMEOUT:
                    reason = "长时间无操作，会话已自动结束"
                    break
                try:
                    ready, _, _ = select.select([self.master], [], [], 0.5)
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                try:
                    data = os.read(self.master, 8192)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if not data:
                    break
                self._append(data)
        finally:
            if not self.closed:
                self._terminate_process()
                self._finish(reason)

    def _terminate_process(self) -> None:
        proc = getattr(self, "proc", None)
        if proc is None:
            return
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    pass

    def _append(self, data: bytes) -> None:
        with self._lock:
            self._history.extend(data)
            self._total += len(data)
            overflow = len(self._history) - HISTORY_LIMIT
            if overflow > 0:
                del self._history[:overflow]
            self._lock.notify_all()

    def _finish(self, reason: str) -> None:
        with self._lock:
            if self.closed:
                return
            self.closed = True
            self.exit_reason = reason
            self._lock.notify_all()
        if self.master is not None:
            try:
                os.close(self.master)
            except OSError:
                pass
            self.master = None
        logger.info("网页终端会话结束：%s（%s）", self.id[:8], reason)

    @property
    def history_start(self) -> int:
        with self._lock:
            return self._total - len(self._history)

    def detached_for(self, now: float | None = None) -> float:
        """没有 SSE 连接的持续时间；仍连着或有连接时为 0。"""
        with self._lock:
            if self._streams > 0 or self._disconnect_since is None:
                return 0.0
            return max(0.0, (now or time.time()) - self._disconnect_since)

    def write(self, text: str) -> None:
        if self.closed or self.master is None:
            raise RuntimeError("终端会话已结束")
        data = text.encode("utf-8", "replace")
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("输入内容过长")
        if not data:
            return
        self.last_active = time.time()
        try:
            os.write(self.master, data)
        except OSError as exc:
            raise RuntimeError("写入终端失败") from exc

    def resize(self, cols: int, rows: int) -> None:
        if self.closed or self.master is None:
            return
        self._set_winsize_fd(self.master, cols, rows)
        self.last_active = time.time()

    def close(self, reason: str = "会话已断开") -> None:
        if self.closed:
            return
        self._terminate_process()
        self._finish(reason)

    def iter_sse(self, offset: int = 0):
        """按字节偏移输出 SSE 事件，断线重连时从上次位置继续。"""
        with self._lock:
            self._streams += 1
            self._disconnect_since = None
        try:
            yield b"retry: 1500\n\n"
            with self._lock:
                start = self._total - len(self._history)
                if offset < start:
                    offset = start
                if offset > self._total:
                    offset = self._total
            while True:
                with self._lock:
                    if self._total <= offset and not self.closed:
                        self._lock.wait(timeout=KEEPALIVE_SECONDS)
                    total = self._total
                    start = total - len(self._history)
                    if offset < start:
                        offset = start
                    if total > offset:
                        chunk = bytes(self._history[offset - start :])
                        offset = total
                        closed = False
                        reason = ""
                    else:
                        chunk = b""
                        closed = self.closed
                        reason = self.exit_reason
                if chunk:
                    encoded = base64.b64encode(chunk).decode("ascii")
                    yield f"id: {offset}\ndata: {encoded}\n\n".encode("ascii")
                    continue
                if closed:
                    payload = json.dumps({"reason": reason or "会话已结束"}, ensure_ascii=False)
                    yield f"event: closed\ndata: {payload}\n\n".encode("utf-8")
                    break
                yield b": ping\n\n"
        finally:
            with self._lock:
                self._streams = max(0, self._streams - 1)
                if self._streams == 0:
                    self._disconnect_since = time.time()


class TerminalManager:
    """管理所有网页终端会话，限制并发数量。"""

    def __init__(
        self,
        shell: str | None = None,
        cwd: str | None = None,
        max_sessions: int = MAX_SESSIONS,
    ) -> None:
        self._shell = shell
        self._cwd = cwd
        self._max_sessions = max_sessions
        self._sessions: dict[str, TerminalSession] = {}
        self._lock = threading.Lock()

    def _cleanup_locked(self) -> None:
        now = time.time()
        for sid, sess in list(self._sessions.items()):
            expired = (
                sess.closed
                or now - sess.last_active > IDLE_TIMEOUT
                or sess.detached_for(now) > DISCONNECT_GRACE
            )
            if expired:
                reason = (
                    "长时间无操作，会话已自动结束"
                    if not sess.closed and now - sess.last_active > IDLE_TIMEOUT
                    else "浏览器已断开，会话自动清理"
                )
                if not sess.closed:
                    sess.close(reason)
                self._sessions.pop(sid, None)

    def create(self, cols: int = 100, rows: int = 30) -> TerminalSession:
        with self._lock:
            self._cleanup_locked()
            if len(self._sessions) >= self._max_sessions:
                # 先回收浏览器已断开/刷新遗留的旧会话，避免刷新几次后顶满上限
                detached = [
                    (sid, sess) for sid, sess in self._sessions.items()
                    if sess.detached_for() > 0
                ]
                if detached:
                    sid, sess = max(detached, key=lambda item: item[1].detached_for())
                    self._sessions.pop(sid, None)
                    sess.close("被新会话替换")
                    logger.info("回收已断开的旧网页终端会话：%s", sid[:8])
            if len(self._sessions) >= self._max_sessions:
                raise RuntimeError(
                    f"终端会话数已达上限（{self._max_sessions} 个），请先断开旧会话"
                )
            session = TerminalSession(
                shell=self._shell, cwd=self._cwd, cols=cols, rows=rows
            )
            self._sessions[session.id] = session
        logger.info("网页终端会话已创建：%s（%s）", session.id[:8], session.shell)
        return session

    def get(self, session_id: str) -> TerminalSession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def close(self, session_id: str, reason: str = "已手动断开") -> bool:
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        session.close(reason)
        return True

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close("服务关闭")