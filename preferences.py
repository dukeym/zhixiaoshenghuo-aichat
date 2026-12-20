"""聊天偏好注入。

把项目根目录下 preferences.md 里人工维护的规矩读出来，拼进系统提示。
改文件后不用重启：按 mtime 缓存，下一轮对话自动重新读取。
"""

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent

PREF_PATH = Path(
    os.getenv("PREFERENCES_FILE") or (BASE_DIR / "preferences.md")
)

# 偏好文件最多注入这么多字符，防止手滑写太长把上下文吃光。
MAX_CHARS = 4000

_cache = {"mtime": None, "text": ""}


def _read(path: Path) -> str:
    """读取偏好文件并做基本清洗；任何异常都退化成空字符串。"""

    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""

    text = raw.strip()

    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS].rstrip()

    return text


def get_preferences(path: Path | None = None) -> str:
    """返回当前偏好文本；文件不存在或读不了时返回空串。"""

    target = Path(path) if path else PREF_PATH

    try:
        mtime = target.stat().st_mtime
    except OSError:
        _cache["mtime"] = None
        _cache["text"] = ""
        return ""

    if _cache["mtime"] == mtime:
        return _cache["text"]

    text = _read(target)
    _cache["mtime"] = mtime
    _cache["text"] = text

    return text


def preferences_block(path: Path | None = None) -> str:
    """拼成可以直接追加到系统提示后面的一段文字。"""

    text = get_preferences(path)

    if not text:
        return ""

    return (
        "以下是使用者维护的长期偏好，回答时始终遵守；"
        "与它们冲突的默认风格以这里为准：\n"
        + text
    )
