"""增量更新（F-6-01、F-6-02）。

判断依据是**模块区指纹**，而指纹由区内文件的「路径 + 内容哈希」组成，
所以「改一个字符但长度不变」也能被检出。

调用方需要传入上一次成功任务的 `zones.json`（只用到 name → fingerprint），
否则无从比对，只能退化为全量。
"""
from __future__ import annotations

from ..models.zone import PartitionResult


def plan_incremental(previous: dict[str, str] | None,
                     current: PartitionResult) -> dict:
    """返回 {mode, dirtyZoneIds, cachedZoneIds, removedZoneIds, reason}。

    previous: 上一次成功任务的 {区名: 指纹}，由 API 层从历史任务里读出。
    """
    if not previous:
        return {
            "mode": "full",
            "dirtyZoneIds": [z.id for z in current.zones],
            "cachedZoneIds": [],
            "removedZoneIds": [],
            "reason": "无上一次基线，按全量执行",
            "savedRatio": 0.0,
        }

    cur_by_name = {z.name: z for z in current.zones}

    dirty: list[str] = []
    cached: list[str] = []
    reasons: list[str] = []

    for name, zone in cur_by_name.items():
        old_fp = previous.get(name)
        if old_fp is None:
            dirty.append(zone.id)
            reasons.append(f"{name}：新增模块区")
        elif old_fp != zone.fingerprint:
            dirty.append(zone.id)
            reasons.append(f"{name}：内容变更")
        else:
            cached.append(zone.id)

    removed = [name for name in previous if name not in cur_by_name]

    return {
        "mode": "incremental",
        "dirtyZoneIds": dirty,
        "cachedZoneIds": cached,
        "removedZoneIds": removed,
        "reason": "；".join(reasons) or "未检测到变更",
        "savedRatio": round(len(cached) / max(len(cur_by_name), 1), 3),
    }
