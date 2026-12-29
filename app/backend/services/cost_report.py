"""成本报表（F-7-02）。

把 models.cost 的流水汇总成前端「成本统计」视图需要的形状：
- 按模块区一行：行数 / 探索 token / 费用 / 占比
- 成本构成：探索 / 交叉校验 / 统稿 三段
- 预算占用
"""
from __future__ import annotations

from ..llm.pricing import price_for_model
from ..models.cost import CostSummary
from ..models.zone import PartitionResult
from ..settings import LLMSettings


def build_cost_report(*, cost: CostSummary, partition: PartitionResult,
                      llm: LLMSettings, budget_yuan: float = 20.0) -> dict:
    by_zone = cost.by_zone()
    by_phase = cost.by_phase()

    rows: list[dict] = []
    total_tokens = 0
    for zone in partition.zones:
        cell = by_zone.get(zone.id, {"tokens": 0, "yuan": 0.0, "calls": 0})
        total_tokens += cell["tokens"]
        rows.append({
            "zoneId": zone.id,
            "zoneName": zone.name,
            "lines": zone.lines,
            "tokens": cell["tokens"],
            "yuan": round(cell["yuan"], 4),
            "calls": cell["calls"],
            "pct": 0.0,       # 下方统一回填
        })

    for row in rows:
        row["pct"] = round(row["tokens"] / total_tokens * 100, 1) if total_tokens else 0.0

    explore = by_phase.get("explore", {})
    arbitrate = by_phase.get("arbitrate", {})
    compose = by_phase.get("compose", {})

    def cell(phase_key: str, label: str, model: str, tier, data: dict) -> dict:
        return {
            "phase": phase_key,
            "label": label,
            "model": model,
            "price": tier.to_dict(),          # {hit, miss, out}
            "tokens": data.get("tokens", 0),
            "promptTokens": data.get("promptTokens", 0),
            "completionTokens": data.get("completionTokens", 0),
            "cacheHitTokens": data.get("cacheHitTokens", 0),
            "cacheMissTokens": data.get("cacheMissTokens", 0),
            "yuan": data.get("yuan", 0.0),
        }

    total_yuan = cost.total_yuan
    return {
        "rows": rows,
        "totals": {
            "lines": sum(z.lines for z in partition.zones),
            "tokens": cost.total_tokens,
            "yuan": total_yuan,
            "cacheHitTokens": cost.cache_hit_tokens,
            "cacheHitRate": cost.cache_hit_rate,
        },
        "breakdown": [
            cell("explore", "模块探索 · 低价模型", llm.explore_model,
                 price_for_model(llm.explore_model, llm.price_explore), explore),
            cell("arbitrate", "交叉校验 · 强模型", llm.reason_model,
                 price_for_model(llm.reason_model, llm.price_reason), arbitrate),
            cell("compose", "统稿生成 · 强模型", llm.reason_model,
                 price_for_model(llm.reason_model, llm.price_reason), compose),
        ],
        "budget": {
            "limitYuan": budget_yuan,
            "usedYuan": total_yuan,
            "pct": round(total_yuan / budget_yuan * 100, 2) if budget_yuan else 0.0,
        },
        "calls": len(cost.records),
        "failedCalls": sum(1 for r in cost.records if not r.ok),
    }
