"""NBA 查询模块。

主数据源是 ESPN 公开记分牌（用 site.web.api 这个主机，另一个 site.api
从国内访问会被 Akamai 拦成 403）。TheSportsDB、RapidAPI 依次兜底。

TheSportsDB 免费 key 现在每次只返回 1 场比赛，已经不能当主源，只在 ESPN
不可达时用来给个大概结果。

各源返回的数据先整理成统一结构（status / competitions / competitors），
格式化只写一次，换源不用改展示层。
"""

from datetime import date, datetime, timedelta
import time

import requests

import config


class NBAService:
    # site.web.api 可直连；site.api 被 Akamai 拦，先试前者
    ESPN_URLS = (
        "https://site.web.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
        "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
    )
    TSDB_BASE = "https://www.thesportsdb.com/api/v1/json"
    TSDB_LEAGUE = "4387"  # TheSportsDB 里的 NBA 联赛 ID
    BASE_URL = "https://nba-api-free-data.p.rapidapi.com"
    LOOKBACK_DAYS = 14
    LATEST_LOOKBACK = 8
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

    _cache: dict[str, tuple[float, object]] = {}
    # 每个源最近一次失败原因，全挂时拼进回复，方便远程判断是网络还是接口变了
    _diag: dict[str, str] = {}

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
        if action in {"today", "今天"}:
            return self.today_result()
        if action in {"date", "日期"}:
            if len(parts) != 2:
                return "用法：/nba date 1126（按美国日期查询）"
            target = self._parse_date(parts[1])
            if not target:
                return "日期格式错误，用法：/nba date 1126 或 /nba date 20261126"
            return self._date_result(target)
        if action in {"team", "球队"}:
            if len(parts) != 2 or not parts[1].strip():
                return "用法：/nba team Lakers（英文名、缩写或中文名都可以，如 lakers、lal、湖人）"
            return self._team_result(parts[1].strip())
        return self._team_result(argument)

    @staticmethod
    def help():
        return (
            "NBA 命令：\n"
            "/nba：最近一次打完的比赛（当天全部场次）\n"
            "/nba today：今天（美国时间）的赛程和比分\n"
            "/nba date 1126：按美国日期查询 11 月 26 日全部比赛\n"
            "/nba team 湖人：查询某队最近的比赛（也支持 lakers、lal）\n"
            "/nba help：查看帮助"
        )

    @staticmethod
    def _us_today():
        return (datetime.utcnow() - timedelta(hours=5)).date()

    def latest_result(self):
        """从美国今天往前找，返回最近一个"打完"的比赛日的全部场次。"""
        today = self._us_today()
        reachable = False
        for offset in range(self.LATEST_LOOKBACK):
            day = today - timedelta(days=offset)
            events = self._day_events(day)
            if events is None:
                continue
            reachable = True
            finished = [event for event in events if self._completed(event)]
            if finished:
                return self._format_events(day, finished, "最近一次有最终比分")
        fallback = self._latest_from_tsdb()
        if fallback:
            return fallback
        if not reachable:
            return f"NBA 接口暂时无法连接{self._fail_reason()}，请稍后重试。"
        return f"最近 {self.LATEST_LOOKBACK} 天没有找到已结束的 NBA 比赛。"

    def today_result(self):
        day = self._us_today()
        events = self._day_events(day)
        if events is None:
            return f"NBA 接口暂时无法连接{self._fail_reason()}，请稍后重试。"
        if not events:
            return f"美国时间 {day.isoformat()} 没有 NBA 比赛。"
        return self._format_events(day, events, "今天")

    def _date_result(self, target):
        events = self._day_events(target)
        if events is None:
            return f"NBA 接口暂时无法连接{self._fail_reason()}，请稍后重试。"
        if not events:
            events = [event for event in (self._tsdb_recent() or [])
                      if self._event_day(event) == target]
        if not events:
            return f"美国时间 {target.isoformat()} 没有查到 NBA 比赛。"
        return self._format_events(target, events)

    def _team_result(self, keyword):
        keyword = keyword.lower()
        today = self._us_today()
        reachable = False
        for offset in range(self.LOOKBACK_DAYS + 1):
            day = today - timedelta(days=offset)
            events = self._day_events(day)
            if not events:
                if events is not None:
                    reachable = True
                continue
            reachable = True
            matched = [event for event in events
                       if self._completed(event) and self._matches(event, keyword)]
            if matched:
                return self._format_events(day, matched, f"球队：{keyword}")
        if not reachable:
            return f"NBA 接口暂时无法连接{self._fail_reason()}，请稍后重试。"
        return f"最近 {self.LOOKBACK_DAYS} 天没有找到包含“{keyword}”的 NBA 比赛。"

    def _latest_from_tsdb(self):
        """ESPN 全挂时，用 TheSportsDB 的最近比赛兜个底（可能只有一场）。"""
        recent = self._tsdb_recent()
        finished = [event for event in (recent or []) if self._completed(event)]
        if not finished:
            return None
        latest = max(self._event_day(event) for event in finished)
        day_events = [event for event in finished if self._event_day(event) == latest]
        return self._format_events(latest, day_events, "最近一次有最终比分")

    # ---------- 数据源 ----------

    def _fetch_json(self, url, params=None, headers=None, attempts=2, tag=""):
        """取 JSON。

        先按系统环境走（手机上可能挂着代理，HTTP(S)_PROXY 会生效），
        失败再显式绕过代理重试；两条路都试过才判死刑，并把原因记下来。
        """
        timeout = getattr(config, "SEARCH_TIMEOUT", 12) or 12
        # 总预算压在两倍超时内，别把班牌的其它消息一起堵住
        deadline = time.monotonic() + timeout * 2
        last = ""
        for attempt in range(attempts):
            for trust_env in (True, False):
                try:
                    response = requests.get(
                        url,
                        params=params,
                        headers=headers or {"User-Agent": "ai-chat-bot"},
                        timeout=timeout,
                        proxies=None if trust_env else {"http": None, "https": None},
                    )
                    response.raise_for_status()
                    self._diag.pop(tag, None)
                    return response.json()
                except Exception as exc:  # noqa: BLE001
                    last = self._short_error(exc)
            if attempt + 1 >= attempts or time.monotonic() > deadline:
                break
            time.sleep(0.5 * (attempt + 1))
        if tag:
            self._diag[tag] = last
        return None

    @staticmethod
    def _short_error(exc):
        """把异常压成一句人话，贴在回复里给运维看。"""
        text = str(exc)
        if "getaddrinfo" in text or "Name or service not known" in text:
            return "DNS 解析失败"
        if isinstance(exc, requests.exceptions.ProxyError):
            return "代理连接失败"
        code = getattr(getattr(exc, "response", None), "status_code", None)
        if code:
            return f"HTTP {code}"
        if isinstance(exc, requests.exceptions.SSLError):
            return "TLS 握手失败"
        if isinstance(exc, requests.exceptions.Timeout) or "timed out" in text.lower():
            return "超时"
        if isinstance(exc, requests.exceptions.ConnectionError):
            return "连接被拒/不通"
        return type(exc).__name__

    def _fail_reason(self):
        """全源失败时返回一句可读的原因。"""
        if not self._diag:
            return ""
        bits = "；".join(f"{key} {value}" for key, value in self._diag.items())
        return f"（{bits}）"

    def _espn_day(self, target):
        for url in self.ESPN_URLS:
            payload = self._fetch_json(
                url, params={"dates": target.strftime("%Y%m%d")}, tag="ESPN"
            )
            if payload is not None:
                return payload.get("events") or []
        return None

    def _tsdb(self, path, params, key):
        """TheSportsDB 免费测试 key 默认 123，可在 .env 用 THESPORTSDB_KEY 换成自己的。"""
        cached = self._cache.get(key)
        now = time.time()
        if cached and now - cached[0] < self.CACHE_TTL:
            return cached[1]
        token = config.THESPORTSDB_KEY or "123"
        payload = self._fetch_json(
            f"{self.TSDB_BASE}/{token}/{path}", params=params, tag="TheSportsDB"
        )
        if payload is None:
            return None
        events = [self._normalize_tsdb(item) for item in payload.get("events") or []]
        events = [event for event in events if event]
        self._cache[key] = (now, events)
        return events

    def _tsdb_recent(self):
        """最近打完的几场 NBA 比赛（免费档现在只给 1 场）。"""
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

    def _rapidapi_day(self, target):
        """最后的备用源，免费额度每月 100 次，用尽会返回 429。"""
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
            except Exception as exc:  # noqa: BLE001
                self._diag["RapidAPI"] = self._short_error(exc)
                if attempt < 1:
                    time.sleep(0.5)
        return None

    def _day_events(self, target):
        """某一天的比赛：ESPN → TheSportsDB → RapidAPI，带 10 分钟缓存。

        返回 None 表示三个源都没响应（网络问题），返回 [] 表示当天确实没有比赛。
        """
        key = f"day:{target.isoformat()}"
        cached = self._cache.get(key)
        now = time.time()
        if cached and now - cached[0] < self.CACHE_TTL:
            return cached[1]
        reachable = False
        result = None
        for loader in (self._espn_day, self._tsdb_day, self._rapidapi_day):
            events = loader(target)
            if events:
                result = events
                break
            if events is not None:
                reachable = True
        if result is None:
            result = [] if reachable else None
        self._cache[key] = (now, result)
        return result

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
        """各源的时间戳按 UTC 处理，统一折成美东（UTC-5）的比赛日。"""
        raw = event.get("date") or ""
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return date.today()
        return (moment - timedelta(hours=5)).date()

    @staticmethod
    def _beijing_label(event):
        raw = event.get("date") or ""
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00")) + timedelta(hours=8)
        except ValueError:
            return ""
        return f"北京时间 {moment.month}月{moment.day}日 {moment:%H:%M}"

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
            completed = bool(status.get("completed"))
            if not completed:
                # 班牌用户看北京时间更有用，把开赛时间换算过来
                detail = cls._beijing_label(event) or detail
            teams = []
            for competitor in cls._competitors(event):
                team = competitor.get("team") or {}
                name = team.get("displayName") or team.get("abbreviation") or "球队"
                name = cls.TEAM_NAMES.get(name, name)
                score = competitor.get("score", "-")
                if not completed and str(score) in {"0", "", "None"}:
                    score = "-"
                teams.append((name, score))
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
