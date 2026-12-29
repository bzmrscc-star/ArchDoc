# -*- coding: utf-8 -*-
"""P1：把超过单区预算的单文件按 tree-sitter 符号边界切块。

支持 Python / Java / Go / TypeScript / JavaScript（含 TSX/JSX）。
每个 chunk 包含：
    - 文件真实行号前缀（证据行号不变）；
    - 模块头（imports / package / 常量 / 模块 docstring）；
    - 例如一个超大类，则每个 chunk 再带类头与类级属性；
    - 一段连续的方法/函数，按 token 预算贪心组合。

如果单个函数/方法本身仍超预算，退化为带重叠的行窗口，保证不会把整块丢掉。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..llm.tokens import estimate_tokens, language_of
from ..settings import PartitionSettings
from ..static_analysis.parser import parse

_OVERLAP_LINES = 20

_CLASS_TYPES: dict[str, set[str]] = {
    "python": {"class_definition"},
    "java": {
        "class_declaration", "interface_declaration", "enum_declaration",
        "record_declaration",
    },
    "go": {"type_declaration"},
    "typescript": {
        "class_declaration", "interface_declaration", "enum_declaration",
        "type_alias_declaration",
    },
    "javascript": {"class_declaration"},
}

_FUNCTION_TYPES: dict[str, set[str]] = {
    "python": {"function_definition"},
    "java": {"method_declaration", "constructor_declaration"},
    "go": {"function_declaration", "method_declaration"},
    "typescript": {
        "function_declaration", "method_definition", "method_signature",
        "abstract_method_signature",
    },
    "javascript": {"function_declaration", "method_definition"},
}

_JS_FUNCTION_VALUES = {"arrow_function", "function_expression"}
_CLASS_BODY_TYPES = {
    "block", "class_body", "interface_body", "enum_body",
    "object_type", "field_declaration_list", "declaration_list",
}


@dataclass
class _Unit:
    """树上的一个类/函数定义（decorated_definition / export_statement 归到同一单位）。"""

    kind: str          # class | function
    start: int         # 1-based, span start
    end: int
    def_node: object   # declaration node
    span_node: object  # outer span node


def _has_function_value(node) -> bool:
    if node.type not in ("lexical_declaration", "variable_declaration"):
        return False
    for child in node.children:
        if child.type != "variable_declarator":
            continue
        value = child.child_by_field_name("value")
        if value is not None and value.type in _JS_FUNCTION_VALUES:
            return True
    return False


def _unwrap(node, language: str):
    """返回 (def_node, span_node)，把 export / decorator 外层包装归入声明范围。"""
    if language in ("typescript", "javascript") and node.type == "export_statement":
        for child in node.children:
            if child.type in _CLASS_TYPES[language] or child.type in _FUNCTION_TYPES[language]:
                return child, node
            if _has_function_value(child):
                return child, node
        return None, None
    if language == "python" and node.type == "decorated_definition":
        for child in node.children:
            if child.type in _CLASS_TYPES[language] or child.type in _FUNCTION_TYPES[language]:
                return child, node
        return None, None
    if language in ("typescript", "javascript") and _has_function_value(node):
        return node, node
    if node.type in _CLASS_TYPES.get(language, set()) or node.type in _FUNCTION_TYPES.get(language, set()):
        return node, node
    return None, None


def _unit(node, language: str) -> _Unit | None:
    inner, span = _unwrap(node, language)
    if inner is None:
        return None
    if inner.type in _CLASS_TYPES.get(language, set()):
        kind = "class"
    elif inner.type in _FUNCTION_TYPES.get(language, set()) or _has_function_value(inner):
        kind = "function"
    else:
        return None
    return _Unit(
        kind=kind,
        start=span.start_point[0] + 1,
        end=span.end_point[0] + 1,
        def_node=inner,
        span_node=span,
    )


def _class_body(node, language: str):
    if language == "go":
        return None
    try:
        body = node.child_by_field_name("body")
    except Exception:  # noqa: BLE001
        body = None
    if body is not None:
        return body
    for child in node.children:
        if child.type in _CLASS_BODY_TYPES:
            return child
    return None


def _class_children(u: _Unit, language: str) -> list[_Unit]:
    if language == "go":
        return []
    body = _class_body(u.def_node, language)
    if body is None:
        return []
    children: list[_Unit] = []
    for child in body.children:
        cu = _unit(child, language)
        if cu is not None:
            children.append(cu)
    return sorted(children, key=lambda x: (x.start, x.end))


def _merge_ranges(ranges: list[tuple[int, int]], line_count: int) -> list[tuple[int, int]]:
    valid = sorted((max(1, s), min(line_count, e)) for s, e in ranges if s <= e and e >= 1 and s <= line_count)
    if not valid:
        return []
    merged = [valid[0]]
    for s, e in valid[1:]:
        ps, pe = merged[-1]
        if s <= pe + 1:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def _build_content(lines: list[str], ranges: list[tuple[int, int]]) -> tuple[str, list[tuple[int, int]]]:
    merged = _merge_ranges(ranges, len(lines))
    parts: list[str] = []
    prev = 0
    for s, e in merged:
        if prev and s > prev + 1:
            parts.append("# …（中间省略）")
        for i in range(s, e + 1):
            parts.append(f"{i:>4}|{lines[i - 1]}")
        prev = e
    return "\n".join(parts), merged


class _Builder:
    def __init__(self, lines: list[str], cfg: PartitionSettings, budget: int,
                 language: str):
        self.lines = lines
        self.cfg = cfg
        self.budget = max(1, budget)
        self.language = language
        self.chunks: list[dict] = []

    def tokens(self, ranges: list[tuple[int, int]]) -> int:
        content, _ = _build_content(self.lines, ranges)
        return estimate_tokens(len(content), self.language, self.cfg)

    def fits(self, ranges: list[tuple[int, int]]) -> bool:
        return bool(ranges) and self.tokens(ranges) <= self.budget

    def emit(self, ranges: list[tuple[int, int]]) -> None:
        content, merged = _build_content(self.lines, ranges)
        if not content:
            return
        self.chunks.append({
            "content": content,
            "ranges": [list(r) for r in merged],
            "tokens": estimate_tokens(len(content), self.language, self.cfg),
            "lines": len(self.lines),
        })

    def context_fit(self, context: list[tuple[int, int]], extra: list[tuple[int, int]]) -> list[tuple[int, int]]:
        """如果 context+extra 超预算，依次尝试缩短 context，最后允许无 context。"""
        for c in (context, context[:1], []):
            if self.fits(c + extra):
                return c
        return []

    def window_split(self, start: int, end: int, context: list[tuple[int, int]]) -> None:
        s = start
        overlap = min(_OVERLAP_LINES, max(0, end - start))
        while s <= end:
            ctx = self.context_fit(context, [(s, s)])
            if not ctx and not self.fits([(s, s)]):
                return
            lo, hi = s, end
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self.fits(ctx + [(s, mid)]):
                    lo = mid
                else:
                    hi = mid - 1
            self.emit(ctx + [(s, lo)])
            if lo >= end:
                break
            s = max(s + 1, lo - overlap + 1)

    def grouped(self, units: list[_Unit], context: list[tuple[int, int]]) -> None:
        current: list[tuple[int, int]] = []
        for u in units:
            span = [(u.start, u.end)]
            if self.fits(context + current + span):
                current.extend(span)
                continue
            if current:
                self.emit(context + current)
                current = []
            if self.fits(context + span):
                current.extend(span)
                continue
            if u.kind == "class":
                self.split_class(u, context)
            else:
                self.window_split(u.start, u.end, context)
        if current:
            self.emit(context + current)

    def split_class(self, u: _Unit, header_context: list[tuple[int, int]]) -> None:
        children = _class_children(u, self.language)
        if not children:
            self.window_split(u.start, u.end, header_context)
            return
        first_child = min(c.start for c in children)
        preamble = [(u.start, max(u.start, first_child - 1))]
        context = self.context_fit(header_context + preamble, [(first_child, first_child)])
        if not self.fits(context + [(children[0].start, children[0].end)]):
            ctx = self.context_fit(header_context, [(children[0].start, children[0].end)])
            self.grouped(children, ctx)
            return
        self.grouped(children, context)


def split_file_for_exploration(path: Path, rel: str, *,
                               budget_tokens: int,
                               cfg: PartitionSettings,
                               overhead_tokens: int = 0) -> list[dict]:
    """把单文件切成不超过 budget_tokens 的符号 chunk；不能切则返回 []。

    overhead_tokens 预留给文件符号大纲等附加上下文；它不放进代码块，
    但会从代码预算里扣除，避免一个 chunk 加提示词后超出单区预算。
    """
    language = language_of(rel)
    if language not in _CLASS_TYPES:
        return []
    if path.suffix.lower() not in (
            ".py", ".java", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        return []
    if not path.exists():
        return []
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    grammar = "tsx" if path.suffix.lower() == ".tsx" else language
    tree = parse(source.encode("utf-8"), grammar)
    if not tree.ok or tree.root is None:
        return []
    lines = source.splitlines()
    if not lines:
        return []
    units: list[_Unit] = []
    for child in tree.root.children:
        u = _unit(child, language)
        if u is not None:
            units.append(u)
    if not units:
        return []
    units.sort(key=lambda u: (u.start, u.end))

    content_budget = budget_tokens - max(0, overhead_tokens)
    if content_budget <= 0:
        return []
    builder = _Builder(lines, cfg, content_budget, language)
    header_end = units[0].start - 1
    header = [(1, header_end)] if header_end > 0 else []
    if header and not builder.fits(header):
        header = []
    if header and header[0][1] > len(lines):
        header = []

    builder.grouped(units, header)
    if len(builder.chunks) <= 1:
        return []
    if any(c["tokens"] > content_budget for c in builder.chunks):
        return []
    return builder.chunks


def merge_chunk_payloads(payloads: list[dict], *, zone_id: str, zone_name: str) -> dict:
    """把同一大文件多个 chunk 的描述合并成一个模块区描述。

    各 chunk 已分别通过契约校验；这里按语义键去重，避免同一类/方法/调用边
    在重叠上下文里出现多次。同一符号若在不同 chunk 中给出不同职责，
    会合并职责文本而不是简单丢掉后者。最终仍会再走一次 build_description。
    """
    duties: list[str] = []
    abstractions: list[dict] = []
    api_index: dict = {}
    edges: list[dict] = []
    uncertainties: list[dict] = []
    data_flow: list[str] = []
    ab_index: dict = {}
    seen_edge: set = set()
    seen_unc: set = set()
    seen_flow: set = set()

    for p in payloads:
        duty = str(p.get("duty") or "").strip()
        if duty and duty not in duties:
            duties.append(duty)
        for a in p.get("abstractions") or []:
            key = (a.get("name"), a.get("file"), a.get("line"))
            if key in ab_index:
                existing = ab_index[key]
                old = str(existing.get("duty") or "").strip()
                new = str(a.get("duty") or "").strip()
                if new and new not in old:
                    existing["duty"] = (old + "；" + new) if old else new
            else:
                item = dict(a)
                ab_index[key] = item
                abstractions.append(item)
        for a in p.get("apis") or []:
            key = (a.get("signature"), a.get("file"), a.get("line"))
            if key not in api_index:
                api_index[key] = dict(a)
        for e in p.get("callEdges") or []:
            key = (e.get("caller"), e.get("callee"), e.get("type"))
            if key not in seen_edge:
                seen_edge.add(key)
                edges.append(e)
        for u in p.get("uncertain") or []:
            key = (u.get("subject"), u.get("reason"), u.get("file"), u.get("line"))
            if key not in seen_unc:
                seen_unc.add(key)
                uncertainties.append(u)
        for d in p.get("dataFlow") or []:
            text = str(d)
            if text not in seen_flow:
                seen_flow.add(text)
                data_flow.append(text)

    return {
        "zoneId": zone_id,
        "zoneName": zone_name,
        "duty": "；".join(duties),
        "abstractions": abstractions,
        "apis": list(api_index.values()),
        "callEdges": edges,
        "uncertain": uncertainties,
        "dataFlow": data_flow,
    }
