"""探索 Agent（F-3-01、F-3-02、F-3-03）。

职责：读取一个模块区的代码 + 共享骨架，输出符合契约的结构化描述。
约束：
- 只看本区代码，别的区一律不给（对等并行的前提）；
- 输出必须过契约校验，不过就重试，重试到上限就标记该区失败；
- 拿不准的写进 uncertain，不许编造。
"""
from __future__ import annotations

from dataclasses import dataclass

from ..contracts import build_description
from ..errors import ContractViolation, LLMResponseError, LLMUnavailableError
from ..llm import LLMClient
from ..llm.base import Message
from ..llm.prompts import explorer_system, explorer_user
from ..models.contract import ModuleDescription
from ..models.cost import CostSummary
from ..settings import PriceTier
from ..models.zone import ModuleZone, Skeleton
from .base import AgentResult, BaseAgent


@dataclass
class ExplorerInput:
    zone: ModuleZone
    skeleton: Skeleton
    excerpts: list[dict]            # [{path, language, lines, content}]
    file_line_counts: dict[str, int]
    # P-07：区内文件的逐行内容，用于「证据行内容核实」
    file_lines: dict[str, list[str]] = None  # type: ignore[assignment]
    verify_content: bool = True
    evidence_window: int = 1


class ExplorerAgent(BaseAgent):
    """一个模块区一个实例，互相不通信。"""

    phase = "explore"

    def __init__(self, client: LLMClient, cost: CostSummary, *,
                 price: PriceTier | None = None, max_attempts: int = 3):
        super().__init__(client, cost, price=price,
                         max_attempts=max_attempts)

    def json_schema(self) -> dict | None:
        from ..contracts import load_schema
        return load_schema()

    async def run(self, data: ExplorerInput) -> AgentResult:  # type: ignore[override]
        """执行探索。成功返回 ModuleDescription 的 dict，失败返回 ok=False。"""
        import time
        t0 = time.time()
        zone = data.zone
        bridge = {b.symbol for b in data.skeleton.bridge_symbols}

        messages = [
            Message("system", explorer_system()),
            Message("user", explorer_user(zone, data.skeleton, data.excerpts)),
        ]

        last_err = ""
        total_tokens = 0
        last_raw: dict | None = None
        for attempt in range(1, self.max_attempts + 1):
            payload = None
            try:
                payload, tokens = await self.ask_json(messages, zone_id=zone.id)
                total_tokens += tokens
                desc: ModuleDescription = build_description(
                    payload,
                    zone_id=zone.id,
                    zone_name=zone.name,
                    file_line_counts=data.file_line_counts,
                    file_lines=data.file_lines,
                    bridge_symbols=bridge,
                    verify_content=data.verify_content,
                    evidence_window=data.evidence_window,
                )
                desc.model = self.client.model
                desc.tokens_used = total_tokens
                desc.attempts = attempt
                return AgentResult(ok=True, payload=desc.to_dict(),
                                   attempts=attempt, tokens=total_tokens,
                                   elapsed=time.time() - t0)
            except ContractViolation as exc:
                # 契约不过：把失败原因回灌给模型再试（比单纯重试更有效）
                last_raw = payload
                last_err = f"契约校验失败（第 {attempt} 次）：{exc}"
                messages = messages[:2] + [
                    Message("user",
                            f"上一次输出未通过校验：{exc}。请严格按 schema 重新输出，"
                            f"callEdges 里每个对象必须包含 caller / callee / type / "
                            f"evidenceFile / evidenceLine 五个键；"
                            f"evidenceLine 必须填写代码块行首标注的真实行号"
                            f"（形如「  12|」的 12），且该行或相邻行确实出现 callee 标识符，"
                            f"不要填函数定义行或文档字符串行。"
                            f"callee 必须是函数/方法/类名（如 Formatter、Contract、self.dict_class），"
                            f"不能写模块路径（如 scrapy.core._spidermw）；"
                            f"super().__init__() 的边请把 callee 写成基类名、"
                            f"evidenceLine 写成 super 所在行。")
                ]
            except LLMUnavailableError as exc:
                return AgentResult(ok=False, error=f"模型不可用：{exc}",
                                   attempts=attempt, tokens=total_tokens,
                                   elapsed=time.time() - t0)
            except LLMResponseError as exc:
                last_err = f"模型响应异常（第 {attempt} 次）：{exc}"

        return AgentResult(ok=False, payload=last_raw, error=last_err,
                           attempts=self.max_attempts,
                           tokens=total_tokens, elapsed=time.time() - t0)
