"""离线模拟客户端（Mock）。

用途：**联调与演示**，不需要联网、不需要 API Key。
它不产生任何真实语义——只是把提示词里的代码块用静态分析读一遍，
合成一份「符合契约」的 JSON，好让探索 → 对账 → 统稿 → 导出整条链路能走通。

明确声明：
    这不是产品功能，产物不可作为架构文档使用。
    启用方式：ARCHDOC_LLM_PROVIDER=mock

它刻意复用 static_analysis.extractor，所以产出的调用边带有**真实的证据行号**，
能通过 contracts 的三层校验（含 P-07 的内容核实）——这正是它能当联调用途的原因。
"""
from __future__ import annotations

import json
import re

from ..static_analysis.extractor import analyze_file
from .base import LLMClient, LLMResponse, Message

# 从提示词里还原「### 文件 <path>（共 N 行...）」+ 代码围栏
_FILE_BLOCK = re.compile(
    r"###\s*文件\s+(?P<path>\S+?)（共\s*(?P<lines>\d+)\s*行[^）]*）\s*\n"
    r"(?:.*?)```[^\n]*\n(?P<code>.*?)\n```",
    re.S,
)

_MAX_ABSTRACTIONS = 12
_MAX_APIS = 12
_MAX_EDGES = 40


class MockClient(LLMClient):
    """确定性输出：同样的输入永远得到同样的输出，便于反复调试。"""

    def __init__(self, model: str = "mock"):
        super().__init__(model, timeout=5, temperature=0.0)

    async def complete(
        self,
        messages: list[Message],
        *,
        json_schema: dict | None = None,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        system = messages[0].content if messages else ""
        user = messages[-1].content if messages else ""

        if "代码仲裁者" in system:
            payload = self._arbitrate()
        elif "技术文档作者" in system:
            payload = self._compose()
        else:
            payload = self._explore(user)

        text = json.dumps(payload, ensure_ascii=False)
        return LLMResponse(
            text=text,
            prompt_tokens=max(1, len(user) // 4),
            completion_tokens=max(1, len(text) // 4),
            model=self.model,
            raw={"mock": True},
        )

    # ------------------------------------------------------------------
    def _explore(self, user: str) -> dict:
        abstractions: list[dict] = []
        apis: list[dict] = []
        edges: list[dict] = []
        file_count = 0
        parsed: list[tuple[str, object]] = []

        # 先把本区所有文件解析一遍，建立「叶子名 → 全限定名」表，
        # 这样调用边才能像真实模型那样输出全限定名，而不是 self.store.take。
        for m in _FILE_BLOCK.finditer(user):
            path = m.group("path").strip()
            total_lines = int(m.group("lines"))
            # 按行号还原到完整文件的占位数组：P1 分块提示只给了部分行，
            # 直接去掉行号前缀会让证据行号错位；用空白行补齐可保持绝对行号。
            reconstructed = [""] * total_lines
            for ln in m.group("code").splitlines():
                mm = re.match(r"^\s*(\d+)\|(.*)$", ln)
                if not mm:
                    continue
                idx = int(mm.group(1))
                if 1 <= idx <= total_lines:
                    reconstructed[idx - 1] = mm.group(2)
            code = "\n".join(reconstructed)
            file_count += 1
            try:
                fa = analyze_file(path, code, module_name=path)
            except Exception:  # noqa: BLE001 - 模拟客户端必须永远不崩
                continue
            parsed.append((path, fa))

        symbols_by_leaf: dict[str, list[str]] = {}
        for _path, fa in parsed:
            for sym in fa.symbols:
                if sym.qualified:
                    symbols_by_leaf.setdefault(sym.name, []).append(sym.qualified)

        from ..services.repo_indexer import RepoIndexer
        from ..static_analysis.extractor import analyze_file as _af  # noqa: F401

        for path, fa in parsed:
            for sym in fa.symbols[:_MAX_ABSTRACTIONS]:
                abstractions.append({
                    "name": sym.name,
                    "kind": "class",
                    "duty": f"{sym.name} 承担 {path} 中的主要职责（离线模拟）",
                    "file": path,
                    "line": sym.line,
                })
            for sym in fa.symbols[:_MAX_APIS]:
                if sym.kind in ("function", "method"):
                    apis.append({
                        "signature": sym.qualified or sym.name,
                        "kind": "method",
                        "file": path,
                        "line": sym.line,
                    })
            for call in fa.calls[:_MAX_EDGES]:
                expr = (call.callee or call.callee_expr or "").strip()
                if not expr:
                    continue
                resolved = RepoIndexer._resolve_callee(expr, call.caller, symbols_by_leaf)
                if not resolved:
                    continue
                edges.append({
                    "caller": call.caller,
                    "callee": resolved,
                    "type": "direct",
                    "evidenceFile": path,
                    "evidenceLine": call.line,
                })

        return {
            "duty": (f"该模块区包含 {file_count} 个源文件、"
                     f"{len(abstractions)} 个关键抽象、{len(apis)} 个对外接口"
                     f"（离线模拟输出，不含真实语义）。"),
            "abstractions": abstractions[:_MAX_ABSTRACTIONS],
            "apis": apis[:_MAX_APIS],
            "callEdges": edges[:_MAX_EDGES],
            "uncertain": [],
            "dataFlow": [],
        }

    # ------------------------------------------------------------------
    @staticmethod
    def _arbitrate() -> dict:
        return {
            "verdict": "A",
            "reason": "（离线模拟）按静态分析结果采信主张 A，仅用于联调。",
            "evidenceLines": [],
        }

    @staticmethod
    def _compose() -> dict:
        note = "（离线模拟）本段由 Mock 客户端生成，不含真实语义描述，仅用于验证链路。"
        return {
            "sections": [
                {"id": "overview", "title": "总览",
                 "blocks": [{"type": "paragraph", "text": note}]},
                {"id": "modules", "title": "逐模块说明",
                 "blocks": [{"type": "note", "text": note}]},
                {"id": "paths", "title": "跨模块关键路径",
                 "blocks": [{"type": "note", "text": note}]},
                {"id": "appendix", "title": "附录",
                 "blocks": [{"type": "note", "text": note}]},
            ]
        }
