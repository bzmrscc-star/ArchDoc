"""导出组件（F-5-02、F-5-03、F-5-04）。

一次分析产出四份交付物：
    output/architecture.docx     架构文档（带目录）
    output/architecture.md       架构文档（便于版本管理）
    output/callgraph.json        机器可读调用图
    output/callgraph.dot         Graphviz 可渲染
    output/contradictions.md     矛盾清单
    output/contradictions.docx   矛盾清单（Word）
    output/zones.json            分区结果
"""
from __future__ import annotations

import json
from pathlib import Path

from ..models.contradiction import Contradiction
from ..models.zone import PartitionResult
from ..settings import RuntimeSettings
from ..static_analysis import DependencyGraph


class Exporter:
    def __init__(self, runtime: RuntimeSettings):
        self.out = runtime.output_path

    # ================= 架构文档 =================
    def document_markdown(self, document: dict, meta: dict,
                          path: Path | None = None) -> str:
        """生成 Markdown。传 path 则同时落盘——之前只返回字符串没写文件，
        导致 output/architecture.md 一直缺失。"""
        lines = [f"# {document.get('title', '架构文档')}", ""]
        lines.append(f"> {meta.get('repo', '')} · {meta.get('lines', 0)} 行 · "
                     f"{meta.get('zones', 0)} 个模块区 · 生成于 {meta.get('generatedAt', '')}")
        lines.append("")
        for sec in document.get("sections", []):
            lines.append(f"## {sec.get('title', '')}")
            lines.append("")
            for block in sec.get("blocks", []):
                lines.extend(self._block_md(block))
                lines.append("")
        text = "\n".join(lines)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return text

    @staticmethod
    def _block_md(block: dict) -> list[str]:
        kind = block.get("type")
        if kind == "paragraph":
            return [str(block.get("text", ""))]
        if kind == "note":
            return [f"> {block.get('text', '')}"]
        if kind == "list":
            return [f"- {item}" for item in block.get("items", [])]
        if kind == "table":
            headers = block.get("headers") or []
            rows = block.get("rows") or []
            out = ["| " + " | ".join(map(str, headers)) + " |",
                   "| " + " | ".join("---" for _ in headers) + " |"]
            for row in rows:
                out.append("| " + " | ".join(map(str, row)) + " |")
            return out
        return []

    def document_docx(self, document: dict, meta: dict, path: Path) -> Path:
        """用 python-docx 生成带目录的 Word 文档。

        Word 的自动目录是域，python-docx 无法求值，所以这里写一个静态目录，
        并在正文用 Heading 样式，使用者可在 Word 里右键「更新域」升级为自动目录。
        """
        from docx import Document as Docx
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt

        doc = Docx()
        title = doc.add_heading(document.get("title", "架构文档"), level=0)
        title.alignment = WD_ALIGN_PARAGRAPH.CENTER

        sub = doc.add_paragraph(
            f"{meta.get('repo', '')} · {meta.get('lines', 0)} 行 · "
            f"{meta.get('zones', 0)} 个模块区 · 生成于 {meta.get('generatedAt', '')}")
        sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
        sub.runs[0].font.size = Pt(9)

        doc.add_heading("目录", level=1)
        for i, sec in enumerate(document.get("sections", []), 1):
            doc.add_paragraph(f"{i}. {sec.get('title', '')}")

        for sec in document.get("sections", []):
            doc.add_heading(sec.get("title", ""), level=1)
            for block in sec.get("blocks", []):
                self._block_docx(doc, block)

        path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(path))
        return path

    @staticmethod
    def _block_docx(doc, block: dict) -> None:
        kind = block.get("type")
        if kind == "paragraph":
            doc.add_paragraph(str(block.get("text", "")))
        elif kind == "note":
            p = doc.add_paragraph()
            run = p.add_run(str(block.get("text", "")))
            run.italic = True
        elif kind == "list":
            for item in block.get("items", []):
                doc.add_paragraph(str(item), style="List Bullet")
        elif kind == "table":
            headers = block.get("headers") or []
            rows = block.get("rows") or []
            if not headers:
                return
            table = doc.add_table(rows=1, cols=len(headers))
            table.style = "Table Grid"
            for i, h in enumerate(headers):
                cell = table.rows[0].cells[i]
                cell.text = str(h)
                for p in cell.paragraphs:
                    for r in p.runs:
                        r.bold = True
            for row in rows:
                cells = table.add_row().cells
                for i, val in enumerate(row[:len(headers)]):
                    cells[i].text = str(val)

    # ================= 调用图 =================
    def callgraph_json(self, graph: DependencyGraph, partition: PartitionResult,
                       path: Path, http_links: dict | None = None,
                       symbol_index: dict | None = None) -> Path:
        zone_of_file = {f: z.name for z in partition.zones for f in z.files}
        payload = {
            "project": partition.repo.get("root", ""),
            "stats": {
                "nodes": len(graph.nodes),
                "edges": graph.edge_count,
                "httpLinks": (http_links or {}).get("summary", {}).get("linked", 0),
            },
            "zones": [z.to_dict() for z in partition.zones],
            "nodes": sorted(graph.nodes),
            "edges": [
                {
                    "from": e.src, "to": e.dst,
                    "weight": e.weight,
                    "evidence": [f"L{n}" for n in e.lines[:5]],
                    "fromZone": zone_of_file.get(e.src, ""),
                }
                for src in sorted(graph.nodes)
                for e in graph.out_edges(src)
            ],
            # P-04：HTTP 接口契约边。它不是调用边，但同样是「可核验的跨模块关系」
            "httpLinks": (http_links or {}).get("links", []),
            "httpGaps": {
                "deadEndpoints": (http_links or {}).get("deadEndpoints", []),
                "missingEndpoints": (http_links or {}).get("missingEndpoints", []),
            },
            "unresolved": [],
            "symbolIndex": symbol_index or {},
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def callgraph_dot(self, graph: DependencyGraph, partition: PartitionResult,
                      path: Path) -> Path:
        zone_of_file = {f: z.name for z in partition.zones for f in z.files}
        text = graph.to_dot(group_of=zone_of_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    # ================= 矛盾清单 =================
    def contradictions_markdown(self, contradictions: list[Contradiction],
                                path: Path) -> Path:
        lines = ["# 矛盾清单", ""]
        counts = {"resolved": 0, "pending": 0, "retry": 0}
        for c in contradictions:
            counts[c.state.value] = counts.get(c.state.value, 0) + 1
        lines.append(f"共 {len(contradictions)} 条：已裁决 {counts['resolved']}、"
                     f"待人工复核 {counts['pending']}、待重试 {counts['retry']}")
        lines.append("")

        for c in contradictions:
            lines.append(f"## {c.id} {c.title}")
            lines.append("")
            lines.append(f"- 类型：{c.kind.value}")
            lines.append(f"- 状态：{c.state.value}")
            if c.zone_names:
                lines.append(f"- 涉及模块区：{', '.join(c.zone_names)}")
            lines.append("")
            lines.append(f"**主张 A**：{c.party_a}  \n证据：`{c.party_a_evidence}`")
            lines.append("")
            lines.append(f"**主张 B**：{c.party_b}  \n证据：`{c.party_b_evidence}`")
            lines.append("")
            lines.append(f"**裁决**：{c.verdict}  ")
            lines.append(f"**理由**：{c.reason}  ")
            lines.append(f"**裁决方**：{c.resolved_by}")
            lines.append("")

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def contradictions_docx(self, contradictions: list[Contradiction],
                            path: Path) -> Path:
        from docx import Document as Docx
        from docx.enum.text import WD_ALIGN_PARAGRAPH

        doc = Docx()
        h = doc.add_heading("矛盾清单", level=0)
        h.alignment = WD_ALIGN_PARAGRAPH.CENTER

        counts = {"resolved": 0, "pending": 0, "retry": 0}
        for c in contradictions:
            counts[c.state.value] = counts.get(c.state.value, 0) + 1
        doc.add_paragraph(
            f"共 {len(contradictions)} 条：已裁决 {counts['resolved']}、"
            f"待人工复核 {counts['pending']}、待重试 {counts['retry']}")

        for c in contradictions:
            doc.add_heading(f"{c.id} {c.title}", level=2)
            for label, value in (
                ("类型", c.kind.value),
                ("状态", c.state.value),
                ("涉及模块区", ", ".join(c.zone_names) or "—"),
                ("主张 A", f"{c.party_a}（证据：{c.party_a_evidence}）"),
                ("主张 B", f"{c.party_b}（证据：{c.party_b_evidence}）"),
                ("裁决", c.verdict),
                ("理由", c.reason),
                ("裁决方", c.resolved_by),
            ):
                doc.add_paragraph(f"{label}：{value}")

        path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(path))
        return path
