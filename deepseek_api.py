import re

from openai import OpenAI

import config
from app_logging import safe_text


class DeepSeekAPI:
    """DeepSeek API 客户端。"""

    def __init__(self):
        self.clients = {
            "deepseek": OpenAI(
                api_key=config.DEEPSEEK_API_KEY,
                base_url="https://api.deepseek.com",
                timeout=30.0,
                max_retries=0,
            ),
            "xiaomimimo": OpenAI(
                api_key=config.MIMO_API_KEY or "missing-mimo-key",
                base_url=config.MIMO_BASE_URL,
                timeout=30.0,
                max_retries=0,
            ),
            "kimi": OpenAI(
                api_key=config.MOONSHOT_API_KEY or "missing-moonshot-key",
                base_url="https://api.moonshot.cn/v1",
                # Kimi 新模型（k3 系列）是推理模型，先出思维链再出正文，慢一些
                timeout=45.0,
                max_retries=0,
            ),
            "maas": OpenAI(
                api_key=config.MAAS_API_KEY or "missing-maas-key",
                base_url=config.MAAS_BASE_URL,
                timeout=30.0,
                max_retries=0,
            ),
        }
        self.provider = "deepseek"

    def switch(self, provider: str) -> str:
        if provider not in self.clients:
            raise ValueError("不支持的模型：" + provider)
        if provider == "xiaomimimo" and not config.MIMO_API_KEY:
            raise RuntimeError("缺少 MIMO_API_KEY")
        if provider == "kimi" and not config.MOONSHOT_API_KEY:
            raise RuntimeError("缺少 MOONSHOT_API_KEY")
        if provider == "maas" and not config.MAAS_API_KEY:
            raise RuntimeError("缺少 MAAS_API_KEY")
        self.provider = provider
        return self.provider

    def current_provider(self) -> str:
        return self.provider

    def _model(self) -> str:
        return (
            config.DEEPSEEK_MODEL
            if self.provider == "deepseek"
            else config.MIMO_MODEL
            if self.provider == "xiaomimimo"
            else config.MAAS_MODEL
            if self.provider == "maas"
            else config.KIMI_MODEL
        )

    def _client(self):
        return self.clients[self.provider]

    def _temperature(self, default: float) -> float:
        return 1.0 if self.provider == "kimi" else default

    def _extra_args(self) -> dict:
        """Kimi 的推理模型会先花 token 思考，必须给足预算，否则正文为空。"""
        if self.provider == "kimi":
            return {"max_tokens": 2048}
        return {}

    @staticmethod
    def _clean_reply(content: str) -> str:
        """移除模型误输出的工具调用过程，只保留给用户看的正文。"""
        text = safe_text(content).strip()
        if not text:
            return ""

        # 部分模型会把工具调用协议当成普通文本输出。
        text = re.sub(
            r"<tool_call>.*?</tool_call>",
            "",
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        text = re.sub(
            r"<\|(?:tool_call|tool|function_call)[^>]*\|>.*?"
            r"<\|(?:end_tool_call|end_tool|end_function_call)[^>]*\|>",
            "",
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        return text.strip()

    def chat(
        self,
        messages: list[dict],
    ) -> str:
        """根据聊天上下文生成回复。"""

        # 历史接口或模型上下文偶尔会带入非法 Unicode surrogate，
        # requests/OpenAI 在 UTF-8 编码时会直接报错。
        messages = [
            {
                **message,
                "content": safe_text(message.get("content", "")),
            }
            for message in messages
        ]

        print(f"正在请求 {self.provider}...")

        try:
            response = self._client().chat.completions.create(
                model=self._model(),
                messages=messages,
                stream=False,
                temperature=self._temperature(0.7),
                **self._extra_args(),
            )
        except Exception as exc:
            raise RuntimeError(
                self._explain_error(exc)
            ) from exc

        content = self._clean_reply(response.choices[0].message.content or "")

        # 如果模型只返回了工具调用，没有任何可展示正文，禁止把协议内容
        # 发给用户；补充一次明确的纯文本要求，让模型重新生成答案。
        if not content:
            retry_messages = messages + [
                {
                    "role": "system",
                    "content": (
                        "刚才的输出包含内部工具调用过程。请不要调用工具，"
                        "不要输出 tool_call、function_call、XML 或 JSON 协议，"
                        "只直接用普通纯文本回答用户最后一个问题。"
                    ),
                }
            ]
            retry_response = self._client().chat.completions.create(
                model=self._model(),
                messages=retry_messages,
                stream=False,
                temperature=self._temperature(0.7),
                **self._extra_args(),
            )
            content = self._clean_reply(
                retry_response.choices[0].message.content or ""
            )

        if not content:
            raise RuntimeError(
                f"{self.provider} 没有返回有效内容"
            )

        return content

    def _explain_error(self, exc: Exception) -> str:
        """把常见上游报错翻成人能看懂的一句话。"""
        text = str(exc)
        model = self._model()
        if "invalid temperature" in text:
            return (
                f"{self.provider} 请求失败: 模型 {model} 只接受 temperature=1，"
                "已按该限制发送，请检查是否被代理改写"
            )
        if "429" in text or "rate limit" in text.lower():
            return (
                f"{self.provider} 请求失败: 模型 {model} 被限流或额度用尽"
                "（429），过一会儿再试或换个模型"
            )
        if "model" in text and ("not found" in text or "does not exist" in text):
            return (
                f"{self.provider} 请求失败: 模型 {model} 不存在，"
                "检查 KIMI_MODEL 配置（目前可用 kimi-k3）"
            )
        return f"{self.provider} 请求失败: {exc}"

    def _legacy_chat_removed(self):
        """保留类结构兼容性；实际请求逻辑见 chat。"""
        return OpenAI(
            api_key=config.DEEPSEEK_API_KEY,
            base_url="https://api.deepseek.com",
            timeout=30.0,
            max_retries=0,
        )

    def summarize(self, existing_summary: str, messages: list[dict]) -> str:
        """将较早的对话压缩为稳定的长期记忆摘要。"""
        material = "\n".join(
            f"{item['role']}: {safe_text(item['content'])}"
            for item in messages
        )
        prompt = (
            "请把下面的聊天内容整理成简洁的长期记忆摘要。\n"
            "只保留用户长期偏好、身份背景、重要事实、未完成事项和明确约定。\n"
            "不要记录密码、密钥等敏感信息；不要猜测；没有内容时写‘暂无长期记忆’。\n"
            "已有摘要：\n"
            f"{safe_text(existing_summary) or '暂无长期记忆'}\n\n"
            "新增聊天：\n"
            f"{material}"
        )
        response = self._client().chat.completions.create(
            model=self._model(),
            messages=[
                {
                    "role": "system",
                    "content": "你是一个严谨的对话记忆整理器，只输出摘要。",
                },
                {"role": "user", "content": prompt},
            ],
            stream=False,
            temperature=self._temperature(0.2),
        )
        content = response.choices[0].message.content
        if not content:
            raise RuntimeError("DeepSeek 没有返回有效摘要")
        return content.strip()
