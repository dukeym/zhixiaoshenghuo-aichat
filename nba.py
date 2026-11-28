"""NBA 查询模块，直接使用 RapidAPI 的 NBA API Free Data。"""

from datetime import date, timedelta
import time

import requests

import config


class NBAService:
    BASE_URL = "https://nba-api-free-data.p.rapidapi.com"
    TEAM_NAMES = {
        "Atlanta Hawks": "老鹰", "Boston Celtics": "凯尔特人",
        "Brooklyn Nets": "篮网", "Charlotte Hornets": "黄蜂",
        "Chicago Bulls": "公牛", "Cleveland Cavaliers": "骑士",
        "Dallas Mavericks": "独行侠", "Denver Nuggets": "掘金",
        "Detroit Pistons": "活塞", "Golden State Warriors": "勇士",
        "Houston Rockets": "火箭", "Indiana Pacers": "步行者",
        "LA Clippers": "快船", "Los Angeles Lakers": "湖人",
        "Memphis Grizzlies": "灰熊", "Miami Heat": "热火",
        "Milwaukee Bucks": "雄鹿", "Minnesota Timberwolves": "森林狼",
        "New Orleans Pelicans": "鹈鹕", "New York Knicks": "尼克斯",
        "Oklahoma City Thunder": "雷霆", "Orlando Magic": "魔术",
        "Philadelphia 76ers": "76人", "Phoenix Suns": "太阳",
        "Portland Trail Blazers": "开拓者", "Sacramento Kings": "国王",
        "San Antonio Spurs": "马刺", "Toronto Raptors": "猛龙",
        "Utah Jazz": "爵士", "Washington Wizards": "奇才",
    }

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "X-RapidAPI-Key": config.RAPIDAPI_NBA_KEY,
            "X-RapidAPI-Host": "nba-api-free-data.p.rapidapi.com",
            "User-Agent": "ai-chat-bot",
        })

    def query(self, argument=""):
        argument = argument.strip()
        if not config.RAPIDAPI_NBA_KEY:
            return "NBA 查询还没有配置 RAPIDAPI_NBA_KEY。"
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
            return self._format_events(target, self._events(target))
        if action in {"team", "球队"}:
            if len(parts) != 2 or not parts[1].strip():
                return "用法：/nba team Lakers（按球队名称、缩写或 ID 查询）"
            return self._team_result(parts[1].strip())
        return self._team_result(argument)

    @staticmethod
    def help():
        return (
            "NBA 命令：\n"
            "/nba：查询最近一次有最终比分的比赛\n"
            "/nba date 1126：按美国日期查询 11 月 26 日全部比赛\n"
            "/nba date 20261126：按完整日期查询\n"
            "/nba team Lakers：查询指定球队的比赛\n"
            "/nba help：查看帮助"
        )

    def latest_result(self):
        today = date.today()
        failed_requests = 0
        for offset in range(0, 31):
            target = today - timedelta(days=offset)
            events = self._events(target)
            if events is None:
                failed_requests += 1
                continue
            completed = [event for event in events if self._completed(event)]
            if completed:
                return self._format_events(target, completed, "最近一次有最终比分")
        if failed_requests == 31:
            return "NBA 接口暂时无法连接，请稍后重试。"
        return "最近 30 天没有找到已结束的 NBA 比赛。"

    def _team_result(self, keyword):
        keyword = keyword.lower()
        for offset in range(0, 31):
            target = date.today() - timedelta(days=offset)
            events = self._events(target)
            if events is None:
                continue
            matched = []
            for event in events:
                text = event.get("name", "").lower()
                competitors = self._competitors(event)
                names = " ".join(str(c.get("team", {}).get("displayName", "")) for c in competitors).lower()
                abbreviations = " ".join(str(c.get("team", {}).get("abbreviation", "")) for c in competitors).lower()
                if keyword in text or keyword in names or keyword == abbreviations:
                    matched.append(event)
            if matched:
                return self._format_events(target, matched, f"球队：{keyword}")
        return f"最近 30 天没有找到包含“{keyword}”的 NBA 比赛。"

    def _events(self, target):
        for attempt in range(3):
            try:
                response = self.session.get(
                    f"{self.BASE_URL}/nba-scoreboard-by-date",
                    params={"date": target.strftime("%Y%m%d")},
                    timeout=config.SEARCH_TIMEOUT,
                )
                response.raise_for_status()
                return (response.json().get("response") or {}).get("Events") or []
            except Exception:
                if attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
        return None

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

    @classmethod
    def _format_events(cls, target, events, label=""):
        if not events:
            return f"美国时间 {target.isoformat()} 没有 NBA 比赛。"
        lines = [f"NBA 美国时间 {target.isoformat()}" + (f"（{label}）" if label else "") + "："]
        for event in events:
            status = ((event.get("status") or {}).get("type") or {})
            detail = status.get("detail") or status.get("shortDetail") or "状态未知"
            detail = {"Final": "已结束", "Scheduled": "未开始", "In Progress": "进行中"}.get(detail, detail)
            competitors = cls._competitors(event)
            teams = []
            for competitor in competitors:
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
