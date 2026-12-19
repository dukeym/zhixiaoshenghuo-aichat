"""联网搜索（web_search）的单元测试：日期补全、time_window、日期提取排序、兜底重试。"""

import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import config
import web_search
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


class ExaSearchTest(unittest.TestCase):
    def setUp(self):
        self.search = WebSearch()
        for name, value in (
            ("EXA_API_KEY", "exa-test-key"),
            ("EXA_SEARCH_TYPE", "auto"),
            ("SEARCH_MAX_RESULTS", 3),
            ("SEARCH_SNIPPET_MAX_LENGTH", 100),
            ("SEARCH_TIMEOUT", 8),
        ):
            patcher = mock.patch.object(config, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _response(payload):
        response = mock.Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = payload
        return response

    def test_missing_key_returns_empty(self):
        with mock.patch.object(config, "EXA_API_KEY", ""):
            self.assertEqual(self.search._exa_search("邯郸天气"), "")

    def test_formats_results_with_date(self):
        payload = {
            "results": [
                {
                    "title": "邯郸天气",
                    "url": "https://example.com/weather",
                    "publishedDate": "2026-12-18T02:00:00Z",
                    "text": "今日多云，气温 2 到 9 度。",
                }
            ]
        }
        with mock.patch.object(
            web_search.requests, "post", return_value=self._response(payload)
        ) as post:
            output = self.search._exa_search("邯郸天气")

        self.assertIn("1. 邯郸天气", output)
        self.assertIn("日期：2026-12-18", output)
        self.assertIn("摘要：今日多云", output)
        self.assertIn("来源：https://example.com/weather", output)
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["type"], "auto")
        self.assertGreaterEqual(body["numResults"], 5)
        self.assertEqual(
            post.call_args.kwargs["headers"]["x-api-key"], "exa-test-key"
        )
        self.assertEqual(post.call_args.args[0], "https://api.exa.ai/search")

    def test_http_error_returns_empty(self):
        with mock.patch.object(
            web_search.requests, "post", side_effect=RuntimeError("boom")
        ):
            self.assertEqual(self.search._exa_search("邯郸天气"), "")

    def test_routes_to_exa_provider(self):
        with mock.patch.object(
            self.search, "_exa_search", return_value="exa 结果"
        ) as exa:
            self.assertEqual(self.search._dispatch_search("天气", "exa"), "exa 结果")
        exa.assert_called_once_with("天气")

    def test_fallback_used_when_primary_empty(self):
        with mock.patch.object(config, "SEARCH_PROVIDER", "kimi_pro"), \
             mock.patch.object(config, "SEARCH_FALLBACK_PROVIDER", "exa"), \
             mock.patch.object(self.search, "_kimi_search", return_value=""), \
             mock.patch.object(self.search, "_exa_search", return_value="exa 兜底结果") as exa, \
             mock.patch.object(web_search.runtime_switches, "is_on", return_value=True), \
             mock.patch.object(web_search.WebSearch, "_looks_like_sports", return_value=False), \
             mock.patch.object(web_search.WebSearch, "_looks_like_hot_search", return_value=False), \
             mock.patch.object(web_search.WebSearch, "_local_weather", return_value=""):
            self.assertEqual(self.search.maybe_search("邯郸天气"), "exa 兜底结果")
        exa.assert_called_once()

    def test_no_fallback_when_primary_ok(self):
        with mock.patch.object(config, "SEARCH_PROVIDER", "kimi_pro"), \
             mock.patch.object(config, "SEARCH_FALLBACK_PROVIDER", "exa"), \
             mock.patch.object(self.search, "_kimi_search", return_value="kimi 结果"), \
             mock.patch.object(self.search, "_exa_search") as exa, \
             mock.patch.object(web_search.runtime_switches, "is_on", return_value=True), \
             mock.patch.object(web_search.WebSearch, "_looks_like_sports", return_value=False), \
             mock.patch.object(web_search.WebSearch, "_looks_like_hot_search", return_value=False), \
             mock.patch.object(web_search.WebSearch, "_local_weather", return_value=""):
            self.assertEqual(self.search.maybe_search("邯郸天气"), "kimi 结果")
        exa.assert_not_called()


class LocalWeatherRoutingTest(unittest.TestCase):
    def setUp(self):
        self.search = WebSearch()

    def _run(self, query, weather_return="邯郸天气\n当前 -1°C，多云", weather_error=None):
        close = mock.Mock()
        if weather_error:
            close.side_effect = weather_error
        else:
            close.return_value = weather_return
        dispatch = mock.Mock(return_value="")
        with mock.patch("weather.WeatherService") as service_cls, \
             mock.patch.object(config, "SEARCH_FALLBACK_PROVIDER", ""), \
             mock.patch.object(web_search.runtime_switches, "is_on", return_value=True), \
             mock.patch.object(self.search, "_dispatch_search", dispatch):
            service_cls.return_value.forecast = close
            service_cls.return_value.hourly_forecast = close
            service_cls.return_value.forecast_days = close
            service_cls.return_value.forecast_date = close
            output = self.search.maybe_search(query)
        return output, dispatch, close

    def test_weather_goes_local_not_search(self):
        output, dispatch, _ = self._run("邯郸今天天气怎么样")
        self.assertIn("当前 -1°C", output)
        dispatch.assert_not_called()

    def test_hourly_and_seven_day_variants(self):
        _, _, close = self._run("未来12小时天气", weather_return="逐小时")
        close.assert_called_once()
        _, _, close = self._run("未来7天天气", weather_return="7天")
        close.assert_called_once()
        _, _, close = self._run("12月22日天气", weather_return="指定日")
        close.assert_called_once()

    def test_non_weather_skips_local_weather(self):
        with mock.patch("weather.WeatherService") as service_cls, \
             mock.patch.object(web_search.runtime_switches, "is_on", return_value=True), \
             mock.patch.object(self.search, "_dispatch_search", return_value="搜索") as dispatch:
            output = self.search.maybe_search("明天有什么新闻")
        self.assertEqual(output, "搜索")
        service_cls.assert_not_called()

    def test_local_weather_failure_falls_back_to_search(self):
        output, dispatch, _ = self._run(
            "邯郸天气", weather_error=RuntimeError("open-meteo 挂了")
        )
        dispatch.assert_called_once()
        self.assertEqual(output, "")


if __name__ == "__main__":
    unittest.main()
