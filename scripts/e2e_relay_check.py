"""班牌互聊端到端自检（在服务器上跑，用假发送器，不会真发到班牌）。

用法（服务器上，项目根目录）：

    PYTHONPATH=. ./bin/python scripts/e2e_relay_check.py

覆盖：账号/配对现状、# 单条双向转发、抬头格式、不带 # 不转发、显式短名、
光发 # 给帮助、长文本分段（每段 ≤150 字）、同 msg_uid 去重、2 分钟回环保护、
##status / ##pair / ##off、配对关闭时不转发、default 无配对不乱发、三个账号发送凭证齐全。

副作用：临时把 dym↔jbx 配对 enabled 置 0 再恢复（try/finally），
会在 relay_messages 写测试记录，结束后按运行编号自动删除。
"""

import sqlite3
import time

import board_relay
from chat_accounts import AccountStore
from chat_api import ChatAPI

RUN = str(int(time.time() * 1000))[-7:]
rows = []


class S:
    def __init__(self):
        self.sent = []

    def send_message(self, content):
        self.sent.append(content)
        return {"code": 0}


def check(name, ok, detail=""):
    rows.append((ok, name, detail))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""))


def shape(sent):
    if len(sent) != 1:
        return f"条数={len(sent)}"
    header, sep, body = sent[0].partition("\n")
    return f"{header} ⏎ {body}" if sep else f"无换行: {sent[0]!r}"


st = board_relay.RelayStore()
acc = AccountStore()
dym, jbx = S(), S()
service = board_relay.RelayService(senders={"duyoumo_gege": dym, "jbx": jbx})

enabled = [a["id"] for a in acc.list_accounts(enabled_only=True)]
check("启用账号三个", enabled == ["default", "duyoumo_gege", "jbx"], str(enabled))
check("dym 只配对 jbx", st.paired_accounts("duyoumo_gege") == ["jbx"], str(st.paired_accounts("duyoumo_gege")))
check("jbx 只配对 dym", st.paired_accounts("jbx") == ["duyoumo_gege"], str(st.paired_accounts("jbx")))
check("default 无配对", st.paired_accounts("default") == [], str(st.paired_accounts("default")))

dym.sent.clear(); jbx.sent.clear()
o = service.handle("duyoumo_gege", "#你好", f"{RUN}-1", True)
check("dym 发 #你好 被处理", o.handled and o.ok and not o.reply)
check("jbx 收到 1 条", len(jbx.sent) == 1, shape(jbx.sent))
check("抬头是 【dym】+时间", bool(jbx.sent) and jbx.sent[0].startswith("【dym】"))

dym.sent.clear(); jbx.sent.clear()
o = service.handle("jbx", "#收到 我下课回你", f"{RUN}-2", True)
check("jbx 发 #收到 被处理", o.handled and o.ok)
check("dym 收到 1 条", len(dym.sent) == 1, shape(dym.sent))

dym.sent.clear(); jbx.sent.clear()
o = service.handle("duyoumo_gege", "今天天气怎么样", f"{RUN}-3", True)
check("不带 # 不转发", (not o.handled) and not jbx.sent)

dym.sent.clear(); jbx.sent.clear()
o = service.handle("duyoumo_gege", "#jbx 指定发给你的", f"{RUN}-4", True)
check("#jbx 内容 显式转发", o.ok and len(jbx.sent) == 1 and jbx.sent[0].endswith("指定发给你的"), shape(jbx.sent))

dym.sent.clear(); jbx.sent.clear()
o = service.handle("duyoumo_gege", "#", f"{RUN}-5", True)
check("光发 # 给帮助不转发", "互聊用法" in (o.reply or "") and not jbx.sent)

dym.sent.clear(); jbx.sent.clear()
long_text = "这是一条很长的测试消息，" * 12
o = service.handle("duyoumo_gege", "#" + long_text, f"{RUN}-6", True)
total = sum(len(p) for p in jbx.sent)
check("长文本自动分段", len(jbx.sent) >= 2 and total > 150, f"{len(jbx.sent)} 段 / {total} 字")
check("每段不超过 150 字", all(len(p) <= 150 for p in jbx.sent), str([len(p) for p in jbx.sent]))

