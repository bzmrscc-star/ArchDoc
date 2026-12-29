"""分区产物（F-2 组）。

这是分区器交给下游的唯一契约：调度器按 zones 排队，探索 Agent 按 files 取代码，
增量更新按 fingerprint 判断是否重跑，界面按本结构渲染模块区列表。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class BridgeSymbol:
    """跨区被引用的符号（F-2-04 跨区接口抽取）。

    它不是任何模块区的私有财产，必须进共享骨架，且各区只需引用、不得重复描述，
    否则对账阶段必然出现「同一实体的冲突职责描述」。
    """

    symbol: str
    used_by_zones: list[str] = field(default_factory=list)
    file: str = ""
    line: int = 0
    signature: str = ""

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "usedByZones": self.used_by_zones,
            "file": self.file,
            "line": self.line,
            "signature": self.signature,
        }


@dataclass
class Skeleton:
    """共享骨架（F-1-05）。

    注意：骨架不属于任何模块区，它挂在分区结果的同级字段上，
    不作为「第 0 号区」参与探索——否则会被写出一份职责描述并与其他区冲突。
    """

    top_dirs: list[str] = field(default_factory=list)
    build_files: list[str] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    readme_excerpt: str = ""
    bridge_symbols: list[BridgeSymbol] = field(default_factory=list)
    tokens: int = 0                     # 骨架自身也占预算（F-2-03 复核时要算进去）

    def to_dict(self) -> dict:
        return {
            "topDirs": self.top_dirs,
            "buildFiles": self.build_files,
            "entryPoints": self.entry_points,
            "readmeExcerpt": self.readme_excerpt,
            "bridgeSymbols": [b.to_dict() for b in self.bridge_symbols],
            "tokens": self.tokens,
        }


@dataclass
class ModuleZone:
    """一个模块区（F-2-01～F-2-03）。"""

    id: str                                   # 稳定标识：区名哈希，不用序号
    name: str                                 # 人类可读，如 app/service
    kind: str = "package"                     # package | directory | symbol（超限兜底）
    files: list[str] = field(default_factory=list)
    lines: int = 0
    tokens: int = 0
    depends_on: list[str] = field(default_factory=list)        # 出边（区级）
    cross_zone_calls: list[dict] = field(default_factory=list)  # 跨区调用边，对账重点
    fingerprint: str = ""                     # 输入内容指纹，增量更新用
    status: str = "ready"                     # ready | oversized | skipped | partial
    note: str = ""                            # oversized/skipped 的原因

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "files": self.files,
            "lines": self.lines,
            "tokens": self.tokens,
            "dependsOn": self.depends_on,
            "crossZoneCalls": self.cross_zone_calls,
            "fingerprint": self.fingerprint,
            "status": self.status,
            "note": self.note,
        }


@dataclass
class PartitionResult:
    """分区器输出，对应 output/zones.json。"""

    repo: dict = field(default_factory=dict)
    budget: dict = field(default_factory=dict)
    zones: list[ModuleZone] = field(default_factory=list)
    skeleton: Skeleton = field(default_factory=Skeleton)
    unassigned: list[dict] = field(default_factory=list)   # 超限/无法归属，进缺口清单
    stats: dict = field(default_factory=dict)
    schema_version: str = "1.0"

    def by_id(self, zone_id: str) -> ModuleZone | None:
        return next((z for z in self.zones if z.id == zone_id), None)

    def to_dict(self) -> dict:
        return {
            "schemaVersion": self.schema_version,
            "repo": self.repo,
            "budget": self.budget,
            "zones": [z.to_dict() for z in self.zones],
            "sharedSkeleton": self.skeleton.to_dict(),
            "unassigned": self.unassigned,
            "stats": self.stats,
        }
