"""矛盾条目（F-4-03、F-4-04）。

设计约束（SRS 3.3 分析类图）：每条矛盾必须记录双方主张、裁决方与理由，
这是「文档可信度」的制度性保障，而不是靠模型自觉。
"""
from __future__ import annotations

import enum
from dataclasses import dataclass, field


class ContradictionKind(str, enum.Enum):
    """三类可程序化检出的问题（F-4-03）。"""

    MUTEX_CALL = "mutex_call"            # 同一调用边互斥声明
    CONFLICT_DUTY = "conflict_duty"      # 同一实体的冲突职责描述
    ORPHAN = "orphan"                    # 孤立节点：被引用未描述 / 被描述未引用
    MISSING_EDGE = "missing_edge"        # 静态图里有、但无任何区声明（遗漏类）


class ContradictionState(str, enum.Enum):
    RESOLVED = "resolved"                # 已裁决
    PENDING = "pending"                  # 待人工复核
    RETRY = "retry"                      # 待重试（所属区失败）


@dataclass
class Contradiction:
    """一条矛盾。"""

    id: str
    kind: ContradictionKind
    state: ContradictionState
    title: str
    zone_names: list[str] = field(default_factory=list)

    # 双方主张
    party_a: str = ""
    party_a_evidence: str = ""
    party_b: str = ""
    party_b_evidence: str = ""

    # 裁决留痕（SRS 要求四个字段必须齐全）
    verdict: str = ""
    reason: str = ""
    resolved_by: str = ""                # 模型标识 或 "program" 或 "human"

    # 结构化线索，供重算与回读
    caller: str = ""
    callee: str = ""
    evidence_file: str = ""
    evidence_line: int = 0
    call_type: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "state": self.state.value,
            "title": self.title,
            "zones": self.zone_names,
            "partyA": self.party_a,
            "partyAEvidence": self.party_a_evidence,
            "partyB": self.party_b,
            "partyBEvidence": self.party_b_evidence,
            "verdict": self.verdict,
            "reason": self.reason,
            "resolvedBy": self.resolved_by,
            "caller": self.caller,
            "callee": self.callee,
            "evidenceFile": self.evidence_file,
            "evidenceLine": self.evidence_line,
            "callType": self.call_type,
        }
