#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""班牌 /xuekao —— 河北省普通高中学业水平合格性考试（xk.hebeea.edu.cn）成绩查询。

官网是「免登录表单查询」，只要三个信息：学考准考证号 / 姓名 / 身份证号 + 算术验证码。
本模块把整条链路封装成班牌能直接回话的几行文本。

关键细节（都是踩坑得来的，别改）：

1. 表单三个字段是**双重 base64**：base64(随机字母 + base64(原文))，
   单层 base64 会让服务端抛「运行异常」。
2. 验证码**绑定 WSESSIONID**，取图和提交必须同一个 session。
3. 验证码是蓝色手写体算术题（8*4=?），字体强扭曲倾斜，tesseract 要
   多套二值化 + 多角度 + 多 psm 投票，认错就换一张重试（服务端只回「验证码错误」，不锁）。
4. `publishedTask` 恒返回空数组，别拿它判断有没有成绩。

对外接口：
    handle(account_id, args, account_alias) -> str    班牌命令入口
    take_pending(account_id, text) -> str | None       /xuekao new 之后那条输入的解析
"""

import base64
import io
import json
import os
import random
import re
import subprocess
import threading
import time
from pathlib import Path

import requests

BASE = "https://xk.hebeea.edu.cn"
CAPTCHA_API = "/api/captcha/getKaptchaImage"
SCORE_API = "/api/business/website/score/getExamScore"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": BASE + "/scoreIndex",
    "Origin": BASE,
}

HERE = Path(__file__).resolve().parent
PROFILE_FILE = HERE / "xuekao_profiles.json"
CACHE_FILE = HERE / "xuekao_cache.json"
COOKIE_FILE = HERE / ".xuekao_cookies.json"

CACHE_TTL = 30 * 86400         # 学考成绩公布后不变，缓存 30 天
MAX_TRIES = 3                  # 自动识别只试 3 张（tesseract 对这套字体基本无效）
PENDING_TTL = 600              # /xuekao new 之后 10 分钟内有效

_lock = threading.Lock()
_pending: dict = {}            # account_id -> (deadline, alias)

SUBJECTS = [
    ("languageArtsLevel", "语文"), ("mathematicsLevel", "数学"), ("englishLevel", "英语"),
    ("physicsLevel", "物理"), ("chemistryLevel", "化学"), ("biologyLevel", "生物"),
    ("politicsLevel", "政治"), ("historyLevel", "历史"), ("geographyLevel", "地理"),
    ("genericTechnologyLevel", "通用技术"), ("informationTechnologyLevel", "信息技术"),
    ("artLevel", "美术"), ("sportsLevel", "体育"), ("musicLevel", "音乐"),
    ("russianLevel", "俄语"), ("frenchLevel", "法语"), ("germanLevel", "德语"),
    ("japaneseLevel", "日语"), ("spanishLevel", "西班牙语"),
]


# ---------------------------------------------------------------- 存储


def save_cookies(sess) -> None:
    _write_json(COOKIE_FILE, {c.name: c.value for c in sess.cookies})


def load_cookies(sess) -> None:
    for k, v in (_read_json(COOKIE_FILE, {}) or {}).items():
        sess.cookies.set(k, v)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def load_profile(alias: str):
    return (_read_json(PROFILE_FILE, {}) or {}).get(alias)


def save_profile(alias: str, name: str, ticket: str, idcard: str) -> None:
    with _lock:
        data = _read_json(PROFILE_FILE, {}) or {}
        data[alias] = {"name": name, "ticket": ticket, "idcard": idcard,
                       "updatedAt": int(time.time())}
        _write_json(PROFILE_FILE, data)


def list_profiles():
    return _read_json(PROFILE_FILE, {}) or {}


def cache_get(alias: str, ttl: int = CACHE_TTL):
    row = (_read_json(CACHE_FILE, {}) or {}).get(alias)
    if row and time.time() - row.get("ts", 0) < ttl:
        return row
    return None


def cache_put(alias: str, payload: dict) -> None:
    with _lock:
        data = _read_json(CACHE_FILE, {}) or {}
        data[alias] = {"ts": int(time.time()), "data": payload}
        _write_json(CACHE_FILE, data)


# ---------------------------------------------------------------- 编码


def enc(text: str) -> str:
    """官网 setBase64：base64( 随机小写字母 + base64(原文) )。"""
    inner = base64.b64encode(str(text).encode("utf-8")).decode()
    outer = random.choice("abcdefghijklmnopqrstuvwxyz") + inner
    return base64.b64encode(outer.encode("utf-8")).decode()


def new_key() -> str:
    return "%d%d" % (int(time.time() * 1000), random.randint(10000, 99999))


# ---------------------------------------------------------------- 验证码


def fetch_captcha(sess: requests.Session, key: str, retries: int = 2) -> bytes:
    url = "%s%s?validateKey=%s" % (BASE, CAPTCHA_API, key)
    last = None
    for _ in range(retries):
        try:
            r = sess.get(url, headers={**HEADERS,
                                       "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"},
                         timeout=20)
            r.raise_for_status()
            return r.content
        except Exception as e:
            last = e
            time.sleep(0.8)
    raise last


def _masks(png: bytes):
    """几种二值化，取蓝色笔画；返回 [PIL.Image(单通道)]。"""
    from PIL import Image
    import numpy as np

    rgb = Image.open(io.BytesIO(png)).convert("RGB")
    a = np.asarray(rgb).astype(int)
    r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]
    out = []
    cand = [
        (b > 150) & (r < 130),                          # 深蓝主体
        (b - np.maximum(r, g) > 30) & (b > 110),        # 宽松蓝
        (np.asarray(rgb.convert("L")) < 165),           # 灰度兜底
    ]
    for m in cand:
        if m.sum() < 30:
            continue
        img = np.where(m, 0, 255).astype(np.uint8)
        ys, xs = np.where(img == 0)
        if len(xs) == 0:
            continue
        pad = 3
        crop = img[max(0, ys.min() - pad):ys.max() + pad + 1,
                   max(0, xs.min() - pad):xs.max() + pad + 1]
        out.append(Image.fromarray(crop))
    return out


def _ocr(img, psm: str) -> str:
    from PIL import Image
    im = img.resize((img.width * 5, img.height * 5), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    try:
        p = subprocess.run(
            ["tesseract", "stdin", "stdout", "--psm", psm,
             "-c", "tessedit_char_whitelist=0123456789+-*/=?"],
            input=buf.getvalue(), stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=15)
        return p.stdout.decode("utf-8", "ignore")
    except Exception:
        return ""


def parse_answer(text: str):
    t = (text or "").replace(" ", "").replace("\n", "")
    t = t.replace("x", "*").replace("X", "*").replace("×", "*").replace("÷", "/")
    t = re.sub(r"[^0-9+\-*/=]", "", t)
    m = re.search(r"(\d{1,2})([+\-*/])(\d{1,2})", t)
    if not m:
        return None
    a, op, b = int(m.group(1)), m.group(2), int(m.group(3))
    if op == "+":
        v = a + b
    elif op == "-":
        v = a - b
    elif op == "*":
        v = a * b
    else:
        if b == 0:
            return None
        v = a / b
        if v != int(v):
            return None
        v = int(v)
    return str(v)


def solve_captcha(png: bytes):
    """多套二值化 + 多 psm + 多角度投票；返回 (答案, 明细)。"""
    from PIL import Image

    votes: dict = {}
    detail = []
    imgs = _masks(png)
    for idx, img in enumerate(imgs):
        for psm in ("7", "8"):
            txt = _ocr(img, psm)
            ans = parse_answer(txt)
            detail.append((idx, psm, txt.strip()[:12], ans))
            if ans:
                votes[ans] = votes.get(ans, 0) + 1
        if not votes:                         # 还没投出结果就试试倾斜
            for ang in (-12, -6, 6, 12):
                rot = img.rotate(ang, expand=True, fillcolor=255)
                txt = _ocr(rot, "7")
                ans = parse_answer(txt)
                detail.append((idx, "rot%d" % ang, txt.strip()[:12], ans))
                if ans:
                    votes[ans] = votes.get(ans, 0) + 1
    if not votes:
        return None, detail
    best = max(votes.items(), key=lambda kv: kv[1])[0]
    return best, detail


# ---------------------------------------------------------------- 查询


def query(name: str, ticket: str, idcard: str, tries: int = MAX_TRIES):
    """返回 dict：{ok, msg, rows, tries, captcha}（rows 是 [{taskName, subjects:{科目:等级}}]）。"""
    sess = requests.Session()
    sess.headers.update({"User-Agent": UA})
    attempts = []
    for i in range(1, tries + 1):
        key = new_key()
        try:
            png = fetch_captcha(sess, key)
        except Exception as e:
            attempts.append("取图失败:%s" % e)
            continue
        ans, detail = solve_captcha(png)
        if not ans:
            attempts.append("识别失败")
            continue
        data = {"name": enc(name), "registerNum": enc(ticket), "idCard": enc(idcard),
                "validateCode": ans, "validateKey": key}
        try:
            r = sess.post(BASE + SCORE_API,
                          headers={**HEADERS,
                                   "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                                   "X-Requested-With": "XMLHttpRequest"},
                          data=data, timeout=25)
            js = r.json()
        except Exception as e:
            attempts.append("提交异常:%s" % e)
            continue
        msg = str(js.get("msg") or "")
        if js.get("code") == 0:
            rows = []
            for s in (js.get("data", {}).get("scores") or []):
                subjects = {}
                for key_, label in SUBJECTS:
                    v = s.get(key_)
                    if v:
                        subjects[label] = v
                rows.append({"taskName": s.get("taskName") or "", "subjects": subjects})
            return {"ok": True, "rows": rows, "tries": i, "captcha": ans}
        if "验证码" in msg:
            attempts.append("验证码错(答%s)" % ans)
            continue
        return {"ok": False, "msg": msg, "tries": i, "detail": attempts}
    return {"ok": False, "msg": "验证码始终不对", "tries": tries, "detail": attempts}


# ---------------------------------------------------------------- 格式化


def format_rows(name: str, payload: dict) -> str:
    rows = payload.get("rows") or []
    if not rows:
        return "学考 %s：接口没返回成绩" % name
    lines = []
    for row in rows:
        subjects = row.get("subjects") or {}
        if not subjects:
            continue
        parts = "  ".join("%s %s" % (k, v) for k, v in subjects.items())
        lines.append("%s\n%s" % (row.get("taskName") or "学考", parts))
    if not lines:
        return "学考 %s：没有已公布科目" % name
    return "学考 %s · %s\n%s" % (name, time.strftime("%m-%d %H:%M"), "\n".join(lines))


# ---------------------------------------------------------------- 班牌入口

HELP = ("用法：\n"
        "/xuekao <短名>   查这个人的学考成绩（如 /xuekao dym）\n"
        "/xuekao new      录入：准考证号,姓名,身份证号\n"
        "/xuekao list     看已录入的人\n"
        "/xuekao refresh <短名>  强制重查（学考成绩不变，默认用缓存）")


def handle(account_id: str, args: str, account_alias: str = "") -> str:
    args = (args or "").strip()
    parts = args.split()
    if not args:
        return HELP

    head = parts[0].lower()

    if head == "help":
        return HELP

    if head == "list":
        data = list_profiles()
        if not data:
            return "还没录入。用 /xuekao new 加一个"
        return "已录入：%s" % "、".join(sorted(data))

    if head == "new":
        target = account_alias or account_id
        _pending[account_id] = (time.time() + PENDING_TTL, target)
        return ("请发送：准考证号,姓名,身份证号\n"
                "用英文逗号隔开，例如 26xxxxxxxxxx,张三,1304xxxxxxxxxxxxxx")

    if head == "refresh":
        alias = parts[1].lower() if len(parts) > 1 else (account_alias or "")
        if not alias:
            return "要查谁？用法 /xuekao refresh dym"
        return _query_alias(alias, use_cache=False)

    # 其余一律当短名查询
    return _query_alias(head, use_cache=True)


def _query_alias(alias: str, use_cache: bool = True) -> str:
    profile = load_profile(alias)
    if not profile:
        return "没有 %s 的学考信息。先 /xuekao new 录入" % alias

    if use_cache:
        row = cache_get(alias)
        if row:
            when = time.strftime("%m-%d %H:%M", time.localtime(row.get("ts", 0)))
            return format_rows(profile["name"], row["data"]) + "\n（缓存于 %s）" % when

    res = query(profile["name"], profile["ticket"], profile["idcard"])
    if not res.get("ok"):
        hint = res.get("msg") or "查询失败"
        if "验证码" in str(hint):
            return ("学考 %s：验证码是强扭曲算术题，这台机器上的 OCR 认不准（试了 %s 张）。\n"
                    "去 score.dukeym.sryze.cc 的「河北学考」页手动刷一次，这里就有缓存了"
                    % (profile["name"], res.get("tries")))
        return "查询失败：%s" % hint
    cache_put(alias, {"rows": res["rows"]})
    return format_rows(profile["name"], res)


def parse_profile_input(text: str):
    """解析「准考证号,姓名,身份证号」。返回 (ticket, name, idcard) 或 None。"""
    raw = (text or "").strip().replace("，", ",")
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if len(parts) != 3:
        return None
    ticket, name, idcard = parts
    if not re.fullmatch(r"\d{8,20}", ticket):
        return None
    if not re.fullmatch(r"[\u4e00-\u9fa5·]{2,20}", name):
        return None
    if not re.fullmatch(r"\d{17}[\dXx]", idcard):
        return None
    return ticket, name, idcard.upper()


def take_pending(account_id: str, text: str):
    """/xuekao new 之后的一条消息。命中返回回话文本，否则 None。"""
    row = _pending.get(account_id)
    if not row:
        return None
    deadline, alias = row
    if time.time() > deadline:
        _pending.pop(account_id, None)
        return None
    data = parse_profile_input(text)
    if not data:
        return None                      # 不像三个信息，交回正常流程
    _pending.pop(account_id, None)
    ticket, name, idcard = data
    save_profile(alias, name, ticket, idcard)
    head = "已录入 %s：%s / %s\n" % (alias, name, ticket[:4] + "******")
    return head + _query_alias(alias, use_cache=False)


def _cli():
    import sys
    args = sys.argv[1:]
    if not args:
        print(HELP)
        return
    cmd = args[0]

    if cmd == "seed":
        # 取一张验证码存盘，打印 key 和路径，供人/视觉识别后 submit
        alias = args[1] if len(args) > 1 else ""
        sess = requests.Session()
        sess.headers.update({"User-Agent": UA})
        key = new_key()
        png = fetch_captcha(sess, key)
        save_cookies(sess)
        out = HERE / "captcha_seed.png"
        out.write_bytes(png)
        os.chmod(out, 0o600)
        print("key=%s" % key)
        print("file=%s" % out)
        print("然后：python3 xuekao_score.py submit %s %s <答案>" % (alias, key))
        return

    if cmd == "submit":
        # submit <alias> <key> <code>
        alias, key, code = args[1], args[2], args[3]
        profile = load_profile(alias)
        if not profile:
            print("没有 %s 的档案" % alias)
            return
        sess = requests.Session()
        sess.headers.update({"User-Agent": UA})
        load_cookies(sess)
        data = {"name": enc(profile["name"]), "registerNum": enc(profile["ticket"]),
                "idCard": enc(profile["idcard"]), "validateCode": code, "validateKey": key}
        r = sess.post(BASE + SCORE_API,
                      headers={**HEADERS,
                               "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
                               "X-Requested-With": "XMLHttpRequest"},
                      data=data, timeout=25)
        js = r.json()
        print(json.dumps(js.get("msg"), ensure_ascii=False), js.get("code"))
        if js.get("code") == 0:
            rows = []
            for s in (js.get("data", {}).get("scores") or []):
                subjects = {label: s.get(k) for k, label in SUBJECTS if s.get(k)}
                rows.append({"taskName": s.get("taskName") or "", "subjects": subjects})
            cache_put(alias, {"rows": rows})
            print(format_rows(profile["name"], {"rows": rows}))
            print("已写入缓存")
        return

    if cmd == "add":
        # add <alias> <ticket> <name> <idcard>
        alias, ticket, name, idcard = args[1], args[2], args[3], args[4]
        save_profile(alias, name, ticket, idcard)
        print("已录入", alias, name)
        return

    if cmd == "show":
        row = cache_get(args[1] if len(args) > 1 else "", ttl=10 ** 9)
        print(json.dumps(row, ensure_ascii=False, indent=2) if row else "无缓存")
        return

    print(handle("cli", " ".join(args)))


if __name__ == "__main__":
    _cli()
