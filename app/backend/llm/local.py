"""全离线模式（SRS 2.1：模型调用改为本地部署模型，系统其余部分不变）。

对接 Ollama 的 /api/chat；也可换成 llama.cpp server 的 OpenAI 兼容端点。
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from ..errors import LLMUnavailableError
from .base import LLMClient, LLMResponse, Message


class LocalClient(LLMClient):
    def __init__(self, model: str, *, base_url: str = "http://127.0.0.1:11434",
                 timeout: int = 300, temperature: float = 0.0):
        super().__init__(model, timeout=timeout, temperature=temperature)
        self.base_url = base_url.rstrip("/")

    async def complete(
        self,
        messages: list[Message],
        *,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [m.to_dict() for m in messages],
            "stream": False,
            "options": {"temperature": self.temperature, "num_predict": max_tokens},
        }
        if json_schema is not None:
            payload["format"] = json_schema      # Ollama 支持直接传 schema

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as cli:
                resp = await cli.post(f"{self.base_url}/api/chat", json=payload)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMUnavailableError(f"本地模型不可达: {exc}") from exc

        if resp.status_code >= 400:
            raise LLMUnavailableError(f"本地模型返回 {resp.status_code}")

        data = resp.json()
        text = (data.get("message") or {}).get("content") or ""
        return LLMResponse(
            text=text,
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            model=data.get("model") or self.model,
            raw=data,
        )
