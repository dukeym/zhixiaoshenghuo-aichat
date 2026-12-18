"""Kimi（Moonshot）通道的回归测试：模型名、推理预算、报错翻译。

不联网，用假 client 顶替 OpenAI 客户端。
"""

import unittest

import config
import deepseek_api


class FakeCompletions:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeClient:
    def __init__(self, replies):
        self.completions = FakeCompletions(replies)
        self.chat = self


class Message:
    def __init__(self, content, reasoning=""):
        self.content = content
        self.reasoning_content = reasoning


class Choice:
    def __init__(self, content, finish_reason="stop"):
        self.message = Message(content)
        self.finish_reason = finish_reason


class Response:
    def __init__(self, content):
        self.choices = [Choice(content)]


class KimiChatTest(unittest.TestCase):
    def make_api(self, replies):
        api = deepseek_api.DeepSeekAPI()
        fake = FakeClient(replies)
        api.provider = "kimi"
        api.clients["kimi"] = fake
        return api, fake

    def test_uses_configured_model_and_temperature(self):
        api, fake = self.make_api([Response("我是 Kimi")])
        self.assertEqual(api.chat([{"role": "user", "content": "你好"}]), "我是 Kimi")
        call = fake.completions.calls[0]
        self.assertEqual(call["model"], config.KIMI_MODEL)
        self.assertEqual(call["temperature"], 1.0)

    def test_gives_reasoning_models_enough_budget(self):
        """k3 先出思维链，不给 max_tokens 会被思考吃光、正文为空。"""
        api, fake = self.make_api([Response("好的")])
        api.chat([{"role": "user", "content": "你好"}])
        self.assertGreaterEqual(fake.completions.calls[0]["max_tokens"], 1024)

    def test_empty_reply_retries_once(self):
        api, fake = self.make_api([Response(""), Response("重试后的正文")])
        reply = api.chat([{"role": "user", "content": "你好"}])
        self.assertEqual(reply, "重试后的正文")
        self.assertEqual(len(fake.completions.calls), 2)
        retry_messages = fake.completions.calls[1]["messages"]
        self.assertIn("不要调用工具", retry_messages[-1]["content"])

    def test_empty_reply_twice_raises(self):
        api, _ = self.make_api([Response(""), Response("")])
        with self.assertRaises(RuntimeError) as ctx:
            api.chat([{"role": "user", "content": "你好"}])
        self.assertIn("没有返回有效内容", str(ctx.exception))

    def test_rate_limit_message_is_readable(self):
        api, _ = self.make_api([RuntimeError("Error code: 429 - rate limit exceeded")])
        with self.assertRaises(RuntimeError) as ctx:
            api.chat([{"role": "user", "content": "你好"}])
        text = str(ctx.exception)
        self.assertIn("限流", text)
        self.assertIn(config.KIMI_MODEL, text)

    def test_unknown_model_message_points_at_config(self):
        api, _ = self.make_api([RuntimeError("Error code: 404 - model not found")])
        with self.assertRaises(RuntimeError) as ctx:
            api.chat([{"role": "user", "content": "你好"}])
        self.assertIn("KIMI_MODEL", str(ctx.exception))

    def test_other_providers_send_no_max_tokens(self):
        api = deepseek_api.DeepSeekAPI()
        fake = FakeClient([Response("deepseek 回复")])
        api.provider = "deepseek"
        api.clients["deepseek"] = fake
        api.chat([{"role": "user", "content": "你好"}])
        self.assertNotIn("max_tokens", fake.completions.calls[0])


if __name__ == "__main__":
    unittest.main()
