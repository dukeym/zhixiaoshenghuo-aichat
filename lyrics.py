"""歌词查询服务。

大模型（DeepSeek/Kimi/MiMo）遇到"给我某某歌的歌词"基本都会以版权为由拒绝，
所以歌词不再让模型生成，改成直接查公开歌词库：

1. QQ 音乐（简体、正版曲库、搜索排序准）—— 首选
2. 网易云音乐（简体、带艺人信息）—— 次选
3. LRCLIB（lrclib.net 纯文本歌词库，曲库偏海外）—— 兜底

三家都失败才返回 None，让上层退回大模型回答。
"""

import html
import re

import requests

import config


QQ_SEARCH = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
QQ_LYRIC = "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg"
NETEASE_SEARCH = "https://music.163.com/api/cloudsearch/pc"
NETEASE_LYRIC = "https://music.163.com/api/song/lyric"
LRCLIB_SEARCH = "https://lrclib.net/api/search"

QQ_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Referer": "https://y.qq.com/",
}

NETEASE_HEADERS = {
    "User-Agent": QQ_HEADERS["User-Agent"],
    "Referer": "https://music.163.com/",
}

LRCLIB_HEADERS = {
    "User-Agent": "zxsh-bot/1.0 (https://github.com/dukeym/zhixiaoshenghuo-aichat)"
}

LYRIC_WORDS = ("歌词", "歌詞", "lrc")
EXPLAIN_TARGETS = ("意思", "含义", "赏析", "翻译", "讲解", "解读", "表达", "想表达")

# 中文歌名里常带的口语外壳，提取歌名时整段剥掉（长词在前，避免被短词截断）。
FILLERS = (
    "发给我", "帮我找", "帮忙找", "给我找", "帮我", "帮忙", "麻烦",
    "给我", "发我", "发一下", "来一首", "来首", "听一下", "唱一下",
    "找一下", "查一下", "搜一下", "看一下", "我想要", "我要", "我想",
    "想听", "看看", "一下", "全部", "完整版", "全首", "全文",
    "是什么意思", "什么意思", "的意思", "想表达什么", "表达什么",
    "含义", "赏析", "翻译一下", "翻译", "讲解", "解读",
    "吧", "呢", "啊", "吗", "呀", "哦", "谢谢", "的", "是",
)

# 单个动词只在整句够长时才剥，避免把《发如雪》《我的天空》这类歌名拆坏。
SINGLE_VERBS = ("发", "唱", "找", "查", "搜", "来", "请", "求")

PUNCT = " \t\r\n，。！？、；：,.!?;:\"'“”‘’《》<>()（）[]【】~～"

# 歌词正文里的制作人员行："词：周杰伦""录音工程 : 杨瑞代"，输出时去掉。
# 用"冒号前是短标签、冒号后有内容"来判定，比死列关键词更省事。
CREDIT_MIN_FREE = 14
# 对唱/合唱的行首标记要保留。
KEEP_LABELS = {"男", "女", "合", "合唱", "男声", "女声"}   # 兼容旧引用

# 版权提示行，如"（未经著作权人许可，不得翻唱、翻录或使用）"
NOTICE_RE = re.compile(r"^[（(][^）)]*(许可|授權|授权|翻唱|翻录|翻錄|不得)[^）)]*[）)]$")

# 标题里出现这些词，多半是伴奏/翻唱/剪辑版，排序时降权。
NOISE_RE = re.compile(
    r"原唱|翻唱|cover|伴奏|remix|dj|纯音乐|純音樂|demo|片段|剪辑|剪輯|"
    r"live|钢琴版|吉他版|童声版|女声版|男声版|弦乐版|交响",
    re.I,
)

TAG_RE = re.compile(r"\[[^\]]*\]")
BRACKET_RE = re.compile(r"[（(].*?[)）]")


