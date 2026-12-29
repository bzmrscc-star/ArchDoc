"""任务与阶段状态（SRS 4.2 可靠性约束、3.3 状态图）。

需求上必须保证：任务状态持久化，进程中断后可从「扫描中/探索中/对账中」恢复；
「部分失败」是允许的正常终止状态之一。
"""
from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field


class StageState(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    WARN = "warn"          # 部分失败
    FAILED = "failed"
    CACHE = "cache"        # 增量更新命中缓存
    SKIPPED = "skipped"    # 无矛盾时不触发校验


class TaskStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"          # 已完成
    PARTIAL = "partial"    # 部分失败
    ABORTED = "aborted"    # 已中止
    FAILED = "failed"      # 整体失败（不可恢复）


# 七个阶段，与原型「分析中」遮罩的阶段计数一致
STAGE_ORDER: tuple[str, ...] = (
    "ingest",       # 仓库接入与扫描
    "skeleton",     # 共享骨架提取
    "partition",    # 智能分区
    "explore",      # 并行模块探索
    "reconcile",    # 调用边对账
    "arbitrate",    # 矛盾交叉校验
    "compose",      # 统稿与输出
)

STAGE_LABELS: dict[str, str] = {
    "ingest": "仓库接入与扫描",
    "skeleton": "共享骨架提取",
    "partition": "智能分区",
    "explore": "并行模块探索",
    "reconcile": "调用边对账",
    "arbitrate": "矛盾交叉校验",
    "compose": "统稿与输出",
}


@dataclass
class Stage:
    key: str
    state: StageState = StageState.PENDING
    detail: str = ""
    started_at: float = 0.0
    finished_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": STAGE_LABELS.get(self.key, self.key),
            "state": self.state.value,
            "detail": self.detail,
            "elapsed": round((self.finished_at or time.time()) - self.started_at, 1)
            if self.started_at else 0.0,
        }


@dataclass
class TaskState:
    """一次分析的完整状态。落盘为 data/tasks/<id>/task.json。"""

    id: str
    repo_path: str
    repo_source: str = "local"
    mode: str = "full"                 # full | incremental | retry
    status: TaskStatus = TaskStatus.QUEUED
    stages: list[Stage] = field(default_factory=lambda: [Stage(k) for k in STAGE_ORDER])
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    error: str = ""
    aborted: bool = False

    # 中间结果索引（实际内容各自落盘，避免 task.json 过大）
    repo_summary: dict = field(default_factory=dict)
    zone_ids: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)   # zones / contradictions / unresolved ...

    def stage(self, key: str) -> Stage:
        return next(s for s in self.stages if s.key == key)

    def mark(self, key: str, state: StageState, detail: str = "") -> None:
        st = self.stage(key)
        st.state = state
        if detail:
            st.detail = detail
        if state is StageState.RUNNING and not st.started_at:
            st.started_at = time.time()
        if state in (StageState.DONE, StageState.WARN, StageState.FAILED,
                     StageState.CACHE, StageState.SKIPPED):
            st.finished_at = time.time()

    @property
    def elapsed(self) -> float:
        if not self.started_at:
            return 0.0
        return (self.finished_at or time.time()) - self.started_at

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "repoPath": self.repo_path,
            "repoSource": self.repo_source,
            "mode": self.mode,
            "status": self.status.value,
            "stages": [s.to_dict() for s in self.stages],
            "createdAt": self.created_at,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "elapsed": round(self.elapsed, 1),
            "error": self.error,
            "repo": self.repo_summary,
            "zoneIds": self.zone_ids,
            "counts": self.counts,
        }
