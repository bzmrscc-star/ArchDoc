"""OpenAI 兼容接口适配器。

适用于 OpenAI / DeepSeek / 通义 / 各类 vLLM、OpenRouter 等兼容端点。
换厂商只需改 base_url 与模型名，业务代码不动。
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx

from ..errors import LLMResponseError, LLMUnavailableError
from .base import LLMClient, LLMResponse, Message


class OpenAICompatClient(LLMClient):
    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key: str,
        timeout: int = 180,
        temperature: float = 0.0,
        max_retries: int = 3,
        enable_thinking: bool = False,
    ):
        super().__init__(model, timeout=timeout, temperature=temperature)
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.max_retries = max_retries
        self.enable_thinking = enable_thinking
        # OpenCode Go 的推理网关要求每个请求带 x-opencode-session（ses_...），
        # 否则直接 400 MissingSessionID；其他厂商不需要，保持空。
        self._session_header = ""
        if "opencode.ai/inference/go" in self.base_url:
            self._session_header = "ses_" + uuid.uuid4().hex[:24]

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    async def complete(
        self,
        messages: list[Message],
        *,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        if not self.api_key:
            raise LLMUnavailableError("未配置 API 密钥")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [m.to_dict() for m in messages],
            "temperature": self.temperature,
            "max_tokens": max_tokens,
        }
        # 思考型模型默认开启推理，会把 max_tokens 烧在 reasoning_content 上，
        # 导致 content 为空。抽取/裁决/统稿都是结构化输出任务，统一关闭思考。
        if not self.enable_thinking:
            payload["thinking"] = {"type": "disabled"}
        # 结构化输出参数的可移植性很差：
        #   OpenAI 支持 json_schema；DeepSeek / 多数国产端点只支持 json_object；
        #   部分自建端点完全不认这个字段。
        # 因此这里用最通用的 json_object，并在被拒时自动去掉该参数重试一次。
        # 真正的字段约束由 prompts + contracts 三层校验保证，不依赖厂商特性。
        if json_schema is not None:
            payload["response_format"] = {"type": "json_object"}

        last_err: Exception | None = None
        stripped_format = False
        stripped_thinking = False
        for attempt in range(1, self.max_retries + 1):
            try:
                headers = {
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                }
                if self._session_header:
                    headers["x-opencode-session"] = self._session_header
                async with httpx.AsyncClient(timeout=self.timeout) as cli:
                    resp = await cli.post(
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
                if resp.status_code >= 500:
                    last_err = LLMUnavailableError(f"服务端错误 {resp.status_code}")
                    if attempt < self.max_retries:
                        await asyncio.sleep(min(8.0, 0.8 * (2 ** (attempt - 1))))
                    continue
                if resp.status_code == 429:
                    # 大规模并行时网关会限流；尊重 Retry-After，并做指数退避。
                    retry_after = 0.0
                    try:
                        retry_after = float(resp.headers.get("retry-after", "0"))
                    except (TypeError, ValueError):
                        retry_after = 0.0
                    last_err = LLMResponseError("触发速率限制")
                    if attempt < self.max_retries:
                        await asyncio.sleep(
                            min(20.0, max(retry_after, 1.0 * attempt)))
                    continue
                if resp.status_code >= 400:
                    body = resp.text[:400]
                    # 端点不认 response_format：去掉后原地重试一次
                    if ("response_format" in body or "json_object" in body) and not stripped_format:
                        payload.pop("response_format", None)
                        stripped_format = True
                        last_err = LLMResponseError(f"端点不支持 response_format，已降级重试：{body[:120]}")
                        continue
                    if "thinking" in body.lower() and not stripped_thinking:
                        payload.pop("thinking", None)
                        stripped_thinking = True
                        last_err = LLMResponseError(f"端点不支持 thinking 参数，已降级重试：{body[:120]}")
                        continue
                    raise LLMResponseError(f"请求被拒绝 {resp.status_code}: {body[:200]}")

                data = resp.json()
                choice = (data.get("choices") or [{}])[0]
                content = (choice.get("message") or {}).get("content") or ""
                usage = data.get("usage") or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                # DeepSeek 给 prompt_cache_hit_tokens / prompt_cache_miss_tokens；
                # OpenAI 给 prompt_tokens_details.cached_tokens。两种都读。
                hit = int(usage.get("prompt_cache_hit_tokens") or 0)
                miss = int(usage.get("prompt_cache_miss_tokens") or 0)
                if not hit and not miss:
                    details = usage.get("prompt_tokens_details") or {}
                    hit = int(details.get("cached_tokens") or 0)
                    miss = max(0, prompt_tokens - hit)
                return LLMResponse(
                    text=content,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=int(usage.get("completion_tokens") or 0),
                    cache_hit_tokens=hit,
                    cache_miss_tokens=miss,
                    model=data.get("model") or self.model,
                    raw=data,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                # 网络偶发抖动时立即重试往往还是失败；加入短暂退避，给代理/路由恢复留时间。
                # 把异常类型也带上，避免出现 “网络异常: ” 这种没有诊断信息的错误。
                last_err = LLMUnavailableError(
                    f"网络异常: {type(exc).__name__}: {exc}".rstrip(": "))
                if attempt < self.max_retries:
                    await asyncio.sleep(min(4.0, 0.8 * (2 ** (attempt - 1))))

        raise last_err or LLMUnavailableError("模型调用失败")
