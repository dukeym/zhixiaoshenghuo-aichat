"""班牌互聊中转：让两个班牌学生借用各自绑定的亲属账号互相发消息。

平台限制：每个班牌只能跟自己绑定的亲属账号对话，不能直接找另一个班牌。
所以服务器当中转站：
    班牌A → 亲属账号A → (本模块) → 亲属账号B → 班牌B

对学生的用法（短前缀，班牌只有 50 字额度，前缀要尽量短）：

    #内容            只有两个班牌时，直接单条转发给对方（也兼容 #dym 内容）
    #dym 内容        指定短名时单条转发给对应账号
    ##pair dym       进入连续互聊，之后直接发内容就一直转给对方
    ##off            退出连续互聊
    ##status         看当前是不是在连续互聊

`#` 单条和 `##` 命令按前缀长度优先匹配，两者不冲突；`#`/`##` 开头的消息
都不会触发 AI 回复，普通消息仍然是原来的 AI 聊天。

连续模式带 30 分钟空闲自动退出，避免孩子忘了关、把日常聊天误发给同学。
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from chat_accounts import DEFAULT_ACCOUNT_ID, DEFAULT_DB, AccountStore

import qitian_score
import xuekao_score

logger = logging.getLogger("board_relay")

# 连续互聊空闲多久自动退出（秒）
PAIR_IDLE_SECONDS = 30 * 60
# 单条转发的正文上限，超出的部分截断（班牌接口本身也有长度限制）
MAX_CONTENT_CHARS = 500
# 防刷屏：同一账号每分钟最多转发的条数
RATE_LIMIT_PER_MINUTE = 10
# 防循环：同内容在该秒数内重复出现视为回环，忽略
DEDUPE_WINDOW_SECONDS = 120

PAIR_COMMANDS = {"##pair", "##配对"}
OFF_COMMANDS = {"##off", "##end", "##stop", "##退出", "##停止"}
STATUS_COMMANDS = {"##status", "##状态"}
HELP_TEXT = (
    "互聊用法：\n"
    "#内容：直接发给对方（配好对就够，不用带名字）\n"
    "#dym 内容：指定短名单条转发（可选）\n"
    "##pair dym：进入连续互聊，普通消息也转\n"
    "##off：退出连续互聊\n"
    "##status：看当前状态\n"
    "##qitian：看最新成绩（同 ##qitian list）\n"
    "##qitian all：全部场次\n"
    "##qitian now：不刷新看缓存\n"
    "/xuekao dym：查某人的河北学考成绩（dym 换成短名）\n"
    "/xuekao new 短名：录入（先发短名，再发准考证号,姓名,身份证号）\n"
    "/xuekao list：看已录入的人"
)


@dataclass
class RelayOutcome:
    """一次消息处理的结论。handled=False 表示交给原来的 AI 流程。"""

    handled: bool
    reply: str = ""
    ok: bool = True


class RelayStore:
    """`chat_pairs`（谁和谁能互聊）、`relay_messages`（转发记录）、`relay_modes`（连续模式）。"""

    def __init__(self, db_path: Path | str = DEFAULT_DB):
        self.db_path = Path(db_path)
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_pairs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_a TEXT NOT NULL,
                    account_b TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT '',
                    UNIQUE(account_a, account_b)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS relay_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    msg_uid TEXT NOT NULL DEFAULT '',
                    from_account TEXT NOT NULL DEFAULT '',
                    to_account TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_relay_from_time "
                "ON relay_messages(from_account, created_at)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS relay_modes (
                    account_id TEXT PRIMARY KEY,
                    target_account TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL DEFAULT 0
                )
                """
            )
            conn.commit()

    # ---------- 配对 ----------

    def list_pairs(self, enabled_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM chat_pairs"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY id"
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["enabled"] = bool(item["enabled"])
            result.append(item)
        return result

    def add_pair(self, account_a: str, account_b: str) -> dict | None:
        """建立双向配对；同一对只存一行，重复添加会重新启用。"""
        a, b = sorted({str(account_a), str(account_b)})
        if not a or not b or a == b:
            raise ValueError("配对需要两个不同的账号")
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO chat_pairs (account_a, account_b, enabled, created_at, updated_at) "
                "VALUES (?, ?, 1, strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'), "
                "strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')) "
                "ON CONFLICT(account_a, account_b) DO UPDATE SET enabled = 1, "
                "updated_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime')",
                (a, b),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM chat_pairs WHERE account_a = ? AND account_b = ?",
                (a, b),
            ).fetchone()
        return dict(row) if row else None

    def set_pair_enabled(self, pair_id: int, enabled: bool) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE chat_pairs SET enabled = ?, "
                "updated_at = strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime') WHERE id = ?",
                (1 if enabled else 0, int(pair_id)),
            )
            conn.commit()
        return cursor.rowcount > 0

    def delete_pair(self, pair_id: int) -> bool:
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM chat_pairs WHERE id = ?", (int(pair_id),))
            conn.commit()
        return cursor.rowcount > 0

    # ---------- 连续模式 ----------

    def get_mode(self, account_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM relay_modes WHERE account_id = ?", (account_id,)
            ).fetchone()
        return dict(row) if row else None

    def set_mode(self, account_id: str, target_account: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO relay_modes (account_id, target_account, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET "
                "target_account = excluded.target_account, updated_at = excluded.updated_at",
                (account_id, str(target_account), time.time()),
            )
            conn.commit()

    def touch_mode(self, account_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE relay_modes SET updated_at = ? WHERE account_id = ?",
                (time.time(), account_id),
            )
            conn.commit()

    def clear_mode(self, account_id: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM relay_modes WHERE account_id = ?", (account_id,)
            )
            conn.commit()
        return cursor.rowcount > 0

    def active_mode(self, account_id: str, now: float | None = None) -> str:
        """返回该账号当前连续互聊的目标账号 id；过期自动清掉并返回空串。"""
        now = time.time() if now is None else now
        mode = self.get_mode(account_id)
        if not mode:
            return ""
        if now - float(mode.get("updated_at") or 0) > PAIR_IDLE_SECONDS:
            self.clear_mode(account_id)
            return ""
        return str(mode.get("target_account") or "")

    # ---------- 转发记录 ----------

    def save_relay(
        self,
        msg_uid: str,
        from_account: str,
        to_account: str,
        content: str,
        status: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO relay_messages (msg_uid, from_account, to_account, content, status, created_at) "
                "VALUES (?, ?, ?, ?, ?, strftime('%Y-%m-%d %H:%M:%S', 'now', 'localtime'))",
                (msg_uid or "", from_account, to_account, content, status),
            )
            conn.commit()

    def relayed(self, msg_uid: str) -> bool:
        if not msg_uid:
            return False
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM relay_messages WHERE msg_uid = ? LIMIT 1", (msg_uid,)
            ).fetchone()
        return row is not None

    def recent_same_content(
        self, from_account: str, to_account: str, content: str
    ) -> bool:
        """最近 DEDUPE_WINDOW_SECONDS 内是否转发过完全相同的内容（防回环）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM relay_messages WHERE from_account = ? AND to_account = ? "
                "AND content = ? AND created_at >= datetime('now', 'localtime', ?) LIMIT 1",
                (from_account, to_account, content, f"-{DEDUPE_WINDOW_SECONDS} seconds"),
            ).fetchone()
        return row is not None

    def has_pair(self, account_a: str, account_b: str) -> bool:
        a, b = sorted({str(account_a), str(account_b)})
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM chat_pairs WHERE account_a = ? AND account_b = ? AND enabled = 1",
                (a, b),
            ).fetchone()
        return row is not None

    def paired_accounts(self, account_id: str) -> list[str]:
        """这个账号配了谁（只看启用的配对），用来支持「两个人都 # 直接发」的双人模式。"""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT account_a, account_b FROM chat_pairs "
                "WHERE enabled = 1 AND (account_a = ? OR account_b = ?)",
                (str(account_id), str(account_id)),
            ).fetchall()
        partners: list[str] = []
        for row in rows:
            other = row["account_b"] if row["account_a"] == account_id else row["account_a"]
            if other not in partners:
                partners.append(other)
        return partners

    def list_relay_recent(self, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM relay_messages ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(row) for row in rows]


