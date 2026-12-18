"""多段消息拼接：班牌输入框有字数限制时，用行尾反斜杠续行。

约定：一条消息以 ``\\``（半角或全角）结尾，表示"这段还没说完"，
下一段会拼在这段后面；最后一段不带反斜杠，收尾时整段交给后续处理。

    /  第 1 条：请帮我总结下面这段通知，重点是时间和地点\\
    /  第 2 条：本周五下午三点在报告厅召开家长会，请各位家长\\
    /  第 3 条：准时参加，会前十分钟签到。

第 3 条到达时，三段拼成一条完整文本再交给 AI 处理。

规则：
- 只有普通文本参与拼接，以 ``/`` 开头的命令优先执行并清空未完成的分段。
- 累积超过 ``MESSAGE_SEGMENT_TIMEOUT`` 秒没有下文，视为放弃。
- 拼接总长超过 ``MESSAGE_SEGMENT_MAX_CHARS`` 字，整段作废并提示。
"""

import time
from dataclasses import dataclass

import config

CONTINUATION_MARKS = ("\\", "＼")

NOTICE_TIMEOUT = "上一段拼接超时已取消，这条按新消息处理。"
NOTICE_COMMAND = "上一段还没拼完，已丢弃，命令继续执行。"


@dataclass
class Assembled:
    """一次拼接的结果。

    text 为 None 表示还在等后续分段，本轮不回复；
    notice 是要直接回给班牌的提示语，和 text 可以同时有。
    """

    text: str | None = None
    notice: str | None = None


class MessageAssembler:
    """把带续行符的连续消息拼成一条，供上层一次性处理。"""

    def __init__(self, timeout=None, max_chars=None):
        self.timeout = config.MESSAGE_SEGMENT_TIMEOUT if timeout is None else timeout
        self.max_chars = (
            config.MESSAGE_SEGMENT_MAX_CHARS if max_chars is None else max_chars
        )
        self._parts: list[str] = []
        self._started_at = 0.0

    def pending_chars(self) -> int:
        return len("".join(self._parts))

    def _expired(self) -> bool:
        if not self._parts or self.timeout <= 0:
            return False
        return time.monotonic() - self._started_at > self.timeout

    def _drop(self) -> None:
        self._parts = []
        self._started_at = 0.0

    def feed(self, text: str) -> Assembled:
        text = (text or "").strip()
        if not text:
            return Assembled()

        continued = text.endswith(CONTINUATION_MARKS)
        body = text[:-1].rstrip() if continued else text

        if text.startswith("/"):
            had_pending = bool(self._parts)
            self._drop()
            return Assembled(text=text, notice=NOTICE_COMMAND if had_pending else None)

        timed_out = self._expired()
        if timed_out:
            self._drop()

        if continued:
            if not self._parts:
                self._started_at = time.monotonic()
            self._parts.append(body)
            if self.pending_chars() > self.max_chars:
                self._drop()
                return Assembled(
                    notice=f"拼接内容超过 {self.max_chars} 字上限，这次分段已取消。"
                )
            return Assembled(notice=NOTICE_TIMEOUT if timed_out else None)

        if not self._parts:
            return Assembled(text=body, notice=NOTICE_TIMEOUT if timed_out else None)

        self._parts.append(body)
        joined = "\n".join(part for part in self._parts if part)
        self._drop()
        if len(joined) > self.max_chars:
            return Assembled(
                notice=f"拼接内容超过 {self.max_chars} 字上限，这次分段已取消。"
            )
        return Assembled(text=joined, notice=NOTICE_TIMEOUT if timed_out else None)
