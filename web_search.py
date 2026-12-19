import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import config
import runtime_switches


SEARCH_WORDS = (
    "帮我搜", "搜索", "查一下", "查查", "最新", "今天", "现在",
    "新闻", "天气", "价格", "票价", "汇率", "比赛", "赛程",
    "比分", "战况", "赛况", "nba", "篮球",
    "政策", "公告", "最近", "实时", "缅甸",
    "热搜", "热榜", "头条热榜",
)

HOT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
    )
}

LOCAL_WORDS = (
    "天气", "学校", "班级", "邯郸", "河北", "附近", "周边", "交通",
    "活动", "餐馆", "公交", "医院", "开学",
)

FRESH_WORDS = (
    "最新", "最近", "现在", "当前", "今天", "今日", "当天",
    "昨天", "昨日", "本周", "这周", "本月", "这个月",
    "刚刚", "实时", "新闻", "公告", "政策", "价格",
    "票价", "汇率", "赛程", "比分", "战况", "赛况",
)

MONTH_FRESH_WORDS = (
    "今天", "今日", "当天", "昨天", "昨日",
    "本周", "这周", "最近", "最新", "刚刚", "实时", "新闻",
)

DATE_FIELD_KEYS = (
    "date", "published_at", "publish_time", "publishedTime",
    "date_published", "datePublished", "pub_date", "page_time",
    "update_time", "updated_at",
)

EXPLICIT_YEAR_RE = re.compile(r"(?<!\d)(20\d{2})(?!\d)")
ISO_DATE_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})")


