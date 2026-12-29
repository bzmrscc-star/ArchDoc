"""降级客户端：模型不可用时的占位（SRS 2.3 假设 2）。

行为：任何 complete() 都抛 LLMUnavailableError，上层据此走「仅静态分析」路径——
仍然产出调用图，但没有职责描述。这是明确的降级，而不是静默失败。
"""
from __future__ import annotations

from typing import Any

from ..errors import LLMUnavailableError
from .base import LLMClient, LLMResponse, Message


class NullClient(LLMClient):
    def __init__(self, model: str = "null"):
        super().__init__(model)

    @property
    def available(self) -> bool:
        return False

    async def complete(
        self,
        messages: list[Message],
        *,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        raise LLMUnavailableError("模型服务不可用，已降级为仅静态分析模式")
