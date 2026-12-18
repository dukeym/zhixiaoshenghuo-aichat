"""运行期开关。

班牌命令、Web 控制台和 bot.py 主循环共用同一份开关状态。值保存在
SQLite 的 bot_settings 表，从未写入过时回落到 .env 的默认值，所以改完
立即生效，不需要重启服务。
"""

import config
from database import Database


# 开关名 -> (显示名称, 说明, 未设置时的默认值)
SWITCH_META = {
    "ai_send": (
        "AI 回复发送",
        "关闭后仍会生成回复并写入日志，但不会真正发到班牌",
        lambda: config.AI_SEND_ENABLED,
    ),
    "search": (
        "联网搜索",
        "关闭后普通聊天不再附带 Kimi 搜索结果，/search 命令仍然可用",
        lambda: config.SEARCH_ENABLED,
    ),
    "daily_weather": (
        "每日天气推送",
        "每天 21 点后自动发送一次今明两天天气",
        lambda: True,
    ),
    "scheduled_tasks": (
        "定时任务推送",
        "到期任务（背单词、提醒等）是否自动发到班牌",
        lambda: True,
    ),
}


_database = None


def setup(database):
    """让开关跟随指定数据库，终端模式使用自己的数据库。"""
    global _database
    _database = database


def _db():
    global _database
    if _database is None:
        _database = Database()
    return _database


def is_on(name: str) -> bool:
    """读取开关当前状态。"""
    if name not in SWITCH_META:
        raise KeyError(f"未知开关: {name}")

    raw = _db().get_setting(f"switch_{name}", "")
    if raw == "":
        return bool(SWITCH_META[name][2]())
    return raw == "1"


def set_on(name: str, enabled: bool) -> bool:
    """写入开关状态，返回写入后的值。"""
    if name not in SWITCH_META:
        raise KeyError(f"未知开关: {name}")

    _db().save_setting(f"switch_{name}", "1" if enabled else "0")
    return is_on(name)


def snapshot() -> dict:
    return {name: is_on(name) for name in SWITCH_META}


def describe() -> list[dict]:
    """给 Web 控制台用的开关列表。"""
    return [
        {
            "key": name,
            "label": meta[0],
            "desc": meta[1],
            "on": is_on(name),
        }
        for name, meta in SWITCH_META.items()
    ]
