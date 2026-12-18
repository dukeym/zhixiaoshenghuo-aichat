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
    """把网络请求换成按日期给好的固定数据。"""

    def __init__(self, by_day=None, unreachable=False, today=date(2026, 12, 18), tsdb_recent=None):
        super().__init__()
        self.by_day = by_day or {}
        self._unreachable = unreachable
        self._today = today
        self._tsdb_data = tsdb_recent
        self.day_calls = []

    def _us_today(self):
        return self._today

    def _day_events(self, target):
        self.day_calls.append(target)
        if self._unreachable:
            return None
        return list(self.by_day.get(target, []))

    def _tsdb_recent(self):
        return self._tsdb_data


class NBATest(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 18)

    def test_latest_result_returns_all_games_of_latest_day(self):
        games = [
            make_event("2026-12-18", "Portland Trail Blazers", "Indiana Pacers", "108", "100"),
            make_event("2026-12-18", "Philadelphia 76ers", "Dallas Mavericks", "111", "108"),
            make_event("2026-12-18", "Denver Nuggets", "Atlanta Hawks", "115", "122"),
        ]
        service = FakeNBA({date(2026, 12, 17): games})
        text = service.latest_result()
        self.assertIn("2026-12-17", text)
        self.assertIn("开拓者", text)
        self.assertIn("76人", text)
        self.assertIn("老鹰", text)
        self.assertEqual(text.count("已结束"), 3)

    def test_latest_result_skips_days_without_finished_games(self):
        by_day = {
            date(2026, 12, 18): [make_event("2026-12-19", "Utah Jazz", "Denver Nuggets", "0", "0", completed=False)],
            date(2026, 12, 17): [make_event("2026-12-17", "Boston Celtics", "Miami Heat", "99", "105")],
        }
        text = FakeNBA(by_day).latest_result()
        self.assertIn("2026-12-17", text)
        self.assertIn("凯尔特人", text)
        self.assertNotIn("爵士", text)

    def test_latest_result_falls_back_to_tsdb(self):
        recent = [make_event("2026-12-18", "Denver Nuggets", "Atlanta Hawks", "115", "122")]
        service = FakeNBA(unreachable=True, tsdb_recent=recent)
        self.assertIn("老鹰", service.latest_result())

    def test_unreachable_api(self):
        service = FakeNBA(unreachable=True)
        self.assertIn("暂时无法连接", service.latest_result())
        self.assertIn("暂时无法连接", service.today_result())
        self.assertIn("暂时无法连接", service.query("team lakers"))
        self.assertIn("暂时无法连接", service.query("date 1217"))

    def test_today_result_shows_scheduled_games(self):
        games = [make_event("2026-12-19", "Charlotte Hornets", "Oklahoma City Thunder", "0", "0", completed=False)]
        text = FakeNBA({self.today: games}).today_result()
        self.assertIn("北京时间", text)
        self.assertIn("黄蜂", text)
        self.assertIn("- : -", text)

    def test_team_match_by_name_across_days(self):
        by_day = {
            date(2026, 12, 17): [make_event("2026-12-17", "Boston Celtics", "Miami Heat", "99", "105")],
            date(2026, 12, 15): [make_event("2026-12-15", "Los Angeles Lakers", "Golden State Warriors", "110", "120")],
        }
        text = FakeNBA(by_day).query("team lakers")
        self.assertIn("湖人", text)
        self.assertIn("勇士", text)
        self.assertNotIn("凯尔特人", text)

    def test_team_match_by_abbreviation(self):
        event = make_event("2026-12-15", "Los Angeles Lakers", "Golden State Warriors", "110", "120")
        event["competitions"][0]["competitors"][0]["team"]["abbreviation"] = "LAL"
        text = FakeNBA({date(2026, 12, 15): [event]}).query("team LAL")
        self.assertIn("湖人", text)

    def test_team_match_by_chinese_name(self):
        games = [make_event("2026-12-18", "Denver Nuggets", "Atlanta Hawks", "115", "122")]
        text = FakeNBA({date(2026, 12, 17): games}).query("team 掘金")
        self.assertIn("掘金", text)
        self.assertIn("老鹰", text)

    def test_team_not_found(self):
        games = [make_event("2026-12-18", "Boston Celtics", "Miami Heat", "99", "105")]
        text = FakeNBA({date(2026, 12, 17): games}).query("team lakers")
        self.assertIn("没有找到包含", text)

    def test_date_query(self):
        games = [make_event("2026-11-27", "Denver Nuggets", "Utah Jazz", "120", "110")]
        text = FakeNBA({date(2026, 11, 26): games}).query("date 1126")
        self.assertIn("掘金", text)
        self.assertIn("爵士", text)

    def test_event_day_uses_us_eastern(self):
        event = make_event("2026-12-18", "A", "B", "1", "2", utc="04:00")
        self.assertEqual(nba.NBAService._event_day(event).isoformat(), "2026-12-17")

    def test_bad_date_rejected(self):
        service = FakeNBA({})
        self.assertIn("日期格式错误", service.query("date 1234567"))

    def test_no_key_still_works_with_espn(self):
        original = config.RAPIDAPI_NBA_KEY
        config.RAPIDAPI_NBA_KEY = ""
        try:
            games = [make_event("2026-12-18", "Boston Celtics", "Miami Heat", "99", "105")]
            self.assertIn("凯尔特人", FakeNBA({date(2026, 12, 17): games}).query(""))
        finally:
            config.RAPIDAPI_NBA_KEY = original

    def test_tsdb_record_normalized(self):
        raw = {
            "strLeague": "NBA",
            "strHomeTeam": "Atlanta Hawks",
            "strAwayTeam": "Denver Nuggets",
            "intHomeScore": "122",
            "intAwayScore": "115",
            "strTimestamp": "2026-12-18T02:00:00",
            "strStatus": "FT",
        }
        event = nba.NBAService._normalize_tsdb(raw)
        self.assertTrue(nba.NBAService._completed(event))
        self.assertEqual(nba.NBAService._event_day(event).isoformat(), "2026-12-17")
        text = nba.NBAService._format_events(nba.NBAService._event_day(event), [event])
        self.assertIn("掘金", text)
        self.assertIn("老鹰", text)
        self.assertIn("已结束", text)

    def test_tsdb_record_without_teams_skipped(self):
        self.assertIsNone(nba.NBAService._normalize_tsdb({"strHomeTeam": "", "strAwayTeam": "X"}))

    def test_help_lists_commands(self):
        self.assertIn("/nba today", nba.NBAService.help())


if __name__ == "__main__":
    unittest.main()