class RelayService:
    """解析 #dym / ##pair 之类的指令，并把内容用对方账号发到对方班牌。"""

    def __init__(
        self,
        store: RelayStore | None = None,
        account_store: AccountStore | None = None,
        senders: dict | None = None,
        db_path: Path | str = DEFAULT_DB,
    ):
        self.store = store or RelayStore(db_path)
        self.accounts = account_store or AccountStore(db_path)
        # account_id -> 带 send_message 的对象（复用轮询里的 ChatAPI，Cookie 才是活的）
        self.senders = senders if senders is not None else {}

    # ---------- 对外入口 ----------

    def handle(
        self,
        account_id: str,
        text: str,
        msg_uid: str = "",
        send_enabled: bool = True,
    ) -> RelayOutcome:
        """处理一条来自班牌的消息；handled=False 时交回 AI 流程。"""
        content = (text or "").strip()
        if not content:
            return RelayOutcome(False)
        # 学生在班牌上容易手滑写成 /#内容 或 /##pair，先去掉打头的斜杠再判断
        if content.startswith("/") and content[1:2] in {"#"}:
            content = content[1:].strip()
            if not content:
                return RelayOutcome(False)
        self._send_enabled = send_enabled

        source = self.accounts.get(account_id) or {}
        if not source:
            return RelayOutcome(False)

        # 转发过的消息被轮询重复读到，直接吞掉
        if msg_uid and self.store.relayed(msg_uid):
            logger.info("[relay] 重复消息已跳过 uid=%s", msg_uid)
            return RelayOutcome(True)

        lower = content.lower()

        # 0.0) /xuekao new 之后紧接着的一条「准考证号,姓名,身份证号」
        pending = xuekao_score.take_pending(account_id, content)
        if pending:
            return RelayOutcome(True, pending)

        # 0.1) 学考：/xuekao dym、/xuekao new、##xuekao 都认（必须在 ## 之前）
        if lower.startswith("/xuekao") or lower.startswith("##xuekao"):
            args = re.sub(r"^(/|##)xuekao", "", content, flags=re.I).strip()
            return self._handle_xuekao(account_id, args, source)

        # 0) 成绩查询：/qitian list 与 ##qitian list 都认（会被 ## 分支吃掉，所以放最前）
        if lower.startswith("/qitian") or lower.startswith("##qitian"):
            _, _, args = lower.replace("/qitian", "##qitian", 1).partition(" ")
            return self._handle_qitian(account_id, args.strip(), source)

        # 1) ## 命令（必须放在 # 单条之前，前缀优先）
        if lower.startswith("##"):
            return self._handle_command(account_id, content, lower)

        # 2) #dym 内容 单条转发
        if lower.startswith("#") and not lower.startswith("##"):
            return self._handle_single(account_id, content[1:], msg_uid)

        # 3) 连续互聊模式下的普通消息
        target_id = self.store.active_mode(account_id)
        if target_id:
            target = self.accounts.get(target_id)
            if target:
                self.store.touch_mode(account_id)
                return self._relay(account_id, target, content, msg_uid)
            self.store.clear_mode(account_id)

        return RelayOutcome(False)

    # ---------- 指令 ----------

    def _handle_command(self, account_id: str, content: str, lower: str) -> RelayOutcome:
        head, _, rest = lower.partition(" ")
        rest = rest.strip()

        if head in OFF_COMMANDS:
            removed = self.store.clear_mode(account_id)
            return RelayOutcome(
                True,
                "已退出连续互聊" if removed else "当前没有在连续互聊",
            )

        if head in STATUS_COMMANDS:
            target_id = self.store.active_mode(account_id)
            if target_id:
                target = self.accounts.get(target_id) or {}
                label = target.get("alias") or target.get("name") or target_id
                return RelayOutcome(True, f"正在和 {label} 连续互聊，发 ##off 退出")
            return RelayOutcome(True, "当前没有连续互聊；单条转发直接发 # 内容就行")

        if head in PAIR_COMMANDS:
            if rest:
                return self._start_pair(account_id, rest.split()[0])
            return RelayOutcome(True, HELP_TEXT)

        return RelayOutcome(True, HELP_TEXT)

    def _handle_xuekao(self, account_id: str, args: str, source: dict) -> RelayOutcome:
        """/xuekao <短名|new|list> —— 河北省学考成绩"""
        try:
            alias = (source or {}).get("alias") or ""
            return RelayOutcome(True, xuekao_score.handle(account_id, args, alias))
        except Exception as e:  # 学考查询挂了不能把互聊带崩
            logger.exception("[xuekao] 处理失败")
            return RelayOutcome(True, "学考查询失败：%s" % e, ok=False)


    def _handle_qitian(self, account_id: str, args: str, source: dict) -> RelayOutcome:
        """/qitian list —— 刷两遍再看最新成绩（仅白名单账号可看）"""
        try:
            alias = (source or {}).get("alias") or ""
            return RelayOutcome(
                True,
                qitian_score.handle(args, account_id=account_id, account_alias=alias),
            )
        except Exception as e:  # 成绩服挂了不能把互聊带崩
            logger.exception("[qitian] 处理失败")
            return RelayOutcome(True, "成绩查询失败：%s" % e, ok=False)

    def _start_pair(self, account_id: str, alias: str) -> RelayOutcome:
        target = self._resolve(account_id, alias)
        if isinstance(target, RelayOutcome):
            return target
        problem = self._check_ready(account_id, target)
        if problem:
            return RelayOutcome(True, problem, ok=False)
        self.store.set_mode(account_id, target["id"])
        label = target.get("alias") or target.get("name") or target["id"]
        return RelayOutcome(
            True, f"已开启和 {label} 的连续互聊，直接发消息就行，发 ##off 退出"
        )

    # ---------- 单条转发 ----------

    def _handle_single(self, account_id: str, body: str, msg_uid: str) -> RelayOutcome:
        body = body.strip()
        if not body:
            return RelayOutcome(True, HELP_TEXT)

        head, _, rest = body.partition(" ")
        head = head.strip()
        rest = rest.strip()

        # 先按显式短名/账号 id 匹配，兼容 #dym 内容、#dym、#自己 等用法
        matched = self.accounts.find_by_alias(head) if head else None
        if matched:
            if matched["id"] == account_id:
                return RelayOutcome(True, "不能发给自己", ok=False)
            if not rest:
                return RelayOutcome(True, "要发什么？格式：#内容（直接发）")
            return self._relay(account_id, matched, rest, msg_uid)

        # 双人模式：配对表里只配了一个人时，# 后面整段内容直接转给对方，不用带短名
        partners = self.store.paired_accounts(account_id)
        if len(partners) == 1:
            partner = self.accounts.get(partners[0])
            if partner:
                return self._relay(account_id, partner, body, msg_uid)

        # 没有配对时，退回「只有两个启用账号」的老逻辑
        others = [
            acc
            for acc in self.accounts.list_accounts(enabled_only=True)
            if acc["id"] != account_id
        ]
        if len(others) == 1:
            return self._relay(account_id, others[0], body, msg_uid)

        if not rest:
            if not partners:
                return RelayOutcome(
                    True, "还没有互聊对象，先在控制台「班牌互聊」里配一条", ok=False
                )
            return RelayOutcome(True, "要发什么？格式：#短名 内容", ok=False)
        target = self._resolve(account_id, head)
        if isinstance(target, RelayOutcome):
            return target
        return self._relay(account_id, target, rest, msg_uid)

    # ---------- 公共校验 ----------

    def _resolve(self, account_id: str, alias: str):
        """把 dym / jbx 解析成账号；找不到或指向自己时返回带提示的 RelayOutcome。"""
        target = self.accounts.find_by_alias(alias)
        if not target:
            return RelayOutcome(
                True, f"没有找到账号 {alias}，先在控制台给它设个短名", ok=False
            )
        if target["id"] == account_id:
            return RelayOutcome(True, "不能发给自己", ok=False)
        return target

    def _check_ready(self, account_id: str, target: dict) -> str:
        """配对与授权检查，返回非空字符串表示不能发。"""
        pairs = self.store.list_pairs(enabled_only=True)
        if pairs and not self.store.has_pair(account_id, target["id"]):
            return "这两个班牌还没有配对，先让管理员在控制台加上"
        if not (target.get("enabled")):
            return f"{target.get('alias') or target['id']} 的账号已停用"
        if not target.get("guardian_id") or not (target.get("authorization") or target.get("cookie")):
            return f"{target.get('alias') or target['id']} 的班牌还没登录，等授权后再聊"
        if self._too_fast(account_id):
            return "发太快了，歇一会儿再发"
        return ""

    def _too_fast(self, account_id: str) -> bool:
        with self.store._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM relay_messages WHERE from_account = ? "
                "AND created_at >= datetime('now', 'localtime', '-60 seconds')",
                (account_id,),
            ).fetchone()
        return int(row[0] or 0) >= RATE_LIMIT_PER_MINUTE

    # ---------- 真正发送 ----------

    def _relay(
        self, account_id: str, target: dict, text: str, msg_uid: str
    ) -> RelayOutcome:
        if not getattr(self, "_send_enabled", True):
            return RelayOutcome(True, "AI 发送开关已关闭，这条没有转发", ok=False)
        problem = self._check_ready(account_id, target)
        if problem:
            return RelayOutcome(True, problem, ok=False)

        text = text.strip()[:MAX_CONTENT_CHARS]
        if not text:
            return RelayOutcome(True, "内容为空，没有转发")

        if self.store.recent_same_content(account_id, target["id"], text):
            logger.info("[relay] 疑似回环，跳过：%s → %s", account_id, target["id"])
            return RelayOutcome(True)

        source = self.accounts.get(account_id) or {}
        # 抬头用英文短名（dym / jbx），三个字母最省额度；没短名才退回账号名
        name = source.get("alias") or source.get("name") or account_id
        # 班牌上第一行「【谁】时间」，第二行才是正文，学生一眼看出是谁、什么时候发的
        stamp = time.strftime("%m-%d %H:%M")
        body = f"【{name}】{stamp}\n{text}"

        sender = self.senders.get(target["id"])
        try:
            if sender is None:
                from chat_api import ChatAPI

                sender = ChatAPI(account=target)
                self.senders[target["id"]] = sender
            from message_sender import split_message

            for part in split_message(body):
                sender.send_message(part)
        except Exception as exc:  # noqa: BLE001 - 发送失败要把原因回给学生
            logger.exception("[relay] 转发失败 %s → %s: %s", account_id, target["id"], exc)
            self.store.save_relay(msg_uid, account_id, target["id"], text, f"失败: {exc}")
            return RelayOutcome(True, "没发出去，稍后再试一次", ok=False)

        self.store.save_relay(msg_uid, account_id, target["id"], text, "已转发")
        logger.info(
            "[relay] 已转发 %s → %s，%s 字",
            account_id,
            target["id"],
            len(body),
        )
        # 成功不回复，避免两个班牌互相刷屏
        return RelayOutcome(True)
