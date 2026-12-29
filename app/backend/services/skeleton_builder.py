"""共享骨架提取（F-1-05）。

骨架不属于任何模块区，它挂在分区结果的同级字段上，
所有探索 Agent 共享同一份——这是「分头工作但整体认识一致」的前提。
"""
from __future__ import annotations

from pathlib import Path

from ..llm.tokens import estimate_text_tokens
from ..models.repo import RepoInfo
from ..models.zone import BridgeSymbol, Skeleton
from ..settings import PartitionSettings
from ..static_analysis import DependencyGraph

README_NAMES = ("README.md", "README.rst", "README.txt", "readme.md", "Readme.md")
EXCERPT_CHARS = 2000


class SkeletonBuilder:
    def __init__(self, partition: PartitionSettings):
        self.partition = partition

    def build(self, root: Path, info: RepoInfo, file_graph: DependencyGraph,
              bridge_symbols: list[BridgeSymbol]) -> Skeleton:
        top_dirs = sorted({f.path.split("/")[0] for f in info.files if "/" in f.path})
        readme = self._read_readme(root)

        skeleton = Skeleton(
            top_dirs=top_dirs,
            build_files=info.build_files,
            entry_points=info.entry_points or file_graph.entry_points()[:50],
            readme_excerpt=readme,
            bridge_symbols=bridge_symbols,
        )
        # 骨架自身也占预算（F-2-03 复核时必须算进去）
        skeleton.tokens = (
            sum(len(x) + 4 for x in top_dirs)
            + sum(len(x) + 4 for x in info.build_files)
            + sum(len(x) + 4 for x in skeleton.entry_points)
            + estimate_text_tokens(readme, self.partition)
            + sum(estimate_text_tokens(b.symbol + b.signature, self.partition)
                  for b in bridge_symbols)
        )
        return skeleton

    @staticmethod
    def _read_readme(root: Path) -> str:
        for name in README_NAMES:
            p = root / name
            if p.is_file():
                try:
                    return p.read_text(encoding="utf-8", errors="replace")[:EXCERPT_CHARS]
                except OSError:
                    return ""
        return ""
