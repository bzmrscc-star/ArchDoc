"""结构化契约（F-3-02、F-4-01）。

这是全系统最关键的约束：探索 Agent 的输出必须是可程序化比对的字段，
而不是自然语言散文。没有它，对账只能靠模型「感觉」谁对。
"""
from __future__ import annotations

from dataclasses import dataclass, field

CALL_TYPES = ("direct", "indirect", "dynamic")


@dataclass
class CallEdge:
    """调用边的四元组：调用方、被调用方、调用类型、证据行号（SRS 1.5 定义）。"""

    caller: str                  # 全限定名，如 app.service.OrderService.create
    callee: str
    call_type: str = "direct"    # direct | indirect | dynamic
    evidence_file: str = ""
    evidence_line: int = 0
    zone_id: str = ""            # 声明该边的模块区，用于追溯

    def key(self) -> tuple[str, str, str]:
        """去重键：只保留三元组，忽略行号——行号可能因两侧视角不同而不同。"""
        return (self.caller, self.callee, self.call_type)

    def to_dict(self) -> dict:
        return {
            "caller": self.caller,
            "callee": self.callee,
            "type": self.call_type,
            "evidenceFile": self.evidence_file,
            "evidenceLine": self.evidence_line,
            "zone": self.zone_id,
        }


@dataclass
class Abstraction:
    """关键抽象：类 / 接口及其职责。"""

    name: str
    kind: str = "class"          # class | interface | enum | trait
    duty: str = ""
    file: str = ""
    line: int = 0

    def to_dict(self) -> dict:
        return {"name": self.name, "kind": self.kind, "duty": self.duty,
                "file": self.file, "line": self.line}


@dataclass
class ApiEntry:
    """对外接口：被外部调用的入口签名。"""

    signature: str
    kind: str = "method"         # method | http | event
    file: str = ""
    line: int = 0

    def to_dict(self) -> dict:
        return {"signature": self.signature, "kind": self.kind,
                "file": self.file, "line": self.line}


@dataclass
class UncertainItem:
    """不确定事项（F-3-03）。

    允许模型说「我不确定」，而不是编造。这是把幻觉挡在调用图之外的第一道闸。
    """

    subject: str
    reason: str
    kind: str = "dynamic"        # dynamic | reflection | di | missing_context
    file: str = ""
    line: int = 0

    def to_dict(self) -> dict:
        return {"subject": self.subject, "reason": self.reason, "kind": self.kind,
                "file": self.file, "line": self.line}


@dataclass
class ModuleDescription:
    """一个模块区的探索结果，即契约要求的全部字段。"""

    zone_id: str
    zone_name: str
    duty: str = ""
    abstractions: list[Abstraction] = field(default_factory=list)
    apis: list[ApiEntry] = field(default_factory=list)
    call_edges: list[CallEdge] = field(default_factory=list)
    uncertain: list[UncertainItem] = field(default_factory=list)
    data_flow: list[str] = field(default_factory=list)
    model: str = ""
    tokens_used: int = 0
    attempts: int = 1
    contract_ok: bool = True
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "zoneId": self.zone_id,
            "zoneName": self.zone_name,
            "duty": self.duty,
            "abstractions": [a.to_dict() for a in self.abstractions],
            "apis": [a.to_dict() for a in self.apis],
            "callEdges": [c.to_dict() for c in self.call_edges],
            "uncertain": [u.to_dict() for u in self.uncertain],
            "dataFlow": self.data_flow,
            "model": self.model,
            "tokensUsed": self.tokens_used,
            "attempts": self.attempts,
            "contractOk": self.contract_ok,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, raw: dict, *, zone_id: str, zone_name: str) -> "ModuleDescription":
        """把模型返回的 JSON 转成对象。字段缺失不抛错——由契约校验负责判定。"""
        def _ab(o: dict) -> Abstraction:
            return Abstraction(
                name=str(o.get("name", "")), kind=str(o.get("kind", "class")),
                duty=str(o.get("duty", "")), file=str(o.get("file", "")),
                line=int(o.get("line") or 0))

        def _api(o: dict) -> ApiEntry:
            return ApiEntry(signature=str(o.get("signature", "")),
                            kind=str(o.get("kind", "method")),
                            file=str(o.get("file", "")), line=int(o.get("line") or 0))

        def _edge(o: dict) -> CallEdge:
            return CallEdge(
                caller=str(o.get("caller", "")), callee=str(o.get("callee", "")),
                call_type=str(o.get("type", "direct")),
                evidence_file=str(o.get("evidenceFile", "")),
                evidence_line=int(o.get("evidenceLine") or 0),
                zone_id=zone_id)

        def _unc(o: dict) -> UncertainItem:
            return UncertainItem(subject=str(o.get("subject", "")),
                                 reason=str(o.get("reason", "")),
                                 kind=str(o.get("kind", "dynamic")),
                                 file=str(o.get("file", "")),
                                 line=int(o.get("line") or 0))

        return cls(
            zone_id=zone_id, zone_name=zone_name,
            duty=str(raw.get("duty", "")),
            abstractions=[_ab(o) for o in raw.get("abstractions") or []],
            apis=[_api(o) for o in raw.get("apis") or []],
            call_edges=[_edge(o) for o in raw.get("callEdges") or []],
            uncertain=[_unc(o) for o in raw.get("uncertain") or []],
            data_flow=[str(x) for x in raw.get("dataFlow") or []],
            model=str(raw.get("model", "")),
        )