class WebSearch:
    """只在问题明显需要实时信息时调用搜索服务。"""

    def should_search(self, query: str) -> bool:
        normalized = query.strip()
        return any(word in normalized for word in SEARCH_WORDS)

    def maybe_search(self, query: str) -> str:
        if not runtime_switches.is_on("search") or not self.should_search(query):
            return ""

        # 天气类先走本地 Open-Meteo（°C、中文、直接给数值），
        # 别让搜索源返回华氏度或英文天气站。
        if self._looks_like_weather(query):
            local_weather = self._local_weather(query)
            if local_weather:
                return local_weather

        if self._looks_like_sports(query):
            sports_result = self._sports_scores(query)
            if sports_result:
                return sports_result

        if self._looks_like_hot_search(query):
            hot_result = self.hot_search(query)
            if hot_result:
                return hot_result

        result = self._dispatch_search(query, config.SEARCH_PROVIDER)
        fallback = config.SEARCH_FALLBACK_PROVIDER
        if not result and fallback and fallback != config.SEARCH_PROVIDER:
            # 主搜索源没结果（挂了、没 key、查空）时换兜底源再试一次
            result = self._dispatch_search(query, fallback)
        return result

    def _looks_like_weather(self, query: str) -> bool:
        return any(
            word in query
            for word in ("天气", "气温", "下雨", "下雪", "多少度", "冷不冷", "热不热")
        )

    def _local_weather(self, query: str) -> str:
        """按问法挑天气接口；拿不到就返回空串，交给搜索兜底。"""
        try:
            from weather import WeatherService

            service = WeatherService()
            if "小时" in query:
                return service.hourly_forecast()
            match = re.search(r"(\d{1,2})[.月](\d{1,2})", query)
            if match:
                return service.forecast_date(f"{match.group(1)}.{match.group(2)}")
            if "7天" in query or "七天" in query or "一周" in query:
                return service.forecast_days(7)
            return service.forecast()
        except Exception as exc:
            print(f"本地天气查询失败，改用搜索: {exc}")
            return ""

    def _dispatch_search(self, query: str, provider: str) -> str:
        if provider in {"kimi_basic", "kimi_pro"}:
            return self._kimi_search(query, provider)
        if provider == "exa":
            return self._exa_search(query)
        print(f"暂不支持搜索服务: {provider}")
        return ""

    def _exa_search(self, query: str) -> str:
        """Exa 语义搜索：自有索引，一次请求直接带回正文片段。

        文档：https://exa.ai/docs/reference/search
        """
        if not config.EXA_API_KEY:
            print("未配置 EXA_API_KEY，跳过 Exa 搜索")
            return ""
        try:
            response = requests.post(
                "https://api.exa.ai/search",
                headers={
                    "x-api-key": config.EXA_API_KEY,
                    "Content-Type": "application/json",
                },
                json={
                    "query": self._build_query(query),
                    "type": config.EXA_SEARCH_TYPE,
                    "numResults": min(max(int(config.SEARCH_MAX_RESULTS), 5), 20),
                    "contents": {
                        "text": {
                            "maxCharacters": config.SEARCH_SNIPPET_MAX_LENGTH * 4
                        }
                    },
                },
                timeout=max(config.SEARCH_TIMEOUT + 10, 20),
            )
            response.raise_for_status()
            results = response.json().get("results", []) or []
        except Exception as exc:
            print(f"Exa 搜索失败，继续使用本地知识: {exc}")
            return ""

        items = []
        for idx, item in enumerate(results):
            title = self._clean(item.get("title", ""))
            snippet = self._clean(item.get("text", ""))[
                : config.SEARCH_SNIPPET_MAX_LENGTH
            ]
            url = self._clean(item.get("url", ""))
            if not (title and (snippet or url)):
                continue
            # Exa 的发布日期字段是 publishedDate，转成内部统一字段名再解析
            if item.get("publishedDate"):
                item = {**item, "published_at": item["publishedDate"]}
            pub_date = self._extract_date(item, title, snippet)
            items.append((pub_date, idx, title, snippet, url))

        if self._needs_freshness(query) and not EXPLICIT_YEAR_RE.search(query):
            items.sort(key=lambda row: (row[0] != "", row[0], -row[1]), reverse=True)

        lines = []
        for index, (pub_date, _idx, title, snippet, url) in enumerate(
            items[: config.SEARCH_MAX_RESULTS], start=1
        ):
            parts = [f"{index}. {title}"]
            if pub_date:
                parts.append(f"日期：{pub_date}")
            if snippet:
                parts.append(f"摘要：{snippet}")
            if url:
                parts.append(f"来源：{url}")
            lines.append("\n".join(parts))
        return "\n\n".join(lines)

    def _call_kimi(self, endpoint: str, payload: dict) -> list[dict]:
        response = requests.post(
            f"https://api.moonshot.cn/v1/tools/{endpoint}",
            headers={
                "Authorization": f"Bearer {config.MOONSHOT_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=max(config.SEARCH_TIMEOUT + 10, 20),
        )
        response.raise_for_status()
        return response.json().get("search_results", []) or []

    def _kimi_search(self, query: str, provider: str) -> str:
        if not config.MOONSHOT_API_KEY:
            print("未配置 MOONSHOT_API_KEY，跳过 Kimi 搜索")
            return ""
        endpoint = "search_pro" if provider == "kimi_pro" else "search"
        fetch_limit = min(max(int(config.SEARCH_MAX_RESULTS), 8), 20)
        payload = {
            "text_query": self._build_query(query),
            "limit": fetch_limit,
            "timeout_seconds": int(config.SEARCH_TIMEOUT),
        }
        time_window = self._get_time_window(query) if endpoint == "search_pro" else None
        if time_window:
            payload["time_window"] = time_window

        try:
            results = self._call_kimi(endpoint, payload)
            # 时间窗口过滤太严导致空结果时，放开时间窗口再查一次，避免完全搜不到。
            if not results and time_window:
                fallback_payload = dict(payload)
                fallback_payload.pop("time_window", None)
                results = self._call_kimi(endpoint, fallback_payload)
        except Exception as exc:
            print(f"Kimi 联网搜索失败，继续使用本地知识: {exc}")
            return ""

        items = []
        for idx, item in enumerate(results):
            title = self._clean(item.get("title", ""))
            snippet = self._clean(item.get("snippet", ""))
            chunks = item.get("chunks", [])
            if not snippet and chunks:
                snippet = self._clean(chunks[0].get("text", ""))
            snippet = snippet[:config.SEARCH_SNIPPET_MAX_LENGTH]
            url = self._clean(item.get("url", ""))
            if not (title and (snippet or url)):
                continue
            pub_date = self._extract_date(item, title, snippet)
            items.append((pub_date, idx, title, snippet, url))

        # 需要时效性且用户没指定年份时，把日期更新的结果排在前面（无日期放最后）。
        if self._needs_freshness(query) and not EXPLICIT_YEAR_RE.search(query):
            items.sort(key=lambda row: (row[0] != "", row[0], -row[1]), reverse=True)

        lines = []
        for index, (pub_date, _idx, title, snippet, url) in enumerate(
            items[:config.SEARCH_MAX_RESULTS], start=1
        ):
            parts = [f"{index}. {title}"]
            if pub_date:
                parts.append(f"日期：{pub_date}")
            if snippet:
                parts.append(f"摘要：{snippet}")
            if url:
                parts.append(f"来源：{url}")
            lines.append("\n".join(parts))
        return "\n\n".join(lines)

    def search(self, query: str) -> str:
        """强制搜索，不要求查询包含实时关键词。"""
        original = self.should_search
        try:
            self.should_search = lambda _query: True
            return self.maybe_search(query)
        finally:
            self.should_search = original

    def nba_messages(self, query: str = "") -> list[str]:
        """直接查询 NBA，返回可分别发送的纯文本消息。"""
        target_date = self._query_date(query)
        if target_date:
            events = self._nba_events(target_date)
            if events is not None:
                return self._format_nba_events(events, target_date, query)
            return [self._nba_error_message()]

        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        candidates = []
        failed_requests = 0
        for offset in range(-7, 8):
            date = today + timedelta(days=offset)
            events = self._nba_events(date)
            if events is None:
                failed_requests += 1
                continue
            candidates.extend((date, event) for event in events)

        if query.strip():
            keyword = query.lower().replace("nba", "").strip()
            candidates = [
                item for item in candidates
                if keyword in str(item[1].get("name", "")).lower()
                or any(
                    keyword in str(c.get("team", {}).get("displayName", "")).lower()
                    for c in (item[1].get("competitions") or [{}])[0].get("competitors", [])
                )
            ]

        completed = [item for item in candidates if self._event_completed(item[1])]
        upcoming = [item for item in candidates if not self._event_completed(item[1])]
        messages = []
        if completed:
            date, event = sorted(completed, key=lambda item: item[1].get("date", ""))[-1]
            messages.append(self._format_nba_event(event, date, "最近一场已结束比赛"))
        if upcoming:
            date, event = sorted(upcoming, key=lambda item: item[1].get("date", ""))[0]
            messages.append(self._format_nba_event(event, date, "下一场比赛"))
        if messages:
            return messages
        if failed_requests:
            return [self._nba_error_message()]
        return ["最近 7 天到未来 7 天没有找到符合条件的 NBA 比赛。"]

    @staticmethod
    def _nba_error_message():
        if not config.JUHE_NBA_KEY:
            return "NBA 查询还没有配置聚合数据 JUHE_NBA_KEY。"
        return "聚合数据 NBA 接口暂时无法连接或返回错误，请稍后再试。"

    def _bing_nba_search(self, query, date):
        """NBA 接口失败时读取 Bing RSS 搜索结果，不经过模型推测比分。"""
        date_text = date.strftime("%Y年%m月%d日")
        search_text = query.strip() or f"NBA scores {date_text}"
        try:
            response = requests.get(
                "https://www.bing.com/search",
                params={"q": search_text, "format": "rss", "setlang": "zh-CN"},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=config.SEARCH_TIMEOUT,
            )
            response.raise_for_status()
            root = ET.fromstring(response.content)
            items = root.findall("./channel/item")[:5]
        except Exception:
            return ["NBA 数据接口和 Bing 搜索都无法连接，请检查网络或稍后再试。"]

        results = []
        for item in items:
            title = self._clean(item.findtext("title", ""))
            description = self._clean(item.findtext("description", ""))
            if title and description:
                results.append(f"{title}\n{description}")
        if not results:
            return [f"Bing 没有找到 {date_text} 的 NBA 搜索结果。"]
        return [f"NBA 北京时间 {date_text} 的 Bing 搜索结果：\n" + "\n\n".join(results)]

    @staticmethod
    def _query_date(query):
        text = query.lower()
        match = re.search(r"(20\d{2})[-年](\d{1,2})[-月](\d{1,2})日?", text)
        if match:
            return datetime(int(match.group(1)), int(match.group(2)), int(match.group(3))).date()
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        if "昨天" in text or "yesterday" in text:
            return today - timedelta(days=1)
        if "明天" in text or "tomorrow" in text:
            return today + timedelta(days=1)
        if "今天" in text or "today" in text:
            return today
        return None

    def _nba_events(self, date):
        if not config.JUHE_NBA_KEY:
            return None
        try:
            response = requests.get(
                "https://apis.juhe.cn/fapig/nba/query",
                params={"key": config.JUHE_NBA_KEY, "date": date.isoformat()},
                timeout=config.SEARCH_TIMEOUT,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("error_code", 0) != 0:
                return None
            events = payload.get("result", {}).get("list") or []
            return [
                self._normalize_juhe_event(event, date)
                for event in events
            ]
        except Exception:
            return None

    @staticmethod
    def _normalize_juhe_event(event, date):
        home = event.get("hometeam") or "主队"
        away = event.get("awayteam") or "客队"
        home_score = event.get("hometeam_score")
        away_score = event.get("awayteam_score")
        status_code = str(event.get("status", ""))
        status_text = {"1": "未开始", "2": "进行中", "3": "已结束", "4": "延期"}.get(
            status_code, "状态未知"
        )
        completed = status_code == "3"
        return {
            "date": f"{date.isoformat()}T{event.get('starttime', '00:00')}:00",
            "name": f"{away} at {home}",
            "status": {
                "type": {
                    "completed": completed,
                    "detail": status_text,
                }
            },
            "competitions": [{
                "competitors": [
                    {"team": {"displayName": away}, "score": away_score if away_score is not None else "-"},
                    {"team": {"displayName": home}, "score": home_score if home_score is not None else "-"},
                ]
            }],
        }

    @staticmethod
    def _event_completed(event):
        return bool((event.get("status") or {}).get("type", {}).get("completed"))

    def _format_nba_events(self, events, date, query):
        if not events:
            return [f"NBA 北京时间 {date.isoformat()} 没有比赛。"]
        return [self._format_nba_event(event, date) for event in events]

    @staticmethod
    def _format_nba_event(event, date, label=""):
        competition = (event.get("competitions") or [{}])[0]
        status = event.get("status", {}).get("type", {})
        detail = status.get("detail") or status.get("shortDetail") or "状态未知"
        teams = []
        for competitor in competition.get("competitors", []):
            team = competitor.get("team", {})
            name = team.get("displayName") or team.get("abbreviation", "球队")
            teams.append(f"{name} {competitor.get('score', '-')}")
        title = f"NBA 北京时间 {date.isoformat()}"
        if label:
            title += f"（{label}）"
        return title + "：\n" + "，".join(teams) + f"\n状态：{detail}"

    @staticmethod
    def _clean(value: str) -> str:
        return re.sub(r"\s+", " ", value or "").strip()

    @staticmethod
    def _looks_like_news(query: str) -> bool:
        return any(word in query for word in ("新闻", "公告", "最新消息"))

    @staticmethod
    def _looks_like_sports(query: str) -> bool:
        text = query.lower()
        return any(word in text for word in (
            "nba", "篮球", "比分", "战况", "赛况", "比赛结果",
        ))

    @staticmethod
    def _looks_like_hot_search(query: str) -> bool:
        text = query.lower()
        return any(word in text for word in ("热搜", "热榜"))

    def hot_search(self, query: str = "", limit: int = 8) -> str:
        """直连免费热搜接口返回实时榜单（微博/百度/头条/B站）。"""
        text = (query or "").lower()
        stamp = self._now().strftime("%m-%d %H:%M")

        fetchers = {
            "weibo": ("微博热搜", self._fetch_weibo_hot),
            "baidu": ("百度热搜", self._fetch_baidu_hot),
            "toutiao": ("头条热榜", self._fetch_toutiao_hot),
            "bilibili": ("B站热搜", self._fetch_bilibili_hot),
        }

        if any(word in text for word in ("全部", "所有", "各平台", "all")):
            blocks = []
            for label, fn in fetchers.values():
                items = fn(4)
                if items:
                    body = "\n".join(f"{i}. {title}" for i, title in enumerate(items, 1))
                    blocks.append(f"{label}（{stamp}）：\n{body}")
            return "\n\n".join(blocks)

        preferred = None
        if any(word in text for word in ("微博", "weibo")):
            preferred = "weibo"
        elif any(word in text for word in ("百度", "baidu")):
            preferred = "baidu"
        elif any(word in text for word in ("头条", "toutiao")):
            preferred = "toutiao"
        elif any(word in text for word in ("b站", "bilibili", "哔哩")):
            preferred = "bilibili"

        order = (
            [preferred] + [k for k in fetchers if k != preferred]
            if preferred
            else ["weibo", "baidu", "toutiao", "bilibili"]
        )
        for key in order:
            label, fn = fetchers[key]
            items = fn(limit)
            if items:
                body = "\n".join(f"{i}. {title}" for i, title in enumerate(items, 1))
                return f"{label}（{stamp}）：\n{body}"
        return ""

    @classmethod
    def _fetch_weibo_hot(cls, limit: int = 8) -> list[str]:
        try:
            r = requests.get(
                "https://60s.viki.moe/v2/weibo",
                headers=HOT_HEADERS,
                timeout=config.SEARCH_TIMEOUT,
            )
            r.raise_for_status()
            data = r.json().get("data") or []
            return [cls._clean(item.get("title", "")) for item in data[:limit] if item.get("title")]
        except Exception as exc:
            print(f"微博热搜获取失败: {exc}")
            return []

    @classmethod
    def _fetch_baidu_hot(cls, limit: int = 8) -> list[str]:
        try:
            r = requests.get(
                "https://top.baidu.com/api/board?platform=wise&tab=realtime",
                headers=HOT_HEADERS,
                timeout=config.SEARCH_TIMEOUT,
            )
            r.raise_for_status()
            cards = (r.json().get("data") or {}).get("cards") or []
            items = ((cards[0].get("content") or [{}])[0].get("content") or []) if cards else []
            titles = []
            for item in items:
                if item.get("isTop"):
                    continue
                word = cls._clean(item.get("word", ""))
                if word:
                    titles.append(word)
                if len(titles) >= limit:
                    break
            return titles
        except Exception as exc:
            print(f"百度热搜获取失败: {exc}")
            return []

    @classmethod
    def _fetch_toutiao_hot(cls, limit: int = 8) -> list[str]:
        try:
            r = requests.get(
                "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
                headers=HOT_HEADERS,
                timeout=config.SEARCH_TIMEOUT,
            )
            r.raise_for_status()
            data = r.json().get("data") or []
            return [cls._clean(item.get("Title", "")) for item in data[:limit] if item.get("Title")]
        except Exception as exc:
            print(f"头条热榜获取失败: {exc}")
            return []

    @classmethod
    def _fetch_bilibili_hot(cls, limit: int = 8) -> list[str]:
        try:
            r = requests.get(
                "https://api.bilibili.com/x/web-interface/wbi/search/square?limit=10",
                headers=HOT_HEADERS,
                timeout=config.SEARCH_TIMEOUT,
            )
            r.raise_for_status()
            trending = ((r.json().get("data") or {}).get("trending") or {}).get("list") or []
            titles = []
            for item in trending[:limit]:
                name = cls._clean(item.get("show_name") or item.get("keyword") or "")
                if name:
                    titles.append(name)
            return titles
        except Exception as exc:
            print(f"B站热搜获取失败: {exc}")
            return []

    @staticmethod
    def _sports_scores(query: str = "") -> str:
        """读取指定日期的 ESPN scoreboard，避免模型自行猜日期。"""
        # 项目运行环境按北京时间（UTC+8）解释“今天、昨天、明天”。
        target_date = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        if any(word in query.lower() for word in ("昨天", "yesterday")):
            target_date -= timedelta(days=1)
        elif any(word in query.lower() for word in ("明天", "tomorrow")):
            target_date += timedelta(days=1)
        date_text = target_date.strftime("%Y%m%d")
        try:
            response = requests.get(
                "https://site.web.api.espn.com/apis/site/v2/sports/"
                "basketball/nba/scoreboard",
                params={"dates": date_text},
                timeout=config.SEARCH_TIMEOUT,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            response.raise_for_status()
            events = response.json().get("events", [])
        except Exception as exc:
            print(f"NBA 实时比分接口失败，改用网页搜索: {exc}")
            return ""

        if not events:
            return f"NBA 北京时间 {target_date.isoformat()} 没有比赛，或当天还没有发布赛程。"

        lines = [f"NBA 北京时间 {target_date.isoformat()} 比分："]
        for event in events:
            competition = (event.get("competitions") or [{}])[0]
            status = event.get("status", {}).get("type", {})
            detail = status.get("detail") or status.get("shortDetail") or "状态未知"
            teams = []
            for competitor in competition.get("competitors", []):
                team = competitor.get("team", {})
                name = team.get("displayName") or team.get("abbreviation", "球队")
                score = competitor.get("score", "-")
                teams.append(f"{name} {score}")
            if teams:
                lines.append(f"{'，'.join(teams)}（{detail}）")
        return "\n".join(lines)

    @staticmethod
    def _now() -> datetime:
        return datetime.now(ZoneInfo("Asia/Shanghai"))

    @staticmethod
    def _needs_freshness(query: str) -> bool:
        return any(word in query for word in FRESH_WORDS)

    @classmethod
    def _extract_date(cls, item: dict, title: str = "", snippet: str = "") -> str:
        """从搜索结果字段或正文里提取发布日期，统一为 YYYY-MM-DD。"""
        for key in DATE_FIELD_KEYS:
            value = item.get(key)
            if not value:
                continue
            normalized = cls._normalize_date(str(value))
            if normalized:
                return normalized
        return cls._normalize_date(title) or cls._normalize_date(snippet)

    @staticmethod
    def _normalize_date(text: str) -> str:
        match = ISO_DATE_RE.search(text or "")
        if not match:
            return ""
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return ""
        return f"{year:04d}-{month:02d}-{day:02d}"

    @classmethod
    def _build_query(cls, query: str) -> str:
        built = query.strip()
        if any(word in built for word in LOCAL_WORDS) and config.SEARCH_LOCATION not in built:
            built = f"{built} {config.SEARCH_LOCATION}"
        # 用户没指定年份且问题偏时效性时，补上当前年/月，减少召回去年旧网页。
        if cls._needs_freshness(built) and not EXPLICIT_YEAR_RE.search(built):
            now = cls._now()
            if any(word in built for word in MONTH_FRESH_WORDS):
                built = f"{built} {now.year}年{now.month}月"
            else:
                built = f"{built} {now.year}年"
        return built

    @classmethod
    def _get_time_window(cls, query: str) -> dict | None:
        """生成 Kimi search_pro 的 time_window 参数（start <= end）。"""
        if EXPLICIT_YEAR_RE.search(query):
            return None
        today = cls._now().date()
        time_range = cls._get_time_range(query)
        if time_range == "day":
            days = 3
        elif time_range == "week":
            days = 7
        elif time_range == "month":
            days = 31
        elif cls._needs_freshness(query):
            days = 90
        else:
            return None
        start = today - timedelta(days=days)
        return {"start": start.isoformat(), "end": today.isoformat()}

    @staticmethod
    def _get_time_range(query: str) -> str:
        if any(word in query for word in ("今天", "今日", "当天", "昨天", "昨日")):
            return "day"
        if any(word in query for word in ("本周", "这周", "最近一周", "近一周")):
            return "week"
        if any(word in query for word in ("本月", "这个月", "最近一个月", "近一个月")):
            return "month"
        return ""
