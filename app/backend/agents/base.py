"""Agent 基类。

每个 Agent 一个文件（explorer / arbitrator / composer），本文件只放公共逻辑：
调用模型、记账、重试计数、把异常翻译成领域异常。
"""
from __future__ import annotations

import abc
import time
from dataclasses import dataclass

from ..errors import LLMResponseError, LLMUnavailableError
from ..llm.base import LLMClient, LLMResponse, Message
from ..models.cost import CostRecord, CostSummary
from ..settings import PriceTier


@dataclass
class AgentResult:
    ok: bool
    payload: dict | None = None
    error: str = ""
    attempts: int = 1
    tokens: int = 0
    elapsed: float = 0.0


class BaseAgent(abc.ABC):
    """所有 Agent 的共同父类。"""

    phase: str = "explore"        # explore | arbitrate | compose，决定计价

    def __init__(self, client: LLMClient, cost: CostSummary, *,
                 price: PriceTier | None = None, max_attempts: int = 3):
        self.client = client
        self.cost = cost
        self.price = price or PriceTier()
        self.max_attempts = max_attempts

    @property
    def name(self) -> str:
        return type(self).__name__

    # ------------------------------------------------------------------
    async def ask_json(self, messages: list[Message], *, zone_id: str = "",
                       max_tokens: int = 4096) -> tuple[dict, int]:
        """调用模型并解析 JSON；失败按 max_attempts 重试。

        BUG-005：大模块区的 JSON 输出可能被 max_tokens 截断（finish_reason=length）。
        此时仅原样重试没有意义，下一次提高输出预算（最多 8192），
        否则会反复拿到同一段不完整 JSON。
        返回 (payload, tokens)。全部失败时抛最后一个异常。
        """
        last: Exception | None = None
        budget = max_tokens
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = await self.client.complete(
                    messages,
                    json_schema=self.json_schema(),
                    max_tokens=budget,
                )
            except LLMUnavailableError:
                # 不可用不重试，直接上抛，由流程降级
                raise
            except LLMResponseError as exc:
                last = exc
                self._record(None, ok=False, zone_id=zone_id, error=str(exc))
                if attempt < self.max_attempts:
                    await self._backoff(attempt)
                continue

            try:
                payload = self.client.extract_json(resp.text)
            except LLMResponseError as exc:
                last = exc
                self._record(resp, ok=False, zone_id=zone_id, error=str(exc))
                finish = ""
                try:
                    finish = str((resp.raw.get("choices") or [{}])[0].get("finish_reason") or "")
                except Exception:  # noqa: BLE001
                    finish = ""
                if finish == "length" and budget < 16384 and attempt < self.max_attempts:
                    budget = min(16384, budget * 2)
                    continue
                if attempt < self.max_attempts:
                    await self._backoff(attempt)
                continue

            self._record(resp, ok=True, zone_id=zone_id)
            return payload, resp.total_tokens
        raise last or LLMResponseError("模型调用失败")

    @staticmethod
    async def _backoff(attempt: int) -> None:
        import asyncio
        await asyncio.sleep(min(2 ** attempt * 0.5, 4.0))

    def _record(self, resp: LLMResponse | None, *, ok: bool,
                zone_id: str = "", error: str = "") -> None:
        """一次调用一条流水，三档 token 分别记账。"""
        p = self.price
        self.cost.add(CostRecord(
            phase=self.phase,
            model=self.client.model,
            prompt_tokens=resp.prompt_tokens if resp else 0,
            completion_tokens=resp.completion_tokens if resp else 0,
            cache_hit_tokens=resp.cache_hit_tokens if resp else 0,
            cache_miss_tokens=resp.cache_miss_tokens if resp else 0,
            zone_id=zone_id,
            ok=ok,
            error=error,
            price_hit=p.hit,
            price_miss=p.miss,
            price_out=p.out,
        ))

    # ------------------------------------------------------------------
    def json_schema(self) -> dict | None:
        return None

    @abc.abstractmethod
    async def run(self, *args, **kwargs) -> AgentResult:
        """子类实现。"""
