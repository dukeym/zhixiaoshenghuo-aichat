import unittest
from unittest import mock

import lyrics
from lyrics import LyricsService


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


QQ_LRC = (
    "[ti:孤勇者]\n[ar:陈奕迅]\n"
    "[00:00.00]孤勇者 - 陈奕迅 (Eason Chan)\n"
    "[00:01.00]词：唐恬\n[00:02.00]曲：钱雷\n"
    "[00:03.00]爱你孤身走暗巷\n[00:04.00]爱你不跪的模样\n"
)

NETEASE_LRC = (
    "[00:00.000] 作词 : 唐恬\n[00:00.463] 作曲 : 钱雷\n"
    "[00:01.000] 爱你孤身走暗巷\n[00:02.000] 爱你不跪的模样\n"
)


def qq_song(mid, title, singers):
    return {"mid": mid, "title": title, "singer": [{"name": name} for name in singers]}


def netease_song(song_id, title, artists):
    return {"id": song_id, "name": title, "ar": [{"name": name} for name in artists]}


class ExtractQueryTest(unittest.TestCase):
    def test_command_with_song_and_artist(self):
        self.assertEqual(LyricsService.extract_query("/lyrics 晴天 周杰伦"), "晴天 周杰伦")

    def test_colloquial_prefix_and_suffix(self):
        self.assertEqual(LyricsService.extract_query("给我发一下晴天的歌词"), "晴天")

    def test_book_title_marks(self):
        self.assertEqual(LyricsService.extract_query("《孤勇者》歌词"), "孤勇者")

    def test_explain_shell(self):
        self.assertEqual(LyricsService.extract_query("晴天歌词是什么意思"), "晴天")

    def test_keeps_song_name_starting_with_verb(self):
        self.assertEqual(LyricsService.extract_query("发如雪 歌词"), "发如雪")

    def test_keeps_inside_de(self):
        self.assertEqual(LyricsService.extract_query("我的天空歌词"), "我的天空")


class IntentTest(unittest.TestCase):
    def test_detects_lyrics_request(self):
        self.assertTrue(LyricsService.is_lyrics_request("晴天歌词"))
        self.assertTrue(LyricsService.is_lyrics_request("/lyrics 晴天"))
        self.assertFalse(LyricsService.is_lyrics_request("今天天气怎么样"))

    def test_explain_request(self):
        self.assertTrue(LyricsService.wants_explanation("晴天歌词是什么意思"))
        self.assertFalse(LyricsService.wants_explanation("晴天歌词"))


class ScoreTest(unittest.TestCase):
    def test_original_beats_cover(self):
        original = LyricsService.score_candidate("晴天", ["周杰伦"], "晴天 周杰伦")
        cover = LyricsService.score_candidate("晴天 (原唱 周杰伦)", ["RyaVocal"], "晴天 周杰伦")
        self.assertGreater(original, cover)

    def test_unrelated_title_rejected(self):
        self.assertEqual(
            LyricsService.score_candidate("布拉格广场", ["蔡依林", "周杰伦"], "晴天 周杰伦"),
            -1,
        )

    def test_artist_bonus(self):
        with_artist = LyricsService.score_candidate("起风了", ["周深"], "起风了 周深")
        without = LyricsService.score_candidate("起风了", ["买辣椒也用券"], "起风了 周深")
        self.assertGreater(with_artist, without)

    def test_pick_returns_payload_of_best(self):
        candidates = [
            ("晴天 (女声版)", ["某某"], "cover"),
            ("晴天", ["周杰伦"], "original"),
        ]
        self.assertEqual(LyricsService.pick(candidates, "晴天 周杰伦"), "original")

    def test_pick_none_when_nothing_matches(self):
        self.assertIsNone(LyricsService.pick([("无关歌曲", ["某人"], "x")], "晴天"))


class CleanLyricTest(unittest.TestCase):
    def test_removes_tags_credits_and_title_line(self):
        body = LyricsService.clean_lyric(QQ_LRC, "孤勇者")
        self.assertEqual(body, "爱你孤身走暗巷\n爱你不跪的模样")

    def test_removes_netease_credits(self):
        body = LyricsService.clean_lyric(NETEASE_LRC, "孤勇者")
        self.assertEqual(body, "爱你孤身走暗巷\n爱你不跪的模样")

    def test_drops_production_credits(self):
        raw = "和声编写 : 周杰伦\n录音工程 : 杨瑞代\n故事的小黄花\n"
        self.assertEqual(LyricsService.clean_lyric(raw, "晴天"), "故事的小黄花")

    def test_keeps_duet_labels(self):
        raw = "男：爱你孤身走暗巷\n女：爱你不跪的模样\n"
        self.assertEqual(
            LyricsService.clean_lyric(raw, "孤勇者"), "男：爱你孤身走暗巷\n女：爱你不跪的模样"
        )


