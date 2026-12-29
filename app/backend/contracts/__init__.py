"""结构化契约的加载与校验（F-3-02）。

校验分三层，任何一层不过即判定该模块区失败，交由调度器重试：
1. 字段齐全性 —— 必填字段存在且类型正确；
2. 行号可定位性 —— 证据行号必须真的落在文件行数范围内（最容易被模型糊弄的一关）；
3. 调用边格式合法性 —— 三元组非空、类型在枚举内。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..errors import ContractViolation
from ..models.contract import CALL_TYPES, ModuleDescription

SCHEMA_PATH = Path(__file__).resolve().parent / "explorer_output.schema.json"


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


# ----------------------------------------------------------------------
# 第 0 层：键名归一（防御性）
# ----------------------------------------------------------------------
# 不同模型对同一语义会给出不同键名。与其让整个模块区因一个别名失败，
# 不如先把常见的等价写法映射回契约键名，再做严格校验。
_EDGE_ALIASES = {
    "caller": ("caller", "from", "source", "src", "callerName", "fromSymbol"),
    "callee": ("callee", "to", "target", "dst", "calleeName", "toSymbol"),
    "type": ("type", "callType", "call_type", "kind", "edgeType"),
    "evidenceFile": ("evidenceFile", "evidence_file", "file", "path", "evidencePath"),
    "evidenceLine": ("evidenceLine", "evidence_line", "line", "lineno", "lineNo", "lineNumber"),
}

_TOP_ALIASES = {
    "duty": ("duty", "responsibility", "role", "description", "purpose"),
    "abstractions": ("abstractions", "classes", "abstraction", "keyAbstractions"),
    "apis": ("apis", "interfaces", "api", "exports", "publicApis"),
    "callEdges": ("callEdges", "call_edges", "calls", "edges", "callRelations"),
    "uncertain": ("uncertain", "uncertainties", "uncertainItems", "unknowns"),
    "dataFlow": ("dataFlow", "data_flow", "flows"),
}


def _pick(obj: dict, aliases: tuple[str, ...]):
    for key in aliases:
        if key in obj and obj[key] not in (None, ""):
            return obj[key]
    return None


def normalize_payload(raw: dict) -> dict:
    """把模型可能给出的别名键收敛成契约键名。不改变语义，只做键名映射。"""
    if not isinstance(raw, dict):
        return raw

    out = dict(raw)
    for canonical, aliases in _TOP_ALIASES.items():
        value = _pick(raw, aliases)
        if value is not None:
            out[canonical] = value

    # 小模块可能真的没有某些字段（例如纯异常定义文件没有对外接口），
    # 缺省补空数组，不让它因为「没东西可写」而失败。
    for key in ("abstractions", "apis", "callEdges", "uncertain", "dataFlow"):
        if not isinstance(out.get(key), list):
            out[key] = []

    edges = out.get("callEdges")
    if isinstance(edges, list):
        fixed = []
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            item = dict(edge)
            for canonical, aliases in _EDGE_ALIASES.items():
                value = _pick(edge, aliases)
                if value is not None:
                    item[canonical] = value
            # evidenceLine 可能是字符串数字
            if isinstance(item.get("evidenceLine"), str):
                try:
                    item["evidenceLine"] = int(item["evidenceLine"].strip())
                except ValueError:
                    pass
            fixed.append(item)
        out["callEdges"] = fixed

    return out


# ----------------------------------------------------------------------
# 第 1 层：字段齐全性
# ----------------------------------------------------------------------
def validate_shape(raw: dict) -> None:
    schema = load_schema()
    for field in schema.get("required", []):
        if field not in raw:
            raise ContractViolation(f"缺少必填字段 {field}", field=field)

    duty = raw.get("duty")
    if not isinstance(duty, str) or len(duty.strip()) < 8:
        raise ContractViolation("duty 为空或过短，疑似套话", field="duty")

    for name in ("abstractions", "apis", "callEdges", "uncertain"):
        if not isinstance(raw.get(name), list):
            raise ContractViolation(f"{name} 必须是数组", field=name)

    for edge in raw.get("callEdges") or []:
        for key in ("caller", "callee", "type", "evidenceFile", "evidenceLine"):
            if key not in edge:
                raise ContractViolation(f"调用边缺少字段 {key}", field="callEdges")
        if edge["type"] not in CALL_TYPES:
            raise ContractViolation(f"调用类型非法: {edge['type']}", field="callEdges")
        if not edge["caller"] or not edge["callee"]:
            raise ContractViolation("调用边的调用方/被调用方为空", field="callEdges")


# ----------------------------------------------------------------------
# 第 2 层：行号可定位性
# ----------------------------------------------------------------------
def validate_evidence(raw: dict, file_line_counts: dict[str, int]) -> None:
    """证据行号必须真实存在。这是把「编造」挡在调用图之外的关键一关。

    file_line_counts: 相对路径 -> 该文件总行数
    """
    for edge in raw.get("callEdges") or []:
        path = edge.get("evidenceFile", "")
        line = edge.get("evidenceLine")
        if not isinstance(line, int) or line <= 0:
            raise ContractViolation(f"证据行号非法: {line!r}", field="evidenceLine")
        if path not in file_line_counts:
            raise ContractViolation(f"证据文件不在本模块区内: {path}", field="evidenceFile")
        if line > file_line_counts[path]:
            raise ContractViolation(
                f"证据行号越界: {path}:{line}（该文件仅 {file_line_counts[path]} 行）",
                field="evidenceLine")

    for item in raw.get("uncertain") or []:
        path = item.get("file")
        line = item.get("line")
        if path and line and path in file_line_counts and line > file_line_counts[path]:
            raise ContractViolation(f"不确定事项行号越界: {path}:{line}", field="line")


# ----------------------------------------------------------------------
# 第 2.5 层：证据内容核实（P-07）
# ----------------------------------------------------------------------
_CALL_TOKENS_RE = None


def _indent_of(s: str) -> int:
    return len(s) - len(s.lstrip(" \t"))


_CLASS_HEADER_RE = re.compile(
    r"^\s*class\s+[A-Za-z_]\w*\s*(?:\[[^\]]*\])?\s*(?:\(|:)")


def _parse_class_header(lines: list[str], idx: int) -> tuple[str, list[str], int]:
    header = lines[idx]
    j = idx
    while ":" not in header and j + 1 < len(lines):
        j += 1
        header += " " + lines[j].strip()
    m = re.match(r"\s*class\s+([A-Za-z_]\w*)", header)
    if not m:
        return "", [], -1
    bases: list[str] = []
    bm = re.search(r"\(([^)]*)\)", header)
    if bm:
        for part in bm.group(1).split(","):
            part = part.strip().split("[")[0].strip()
            if part:
                bases.append(part.split(".")[-1])
    return m.group(1), bases, idx


def _enclosing_class_info(lines: list[str], line: int) -> tuple[str, list[str], int]:
    """取证据行所在类声明信息：(类名, 基类短名列表, 类声明行号)。

    类声明必须像真正的 `class Name(...)` / `class Name:`，避免把
    docstring 里的 "class and are ..." 误当成类定义。同时按缩进区分
    嵌套类：证据行在 MediaPipeline 的方法里时，不能把更早声明的
    嵌套类 SpiderInfo 误认成当前类。
    """
    cur = min(max(int(line) - 1, 0), max(len(lines) - 1, 0))
    if not lines:
        return "", [], -1
    cur_indent = _indent_of(lines[cur]) if lines[cur].strip() else 1
    limit = cur_indent
    nearest_idx = -1
    for k in range(cur - 1, -1, -1):
        s = lines[k]
        if not s.strip():
            continue
        ind = _indent_of(s)
        if ind < cur_indent:
            limit = ind
            nearest_idx = k
            break
    # 若最近一层就是类声明行（证据行位于类体），直接使用它
    if (nearest_idx >= 0 and _CLASS_HEADER_RE.match(lines[nearest_idx])):
        return _parse_class_header(lines, nearest_idx)
    # 否则向上找缩进小于最近外层块（通常是 def 行）的类声明
    for i in range(cur - 1, -1, -1):
        s = lines[i]
        if s.strip() and _indent_of(s) < limit and _CLASS_HEADER_RE.match(s):
            return _parse_class_header(lines, i)
    # 兜底：类体语句与类声明同缩进等情形
    for i in range(cur - 1, -1, -1):
        s = lines[i]
        if s.strip() and _indent_of(s) < cur_indent and _CLASS_HEADER_RE.match(s):
            return _parse_class_header(lines, i)
    return "", [], -1


def _enclosing_base_names(lines: list[str], line: int) -> list[str]:
    """取证据行所在类声明行里的基类短名，用于识别 super().__init__() 边。"""
    return _enclosing_class_info(lines, line)[1]


def validate_evidence_content(raw: dict, file_lines: dict[str, list[str]],
                              *, window: int = 1) -> None:
    """回读证据行，确认被调用的符号确实出现在该行附近。

    只校验 type == "direct" 的边：间接/动态调用本来就不在同一行。

    「行号存在」只能证明那一行存在；「内容核实」才能证明
    那一行真的参与了这次调用。这是把「编造」进一步收窄的关键一关，
    也是相对「LLM 直接写文档」最可辩护的地方——每一条边都能回读核对。

    宽容度：允许证据行上下各 window 行；被调用方按点号切分后
    只要任一标识符出现在片段中即视为通过（兼容 `db.Database(...)`
    这类构造调用，其 callee 是 `Database.__init__`）。
    """
    for edge in raw.get("callEdges") or []:
        if str(edge.get("type", "direct")) != "direct":
            continue
        path = edge.get("evidenceFile", "")
        line = edge.get("evidenceLine") or 0
        lines = file_lines.get(path)
        if not lines:
            continue

        callee = str(edge.get("callee", ""))
        tokens = [p for p in callee.split(".") if p and not p.startswith("__")]
        tokens = [t for t in tokens if all(ch.isalnum() or ch == "_" for ch in t)]
        if not tokens:
            continue      # 无法提取标识符（如含括号的表达式），跳过内容校验

        lo = max(0, int(line) - 1 - window)
        hi = min(len(lines), int(line) + window)
        snippet = "\n".join(lines[lo:hi])

        if not any(tok in snippet for tok in tokens):
            # 以下都是合法但字面上不出现类名的构造调用：
            #   super().__init__()            指向基类构造函数
            #   cls(...) / self.__class__(...) 指向当前类构造函数
            # 此前只放行了 super 且基类写死在同一行类声明里，导致
            # from_crawler 里的 cls(crawler) 被误判为编造证据。
            class_name, bases, class_line = _enclosing_class_info(lines, int(line))
            is_super = bool(re.search(r"\bsuper\s*\(", snippet))
            is_cls = bool(re.search(r"\bcls\s*\(|\b__class__\s*\(", snippet))
            allowed = False
            if is_super:
                if any(tok in bases for tok in tokens):
                    allowed = True
                else:
                    # 基类经别名/嵌套函数动态传入：callee 类名应在本类声明之前出现
                    head_end = class_line if class_line >= 0 else int(line) - 1
                    head_text = "\n".join(lines[:head_end + 1])
                    if any(re.search(r"\b" + re.escape(tok) + r"\b", head_text)
                           for tok in tokens):
                        allowed = True
            if not allowed and is_cls and class_name and any(
                    tok == class_name for tok in tokens):
                allowed = True
            # 隐式特殊方法：`self[k] = v` / `self[k]` 分别调用
            # `Cls.__setitem__` / `Cls.__getitem__`，行内不会出现类名或方法名
            dunder = callee.rsplit(".", 1)[-1]
            class_tokens_ok = any(tok == class_name for tok in tokens)
            if (not allowed and class_name and class_tokens_ok
                    and dunder == "__setitem__"
                    and re.search(r"\[[^\]]*\]\s*=", snippet)):
                allowed = True
            if (not allowed and class_name and class_tokens_ok
                    and dunder == "__getitem__"
                    and re.search(r"\w\s*\[[^\]]+\]", snippet)):
                allowed = True
            # 通过类属性间接构造：`request_class = XmlRpcRequest` + `self.request_class(...)`
            if not allowed and class_name:
                before = "\n".join(lines[:max(0, int(line))])
                attr_tokens = re.findall(r"\b(?:self|cls)\.([A-Za-z_]\w*)\s*\(", snippet)
                alt = "|".join(re.escape(t) for t in tokens)
                for attr in attr_tokens:
                    if re.search(
                            rf"\b{re.escape(attr)}\s*(?::[^=\n]+)?=\s*[^\n]*\b(?:{alt})\b",
                            before):
                        allowed = True
                        break
            if allowed:
                continue
            raise ContractViolation(
                f"证据行内容不匹配：{path}:{line} 附近未出现 "
                f"{' / '.join(tokens[:3])}，疑似编造调用边",
                field="evidenceLine")


# ----------------------------------------------------------------------
# 第 3 层：组装 + 语义约束
# ----------------------------------------------------------------------
def validate_semantics(desc: ModuleDescription, bridge_symbols: set[str]) -> None:
    """防止跨区重复描述：桥接符号已由骨架认领，各区不得再声明其抽象。

    注意：不要求 abstractions 与 apis 都非空——纯异常定义、纯常量模块
    本来就没有对外接口；只要「抽象 / 接口 / 调用边」三者不是全空即可。
    """
    if not desc.abstractions and not desc.apis and not desc.call_edges:
        raise ContractViolation("既无关键抽象、也无对外接口与调用边，模块区描述无信息量",
                                field="abstractions")
    named = {a.name for a in desc.abstractions}
    duplicated = named & bridge_symbols
    if duplicated:
        # 不是硬错误：允许引用，但要提示（对账阶段会用到）
        desc.data_flow.append(f"[提示] 重复描述了桥接符号: {', '.join(sorted(duplicated))}")


def build_description(raw: dict, *, zone_id: str, zone_name: str,
                      file_line_counts: dict[str, int],
                      file_lines: dict[str, list[str]] | None = None,
                      bridge_symbols: set[str] | None = None,
                      verify_content: bool = True,
                      evidence_window: int = 1) -> ModuleDescription:
    """完整校验链路：键名归一 → 形状 → 行号 → 内容 → 组装 → 语义。

    任一步失败抛 ContractViolation，由 ExplorerAgent 决定重试还是标记失败。
    """
    raw = normalize_payload(raw)
    validate_shape(raw)
    validate_evidence(raw, file_line_counts)
    if verify_content and file_lines:
        validate_evidence_content(raw, file_lines, window=evidence_window)
    desc = ModuleDescription.from_dict(raw, zone_id=zone_id, zone_name=zone_name)
    validate_semantics(desc, bridge_symbols or set())
    return desc
