import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import config


SEARCH_WORDS = (
    "帮我搜", "搜索", "查一下", "查查", "最新", "今天", "现在",
    "新闻", "天气", "价格", "票价", "汇率", "比赛", "赛程",
    "比分", "战况", "赛况", "nba", "篮球",
    "政策", "公告", "最近", "实时", "缅甸",
)

LOCAL_WORDS = (
    "天气", "学校", "班级", "邯郸", "河北", "附近", "周边", "交通",
    "活动", "餐馆", "公交", "医院", "开学",
)

class WebSearch:
    """只在问题明显需要实时信息时调用搜索服务。"""

    def should_search(self, query: str) -> bool:
        normalized = query.strip()
        return any(word in normalized for word in SEARCH_WORDS)

    def maybe_search(self, query: str) -> str:
        if not config.SEARCH_ENABLED or not self.should_search(query):
            return ""

        if self._looks_like_sports(query):
            sports_result = self._sports_scores(query)
            if sports_result:
                return sports_result

        if config.SEARCH_PROVIDER in {"kimi_basic", "kimi_pro"}:
            return self._kimi_search(query, config.SEARCH_PROVIDER)
        if config.SEARCH_PROVIDER != "tavily":
            print(f"暂不支持搜索服务: {config.SEARCH_PROVIDER}")
            return ""

        if not config.TAVILY_API_KEY:
            print("未配置 TAVILY_API_KEY，跳过联网搜索")
            return ""

        try:
            search_query = self._build_query(query)
            time_range = self._get_time_range(query)
            topic = "news" if self._looks_like_news(query) else "general"
            response = requests.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": config.TAVILY_API_KEY,
                    "query": search_query,
                    "topic": topic,
                    "search_depth": "basic",
                    "max_results": config.SEARCH_MAX_RESULTS,
                    "include_answer": False,
                    "include_raw_content": False,
                    **({"country": config.SEARCH_COUNTRY} if topic == "general" else {}),
                    **({"time_range": time_range} if time_range else {}),
                },
                timeout=config.SEARCH_TIMEOUT,
            )
            response.raise_for_status()
            results = response.json().get("results", [])
        except Exception as exc:
            print(f"联网搜索失败，继续使用本地知识: {exc}")
            return ""

        lines = []
        for index, item in enumerate(results[:config.SEARCH_MAX_RESULTS], start=1):
            title = self._clean(item.get("title", ""))
            content = self._clean(item.get("content", ""))[
                :config.SEARCH_SNIPPET_MAX_LENGTH
            ]
            url = item.get("url", "")
            if title and content:
                lines.append(f"{index}. {title}\n摘要：{content}\n来源：{url}")
        return "\n\n".join(lines)

    def _kimi_search(self, query: str, provider: str) -> str:
        if not config.MOONSHOT_API_KEY:
            print("未配置 MOONSHOT_API_KEY，跳过 Kimi 搜索")
            return ""
        endpoint = "search_pro" if provider == "kimi_pro" else "search"
        try:
            response = requests.post(
                f"https://api.moonshot.cn/v1/tools/{endpoint}",
                headers={
                    "Authorization": f"Bearer {config.MOONSHOT_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "text_query": self._build_query(query),
                    "limit": config.SEARCH_MAX_RESULTS,
                    "timeout_seconds": int(config.SEARCH_TIMEOUT),
                },
                timeout=max(config.SEARCH_TIMEOUT + 10, 20),
            )
            response.raise_for_status()
            results = response.json().get("search_results", [])
        except Exception as exc:
            print(f"Kimi 联网搜索失败，继续使用本地知识: {exc}")
            return ""

        lines = []
        for index, item in enumerate(results[:config.SEARCH_MAX_RESULTS], start=1):
            title = self._clean(item.get("title", ""))
            snippet = self._clean(item.get("snippet", ""))
            chunks = item.get("chunks", [])
            if not snippet and chunks:
                snippet = self._clean(chunks[0].get("text", ""))
            snippet = snippet[:config.SEARCH_SNIPPET_MAX_LENGTH]
            url = item.get("url", "")
            if title and (snippet or url):
                lines.append(f"{index}. {title}\n摘要：{snippet}\n来源：{url}")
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
                "https://site.api.espn.com/apis/site/v2/sports/"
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
    def _build_query(query: str) -> str:
        if any(word in query for word in LOCAL_WORDS):
            return f"{query} {config.SEARCH_LOCATION}"
        return query

    @staticmethod
    def _get_time_range(query: str) -> str:
        if any(word in query for word in ("今天", "今日", "当天")):
            return "day"
        if any(word in query for word in ("本周", "这周", "最近一周")):
            return "week"
        if any(word in query for word in ("本月", "这个月", "最近一个月")):
            return "month"
        return ""
