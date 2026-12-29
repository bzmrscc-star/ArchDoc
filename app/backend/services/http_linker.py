"""接口契约链接服务（P-04）。

把 static_analysis.http_endpoints 的抽取能力应用到整个仓库，
产出一份 `http_links.json`，并在文档/覆盖率/调用图中体现。

它回答一个静态调用图回答不了的问题：
    「被分析仓库的前端调用了后端的哪些接口？」
"""
from __future__ import annotations

from pathlib import Path

from ..models.repo import RepoInfo
from ..static_analysis.http_endpoints import (
    HttpCall,
    HttpLinkResult,
    Route,
    extract_backend_routes,
    extract_http_calls,
    link,
)

# 只看这些语言，避免把二进制/文档读进来
_EXTRACT_LANGS = {"java", "python", "typescript", "javascript"}
# 单文件读取上限，防止误读巨型文件
_MAX_BYTES = 2_000_000


class HttpLinker:
    """扫描整个仓库，抽取接口表与调用表并做对账。"""

    def __init__(self, *, max_files: int = 20000):
        self.max_files = max_files

    def run(self, root: Path, info: RepoInfo) -> HttpLinkResult:
        routes: list[Route] = []
        calls: list[HttpCall] = []

        for count, fi in enumerate(info.files):
            if count >= self.max_files:
                break
            if fi.language not in _EXTRACT_LANGS:
                continue
            if fi.bytes > _MAX_BYTES:
                continue
            try:
                text = (root / fi.path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            # 两个方向都试：一个文件可能既是后端（暴露接口）又是前端（调用接口）
            try:
                routes.extend(extract_backend_routes(fi.path, text, fi.language))
            except Exception:  # noqa: BLE001 - 单个文件抽取失败不能中断全局
                pass
            try:
                calls.extend(extract_http_calls(fi.path, text, fi.language))
            except Exception:  # noqa: BLE001
                pass

        return link(routes, calls)

    # ------------------------------------------------------------------
    @staticmethod
    def attach_to_zones(result: HttpLinkResult, zones) -> None:
        """把接口契约边挂到对应的模块区上。

        这样「模块分析」里就能看到：本区的某个前端调用，对应哪个区的哪个后端接口。
        这是把两个原本互不相识的区缝起来的地方。
        """
        if not result.links:
            return

        def zone_of(path: str):
            for z in zones:
                if path in z.files:
                    return z
            return None

        for lk in result.links:
            bz = zone_of(lk.backend_file)
            fz = zone_of(lk.frontend_file)
            if bz is None or fz is None or bz.id == fz.id:
                continue
            edge = {
                "kind": "http",
                "method": lk.method,
                "path": lk.path,
                "to": fz.name,
                "symbol": f"{lk.backend_file}:{lk.backend_line}",
                "evidence": f"L{lk.frontend_line}",
            }
            bz.cross_zone_calls.append(edge)
            edge_back = dict(edge)
            edge_back["to"] = bz.name
            edge_back["symbol"] = f"{lk.frontend_file}:{lk.frontend_line}"
            edge_back["evidence"] = f"L{lk.backend_line}"
            fz.cross_zone_calls.append(edge_back)

    @staticmethod
    def gap_items(result: HttpLinkResult) -> list[dict]:
        """把死接口与缺失接口转成缺口条目，供覆盖率视图展示。"""
        items: list[dict] = []
        for r in result.dead_endpoints:
            items.append({
                "zone": r.file,
                "path": f"{r.method} {r.path}",
                "reason": f"后端暴露但前端未调用（{r.file}:{r.line}）",
            })
        for c in result.missing_endpoints:
            items.append({
                "zone": c.file,
                "path": f"{c.method} {c.path}",
                "reason": f"前端调用但后端无对应接口（{c.file}:{c.line}）",
            })
        return items
