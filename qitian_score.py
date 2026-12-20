#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""班牌命令：/qitian list —— 查询成绩服务里最新的成绩列表。

部署位置：/root/apps/zhixiaoshenghuo-aichat/qitian_score.py
被 board_relay.py 调用，不独立运行。

行为：
  · 每次收到命令先触发两次远端拉取（rounds=2），拿到最新成绩再回话；
  · 拉取在后台线程跑，最多等 FIRST_WAIT 秒就回（拉不完就用当前缓存，不卡住轮询）；
  · 同一时刻只允许一个刷新线程，连续发命令不会叠加。
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8770"
CONFIG_PATH = "/root/qitian-board/config.json"
ENV_PATH = "/root/qitian-board/.env"

ROUNDS = 2            # 每次命令刷几遍
FIRST_WAIT = 5.0      # 等第一遍刷新的最长时间（秒）
ROUND_TIMEOUT = 15.0  # 单遍刷新最长等多久

_lock = threading.Lock()
_last = {"ts": 0.0, "ok": None, "count": 0}


def _config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _key():
    """服务密钥优先取 .env 的 SCORE_SERVICE_KEY，兼容老配置里的 config.json"""
    try:
        if os.path.exists(ENV_PATH):
            with open(ENV_PATH, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("SCORE_SERVICE_KEY="):
                        v = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if v:
                            return v
    except Exception:
        pass
    return (_config().get("serviceKey") or "").strip()


def _get(path: str, timeout: float = 8.0):
    req = urllib.request.Request(BASE + path, headers={"X-Service-Key": _key()})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def trigger_refresh():
    """让服务端立刻拉一次（异步，几秒后查 /api/qitian/scores 才看得到）"""
    try:
        req = urllib.request.Request(BASE + "/api/refresh", headers={"X-Service-Key": _key()})
        urllib.request.urlopen(req, timeout=6).read()
        return True
    except Exception:
        return False


def _wait_new(prev_updated: str, deadline: float) -> str:
    """等 updatedAt 变化，超时就返回当前的"""
    cur = prev_updated
    while time.time() < deadline:
        time.sleep(1.0)
        try:
            d = _get("/api/qitian/scores", timeout=5)
            if d.get("updatedAt") and d.get("updatedAt") != prev_updated:
                return d["updatedAt"]
            cur = d.get("updatedAt") or cur
        except Exception:
            pass
    return cur


def refresh_sync(rounds: int = ROUNDS, first_wait: float = FIRST_WAIT) -> dict:
    """刷 rounds 遍；最多阻塞 first_wait 秒，剩下的丢给后台线程。"""
    try:
        base = _get("/api/qitian/scores", timeout=5)
    except Exception as e:
        return {"error": "服务连不上：%s" % e}

    prev = base.get("updatedAt") or ""
    if not _lock.acquire(blocking=False):
        # 已有刷新在跑，直接返回现有数据
        return base

    def worker():
        try:
            for i in range(max(1, rounds)):
                trigger_refresh()
                t0 = time.time()
                while time.time() - t0 < ROUND_TIMEOUT:
                    time.sleep(1.0)
                    try:
                        d = _get("/api/qitian/scores", timeout=5)
                    except Exception:
                        continue
                    if d.get("updatedAt") and d.get("updatedAt") != prev:
                        _last.update(ts=time.time(), ok=d.get("ok"), count=d.get("count") or 0)
                        break
                prev_local = None
        except Exception:
            pass
        finally:
            _lock.release()

    threading.Thread(target=worker, daemon=True).start()

    # 只等第一遍，且不超过 first_wait
    deadline = time.time() + first_wait
    try:
        while time.time() < deadline:
            time.sleep(0.8)
            d = _get("/api/qitian/scores", timeout=5)
            if d.get("updatedAt") and d.get("updatedAt") != prev:
                return d
    except Exception:
        pass
    return base


def _fmt_date(g: str) -> str:
    return "%s-%s" % (g[4:6], g[6:8]) if len(g) >= 8 else g


def format_list(d: dict, limit: int = 5) -> str:
    if d.get("error"):
        return "成绩服不可用：" + d["error"]
    rows = d.get("list") or []
    if not rows:
        return "还没有成绩数据，稍后再试"
    rows = rows[::-1]                      # 新的在前
    shown = rows if limit <= 0 else rows[:limit]
    head = "七天成绩 %d/%s 场" % (d.get("count") or len(rows), d.get("total") or "-")
    dist = " · %s" % (d.get("updatedAt") or "")[11:16] if d.get("updatedAt") else ""
    lines = [head + dist]
    for r in shown:
        name = (r.get("examName") or "").strip()
        if len(name) > 12:
            name = name[:12]
        o, sc = r.get("originalScore"), r.get("score")
        changed = isinstance(o, (int, float)) and isinstance(sc, (int, float)) and abs(o - sc) >= 1
        mark = "*" if changed else ""
        lines.append("%s %s%s %s" % (_fmt_date(r.get("examDate") or ""), r.get("score"), mark, name))
    if len(rows) > len(shown):
        lines.append("…还有 %d 场，发 /qitian list all" % (len(rows) - len(shown)))
    if d.get("ok") is False:
        lines.append("（刚拉取失败，用的是上次缓存：%s）" % (d.get("error") or "")[:40])
    return "\n".join(lines)


def _is_allowed(account_id: str = "", account_alias: str = "") -> bool:
    """只有白名单里的账号能看成绩（默认 default / dym / duyoumo_gege）。"""
    try:
        import config

        allowed = getattr(
            config, "QITIAN_ALLOWED_ACCOUNTS", ("default", "dym", "duyoumo_gege")
        )
    except Exception:
        allowed = ("default", "dym", "duyoumo_gege")
    allowed = {str(item).strip().lower() for item in allowed if str(item).strip()}
    ids = {(account_id or "").strip().lower(), (account_alias or "").strip().lower()}
    ids.discard("")
    return bool(ids & allowed)


HELP = (
    "成绩查询：\n"
    "/qitian：看最新 5 场（先刷新再显示）\n"
    "/qitian list all：看全部场次\n"
    "/qitian list 3：只看 3 场\n"
    "/qitian now：不刷新，直接看缓存\n"
    "/qitian refresh：只触发刷新\n"
    "##qitian 与 /qitian 等价；仅杜酉莫本人账号可查看。"
)

NO_PERMISSION = "无权查看：/qitian 只能查看自己的成绩，当前账号没有权限。"


def handle(args: str = "", account_id: str = "", account_alias: str = "") -> str:
    """/qitian [list|now|refresh|help] [n|all]"""
    if not _is_allowed(account_id, account_alias):
        return NO_PERMISSION

    args = (args or "").strip().lower()
    parts = args.split()
    sub = parts[0] if parts else "list"
    arg2 = parts[1] if len(parts) > 1 else ""

    if sub in ("help", "h", "帮助", "?", "？"):
        return HELP

    if sub in ("now", "cached", "缓存"):
        try:
            return format_list(_get("/api/qitian/scores", timeout=5), 5)
        except Exception as e:
            return "成绩服不可用：%s" % e

    if sub in ("refresh", "刷新", "r"):
        ok = trigger_refresh()
        return "已触发刷新，过十几秒发 /qitian now 看结果" if ok else "刷新触发失败，成绩服没响应"

    limit = 5
    if arg2 in ("all", "全部", "0"):
        limit = 0
    elif arg2.isdigit():
        limit = int(arg2)

    return format_list(refresh_sync(), limit)


if __name__ == "__main__":
    print(handle(" ".join(__import__("sys").argv[1:])))
