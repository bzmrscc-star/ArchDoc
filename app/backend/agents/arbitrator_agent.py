"""交叉校验 Agent（F-4-04）。

只在检出互斥矛盾时介入：回读相关代码片段，裁决哪一方主张成立。
设计要点（SRS 3.3）：裁决必须留下「谁主张什么、谁裁的、凭什么」，
所以本 Agent 的输出只有三样东西：verdict / reason / evidenceLines。
"""
from __future__ import annotations

from dataclasses import dataclass

from ..errors import LLMResponseError, LLMUnavailableError
from ..llm import LLMClient
from ..llm.base import Message
from ..llm.prompts import ARBITRATOR_SYSTEM, arbitrator_user
from ..models.contradiction import Contradiction, ContradictionState
from ..models.cost import CostSummary
from ..settings import PriceTier
from .base import AgentResult, BaseAgent

ARBITRATOR_SCHEMA = {
    "type": "object",
    "required": ["verdict", "reason", "evidenceLines"],
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": ["A", "B", "unknown"],
                    "description": "采信哪一方，无法判定时填 unknown"},
        "reason": {"type": "string", "description": "裁决理由，必须引用代码事实"},
        "evidenceLines": {"type": "array", "items": {"type": "integer"},
                          "description": "支撑结论的行号"},
    },
}


@dataclass
class ArbitratorInput:
    contradiction: Contradiction
    code_snippet: str
    snippet_location: str


class ArbitratorAgent(BaseAgent):
    """一次裁决一条矛盾。"""

    phase = "arbitrate"

    def __init__(self, client: LLMClient, cost: CostSummary, *,
                 price: PriceTier | None = None, max_attempts: int = 2):
        super().__init__(client, cost, price=price,
                         max_attempts=max_attempts)

    def json_schema(self) -> dict | None:
        return ARBITRATOR_SCHEMA

    async def run(self, data: ArbitratorInput) -> AgentResult:  # type: ignore[override]
        c = data.contradiction
        messages = [
            Message("system", ARBITRATOR_SYSTEM),
            Message("user", arbitrator_user(
                c.title, c.party_a, c.party_a_evidence,
                c.party_b, c.party_b_evidence,
                data.code_snippet, data.snippet_location)),
        ]
        try:
            payload, tokens = await self.ask_json(messages, zone_id=c.zone_names[0]
                                                  if c.zone_names else "")
        except LLMUnavailableError as exc:
            # 模型不可用：保持待人工复核，不假装裁决过
            c.state = ContradictionState.PENDING
            c.verdict = "待人工复核"
            c.reason = f"模型不可用，无法自动裁决：{exc}"
            c.resolved_by = "system"
            return AgentResult(ok=False, error=str(exc))

        verdict = str(payload.get("verdict", "unknown")).upper()
        reason = str(payload.get("reason", "")).strip()
        lines = payload.get("evidenceLines") or []

        if verdict in ("A", "B") and reason:
            c.state = ContradictionState.RESOLVED
            c.verdict = f"采信 {verdict}"
            c.reason = reason
            c.resolved_by = self.client.model
            if lines:
                c.evidence_line = int(lines[0])
        else:
            # 无法判定不是失败，是「需要人看一眼」的正常结果
            c.state = ContradictionState.PENDING
            c.verdict = "待人工复核"
            c.reason = reason or "裁决者无法根据现有代码片段判定"
            c.resolved_by = self.client.model

        return AgentResult(ok=True, payload=c.to_dict(), tokens=tokens)
