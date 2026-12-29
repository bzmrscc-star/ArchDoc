"""成本记账（F-7-02、SRS 2.2 成本约束）。

三段独立计价：探索用低价模型，交叉校验与统稿用强模型。
记账必须是「每次调用一条」的流水，而不是最后估算——否则超预算时无法定位。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 三个计费阶段
PHASES = ("explore", "arbitrate", "compose")


@dataclass
class CostRecord:
    """单次模型调用的记账。

    三档计价：输入·缓存命中 / 输入·缓存未命中 / 输出。
    用一个平均单价近似会严重失真——DeepSeek 的命中价与未命中价差 100 倍。
    """

    phase: str                  # explore | arbitrate | compose
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    zone_id: str = ""
    ok: bool = True
    error: str = ""
    price_hit: float = 0.0      # 元 / 百万 token
    price_miss: float = 0.0
    price_out: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def yuan(self) -> float:
        return (self.cache_hit_tokens * self.price_hit
                + self.cache_miss_tokens * self.price_miss
                + self.completion_tokens * self.price_out) / 1_000_000

    def to_dict(self) -> dict:
        return {
            "phase": self.phase,
            "model": self.model,
            "promptTokens": self.prompt_tokens,
            "completionTokens": self.completion_tokens,
            "cacheHitTokens": self.cache_hit_tokens,
            "cacheMissTokens": self.cache_miss_tokens,
            "tokens": self.total_tokens,
            "yuan": round(self.yuan, 6),
            "zone": self.zone_id,
            "ok": self.ok,
            "error": self.error,
        }


@dataclass
class CostSummary:
    """按阶段与按模块区聚合。"""

    records: list[CostRecord] = field(default_factory=list)

    def add(self, rec: CostRecord) -> None:
        self.records.append(rec)

    def _sum(self, pred) -> tuple[int, float]:
        sel = [r for r in self.records if pred(r)]
        return sum(r.total_tokens for r in sel), sum(r.yuan for r in sel)

    def by_phase(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for p in PHASES:
            sel = [r for r in self.records if r.phase == p]
            out[p] = {
                "tokens": sum(r.total_tokens for r in sel),
                "promptTokens": sum(r.prompt_tokens for r in sel),
                "completionTokens": sum(r.completion_tokens for r in sel),
                "cacheHitTokens": sum(r.cache_hit_tokens for r in sel),
                "cacheMissTokens": sum(r.cache_miss_tokens for r in sel),
                "yuan": round(sum(r.yuan for r in sel), 6),
            }
        return out

    def by_zone(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.records:
            if not r.zone_id:
                continue
            cell = out.setdefault(r.zone_id, {"tokens": 0, "yuan": 0.0, "calls": 0})
            cell["tokens"] += r.total_tokens
            cell["yuan"] = round(cell["yuan"] + r.yuan, 4)
            cell["calls"] += 1
        return out

    @property
    def total_tokens(self) -> int:
        return sum(r.total_tokens for r in self.records)

    @property
    def total_yuan(self) -> float:
        return round(sum(r.yuan for r in self.records), 6)

    @property
    def cache_hit_tokens(self) -> int:
        return sum(r.cache_hit_tokens for r in self.records)

    @property
    def cache_hit_rate(self) -> float:
        prompt = sum(r.prompt_tokens for r in self.records)
        return round(self.cache_hit_tokens / prompt * 100, 1) if prompt else 0.0

    def to_dict(self) -> dict:
        return {
            "totalTokens": self.total_tokens,
            "totalYuan": self.total_yuan,
            "cacheHitTokens": self.cache_hit_tokens,
            "cacheHitRate": self.cache_hit_rate,
            "byPhase": self.by_phase(),
            "byZone": self.by_zone(),
            "calls": len(self.records),
        }