class FetchTest(unittest.TestCase):
    def _service(self):
        return LyricsService(timeout=1)

    def test_qq_success(self):
        def fake_get(url, **kwargs):
            if url == lyrics.QQ_SEARCH:
                return FakeResponse(
                    {"data": {"song": {"list": [qq_song("MID1", "孤勇者", ["陈奕迅"])]}}}
                )
            if url == lyrics.QQ_LYRIC:
                return FakeResponse({"lyric": QQ_LRC})
            raise AssertionError(url)

        with mock.patch.object(lyrics.requests, "get", side_effect=fake_get):
            text = self._service().fetch("孤勇者 歌词")
        self.assertTrue(text.startswith("《孤勇者》 - 陈奕迅"))
        self.assertIn("爱你孤身走暗巷", text)
        self.assertNotIn("词：", text)

    def test_falls_back_to_netease(self):
        def fake_get(url, **kwargs):
            if url == lyrics.QQ_SEARCH:
                raise RuntimeError("qq down")
            if url == lyrics.NETEASE_LYRIC:
                return FakeResponse({"lrc": {"lyric": NETEASE_LRC}})
            raise AssertionError(url)

        def fake_post(url, **kwargs):
            if url == lyrics.NETEASE_SEARCH:
                return FakeResponse(
                    {"result": {"songs": [netease_song(1901371647, "孤勇者", ["陈奕迅"])]}}
                )
            raise AssertionError(url)

        with mock.patch.object(lyrics.requests, "get", side_effect=fake_get), \
                mock.patch.object(lyrics.requests, "post", side_effect=fake_post):
            text = self._service().fetch("孤勇者 歌词")
        self.assertIn("爱你孤身走暗巷", text)
        self.assertTrue(text.startswith("《孤勇者》 - 陈奕迅"))

    def test_falls_back_to_lrclib(self):
        def fake_get(url, **kwargs):
            if url == lyrics.QQ_SEARCH:
                raise RuntimeError("qq down")
            if url == lyrics.LRCLIB_SEARCH:
                return FakeResponse(
                    [
                        {
                            "trackName": "孤勇者",
                            "artistName": "陈奕迅",
                            "plainLyrics": "爱你孤身走暗巷\n爱你不跪的模样",
                            "instrumental": False,
                        }
                    ]
                )
            raise AssertionError(url)

        def fake_post(url, **kwargs):
            raise RuntimeError("netease down")

        with mock.patch.object(lyrics.requests, "get", side_effect=fake_get), \
                mock.patch.object(lyrics.requests, "post", side_effect=fake_post):
            text = self._service().fetch("孤勇者 歌词")
        self.assertIn("爱你孤身走暗巷", text)

    def test_instrumental_from_netease(self):
        def fake_get(url, **kwargs):
            if url == lyrics.QQ_SEARCH:
                raise RuntimeError("qq down")
            if url == lyrics.NETEASE_LYRIC:
                return FakeResponse({"nolyric": True})
            raise AssertionError(url)

        def fake_post(url, **kwargs):
            return FakeResponse(
                {"result": {"songs": [netease_song(1, "纯音乐", ["某人"])]}}
            )

        with mock.patch.object(lyrics.requests, "get", side_effect=fake_get), \
                mock.patch.object(lyrics.requests, "post", side_effect=fake_post):
            text = self._service().fetch("纯音乐 歌词")
        self.assertEqual(text, "《纯音乐》是纯音乐，没有歌词。")

    def test_not_found_returns_none(self):
        def fake_get(url, **kwargs):
            if url == lyrics.QQ_SEARCH:
                return FakeResponse({"data": {"song": {"list": []}}})
            return FakeResponse([])

        def fake_post(url, **kwargs):
            return FakeResponse({"result": {"songs": []}})

        with mock.patch.object(lyrics.requests, "get", side_effect=fake_get), \
                mock.patch.object(lyrics.requests, "post", side_effect=fake_post):
            self.assertIsNone(self._service().fetch("找不到的歌歌词"))

    def test_empty_query_returns_usage(self):
        self.assertIn("用法", self._service().fetch("/lyrics"))

    def test_truncates_long_lyrics(self):
        body = "\n".join(f"第{i}行" for i in range(1000))
        text = LyricsService.format("长歌", "某人", body, max_length=100)
        self.assertIn("已截断", text)
        self.assertLess(len(text), 200)


if __name__ == "__main__":
    unittest.main()