class LyricsService:
    """按歌名/歌手查完整歌词。"""

    def __init__(self, timeout=None):
        self.timeout = timeout or getattr(config, "LYRICS_TIMEOUT", 8.0)

    # ---------- 意图识别 ----------

    @staticmethod
    def is_lyrics_request(text):
        text = text or ""
        if text.strip().lower().startswith("/lyrics"):
            return True
        return any(word in text.lower() for word in LYRIC_WORDS)

    @staticmethod
    def wants_explanation(text):
        """用户不是要歌词本身，而是想让人解释歌词（这类仍然交给大模型）。"""
        text = text or ""
        return any(word in text for word in EXPLAIN_TARGETS)

    @classmethod
    def extract_query(cls, text):
        """从"给我发一下《晴天》的歌词"里抠出"晴天"。"""
        query = (text or "").strip()
        if query.lower().startswith("/lyrics"):
            query = query[len("/lyrics"):]

        for word in LYRIC_WORDS:
            query = re.sub(re.escape(word), " ", query, flags=re.I)

        query = query.strip(PUNCT)
        changed = True
        while changed and query:
            changed = False
            for filler in FILLERS:
                if query.startswith(filler):
                    query = query[len(filler):].strip(PUNCT)
                    changed = True
                if query.endswith(filler):
                    query = query[:-len(filler)].strip(PUNCT)
                    changed = True
            for verb in SINGLE_VERBS:
                if query.startswith(verb) and len(query) > len(verb) + 2:
                    query = query[len(verb):].strip(PUNCT)
                    changed = True
        return query.strip(PUNCT)

    # ---------- 对外入口 ----------

    def fetch(self, text):
        """返回可直接发出去的歌词文本；查不到返回 None。"""
        query = self.extract_query(text)
        if not query:
            return "用法：/lyrics 歌名 歌手，例如 /lyrics 晴天 周杰伦"

        for provider in (self._from_qq, self._from_netease, self._from_lrclib):
            try:
                result = provider(query)
            except Exception as exc:
                print(f"歌词源 {provider.__name__} 失败：{exc}")
                continue
            if result:
                return result
        return None

    # ---------- 匹配打分 ----------

    @staticmethod
    def score_candidate(title, artists, query):
        """歌名+歌手与 query 的匹配分；越像原唱分越高。"""
        target = re.sub(r"\s+", "", query)
        tokens = [re.sub(r"\s+", "", token) for token in query.split() if token.strip()]
        plain_title = re.sub(r"\s+", "", BRACKET_RE.sub("", title or ""))

        score = 0
        title_hit = False
        if plain_title:
            if plain_title == target:
                score += 50
                title_hit = True
            elif plain_title in tokens:
                score += 45
                title_hit = True
            elif plain_title in target:
                score += 40
                title_hit = True
            elif target in plain_title:
                score += 20
                title_hit = True
        for artist in artists or []:
            artist = re.sub(r"\s+", "", artist or "")
            if artist and (artist in target or artist in tokens):
                score += 60
                break
        if NOISE_RE.search((title or "") + "".join(artists or [])):
            score -= 40
        # 带括号的版本（Live/旧版/影视主题曲说明）略降权，优先干净的原版名
        if BRACKET_RE.sub("", title or "") != (title or ""):
            score -= 6
        return score if title_hit else -1

    @classmethod
    def pick(cls, candidates, query):
        """candidates: [(title, [artists], payload)]，返回分最高的 payload。

        同分时保留搜索排名靠前的（QQ/网易云的排序本身带热度信息）。
        """
        best, best_score = None, -1
        for index, (title, artists, payload) in enumerate(candidates):
            score = cls.score_candidate(title, artists, query)
            if score < 0:
                continue
            score += max(0, 3 - index)
            if score > best_score:
                best, best_score = payload, score
        return best

    # ---------- QQ 音乐 ----------

    def _from_qq(self, query):
        resp = requests.get(
            QQ_SEARCH,
            params={"w": query, "format": "json", "n": 10, "cr": 1, "new_json": 1},
            headers=QQ_HEADERS,
            timeout=self.timeout,
        )
        data = resp.json()
        songs = ((data.get("data") or {}).get("song") or {}).get("list") or []
        if not songs:
            return None

        candidates = []
        for item in songs:
            title = item.get("title") or item.get("songname") or ""
            artists = [
                singer.get("name") or ""
                for singer in (item.get("singer") or item.get("singers") or [])
            ]
            mid = item.get("mid") or (item.get("file") or {}).get("media_mid")
            candidates.append((title, artists, (mid, title, artists)))

        picked = self.pick(candidates, query)
        if not picked:
            return None
        mid, title, artists = picked
        if not mid:
            return None

        lyric_resp = requests.get(
            QQ_LYRIC,
            params={"songmid": mid, "format": "json", "nobase64": 1},
            headers=QQ_HEADERS,
            timeout=self.timeout,
        )
        raw = html.unescape((lyric_resp.json() or {}).get("lyric") or "")
        body = self.clean_lyric(raw, title)
        if not body:
            return None
        return self.format(title, ",".join(artists), body)

    # ---------- 网易云 ----------

    def _from_netease(self, query):
        resp = requests.post(
            NETEASE_SEARCH,
            data={"s": query, "type": 1, "limit": 20},
            headers=NETEASE_HEADERS,
            timeout=self.timeout,
        )
        data = resp.json()
        songs = ((data.get("result") or {}).get("songs")) or []
        if not songs:
            return None

        candidates = []
        for item in songs:
            title = item.get("name") or ""
            artists = [
                singer.get("name") or ""
                for singer in (item.get("ar") or item.get("artists") or [])
            ]
            candidates.append((title, artists, (item.get("id"), title, artists)))

        picked = self.pick(candidates, query)
        if not picked:
            return None
        song_id, title, artists = picked
        if not song_id:
            return None

        lyric_resp = requests.get(
            NETEASE_LYRIC,
            params={"os": "pc", "id": song_id, "lv": -1, "kv": -1, "tv": -1},
            headers=NETEASE_HEADERS,
            timeout=self.timeout,
        )
        data = lyric_resp.json()
        if data.get("nolyric") or data.get("uncollected"):
            return f"《{title}》是纯音乐，没有歌词。"
        raw = (data.get("lrc") or {}).get("lyric") or ""
        body = self.clean_lyric(raw, title)
        if not body:
            return None
        return self.format(title, ",".join(artists), body)

    # ---------- LRCLIB ----------

    def _from_lrclib(self, query):
        resp = requests.get(
            LRCLIB_SEARCH,
            params={"q": query},
            headers=LRCLIB_HEADERS,
            timeout=self.timeout,
        )
        items = resp.json()
        if not isinstance(items, list):
            return None

        candidates = []
        for item in items:
            plain = (item.get("plainLyrics") or "").strip()
            if not plain or item.get("instrumental"):
                continue
            title = item.get("trackName") or item.get("name") or ""
            artists = [item.get("artistName") or ""]
            candidates.append((title, artists, (title, artists, plain)))

        picked = self.pick(candidates, query)
        if not picked:
            return None
        title, artists, plain = picked
        return self.format(title or query, ",".join(a for a in artists if a), plain)

    # ---------- 文本处理 ----------

    @staticmethod
    def clean_lyric(raw, title=""):
        """LRC -> 纯歌词：去标签、去制作人员行、去歌名标题行、去版权提示、去空行。"""
        plain_title = BRACKET_RE.sub("", title or "").strip()
        lines = []
        for raw_line in raw.splitlines():
            line = TAG_RE.sub("", raw_line).strip()
            if not line:
                continue
            # "作词 : 唐恬""Vocal edite：汝文博" 这类制作人员行
            if ":" in line or "：" in line:
                label, rest = re.split(r"[:：]", line, maxsplit=1)
                label = label.strip()
                if (
                    label
                    and label not in KEEP_LABELS
                    and len(label) <= CREDIT_MIN_FREE
                    and rest.strip()
                    and not re.search(r"[，。！？、；]", label)
                ):
                    continue
            # "晴天 - 周杰伦 (Jay Chou)" 这种标题行（我们自己已经有抬头了）
            if (
                (" - " in line or "－" in line)
                and len(line) < 60
                and not re.search(r"[，。！？]", line)
                and (not plain_title or plain_title in line or title in line or len(line) < 30)
            ):
                continue
            if NOTICE_RE.match(line):
                continue
            lines.append(line)
        return "\n".join(lines)

    @classmethod
    def format(cls, title, artist, body, max_length=None):
        max_length = max_length or getattr(config, "LYRICS_MAX_CHARS", 1500)
        title = (title or "").strip()
        # 抬头用干净的版本名："孤勇者 (《双城之战》主题曲)" -> "孤勇者"
        plain_title = BRACKET_RE.sub("", title).strip()
        if plain_title:
            title = plain_title
        header = f"《{title}》"
        artist = (artist or "").strip()
        if artist:
            header += f" - {artist}"
        body = (body or "").strip()
        if len(body) > max_length:
            body = body[:max_length].rstrip() + "\n……（歌词过长，已截断）"
        return f"{header}\n\n{body}"


if __name__ == "__main__":
    import sys

    print(LyricsService().fetch(" ".join(sys.argv[1:]) or "晴天 周杰伦"))
