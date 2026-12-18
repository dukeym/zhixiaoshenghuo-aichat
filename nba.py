"""NBA 查询模块。

数据源按顺序尝试：TheSportsDB（免费公开测试 key，国内可直连）→ ESPN 公开记分牌
→ RapidAPI。三个源都不可达时才提示"暂时无法连接"。

各源返回的数据先整理成统一结构（status / competitions / competitors），
格式化只写一次，换源不用改展示层。
"""

from datetime import date, datetime, timedelta
import time

import requests

import config


class NBAService:
    TSDB_BASE = "https://www.thesportsdb.com/api/v1/json"
    TSDB_LEAGUE = "4387"  # TheSportsDB 里的 NBA 联赛 ID
    ESPN_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard"
    BASE_URL = "https://nba-api-free-data.p.rapidapi.com"
    LOOKBACK_DAYS = 30
    CACHE_TTL = 600

    TEAM_NAMES = {
        "Atlanta Hawks": "老鹰", "Boston Celtics": "凯尔特人",
        "Brooklyn Nets": "篮网", "Charlotte Hornets": "黄蜂",
        "Chicago Bulls": "公牛", "Cleveland Cavaliers": "骑士",
        "Dallas Mavericks": "独行侠", "Denver Nuggets": "掘金",
        "Detroit Pistons": "活塞", "Golden State Warriors": "勇士",
        "Houston Rockets": "火箭", "Indiana Pacers": "步行者",
        "LA Clippers": "快船", "Los Angeles Clippers": "快船",
        "Los Angeles Lakers": "湖人",
        "Memphis Grizzlies": "灰熊", "Miami Heat": "热火",
        "Milwaukee Bucks": "雄鹿", "Minnesota Timberwolves": "森林狼",
        "New Orleans Pelicans": "鹈鹕", "New York Knicks": "尼克斯",
        "Oklahoma City Thunder": "雷霆", "Orlando Magic": "魔术",
        "Philadelphia 76ers": "76人", "Phoenix Suns": "太阳",
        "Portland Trail Blazers": "开拓者", "Sacramento Kings": "国王",
        "San Antonio Spurs": "马刺", "Toronto Raptors": "猛龙",
        "Utah Jazz": "爵士", "Washington Wizards": "奇才",
    }

    TEAM_ABBR = {
        "Atlanta Hawks": "ATL", "Boston Celtics": "BOS", "Brooklyn Nets": "BKN",
        "Charlotte Hornets": "CHA", "Chicago Bulls": "CHI",
        "Cleveland Cavaliers": "CLE", "Dallas Mavericks": "DAL",
        "Denver Nuggets": "DEN", "Detroit Pistons": "DET",
        "Golden State Warriors": "GSW", "Houston Rockets": "HOU",
        "Indiana Pacers": "IND", "LA Clippers": "LAC",
        "Los Angeles Clippers": "LAC", "Los Angeles Lakers": "LAL",
        "Memphis Grizzlies": "MEM", "Miami Heat": "MIA",
        "Milwaukee Bucks": "MIL", "Minnesota Timberwolves": "MIN",
        "New Orleans Pelicans": "NOP", "New York Knicks": "NYK",
        "Oklahoma City Thunder": "OKC", "Orlando Magic": "ORL",
        "Philadelphia 76ers": "PHI", "Phoenix Suns": "PHX",
        "Portland Trail Blazers": "POR", "Sacramento Kings": "SAC",
        "San Antonio Spurs": "SAS", "Toronto Raptors": "TOR",
        "Utah Jazz": "UTA", "Washington Wizards": "WAS",
    }

    _cache: dict[str, tuple[float, list]] = {}

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "X-RapidAPI-Key": config.RAPIDAPI_NBA_KEY,
            "X-RapidAPI-Host": "nba-api-free-data.p.rapidapi.com",
            "User-Agent": "ai-chat-bot",
        })

    # ---------- 对外入口 ----------

    def query(self, argument=""):
        argument = argument.strip()
        if not argument:
            return self.latest_result()
        parts = argument.split(None, 1)
        action = parts[0].lower()
        if action in {"help", "帮助"}:
            return self.help()
        if action in {"date", "日期"}:
            if len(parts) != 2:
                return "用法：/nba date 1126（按美国日期查询）"
            target = self._parse_date(parts[1])
            if not target:
                return "日期格式错误，用法：/nba date 1126 或 /nba date 20261126"
            events = self._events(target)
            if events is None:
                return "NBA 接口暂时无法连接，请稍后重试。"
            if not events:
                # 免费源按天查只覆盖部分联赛，再从最近的比赛列表里碰一次
                events = [event for event in (self._tsdb_recent() or [])
                          if self._event_day(event) == target]
            if not events:
                return (
                    f"美国时间 {target.isoformat()} 没有查到 NBA 比赛。\n"
                    "免费数据源只提供最近的比赛列表，想看得分可以发 /nba 或 /nba team 球队名。"
                )
            return self._format_events(target, events)
        if action in {"team", "球队"}:
            if len(parts) != 2 or not parts[1].strip():
                return "用法：/nba team Lakers（英文名、缩写或中文名都可以，如 lakers、lal、湖人）"
            return self._team_result(parts[1].strip())
        return self._team_result(argument)

    @staticmethod
    def help():
        return (
            "NBA 命令：\n"
            "/nba：查询最近一次有最终比分的比赛\n"
            "/nba date 1126：按美国日期查询 11 月 26 日全部比赛\n"
            "/nba date 20261126：按完整日期查询\n"
            "/nba team 湖人：查询某队最近的比赛（也支持 lakers、lal）\n"
            "/nba help：查看帮助"
        )

    def latest_result(self):
        today = date.today()
        events = self._events_since(today - timedelta(days=self.LOOKBACK_DAYS), today)
        if events is None:
            return "NBA 接口暂时无法连接，请稍后重试。"
        completed = [event for event in events if self._completed(event)]
        if not completed:
            return f"最近 {self.LOOKBACK_DAYS} 天没有找到已结束的 NBA 比赛。"
        latest = max(self._event_day(event) for event in completed)
        day_events = [event for event in completed if self._event_day(event) == latest]
        day_events.sort(key=lambda event: event.get("date", ""))
        return self._format_events(latest, day_events, "最近一次有最终比分")

    def _team_result(self, keyword):
        keyword = keyword.lower()
        today = date.today()
        events = self._events_since(today - timedelta(days=self.LOOKBACK_DAYS), today)
        if events is None:
            return "NBA 接口暂时无法连接，请稍后重试。"
        matched = [event for event in events if self._matches(event, keyword)]
        if not matched:
            # 最近 15 场里没有这支球队，再逐天往回找最多一周。
            for offset in range(1, 8):
                day = today - timedelta(days=offset)
                daily = self._events(day) or []
                matched = [event for event in daily if self._matches(event, keyword)]
                if matched:
                    break
        if not matched:
            return f"最近 {self.LOOKBACK_DAYS} 天没有找到包含“{keyword}”的 NBA 比赛。"
        latest = max(self._event_day(event) for event in matched)
        day_events = [event for event in matched if self._event_day(event) == latest]
        day_events.sort(key=lambda event: event.get("date", ""))
        return self._format_events(latest, day_events, f"球队：{keyword}")

    # ---------- 数据源 ----------

    def _fetch_json(self, url, params=None, headers=None, attempts=1):
        for attempt in range(attempts):
            try:
                response = requests.get(
                    url,
                    params=params,
                    headers=headers or {"User-Agent": "ai-chat-bot"},
                    timeout=config.SEARCH_TIMEOUT,
                )
                response.raise_for_status()
                return response.json()
            except Exception:
                if attempt + 1 < attempts:
                    time.sleep(0.5 * (attempt + 1))
        return None

    def _tsdb(self, path, params, key):
        """TheSportsDB 免费测试 key 默认 123，可在 .env 用 THESPORTSDB_KEY 换成自己的。"""
        cached = self._cache.get(key)
        now = time.time()
        if cached and now - cached[0] < self.CACHE_TTL:
            return cached[1]
        token = config.THESPORTSDB_KEY or "123"
        payload = self._fetch_json(f"{self.TSDB_BASE}/{token}/{path}", params=params)
        if payload is None:
            return None
        events = [self._normalize_tsdb(item) for item in payload.get("events") or []]
        events = [event for event in events if event]
        self._cache[key] = (now, events)
        return events

    def _tsdb_recent(self):
        """最近 15 场 NBA 比赛，按时间倒序。"""
        return self._tsdb("eventspastleague.php", {"id": self.TSDB_LEAGUE}, "tsdb:recent")

    def _tsdb_day(self, target):
        events = self._tsdb(
            "eventsday.php",
            {"d": target.isoformat(), "s": "Basketball"},
            f"tsdb:day:{target.isoformat()}",
        )
        if events is None:
            return None
        # 这个接口会带上当天所有篮球联赛，只留 NBA。
        return [event for event in events if event.get("league") in {None, "NBA"}]

    def _espn_day(self, target):
        payload = self._fetch_json(self.ESPN_URL, params={"dates": target.strftime("%Y%m%d")})
        if payload is None:
            return None
        return payload.get("events") or []

    def _espn_range(self, start, end):
        payload = self._fetch_json(
            self.ESPN_URL, params={"dates": f"{start:%Y%m%d}-{end:%Y%m%d}"}
        )
        if payload is None:
            return None
        return payload.get("events") or []

    def _rapidapi_day(self, target):
        """备用数据源，免费额度每月 100 次，用尽会返回 429。"""
        if not config.RAPIDAPI_NBA_KEY:
            return None
        for attempt in range(2):
            try:
                response = self.session.get(
                    f"{self.BASE_URL}/nba-scoreboard-by-date",
                    params={"date": target.strftime("%Y%m%d")},
                    timeout=config.SEARCH_TIMEOUT,
                )
                response.raise_for_status()
                return (response.json().get("response") or {}).get("Events") or []
            except Exception:
                if attempt < 1:
                    time.sleep(0.5)
        return None

    def _events(self, target):
        """单日比赛：TheSportsDB → ESPN → RapidAPI。

        TheSportsDB 免费档的按天接口只返回部分联赛、常常没有 NBA，
        所以空列表也要继续试下一个源；全都没有响应时才返回 None。
        """
        reachable = False
        for loader in (self._tsdb_day, self._espn_day, self._rapidapi_day):
            events = loader(target)
            if events:
                return events
            if events is not None:
                reachable = True
        return [] if reachable else None

    def _events_since(self, start, end):
        """一段时间内的比赛：TheSportsDB 最近 15 场 → ESPN 区间 → RapidAPI 逐天。"""
        recent = self._tsdb_recent()
        if recent:
            picked = [
                event for event in recent
                if start <= self._event_day(event) <= end
            ]
            if picked:
                return picked
        ranged = self._espn_range(start, end)
        if ranged is not None:
            return ranged
        collected = []
        reachable = False
        day = end
        while day >= start:
            daily = self._rapidapi_day(day)
            if daily is not None:
                reachable = True
                collected.extend(daily)
            day -= timedelta(days=1)
        return collected if reachable else None

    # ---------- 数据整理 ----------

    @classmethod
    def _normalize_tsdb(cls, raw):
        """把 TheSportsDB 的一条记录转成统一结构。"""
        home = (raw.get("strHomeTeam") or "").strip()
        away = (raw.get("strAwayTeam") or "").strip()
        if not home or not away:
            return None
        home_score = raw.get("intHomeScore")
        away_score = raw.get("intAwayScore")
        status_text = (raw.get("strStatus") or "").strip()
        has_score = home_score not in (None, "") and away_score not in (None, "")
        completed = has_score or status_text.upper() in {"FT", "MATCH FINISHED", "FINISHED"}
        stamp = raw.get("strTimestamp") or f"{raw.get('dateEvent') or ''}T00:00:00"
        return {
            "league": raw.get("strLeague"),
            "name": f"{away} at {home}",
            "date": stamp,
            "status": {
                "type": {
                    "completed": completed,
                    "detail": "Final" if completed else (status_text or "Scheduled"),
                }
            },
            "competitions": [
                {
                    "competitors": [
                        {
                            "homeAway": "away",
                            "score": away_score if away_score not in (None, "") else "-",
                            "team": {
                                "displayName": away,
                                "abbreviation": cls.TEAM_ABBR.get(away, ""),
                            },
                        },
                        {
                            "homeAway": "home",
                            "score": home_score if home_score not in (None, "") else "-",
                            "team": {
                                "displayName": home,
                                "abbreviation": cls.TEAM_ABBR.get(home, ""),
                            },
                        },
                    ]
                }
            ],
        }

    @staticmethod
    def _parse_date(value):
        digits = value.replace("/", "").replace("-", "").replace(".", "")
        try:
            if len(digits) == 4:
                return date(date.today().year, int(digits[:2]), int(digits[2:]))
            if len(digits) == 8:
                return date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
        except ValueError:
            return None
        return None

    @staticmethod
    def _completed(event):
        return bool(((event.get("status") or {}).get("type") or {}).get("completed"))

    @staticmethod
    def _event_day(event):
        """ESPN 返回 UTC 时间戳，TheSportsDB 返回不带时区的 UTC，统一按美东（UTC-5）折算比赛日。"""
        raw = event.get("date") or ""
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return date.today()
        return (moment - timedelta(hours=5)).date()

    @classmethod
    def _matches(cls, event, keyword):
        """按事件标题、球队英文名、缩写或中文名匹配，keyword 需先转小写。"""
        if keyword in (event.get("name") or "").lower():
            return True
        for competitor in cls._competitors(event):
            team = competitor.get("team") or {}
            name = str(team.get("displayName", ""))
            if keyword in name.lower():
                return True
            if keyword and keyword == str(team.get("abbreviation", "")).lower():
                return True
            chinese = cls.TEAM_NAMES.get(name, "")
            if chinese and (keyword in chinese or chinese in keyword):
                return True
        return False

    @classmethod
    def _format_events(cls, target, events, label=""):
        if not events:
            return f"美国时间 {target.isoformat()} 没有 NBA 比赛。"
        lines = [f"NBA 美国时间 {target.isoformat()}" + (f"（{label}）" if label else "") + "："]
        for event in events:
            status = ((event.get("status") or {}).get("type") or {})
            detail = status.get("detail") or status.get("shortDetail") or "状态未知"
            detail = {"Final": "已结束", "Scheduled": "未开始", "In Progress": "进行中"}.get(detail, detail)
            teams = []
            for competitor in cls._competitors(event):
                team = competitor.get("team") or {}
                name = team.get("displayName") or team.get("abbreviation") or "球队"
                name = cls.TEAM_NAMES.get(name, name)
                teams.append((name, competitor.get("score", "-")))
            if len(teams) == 2:
                lines.append(f"{teams[0][0]}  {teams[0][1]} : {teams[1][1]}  {teams[1][0]}    {detail}")
            elif teams:
                lines.append(f"{'，'.join(f'{name} {score}' for name, score in teams)}    {detail}")
        return "\n".join(lines)

    @staticmethod
    def _competitors(event):
        competitions = event.get("competitions") or {}
        if isinstance(competitions, list):
            competitions = competitions[0] if competitions else {}
        return competitions.get("competitors", [])
