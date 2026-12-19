"""联网搜索（web_search）的单元测试：日期补全、time_window、日期提取排序、兜底重试。"""

import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import config
from web_search import WebSearch


FIXED_NOW = datetime(2026, 12, 19, 9, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


class WebSearchFreshnessTest(unittest.TestCase):
    def setUp(self):
        self.search = WebSearch()

    def test_build_query_appends_current_year_month_for_fresh_query(self):
        with mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW):
            self.assertEqual(
                WebSearch._build_query("最新科技新闻"),
                "最新科技新闻 2026年12月",
            )
            self.assertEqual(
                WebSearch._build_query("iPhone 17 价格"),
                "iPhone 17 价格 2026年",
            )

    def test_build_query_keeps_explicit_year_and_timeless_query(self):
        with mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW):
            self.assertEqual(
                WebSearch._build_query("2025年高考分数线"),
                "2025年高考分数线",
            )
            self.assertEqual(
                WebSearch._build_query("牛顿第二定律"),
                "牛顿第二定律",
            )

    def test_time_window_ranges(self):
        with mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW):
            self.assertEqual(
                WebSearch._get_time_window("今天的新闻"),
                {"start": "2026-12-16", "end": "2026-12-19"},
            )
            self.assertEqual(
                WebSearch._get_time_window("本周科技动态"),
                {"start": "2026-12-12", "end": "2026-12-19"},
            )
            self.assertEqual(
                WebSearch._get_time_window("本月政策"),
                {"start": "2026-11-18", "end": "2026-12-19"},
            )
            self.assertEqual(
                WebSearch._get_time_window("最新价格"),
                {"start": "2026-09-20", "end": "2026-12-19"},
            )
            self.assertIsNone(WebSearch._get_time_window("2025年发生了什么"))
            self.assertIsNone(WebSearch._get_time_window("勾股定理"))

    def test_kimi_pro_sends_time_window_and_sorts_newest_first(self):
        fake_results = [
            {
                "title": "旧文章",
                "snippet": "2025年发布的消息",
                "url": "https://example.com/old",
                "date": "2025-11-01",
            },
            {
                "title": "无日期文章",
                "snippet": "没有发布时间",
                "url": "https://example.com/none",
            },
            {
                "title": "新文章",
                "snippet": "今天刚发布",
                "url": "https://example.com/new",
                "published_at": "2026-12-18T10:00:00Z",
            },
        ]
        captured = {}

        def fake_call(endpoint, payload):
            captured["endpoint"] = endpoint
            captured["payload"] = payload
            return fake_results

        with mock.patch.object(config, "MOONSHOT_API_KEY", "test-key"), \
             mock.patch.object(config, "SEARCH_MAX_RESULTS", 3), \
             mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW), \
             mock.patch.object(self.search, "_call_kimi", side_effect=fake_call):
            output = self.search._kimi_search("最新科技新闻", "kimi_pro")

        self.assertEqual(captured["endpoint"], "search_pro")
        self.assertEqual(
            captured["payload"]["time_window"],
            {"start": "2026-09-20", "end": "2026-12-19"},
        )
        self.assertIn("日期：2026-12-18", output)
        self.assertLess(output.index("新文章"), output.index("旧文章"))
        self.assertLess(output.index("旧文章"), output.index("无日期文章"))

    def test_kimi_pro_retries_without_time_window_when_empty(self):
        calls = []

        def fake_call(endpoint, payload):
            calls.append(dict(payload))
            if "time_window" in payload:
                return []
            return [{"title": "兜底结果", "snippet": "内容", "url": "https://example.com/f"}]

        with mock.patch.object(config, "MOONSHOT_API_KEY", "test-key"), \
             mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW), \
             mock.patch.object(self.search, "_call_kimi", side_effect=fake_call):
            output = self.search._kimi_search("最新冷门消息", "kimi_pro")

        self.assertEqual(len(calls), 2)
        self.assertIn("time_window", calls[0])
        self.assertNotIn("time_window", calls[1])
        self.assertIn("兜底结果", output)

    def test_kimi_basic_does_not_send_time_window(self):
        captured = {}

        def fake_call(endpoint, payload):
            captured["endpoint"] = endpoint
            captured["payload"] = payload
            return []

        with mock.patch.object(config, "MOONSHOT_API_KEY", "test-key"), \
             mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW), \
             mock.patch.object(self.search, "_call_kimi", side_effect=fake_call):
            self.search._kimi_search("今天的新闻", "kimi_basic")

        self.assertEqual(captured["endpoint"], "search")
        self.assertNotIn("time_window", captured["payload"])

    def test_hot_search_uses_preferred_platform_and_falls_back(self):
        with mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW), \
             mock.patch.object(WebSearch, "_fetch_weibo_hot", return_value=[]), \
             mock.patch.object(WebSearch, "_fetch_baidu_hot", return_value=["百度热点1", "百度热点2"]):
            output = self.search.hot_search("查一下最近热搜")
        self.assertIn("百度热搜（12-19 09:10）", output)
        self.assertIn("1. 百度热点1", output)
        self.assertIn("2. 百度热点2", output)

    def test_hot_search_bilibili_and_all(self):
        with mock.patch.object(WebSearch, "_now", return_value=FIXED_NOW), \
             mock.patch.object(WebSearch, "_fetch_weibo_hot", return_value=["微博A"]), \
             mock.patch.object(WebSearch, "_fetch_baidu_hot", return_value=["百度B"]), \
             mock.patch.object(WebSearch, "_fetch_toutiao_hot", return_value=["头条C"]), \
             mock.patch.object(WebSearch, "_fetch_bilibili_hot", return_value=["B站D"]):
            single = self.search.hot_search("b站热搜")
            self.assertIn("B站热搜", single)
            self.assertIn("1. B站D", single)

            combined = self.search.hot_search("all")
            for title in ("微博A", "百度B", "头条C", "B站D"):
                self.assertIn(title, combined)


if __name__ == "__main__":
    unittest.main()
