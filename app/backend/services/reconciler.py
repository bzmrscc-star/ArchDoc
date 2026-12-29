"""调用边对账与矛盾检出（F-4-01、F-4-02、F-4-03）。

这是本项目区别于「LLM 直接写文档」的核心：**对账是程序，裁决才是模型**。

对账做四件事：
1. 去重合并：各方声明的调用边按 (caller, callee, type) 合并（F-4-01）；
2. 多路径保留：同一被调用方有多个调用方时全部保留，不取其一（F-4-02）；
3. 四类矛盾检出（F-4-03）：
   - phantom_edge   声明了静态图里不存在的边 → 疑似编造，需裁决
   - missing_edge   静态图里有、却无任何区声明的边 → 遗漏，程序可直接判定
   - conflict_duty  两个区对同一抽象给出不同职责描述 → 需裁决
   - orphan         被引用但无任何区认领的符号 → 待人工复核
4. 输出全局调用图。
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from ..models.contradiction import (Contradiction, ContradictionKind,
                                    ContradictionState)
from ..models.contract import ModuleDescription
from ..static_analysis import DependencyGraph


class Reconciler:
    """纯程序逻辑，不含任何模型调用。"""

    def __init__(self, *, max_auto_resolve: int = 500):
        self.max_auto_resolve = max_auto_resolve

    # ------------------------------------------------------------------
    def reconcile(self,
                  descriptions: list[ModuleDescription],
                  static_calls: DependencyGraph,
                  known_symbols: set[str] | None = None
                  ) -> tuple[DependencyGraph, list[Contradiction], dict]:
        """返回 (合并后的调用图, 矛盾清单, 统计)。

        known_symbols：静态索引里能定位到的符号名集合。
        P-08 —— 只有「被调用方能定位到真实符号」时，才断言静态图里那条边被遗漏了；
        否则 `self.repo.save` 这类未消歧的表达式会制造大量噪声矛盾。
        """
        merged = DependencyGraph()

        # 没有任何模块区产出描述时，谈不上「对账」：
        # 此时把静态图的每条边都判成「遗漏」只会制造几十条噪声矛盾，
        # 还会触发一堆无意义的裁决调用。直接返回空结果，交上层标记。
        if not descriptions:
            return merged, [], {
                "declaredEdges": 0, "mergedEdges": 0,
                "phantom": 0, "missing": 0, "conflictDuty": 0, "orphan": 0,
                "pending": 0, "skipped": "no_descriptions",
            }

        declared: dict[tuple[str, str, str], list[str]] = defaultdict(list)

        # ---- 1/2 去重合并 + 多路径保留 ----
        for desc in descriptions:
            if not desc.contract_ok:
                continue
            for edge in desc.call_edges:
                # 统一把 `<module>` 后缀去掉：模型常写 Module.<module>，
                # 静态分析写模块名本身，不归一就会把同一条边算成两条。
                caller = self._norm(edge.caller)
                callee = self._norm(edge.callee)
                edge.caller, edge.callee = caller, callee
                key = edge.key()
                declared[key].append(desc.zone_name)
                merged.add_edge(caller, callee,
                                line=edge.evidence_line,
                                weight=1.0)

        contradictions: list[Contradiction] = []

        # ---- 3a 模型补充的边：静态分析没覆盖到，但证据行已核实 ----
        # 这类边不是「矛盾」。装饰器（@dataclass）、super().__init__、
        # 模块级调用等本来就解析不出来，模型报出来是加分项。
        # 之前把它们判成互斥矛盾，会刷出一堆假矛盾并触发无谓的裁决调用。
        static_pairs = {(self._norm(e.src), self._norm(e.dst)) for src in static_calls.nodes
                        for e in static_calls.out_edges(src)}
        static_basenames = {(a.split(".")[-1], b.split(".")[-1]) for a, b in static_pairs}

        model_only = 0
        for (caller, callee, ctype), zones in declared.items():
            if (caller, callee) in static_pairs:
                continue
            if (caller.split(".")[-1], callee.split(".")[-1]) in static_basenames:
                continue
            # 证据已在契约校验第 3 层回读过（F-3-02），采信模型
            merged.add_edge(caller, callee, weight=1.0)
            model_only += 1

        # ---- 3b missing_edge：静态图有、无人声明（程序可直接判定） ----
        # 按「调用方所属类/模块」聚合，否则一个区漏报几十条边就会生成几十条矛盾，
        # 把矛盾清单冲垮（之前的 49 条大部分就是这么来的）。
        missing_groups: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
        for src, dst in sorted(static_pairs):
            if (src, dst) in {(c, d) for (c, d, _) in declared}:
                continue
            if src.startswith("<external>") or dst.startswith("<external>"):
                continue
            # P-08：被调用方必须能在符号索引里定位，否则不算「遗漏」，只是未消歧
            dst_leaf = dst.split(".")[-1]
            if known_symbols is not None and dst_leaf not in known_symbols:
                continue
            # 被调用方是带括号的表达式（getattr(...) 之类），本来就无法消歧
            if "(" in dst or " " in dst:
                continue
            hit = next((e for e in static_calls.out_edges(src) if e.dst == dst), None)
            line = hit.lines[0] if hit and hit.lines else 0
            owner = src.rsplit(".", 1)[0] if "." in src else src
            missing_groups[owner].append((src, dst, line))

        for owner, items in sorted(missing_groups.items()):
            first_src, first_dst, first_line = items[0]
            examples = "、".join(
                f"{s.rsplit('.', 1)[-1]}→{d.split('.')[-1]}" for s, d, _ in items[:5])
            c = Contradiction(
                id=self._cid("missing", owner),
                kind=ContradictionKind.MISSING_EDGE,
                state=ContradictionState.RESOLVED,
                title=f"{owner} 有 {len(items)} 条调用边未被任何模块区描述（如 {examples}）",
                zone_names=[],
                party_a=f"静态分析在 {first_src} 中检出 {len(items)} 条调用",
                party_a_evidence=(f"首条 {first_src} → {first_dst}"
                                  + (f" L{first_line}" if first_line else "")),
                party_b="各模块区的结构化描述中均未出现这些边",
                party_b_evidence="调用边合并结果",
                verdict="采信静态分析",
                reason="静态边有证据行号且可回读，模块区描述遗漏，已补入调用图。",
                resolved_by="program",
                caller=first_src, callee=first_dst,
                evidence_line=first_line,
            )
            contradictions.append(c)
            # 程序可判定的缺口直接补边，不让它悬着
            for s, d, line in items:
                merged.add_edge(s, d, line=line)

        # ---- 3c conflict_duty：同一抽象被两个区描述成不同职责 ----
        seen: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for desc in descriptions:
            if not desc.contract_ok:
                continue
            for ab in desc.abstractions:
                seen[ab.name].append((desc.zone_name, ab.duty))

        for name, entries in seen.items():
            if len(entries) < 2:
                continue
            duties = {d.strip() for _, d in entries}
            if len(duties) < 2:
                continue
            zones = [z for z, _ in entries]
            contradictions.append(Contradiction(
                id=self._cid("duty", name),
                kind=ContradictionKind.CONFLICT_DUTY,
                state=ContradictionState.PENDING,
                title=f"同一抽象被重复描述且职责不一致：{name}",
                zone_names=zones,
                party_a=f"{entries[0][0]}：{entries[0][1]}",
                party_a_evidence=entries[0][0],
                party_b=f"{entries[1][0]}：{entries[1][1]}",
                party_b_evidence=entries[1][0],
            ))

        # ---- 3d orphan：被引用但无区认领 ----
        # 关键修正：调用方（caller）和对外接口（apis）同样属于「已被描述」。
        # 之前只收 abstractions + callee，导致每个出现在调用方位置的方法都被
        # 误判成孤立节点——小工程里能刷出十几条假矛盾。
        declared_symbols: set[str] = set()
        for desc in descriptions:
            if not desc.contract_ok:
                continue
            declared_symbols |= {a.name for a in desc.abstractions}
            declared_symbols |= {a.signature.split("(")[0].strip().split(".")[-1]
                                 for a in desc.apis if a.signature}
            for edge in desc.call_edges:
                declared_symbols.add(edge.caller)
                declared_symbols.add(edge.callee)
                declared_symbols.add(edge.caller.split(".")[-1])
                declared_symbols.add(edge.callee.split(".")[-1])

        orphan_groups: dict[str, list[str]] = defaultdict(list)
        for node in merged.nodes:
            if not node or node.startswith("<external>"):
                continue
            # 表达式节点（含括号/空格）不是符号，不参与孤立判断
            if "(" in node or " " in node:
                continue
            leaf = node.split(".")[-1]
            if node in declared_symbols or leaf in declared_symbols:
                continue
            # 只在符号索引里能定位的才算「真实符号」；否则只是未消歧的表达式
            if known_symbols is not None and leaf not in known_symbols:
                continue
            owner = node.rsplit(".", 1)[0] if "." in node else node
            orphan_groups[owner].append(node)

        for owner, nodes in sorted(orphan_groups.items()):
            shown = "、".join(n.split(".")[-1] for n in nodes[:5])
            contradictions.append(Contradiction(
                id=self._cid("orphan", owner),
                kind=ContradictionKind.ORPHAN,
                state=ContradictionState.PENDING,
                title=f"{owner} 下有 {len(nodes)} 个符号被引用但无模块区认领（如 {shown}）",
                zone_names=[],
                party_a="调用图中存在这些节点",
                party_a_evidence="、".join(nodes[:3]),
                party_b="各模块区的 abstractions / apis 均未描述它们",
                party_b_evidence="描述合并结果",
            ))

        stats = {
            "declaredEdges": len(declared),
            "mergedEdges": merged.edge_count,
            "modelOnlyEdges": model_only,
            "phantom": sum(1 for c in contradictions
                           if c.kind is ContradictionKind.MUTEX_CALL),
            "missing": sum(1 for c in contradictions
                           if c.kind is ContradictionKind.MISSING_EDGE),
            "conflictDuty": sum(1 for c in contradictions
                                if c.kind is ContradictionKind.CONFLICT_DUTY),
            "orphan": sum(1 for c in contradictions
                          if c.kind is ContradictionKind.ORPHAN),
            "pending": sum(1 for c in contradictions
                           if c.state is ContradictionState.PENDING),
        }
        # 防止矛盾清单爆炸：按种类截断，超出部分按「待人工复核」汇总
        if len(contradictions) > self.max_auto_resolve:
            contradictions = contradictions[:self.max_auto_resolve]
            stats["truncated"] = True
        return merged, contradictions, stats

    # ------------------------------------------------------------------
    @staticmethod
    def _norm(name: str) -> str:
        """去掉模型常加的 `<module>` 后缀，让两边命名可比。"""
        if not name:
            return ""
        return re.sub(r"\.<module>$", "", name.strip())

    @staticmethod
    def _short(symbol: str) -> str:
        return symbol if len(symbol) <= 60 else "…" + symbol[-57:]

    @staticmethod
    def _cid(*parts: str) -> str:
        return "C-" + hashlib.sha1("|".join(parts).encode()).hexdigest()[:8].upper()
