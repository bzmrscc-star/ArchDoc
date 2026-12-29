"""分区器（F-2-01 ～ F-2-04）。

目标函数（写进设计文档的核心公式）：
    maximize   Σ_{e ∈ 区内边} w(e)
    subject to ∀区 z: Σ_{v∈z} c(v) + skeleton_tokens ≤ max_zone_tokens

七步流程（与顺序图一致）：
    ① 按包/目录边界初切
    ② 标记超预算区
    ③ 超预算区按「最小割」递归拆分
    ④ 相邻碎区按边权合并（合并后跨区边下降才合）
    ⑤ 检跨区环 + 算跨区 fan-in
    ⑥ 骨架 + 各区 ≤ 预算复核
    ⑦ 仍超限 → 标记 oversized 并进 unassigned（兜底，不允许死循环）

关键设计决定：分区只用 L1 文件图。L2 调用图有约 15% 解析失败，
拿它分区会误判「两块不相干」，而 L1 覆盖全部文件。
"""
from __future__ import annotations

import hashlib
from collections import defaultdict

from ..models.repo import RepoInfo
from ..models.zone import BridgeSymbol, ModuleZone, PartitionResult, Skeleton
from ..settings import PartitionSettings
from ..static_analysis import DependencyGraph


class Partitioner:
    def __init__(self, partition: PartitionSettings):
        self.cfg = partition

    # ------------------------------------------------------------------
    def partition(self, info: RepoInfo, file_graph: DependencyGraph,
                  *, skeleton_tokens: int = 0) -> PartitionResult:
        file_tokens = {f.path: f.tokens for f in info.files}
        file_lines = {f.path: f.lines for f in info.files}

        # ① 按目录边界初切
        groups = self._initial_groups(info)

        # ②③ 超预算区拆分
        code_budget = self.cfg.max_zone_tokens - skeleton_tokens
        groups, oversized = self._split_oversized(groups, file_graph, file_tokens,
                                                  code_budget)

        # ④ 碎区合并（预算要扣掉骨架，否则合并后加骨架仍会超限）
        groups = self._merge_small(groups, file_graph, file_tokens, file_lines,
                                   budget=code_budget)

        # ⑤ 跨区环与 fan-in → 桥接符号
        group_of = {f: g for g, files in groups.items() for f in files}
        cross_fan_in = file_graph.fan_in_across(group_of)
        bridge = self._bridge_symbols(cross_fan_in, groups, info)
        cycles = self._cross_zone_cycles(file_graph, group_of)

        # ⑥⑦ 预算复核 + 生成 zone 对象
        zones: list[ModuleZone] = []
        unassigned: list[dict] = []
        for name, files in sorted(groups.items()):
            tokens = sum(file_tokens.get(f, 0) for f in files)
            lines = sum(file_lines.get(f, 0) for f in files)
            status, note = "ready", ""
            if tokens + skeleton_tokens > self.cfg.max_zone_tokens:
                # ⑦ 兜底：拆到文件粒度仍超限，就标记而不是继续拆
                status = "oversized"
                note = (f"单区 {tokens} token（含骨架 {skeleton_tokens}）超出预算 "
                        f"{self.cfg.max_zone_tokens}，已拆至文件粒度仍超限")
                unassigned.append({"zone": name, "files": sorted(files),
                                   "tokens": tokens, "reason": note})
            zones.append(ModuleZone(
                id=self._zone_id(name),
                name=name,
                kind="package" if "/" in name else "directory",
                files=sorted(files),
                lines=lines,
                tokens=tokens,
                depends_on=self._depends_on(name, groups, file_graph),
                cross_zone_calls=self._cross_zone_calls(name, groups, info),
                fingerprint=self._fingerprint(files, info),
                status=status,
                note=note,
            ))

        stats = {
            "zoneCount": len(zones),
            "avgTokens": int(sum(z.tokens for z in zones) / len(zones)) if zones else 0,
            "maxTokens": max((z.tokens for z in zones), default=0),
            "cutEdges": file_graph.cut_weight(group_of),
            "crossZoneCycles": len(cycles),
            "bridgeSymbols": len(bridge),
            "oversizedZones": len(oversized),
        }

        return PartitionResult(
            repo=info.to_dict(),
            budget={"tokensPerZone": self.cfg.max_zone_tokens,
                    "skeletonTokens": skeleton_tokens,
                    "maxZoneTokens": stats["maxTokens"]},
            zones=zones,
            skeleton=Skeleton(top_dirs=sorted({f.split("/")[0] for f in group_of}),
                              build_files=info.build_files,
                              entry_points=info.entry_points[:50],
                              bridge_symbols=bridge,
                              tokens=skeleton_tokens),
            unassigned=unassigned,
            stats=stats,
        )

    # ---------------- ① 初切 ----------------
    def _initial_groups(self, info: RepoInfo) -> dict[str, set[str]]:
        groups: dict[str, set[str]] = defaultdict(set)
        for f in info.files:
            parts = f.path.split("/")
            # 三层以上的路径取「目录/子目录」，避免把所有代码塞进 src
            key = "/".join(parts[:2]) if len(parts) >= 3 else (parts[0] if len(parts) > 1 else ".")
            groups[key].add(f.path)
        return dict(groups)

    # ---------------- ②③ 拆分 ----------------
    def _split_oversized(self, groups, graph, file_tokens, budget) -> tuple[dict, list[str]]:
        """反复拆分超预算区，直到全部落在预算内，或触达终止条件。

        终止条件（P-02，SRS F-2-03 已写明）：
            ① 区里只剩 1 个文件，且该文件本身超预算 → 不再拆，标记 oversized
            ② 下钻目录 / 最小割都切不动（只剩一个桶）→ 标记 oversized
            ③ 达到 max_split_depth 层 → 剩下的超限区标记 oversized
        oversized 区不会静默消失，会进入 unassigned 并在覆盖率视图的缺口里列名。
        """
        oversized: list[str] = []

        # P0：先把「单个文件本身超预算」的文件从混合区里剥离。
        # 否则一个 30k token 的大文件会把同目录的 7 个小文件一起拖成
        # oversized 区（贪心二分时大文件排在最后，左右切不开）。
        # 大文件单独成区后仍然会被标 oversized，但其余文件可以继续拆分。
        for name in list(groups):
            files = groups[name]
            if len(files) <= 1:
                continue
            big = {f for f in files if file_tokens.get(f, 0) > budget}
            if not big:
                continue
            rest = files - big
            if rest:
                groups[name] = rest
            else:
                del groups[name]
            for f in sorted(big):
                stem = f.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                isolated = self._unique_group_name(groups, f"{name}#{stem}")
                groups[isolated] = {f}
                oversized.append(isolated)

        for _depth in range(self.cfg.max_split_depth):
            changed = False
            for name in list(groups):
                files = groups[name]
                total = sum(file_tokens.get(f, 0) for f in files)
                if total <= budget:
                    continue

                # ① 单文件仍超预算：停止拆分
                if len(files) <= 1:
                    if name not in oversized:
                        oversized.append(name)
                    continue

                # 先按目录下钻，切不动再用最小割对半分
                sub = self._split_by_subdir(name, files)
                if len(sub) <= 1:
                    sub = self._split_by_min_cut(name, files, graph, file_tokens)

                # ② 两种办法都切不动
                if len(sub) <= 1:
                    if name not in oversized:
                        oversized.append(name)
                    continue

                del groups[name]
                groups.update(sub)
                changed = True

            if not changed:
                break

        # ③ 层数用尽后仍然超预算的，一并标记
        for name, files in groups.items():
            if sum(file_tokens.get(f, 0) for f in files) > budget and name not in oversized:
                oversized.append(name)

        return groups, oversized

    @staticmethod
    def _unique_group_name(groups: dict, base: str) -> str:
        if base not in groups:
            return base
        i = 2
        while f"{base}#{i}" in groups:
            i += 1
        return f"{base}#{i}"

    @staticmethod
    def _split_by_subdir(name: str, files: set[str]) -> dict[str, set[str]]:
        """按下一层目录拆。拆不动（文件都在同一层）返回空字典。"""
        buckets: dict[str, set[str]] = defaultdict(set)
        for f in files:
            parts = f.split("/")
            if len(parts) <= 2:
                buckets[name].add(f)          # 仍在原层，无法继续下钻
            else:
                buckets["/".join(parts[:3]) if len(parts) > 3 else "/".join(parts[:2])].add(f)
        buckets = {k: v for k, v in buckets.items() if v}
        # 只有一个桶说明没拆动
        return buckets if len(buckets) > 1 else {}

    def _split_by_min_cut(self, name: str, files: set[str],
                          graph: DependencyGraph, file_tokens) -> dict[str, set[str]]:
        """最小割近似：按「与外部联系最少的文件」逐次剥离，直到一半预算。

        真正的全局最小割（Stoer-Wagner）在几十万节点上代价过高，
        这里用「入度+出度」作为连接强度的代理指标做贪心剥离，效果足够，
        且结果可复现（排序稳定）。
        """
        ordered = sorted(files, key=lambda f: (graph.in_degree(f) + graph.out_degree(f), f))
        total = sum(file_tokens.get(f, 0) for f in files)
        half = total / 2

        left: set[str] = set()
        acc = 0
        for f in ordered:
            if acc >= half:
                break
            left.add(f)
            acc += file_tokens.get(f, 0)

        right = files - left
        if not left or not right:
            # P0：贪心累加出现空桶（大文件排在最后、或单文件超过总量一半）时，
            # 不再把整组判成 oversized；先把最大文件单独拆出，其余文件继续递归。
            if len(files) <= 1:
                return {}
            largest = max(files, key=lambda f: (file_tokens.get(f, 0), f))
            rest = files - {largest}
            if not rest:
                return {}
            return {f"{name}#1": {largest}, f"{name}#2": rest}
        # 命名沿用原区名加后缀，保证区名可读、且与目录语义不冲突
        return {f"{name}#1": left, f"{name}#2": right}

    # ---------------- ④ 合并 ----------------
    def _merge_small(self, groups, graph, file_tokens, file_lines,
                     budget: int | None = None) -> dict[str, set[str]]:
        """把小而内聚的相邻区并入邻居（P-03，SRS F-2-02 已写明判据）。

        合并判据（三个条件必须同时成立）：
            ① 合并后 token 不超过预算
            ② 两区之间存在调用/依赖边（否则没有合并的理由）
            ③ 两区之间的边数 ÷ 两区相关边数 ≥ merge_gain_ratio
               相关边数 = 两区各自的出边数之和 − 两区之间的边数（避免重复计数）

        判据 ③ 的意义：只有当两个区的耦合「足够紧」时才合并，
        否则合出来的是一个内部松散的大区，反而降低文档可读性。
        """
        def tokens(g: str) -> int:
            return sum(file_tokens.get(f, 0) for f in groups[g])

        limit = self.cfg.max_zone_tokens if budget is None else budget

        def edges_between(a: str, b: str) -> int:
            n = 0
            bset = groups[b]
            for f in groups[a]:
                for e in graph.out_edges(f):
                    if e.dst in bset:
                        n += 1
            aset = groups[a]
            for f in groups[b]:
                for e in graph.out_edges(f):
                    if e.dst in aset:
                        n += 1
            return n

        def involved_edges(g: str) -> int:
            n = 0
            for f in groups[g]:
                n += graph.out_degree(f) + graph.in_degree(f)
            return n

        changed = True
        while changed:
            changed = False
            small = sorted([g for g in groups if tokens(g) < self.cfg.min_zone_tokens],
                           key=lambda g: (tokens(g), g))
            for g in small:
                if g not in groups:
                    continue
                best, best_ratio = None, 0.0
                for other in groups:
                    if other == g:
                        continue
                    # ① 预算
                    if tokens(g) + tokens(other) > limit:
                        continue
                    # ② 必须相邻
                    between = edges_between(g, other)
                    if between <= 0:
                        continue
                    # ③ 耦合度
                    denom = max(1, involved_edges(g) + involved_edges(other) - between)
                    ratio = between / denom
                    if ratio > best_ratio:
                        best, best_ratio = other, ratio

                if best is not None and best_ratio >= self.cfg.merge_gain_ratio:
                    groups[best] |= groups.pop(g)
                    changed = True
        return groups

    # ---------------- ⑤ 桥接与环 ----------------
    def _bridge_symbols(self, cross_fan_in: dict[str, set[str]],
                        groups: dict[str, set[str]], info: RepoInfo) -> list[BridgeSymbol]:
        """被 2 个以上模块区引用的文件 → 桥接符号候选（F-2-04）。"""
        out: list[BridgeSymbol] = []
        for target, zones in sorted(cross_fan_in.items(), key=lambda kv: -len(kv[1])):
            if len(zones) < 2:
                continue
            out.append(BridgeSymbol(
                symbol=target,
                used_by_zones=sorted(zones),
                file=target,
                signature="",       # 签名由骨架提取器补齐
            ))
        return out

    @staticmethod
    def _cross_zone_cycles(graph: DependencyGraph, group_of: dict[str, str]) -> list[list[str]]:
        """把文件级环投影到区级，只保留跨区的环。"""
        raw = graph.cycles(limit=200)
        out: list[list[str]] = []
        for cycle in raw:
            zones = [group_of.get(n, "") for n in cycle if group_of.get(n)]
            if len({z for z in zones if z}) > 1:
                out.append(cycle)
        return out

    # ---------------- 辅助 ----------------
    def _depends_on(self, name: str, groups: dict[str, set[str]],
                    graph: DependencyGraph) -> list[str]:
        deps: set[str] = set()
        own = groups[name]
        for f in own:
            for e in graph.out_edges(f):
                for other, files in groups.items():
                    if other != name and e.dst in files:
                        deps.add(other)
        return sorted(deps)

    def _cross_zone_calls(self, name: str, groups: dict[str, set[str]],
                          info: RepoInfo) -> list[dict]:
        """跨区调用边，供对账重点核对。这里只放文件级线索，符号级由 Agent 补全。"""
        return []

    @staticmethod
    def _zone_id(name: str) -> str:
        return "z-" + hashlib.sha1(name.encode()).hexdigest()[:6]

    @staticmethod
    def _fingerprint(files: set[str], info: RepoInfo) -> str:
        """模块区指纹 = 区内每个文件的「路径 + 内容哈希」的摘要。

        用内容哈希而不是文件大小：改一个字符但长度不变时，大小指纹会漏判，
        增量更新就会错误地复用旧结果。
        """
        payload = "\n".join(
            f"{f.path}:{f.content_hash or f.bytes}"
            for f in sorted(info.files, key=lambda x: x.path) if f.path in files
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]
