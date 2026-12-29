"""汇总 Agent（F-5-01）。

基于「已验证的调用图 + 各模块的权威描述」统稿生成架构文档。
关键约束：它不做事实判断，只做组织与措辞——事实是否成立，在上一阶段已经由对账和裁决确定了。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..errors import LLMResponseError, LLMUnavailableError
from ..llm import LLMClient
from ..llm.base import Message
from ..llm.prompts import COMPOSER_SYSTEM, composer_user
from ..models.contract import ModuleDescription
from ..models.cost import CostSummary
from ..settings import PriceTier
from .base import AgentResult, BaseAgent

COMPOSER_SCHEMA = {
    "type": "object",
    "required": ["sections"],
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "title", "blocks"],
                "properties": {
                    "id": {"type": "string",
                           "enum": ["overview", "modules", "paths", "appendix"]},
                    "title": {"type": "string"},
                    "blocks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["type"],
                            "properties": {
                                "type": {"type": "string",
                                         "enum": ["paragraph", "table", "list", "note"]},
                                "text": {"type": "string"},
                                "rows": {"type": "array",
                                         "items": {"type": "array",
                                                   "items": {"type": "string"}}},
                                "headers": {"type": "array", "items": {"type": "string"}},
                                "items": {"type": "array", "items": {"type": "string"}},
                            },
                        },
                    },
                },
            },
        }
    },
}


@dataclass
class ComposerInput:
    repo_summary: dict
    descriptions: list[ModuleDescription]
    call_edges: list[dict]
    contradiction_summary: dict
    coverage: dict
    skeleton: dict = field(default_factory=dict)


class ComposerAgent(BaseAgent):
    """一次分析调用一次。"""

    phase = "compose"

    def __init__(self, client: LLMClient, cost: CostSummary, *,
                 price: PriceTier | None = None, max_attempts: int = 2):
        super().__init__(client, cost, price=price,
                         max_attempts=max_attempts)

    def json_schema(self) -> dict | None:
        return COMPOSER_SCHEMA

    async def run(self, data: ComposerInput) -> AgentResult:  # type: ignore[override]
        messages = [
            Message("system", COMPOSER_SYSTEM),
            Message("user", composer_user(
                data.repo_summary, data.descriptions, data.call_edges,
                data.contradiction_summary, data.coverage)),
        ]
        try:
            payload, tokens = await self.ask_json(messages, max_tokens=8192)
        except (LLMUnavailableError, LLMResponseError) as exc:
            # 降级：模型不可用或两次输出都无法解析为 JSON 时，用确定性模板
            # 拼一份结构完整、含各模块职责的文档，避免整个任务只在最后一步失败。
            return AgentResult(ok=True, payload=self.fallback_document(data),
                               error=str(exc), tokens=0)

        sections = payload.get("sections") or []
        if not sections:
            return AgentResult(ok=True, payload=self.fallback_document(data),
                               error="模型未返回章节，已使用模板兜底", tokens=tokens)

        # 总览开头必须有「核心功能」摘要；模型漏写时由程序补上，保证每份文档
        # 第一眼就能看到软件总体实现的最主要功能。
        self._ensure_core_summary(sections, data)

        # 缺口必须由程序注入，不能指望模型自觉（SRS 4.6 验收要求）
        self._inject_gaps(sections, data)
        return AgentResult(ok=True, payload={"sections": sections}, tokens=tokens)

    # ------------------------------------------------------------------
    @staticmethod
    def _core_summary_text(data: ComposerInput) -> str:
        """模型未给核心功能摘要时的确定性兜底：取几个模块职责的首句。"""
        parts: list[str] = []
        seen: set[str] = set()
        for desc in data.descriptions:
            duty = " ".join(str(desc.duty or "").split())
            if not duty:
                continue
            first = re.split(r"(?<=[。；;])", duty)[0].strip().rstrip("。；; ")
            if len(first) > 72:
                first = first[:70] + "…"
            if first and first not in seen:
                seen.add(first)
                parts.append(first)
            if len(parts) >= 3:
                break
        if parts:
            return "核心功能：" + "；".join(parts) + "。"
        files = data.repo_summary.get("files", 0)
        lines = data.repo_summary.get("lines", 0)
        return (f"核心功能：本仓库共 {files} 个文件、{lines} 行代码，"
                "核心能力分布在下列模块区中（详见逐模块说明）。")

    @staticmethod
    def _ensure_core_summary(sections: list[dict], data: ComposerInput) -> None:
        overview = next((s for s in sections if s.get("id") == "overview"), None)
        if overview is None:
            overview = next((s for s in sections
                             if "总览" in str(s.get("title", ""))
                             or "概述" in str(s.get("title", ""))), None)
        if overview is None:
            overview = {"id": "overview", "title": "总览", "blocks": []}
            sections.insert(0, overview)
        blocks = overview.setdefault("blocks", [])
        if not isinstance(blocks, list):
            blocks = []
            overview["blocks"] = blocks

        def is_core(block: dict) -> bool:
            if block.get("type") != "paragraph":
                return False
            text = str(block.get("text") or "").lstrip(" \t*#-")
            return text.startswith(("核心功能", "核心能力", "主要功能", "软件功能"))

        idx = next((i for i, b in enumerate(blocks) if is_core(b)), None)
        if idx is not None:
            if idx != 0:
                block = blocks.pop(idx)
                blocks.insert(0, block)
            return
        blocks.insert(0, {"type": "paragraph",
                          "text": ComposerAgent._core_summary_text(data)})

    # ------------------------------------------------------------------
    @staticmethod
    def _inject_gaps(sections: list[dict], data: ComposerInput) -> None:
        """若存在缺口，在附录里追加一条 note——即使模型漏写也必须出现。"""
        gap = data.coverage.get("uncoveredSymbols", 0)
        failed = data.coverage.get("failedZones", 0)
        if not gap and not failed:
            return
        appendix = next((s for s in sections if s.get("id") == "appendix"), None)
        if appendix is None:
            appendix = {"id": "appendix", "title": "附录", "blocks": []}
            sections.append(appendix)
        appendix.setdefault("blocks", []).append({
            "type": "note",
            "text": (f"本次分析存在缺口：{failed} 个模块区未完成校验，"
                     f"{gap} 个导出符号未被描述。缺口明细见「覆盖率与缺口」页签。"),
        })

    @staticmethod
    def fallback_document(data: ComposerInput) -> dict:
        """确定性兜底：不调模型也能产出一份结构完整的文档。"""
        modules_rows = [
            [d.zone_name, d.duty or "（未产出职责描述）"]
            for d in data.descriptions
        ]
        return {
            "sections": [
                {
                    "id": "overview", "title": "总览",
                    "blocks": [
                        {"type": "paragraph",
                         "text": ComposerAgent._core_summary_text(data)},
                        {"type": "paragraph", "text":
                            f"本仓库共 {data.repo_summary.get('files', 0)} 个文件、"
                            f"{data.repo_summary.get('lines', 0)} 行代码，"
                            f"划分为 {len(data.descriptions)} 个模块区。"},
                        {"type": "note", "text": "模型不可用或输出无法解析，本文档由确定性模板生成，"
                                                "仅包含结构信息，未包含模型润色。"},
                    ],
                },
                {
                    "id": "modules", "title": "逐模块说明",
                    "blocks": [{"type": "table",
                                "headers": ["模块区", "职责"],
                                "rows": modules_rows}],
                },
                {
                    "id": "paths", "title": "跨模块关键路径",
                    "blocks": [{"type": "list", "items":
                                [f"{e['caller']} → {e['callee']}"
                                 for e in data.call_edges[:20]] or ["（未检出跨模块调用）"]}],
                },
                {
                    "id": "appendix", "title": "附录",
                    "blocks": [{"type": "table",
                                "headers": ["指标", "数值"],
                                "rows": [[k, str(v)] for k, v in data.coverage.items()]}],
                },
            ]
        }
