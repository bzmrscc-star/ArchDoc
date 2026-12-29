"""覆盖率补漏 Agent。

首次模块探索成功但漏写部分导出符号时，由流水线按模块区把「缺失符号清单 +
相关代码」交给本 Agent，只补写缺失符号，不重跑整区探索、不产出调用边。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from ..errors import LLMResponseError, LLMUnavailableError
from ..llm import LLMClient
from ..llm.base import Message
from ..llm.prompts import gap_fill_system, gap_fill_user
from ..models.contract import ModuleDescription
from ..models.cost import CostSummary
from ..settings import PriceTier
from .base import AgentResult, BaseAgent


@dataclass
class GapFillInput:
    zone: object                    # ModuleZone
    existing: ModuleDescription
    missing: list                   # list[SymbolEntry]
    excerpts: list[dict]


class GapFillAgent(BaseAgent):
    """一个模块区（分批）一次覆盖率补漏调用。"""

    phase = "explore"

    def __init__(self, client: LLMClient, cost: CostSummary, *,
                 price: PriceTier | None = None, max_attempts: int = 2):
        super().__init__(client, cost, price=price, max_attempts=max_attempts)

    def json_schema(self) -> dict | None:
        # 只需要 providers 打开 JSON 模式；字段校验由 merge_gap_payload 做
        return {"type": "object"}

    async def run(self, data: GapFillInput) -> AgentResult:  # type: ignore[override]
        t0 = time.time()
        messages = [
            Message("system", gap_fill_system()),
            Message("user", gap_fill_user(data.zone, data.existing,
                                          data.missing, data.excerpts)),
        ]
        try:
            payload, tokens = await self.ask_json(
                messages, zone_id=getattr(data.zone, "id", ""), max_tokens=8192)
        except LLMUnavailableError as exc:
            return AgentResult(ok=False, error=f"模型不可用：{exc}",
                               attempts=1, tokens=0, elapsed=time.time() - t0)
        except LLMResponseError as exc:
            return AgentResult(ok=False, error=f"模型响应异常：{exc}",
                               attempts=self.max_attempts, tokens=0,
                               elapsed=time.time() - t0)
        if not isinstance(payload, dict):
            return AgentResult(ok=False, error="补漏输出不是 JSON 对象",
                               tokens=tokens, elapsed=time.time() - t0)
        return AgentResult(ok=True, payload=payload, tokens=tokens,
                           elapsed=time.time() - t0)
