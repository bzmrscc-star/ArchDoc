"""领域模型（纯数据，不含逻辑）。

分层：repo（读到了什么）→ zone（切成了什么）→ contract（每区产出了什么）
     → contradiction（冲突与裁决）→ task/cost（运行状态与花销）
"""
from __future__ import annotations

from .repo import FileInfo, RepoInfo
from .zone import BridgeSymbol, ModuleZone, PartitionResult, Skeleton
from .contract import Abstraction, ApiEntry, CallEdge, ModuleDescription, UncertainItem
from .contradiction import Contradiction, ContradictionKind, ContradictionState
from .task import STAGE_ORDER, Stage, StageState, TaskState, TaskStatus
from .cost import CostRecord, CostSummary

__all__ = [
    "FileInfo", "RepoInfo",
    "BridgeSymbol", "ModuleZone", "PartitionResult", "Skeleton",
    "Abstraction", "ApiEntry", "CallEdge", "ModuleDescription", "UncertainItem",
    "Contradiction", "ContradictionKind", "ContradictionState",
    "STAGE_ORDER", "Stage", "StageState", "TaskState", "TaskStatus",
    "CostRecord", "CostSummary",
]
