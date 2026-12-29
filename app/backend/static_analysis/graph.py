"""依赖图（F-1-04）。

节点是文件（L1）或符号（L2），边带权重。分区器只消费 L1 图——因为 L1 覆盖全，
L2 有 15% 左右的解析失败，拿 L2 分区会误判「两块不相干」。
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field


@dataclass
class Edge:
    src: str
    dst: str
    weight: float = 1.0
    lines: list[int] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"from": self.src, "to": self.dst, "weight": self.weight,
                "lines": self.lines[:10]}


class DependencyGraph:
    """带权有向图，附带常用的图算法。"""

    def __init__(self) -> None:
        self._out: dict[str, dict[str, Edge]] = defaultdict(dict)
        self._in: dict[str, dict[str, Edge]] = defaultdict(dict)
        self.nodes: set[str] = set()

    # ---------------- 构建 ----------------
    def add_node(self, node: str) -> None:
        self.nodes.add(node)

    def add_edge(self, src: str, dst: str, line: int = 0, weight: float = 1.0) -> None:
        if src == dst:
            return
        self.nodes.add(src)
        self.nodes.add(dst)
        edge = self._out[src].get(dst)
        if edge is None:
            edge = Edge(src=src, dst=dst, weight=weight)
            self._out[src][dst] = edge
            self._in[dst][src] = edge
        else:
            edge.weight += weight
        if line:
            edge.lines.append(line)

    # ---------------- 查询 ----------------
    def out_edges(self, node: str) -> list[Edge]:
        return list(self._out.get(node, {}).values())

    def in_edges(self, node: str) -> list[Edge]:
        return list(self._in.get(node, {}).values())

    def out_degree(self, node: str) -> int:
        return len(self._out.get(node, {}))

    def in_degree(self, node: str) -> int:
        return len(self._in.get(node, {}))

    def neighbors(self, node: str) -> set[str]:
        return set(self._out.get(node, {})) | set(self._in.get(node, {}))

    @property
    def edge_count(self) -> int:
        return sum(len(v) for v in self._out.values())

    # ---------------- 算法 ----------------
    def entry_points(self) -> list[str]:
        """零入度节点 = 入口（SRS F-1-05 入口点清单）。

        比从构建配置里「猜」入口更稳：不依赖 README 写得对不对，
        也不依赖构建文件是否规整。
        """
        return sorted(n for n in self.nodes if self.in_degree(n) == 0)

    def cycles(self, limit: int = 50) -> list[list[str]]:
        """检出跨模块循环依赖。

        循环依赖是分区的天敌：无论怎么切，至少有一条边会被切断。
        全量 Tarjan 对超大图偏重，这里用迭代式 DFS 找长度受限的环。
        """
        found: list[list[str]] = []
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {n: WHITE for n in self.nodes}
        stack: list[tuple[str, list[str]]] = []

        def dfs(start: str) -> None:
            if len(found) >= limit:
                return
            color[start] = GRAY
            stack.append((start, [start]))
            while stack:
                node, path = stack[-1]
                moved = False
                for nxt in self._out.get(node, {}):
                    if len(found) >= limit:
                        break
                    if color.get(nxt) == GRAY:
                        idx = path.index(nxt) if nxt in path else -1
                        if idx != -1:
                            found.append(path[idx:] + [nxt])
                    elif color.get(nxt) == WHITE:
                        color[nxt] = GRAY
                        stack.append((nxt, path + [nxt]))
                        moved = True
                        break
                if not moved:
                    color[node] = BLACK
                    stack.pop()

        for n in sorted(self.nodes):
            if color.get(n) == WHITE:
                dfs(n)
        return found

    def fan_in_across(self, groups: dict[str, str]) -> dict[str, set[str]]:
        """跨组 fan-in：某个节点被哪些「组」调用。

        分区器用它找桥接符号——被 2 个以上区调用的符号必须进共享骨架。
        groups: node -> group_id
        """
        result: dict[str, set[str]] = defaultdict(set)
        for src, targets in self._out.items():
            gsrc = groups.get(src)
            for dst in targets:
                gdst = groups.get(dst)
                if gsrc and gdst and gsrc != gdst:
                    result[dst].add(gsrc)
        return dict(result)

    def cut_weight(self, group_of: dict[str, str]) -> int:
        """给定分组方案，返回被切断的边数——即分区质量的目标函数。"""
        cut = 0
        for src, targets in self._out.items():
            gs = group_of.get(src)
            for dst in targets:
                gd = group_of.get(dst)
                if gs and gd and gs != gd:
                    cut += 1
        return cut

    def to_dot(self, *, rankdir: str = "LR", group_of: dict[str, str] | None = None) -> str:
        lines = ["digraph callgraph {", f'  rankdir={rankdir};',
                 '  node [shape=box, fontsize=10];']
        for src, targets in self._out.items():
            for dst, edge in targets.items():
                count = max(1, int(round(edge.weight or 1)))
                lines.append(f'  "{src}" -> "{dst}" [label="×{count}"];')
        if group_of:
            by_group: dict[str, list[str]] = defaultdict(list)
            for node, g in group_of.items():
                by_group[g].append(node)
            for i, (g, nodes) in enumerate(sorted(by_group.items())):
                body = "; ".join(f'"{n}"' for n in sorted(nodes))
                lines.append(f'  subgraph cluster_{i} {{ label="{g}"; {body}; }}')
        lines.append("}")
        return "\n".join(lines)

    def to_json(self) -> dict:
        return {
            "nodes": sorted(self.nodes),
            "edges": [e.to_dict() for src in self._out for e in self._out[src].values()],
        }

    def fingerprint(self) -> str:
        """整图指纹，用于判断是否发生结构性变化。"""
        payload = "\n".join(
            f"{src}->{dst}" for src in sorted(self._out) for dst in sorted(self._out[src]))
        return hashlib.sha256(payload.encode()).hexdigest()[:16]
