# -*- coding: utf-8 -*-
"""OpenAI 兼容 LLM 客户端（stdlib urllib 实现，零第三方依赖）。

支持 DeepSeek / 通义 / 智谱 等兼容 /chat/completions 的端点。
核心能力：
  chat(messages)                 纯对话
  chat_with_tools(messages,tools) 带 Function Calling 的对话，返回 (content, tool_calls)

本平台不提供离线模拟模型：未配置 API Key 时 get_llm() 直接抛出 LLMError，
由调用方（编排器 / 接口层）转成明确的"请先接入大模型"提示。
"""
import json
import time
import urllib.error
import urllib.request

from . import config


class LLMError(Exception):
    """LLM 调用失败。"""


class BaseLLM:
    """LLM 客户端基类。"""

    def chat(self, messages, temperature=None, max_tokens=None):
        raise NotImplementedError

    def chat_with_tools(self, messages, tools, tool_choice="auto",
                        temperature=None, max_tokens=None):
        """返回 (content, tool_calls)。tool_calls 为 list，
        每项 {"id","function":{"name","arguments"(json str)}}。"""
        raise NotImplementedError


class OpenAICompatLLM(BaseLLM):
    """直连 OpenAI 兼容 /chat/completions 端点。"""

    def __init__(self, cfg=None):
        self.cfg = cfg or config.get_config()

    RETRY_CODES = (429, 500, 502, 503)  # 限流与网关类错误：可重试

    def _post(self, payload: dict) -> dict:
        """POST /chat/completions，超时/网络抖动/限流类错误自动重试一次。

        单次请求受 cfg["timeout"]（默认 120s）硬超时约束；重试仅一次、
        间隔 2s，避免既拖垮运行又放大故障。4xx 业务错误不重试。
        """
        url = self.cfg["base_url"].rstrip("/") + "/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for attempt in (1, 2):
            req = urllib.request.Request(url, data=body, method="POST", headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.cfg['api_key']}",
            })
            try:
                with urllib.request.urlopen(req, timeout=self.cfg["timeout"]) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "ignore")[:500]
                if e.code in self.RETRY_CODES and attempt == 1:
                    time.sleep(2)
                    continue
                raise LLMError(f"HTTP {e.code}: {detail}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                reason = getattr(e, "reason", None) or e
                if attempt == 1:
                    time.sleep(2)
                    continue
                raise LLMError(f"网络错误: {reason}") from e
        raise LLMError("重试后仍失败")  # 理论上不可达，防御性兜底

    def _base_payload(self, messages, temperature, max_tokens):
        return {
            "model": self.cfg["model"],
            "messages": messages,
            "temperature": self.cfg["temperature"]
                if temperature is None else temperature,
            "top_p": self.cfg["top_p"],
            "max_tokens": self.cfg["max_tokens"]
                if max_tokens is None else max_tokens,
        }

    def chat(self, messages, temperature=None, max_tokens=None):
        data = self._post(self._base_payload(messages, temperature, max_tokens))
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as e:
            raise LLMError(f"响应结构异常: {json.dumps(data)[:300]}") from e

    def chat_with_tools(self, messages, tools, tool_choice="auto",
                        temperature=None, max_tokens=None):
        payload = self._base_payload(messages, temperature, max_tokens)
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice
        data = self._post(payload)
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError) as e:
            raise LLMError(f"响应结构异常: {json.dumps(data)[:300]}") from e
        content = msg.get("content")
        raw_calls = msg.get("tool_calls") or []
        tool_calls = []
        for tc in raw_calls:
            fn = tc.get("function", {})
            tool_calls.append({
                "id": tc.get("id", ""),
                "type": "function",
                "function": {
                    "name": fn.get("name", ""),
                    "arguments": fn.get("arguments", "{}"),
                },
            })
        return content, tool_calls


def get_llm() -> BaseLLM:
    """工厂：返回真实客户端；未接入大模型时抛出 LLMError。"""
    cfg = config.get_config()
    if not cfg["llm_ready"]:
        raise LLMError("尚未接入大模型：请在「设置」中填写 API Key 并保存后再运行")
    return OpenAICompatLLM(cfg)
