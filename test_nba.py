import unittest
from datetime import date

import config
import nba


def make_event(day, away, home, away_score, home_score, completed=True, utc="23:00"):
    """构造一条和 ESPN 记分牌结构一致的事件。"""
    status = "Final" if completed else "Scheduled"
    return {
        "name": f"{away} at {home}",
        "date": f"{day}T{utc}:00Z",
        "status": {"type": {"completed": completed, "detail": status}},
        "competitions": [
            {
                "competitors": [
                    {
                        "homeAway": "away",
                        "score": away_score,
                        "team": {"displayName": away, "abbreviation": away[:3].upper()},
                    },
                    {
                        "homeAway": "home",
                        "score": home_score,
                        "team": {"displayName": home, "abbreviation": home[:3].upper()},
                    },
                ]
            }
        ],
    }


class FakeNBA(nba.NBAService):
    """把网络请求换成固定数据。"""

    def __init__(self, events=None, unreachable=False):
        super().__init__()
        self._events_data = events or []
        self._unreachable = unreachable
        self.requests = []

    def _fetch_espn(self, dates):
        self.requests.append(dates)
        return None if self._unreachable else self._events_data

    def _events_rapidapi(self, target):
        return None


class NBATest(unittest.TestCase):
    def setUp(self):
        self.today = date.today().isoformat()

    def test_latest_result_picks_newest_completed_day(self):
        events = [
            make_event("2026-12-17", "Portland Trail Blazers", "Indiana Pacers", "108", "100"),
            make_event("2026-12-18", "Boston Celtics", "Miami Heat", "99", "105"),
            make_event("2026-12-19", "Utah Jazz", "Denver Nuggets", "0", "0", completed=False),
        ]
        service = FakeNBA(events)
        text = service.latest_result()
        self.assertIn("2026-12-18", text)
        self.assertIn("凯尔特人", text)
        self.assertIn("热火", text)
        self.assertNotIn("爵士", text)
        self.assertEqual(len(service.requests), 1)

    def test_latest_result_without_completed_games(self):
        service = FakeNBA([make_event("2026-12-19", "Utah Jazz", "Denver Nuggets", "0", "0", completed=False)])
        self.assertIn("没有找到已结束", service.latest_result())

    def test_unreachable_api(self):
        service = FakeNBA(unreachable=True)
        self.assertIn("暂时无法连接", service.latest_result())
        self.assertIn("暂时无法连接", service.query("team lakers"))

    def test_team_match_by_name(self):
        events = [
            make_event("2026-12-15", "Los Angeles Lakers", "Golden State Warriors", "110", "120"),
            make_event("2026-12-17", "Boston Celtics", "Miami Heat", "99", "105"),
        ]
        text = FakeNBA(events).query("team lakers")
        self.assertIn("湖人", text)
        self.assertIn("勇士", text)
        self.assertNotIn("凯尔特人", text)

    def test_team_match_by_abbreviation(self):
        events = [make_event("2026-12-15", "Los Angeles Lakers", "Golden State Warriors", "110", "120")]
        text = FakeNBA(events).query("team LOS")
        self.assertIn("湖人", text)

    def test_team_not_found(self):
        service = FakeNBA([make_event("2026-12-15", "Boston Celtics", "Miami Heat", "99", "105")])
        self.assertIn("没有找到包含", service.query("team lakers"))

    def test_date_query(self):
        events = [make_event("2026-11-26", "Denver Nuggets", "Utah Jazz", "120", "110")]
        text = FakeNBA(events).query("date 1126")
        self.assertIn("掘金", text)
        self.assertIn("爵士", text)

    def test_event_day_uses_us_eastern(self):
        event = make_event("2026-12-18", "A", "B", "1", "2", utc="04:00")
        self.assertEqual(nba.NBAService._event_day(event).isoformat(), "2026-12-17")

    def test_bad_date_rejected(self):
        service = FakeNBA([])
        self.assertIn("日期格式错误", service.query("date 1234567"))

    def test_no_key_still_works_with_espn(self):
        original = config.RAPIDAPI_NBA_KEY
        config.RAPIDAPI_NBA_KEY = ""
        try:
            events = [make_event(self.today, "Boston Celtics", "Miami Heat", "99", "105")]
            self.assertIn("凯尔特人", FakeNBA(events).query(""))
        finally:
            config.RAPIDAPI_NBA_KEY = original


if __name__ == "__main__":
    unittest.main()