dym.sent.clear(); jbx.sent.clear()
repeat_text = f"#重复消息{RUN}"
service.handle("duyoumo_gege", repeat_text, f"{RUN}-7", True)
first = len(jbx.sent)
service.handle("duyoumo_gege", repeat_text, f"{RUN}-7", True)
check("同一 msg_uid 不重复转发", first == 1 and len(jbx.sent) == 1, f"第一次 {first} 条，第二次后 {len(jbx.sent)} 条")

service.handle("duyoumo_gege", repeat_text, f"{RUN}-8", True)
check("2 分钟内同内容不重复发", len(jbx.sent) == 1, f"条数={len(jbx.sent)}")

o = service.handle("jbx", "##status", f"{RUN}-9", True)
check("##status 有回复", bool(o.reply), (o.reply or "").replace("\n", " / "))

dym.sent.clear(); jbx.sent.clear()
o = service.handle("duyoumo_gege", "##pair jbx", f"{RUN}-10a", True)
check("##pair 能开启", "连续" in (o.reply or ""), (o.reply or "").replace("\n", " / "))
o = service.handle("duyoumo_gege", f"普通一句话{RUN}", f"{RUN}-10b", True)
check("开启后普通消息也转发", len(jbx.sent) == 1, shape(jbx.sent))
o = service.handle("duyoumo_gege", "##off", f"{RUN}-10c", True)
check("##off 能退出", "退出" in (o.reply or ""), (o.reply or "").replace("\n", " / "))
jbx.sent.clear()
o = service.handle("duyoumo_gege", f"退出后的普通消息{RUN}", f"{RUN}-10d", True)
check("退出后普通消息不转发", (not o.handled) and not jbx.sent)

with sqlite3.connect("chat_bot.db") as conn:
    conn.execute(
        "UPDATE chat_pairs SET enabled = 0 "
        "WHERE account_a = 'duyoumo_gege' AND account_b = 'jbx'"
    )
    conn.commit()
try:
    dym.sent.clear(); jbx.sent.clear()
    o = service.handle("duyoumo_gege", f"#配对关掉后还能发吗{RUN}", f"{RUN}-11", True)
    check(
        "配对关闭后 # 不再转发",
        (not jbx.sent) and ("互聊对象" in (o.reply or "") or "格式" in (o.reply or "")),
        f"reply={(o.reply or '')!r} sent={len(jbx.sent)}",
    )
finally:
    with sqlite3.connect("chat_bot.db") as conn:
        conn.execute(
            "UPDATE chat_pairs SET enabled = 1 "
            "WHERE account_a = 'duyoumo_gege' AND account_b = 'jbx'"
        )
        conn.commit()
check("配对已恢复启用", st.paired_accounts("duyoumo_gege") == ["jbx"], str(st.paired_accounts("duyoumo_gege")))

dym.sent.clear(); jbx.sent.clear()
o = service.handle("default", f"#测试{RUN}", f"{RUN}-12", True)
check(
    "default 没配对时不乱发",
    (not dym.sent) and (not jbx.sent) and "互聊对象" in (o.reply or ""),
    f"reply={(o.reply or '')!r}",
)

for account_id in ("duyoumo_gege", "jbx", "default"):
    api = ChatAPI(account=acc.get(account_id))
    auth = api.session.headers.get("authorization") or ""
    check(
        f"{account_id} 的发送凭证齐全",
        bool(auth) and bool(api.guardian_id) and bool(api.student_id) and bool(api.unit_guid),
        f"auth={auth[:16]}… student=…{str(api.student_id)[-6:]}",
    )

print()
print("总计 %d 项，失败 %d 项" % (len(rows), sum(1 for ok, _, _ in rows if not ok)))

# 清理：模拟产生的转发记录和可能的连续模式残留
with sqlite3.connect("chat_bot.db") as conn:
    cur = conn.execute("DELETE FROM relay_messages WHERE msg_uid LIKE ?", (RUN + "-%",))
    conn.commit()
    print("已清理模拟转发记录 %d 条，剩余 %d 条" % (cur.rowcount, conn.execute("SELECT COUNT(*) FROM relay_messages").fetchone()[0]))
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    if "relay_state" in tables:
        left = conn.execute("SELECT * FROM relay_state").fetchall()
        print("连续互聊状态残留：", left if left else "无")
