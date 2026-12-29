"""从语法树中抽取符号、import 与调用候选边。

分工（SRS F-1-03、F-1-04）：
- import      → 文件级依赖边（L1，可靠）
- 定义        → 符号表（类、方法、模块级函数）
- 调用表达式  → 调用候选边（L2，需要消歧）

消歧策略按可靠性从高到低：
    同文件唯一 > import 表命中 > 同类/同模块限定 > 无法判定（记为 uncertain）
无法判定的边不硬猜，交给上层标注「不确定」。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .languages import language_of
from .parser import available as ts_available, node_text, parse, walk


@dataclass
class ImportRef:
    """文件级依赖边。"""
    target: str          # 被依赖模块的路径或模块名
    symbol: str = ""     # from X import Y 时的 Y
    line: int = 0
    kind: str = "import" # import | from | require | use


@dataclass
class SymbolRef:
    """定义。"""
    name: str
    kind: str            # class | interface | function | method
    line: int
    parent: str = ""     # 所属类名
    qualified: str = ""  # 全限定名
    is_exported: bool = True   # P-01：是否「导出符号」，覆盖率的分子分母都只算它


@dataclass
class CallRef:
    """调用候选边。"""
    caller: str          # 调用方全限定名（尽力而为）
    callee_expr: str     # 原始表达式，如 self.repo.save
    callee: str = ""     # 消歧后的目标；空表示未解析
    line: int = 0
    resolved: bool = False
    reason: str = ""


@dataclass
class FileAnalysis:
    """单个文件的分析结果。"""
    path: str
    language: str
    lines: int
    imports: list[ImportRef] = field(default_factory=list)
    symbols: list[SymbolRef] = field(default_factory=list)
    calls: list[CallRef] = field(default_factory=list)
    parse_ok: bool = True
    error: str = ""


# ----------------------------------------------------------------------
# 每个语言的节点类型表（tree-sitter 的节点名是稳定的，可查 grammar）
# ----------------------------------------------------------------------
NODE_TYPES: dict[str, dict[str, tuple[str, ...]]] = {
    "python": {
        "class": ("class_definition",),
        "function": ("function_definition",),
        "import": ("import_statement", "import_from_statement"),
        "call": ("call",),
    },
    "java": {
        "class": ("class_declaration", "interface_declaration", "enum_declaration"),
        "function": ("method_declaration", "constructor_declaration"),
        "import": ("import_declaration",),
        "call": ("method_invocation", "object_creation_expression"),
    },
    "typescript": {
        "class": ("class_declaration", "interface_declaration"),
        "function": ("function_declaration", "method_definition", "arrow_function"),
        "import": ("import_statement",),
        "call": ("call_expression", "new_expression"),
    },
    "javascript": {
        "class": ("class_declaration",),
        "function": ("function_declaration", "method_definition", "arrow_function"),
        "import": ("import_statement",),
        "call": ("call_expression", "new_expression"),
    },
    "go": {
        "class": ("type_declaration",),
        "function": ("function_declaration", "method_declaration"),
        "import": ("import_declaration",),
        "call": ("call_expression",),
    },
}

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def is_exported(language: str, name: str, decl_text: str) -> bool:
    """判断一个符号是否「导出」（P-01 覆盖率口径的基础）。

    规则按语言分别定义，故意保守——宁可漏算，也不把私有符号算进分母：
        python      名称不以 _ 开头
        java        public / protected 修饰
        go          首字母大写
        ts / js     声明行带 export
    """
    if not name:
        return False
    if language == "python":
        return not name.startswith("_")
    if language == "java":
        return ("public" in decl_text) or ("protected" in decl_text)
    if language == "go":
        return name[0].isupper()
    if language in ("typescript", "javascript"):
        return "export" in decl_text
    return True


def _unescape(s: str) -> str:
    return s.strip().strip("'\"")


def _first_identifier(text: str) -> str:
    m = _IDENT_RE.search(text)
    return m.group(0) if m else ""


# ----------------------------------------------------------------------
def analyze_file(path: str, source_text: str, *, module_name: str = "") -> FileAnalysis:
    """分析单个文件。解析失败时仍返回行数等信息，但 calls 为空。"""
    language = language_of(path)
    lines = source_text.count("\n") + (0 if source_text.endswith("\n") else 1)
    result = FileAnalysis(path=path, language=language,
                          lines=source_text.count("\n") + 1)
    module = module_name or path

    if not ts_available() or language == "other":
        result.parse_ok = False
        result.error = ("tree-sitter 不可用" if language != "other"
                        else f"语言不支持：{path}")
        return result

    tree = parse(source_text.encode("utf-8"),
                 "tsx" if path.lower().endswith(".tsx") else language)
    if not tree.ok or tree.root is None:
        result.parse_ok = False
        result.error = tree.error or "解析失败"
        return result

    kinds = NODE_TYPES.get(language, {})
    class_types = set(kinds.get("class", ()))
    func_types = set(kinds.get("function", ()))
    import_types = set(kinds.get("import", ()))
    call_types = set(kinds.get("call", ()))

    # TS/JS 的导出可能写在文件末尾：export default X / export { X } /
    # export const X = () => ...。只看声明行会漏掉这类导出。
    ts_exported: set[str] = set()
    if language in ("typescript", "javascript"):
        for _node in walk(tree.root):
            if _node.type != "export_statement":
                continue
            _txt = node_text(tree.source, _node)
            m = re.search(r"export\s+default\s+([A-Za-z_$][\w$]*)", _txt)
            if m:
                ts_exported.add(m.group(1))
            m = re.search(r"export\s*\{([^}]*)\}", _txt)
            if m:
                for _part in m.group(1).split(","):
                    _p = _part.strip()
                    if not _p:
                        continue
                    _local = _p.split(" as ")[0].strip()
                    if re.match(r"^[A-Za-z_$][\w$]*$", _local):
                        ts_exported.add(_local)
                    if " as " in _p:
                        _alias = _p.split(" as ")[1].strip()
                        if re.match(r"^[A-Za-z_$][\w$]*$", _alias):
                            ts_exported.add(_alias)
            m = re.search(
                r"export\s+(?:default\s+)?(?:const|let|var|function|class|interface|type)\s+"
                r"([A-Za-z_$][\w$]*)", _txt)
            if m:
                ts_exported.add(m.group(1))

    # ---- 1. import ----
    if language == "python":
        for node in walk(tree.root):
            if node.type not in import_types:
                continue
            text = node_text(tree.source, node)
            result.imports.extend(_parse_python_import(text, node.start_point[0] + 1))
    else:
        for node in walk(tree.root):
            if node.type not in import_types:
                continue
            text = node_text(tree.source, node)
            target = _extract_import_target(text, language)
            if target:
                result.imports.append(ImportRef(
                    target=target, line=node.start_point[0] + 1, kind="import"))

    # ---- 2. 符号 ----
    for node in walk(tree.root):
        if node.type in class_types:
            name = _node_name(tree.source, node)
            if name:
                decl = _decl_line(tree.source, node)
                exported = is_exported(language, name, decl)
                if language in ("typescript", "javascript") and name in ts_exported:
                    exported = True
                result.symbols.append(SymbolRef(
                    name=name, kind="class", line=node.start_point[0] + 1,
                    qualified=f"{module}.{name}",
                    is_exported=exported))
        elif node.type in func_types:
            if language in ("typescript", "javascript") and node.type in (
                    "arrow_function", "function_expression"):
                # 箭头函数只有在被赋给变量时才有名字；嵌套匿名回调不算符号
                parent = node.parent
                if parent is None or parent.type != "variable_declarator":
                    continue
                name_node = parent.child_by_field_name("name")
                name = node_text(tree.source, name_node) if name_node is not None else ""
            else:
                name = _node_name(tree.source, node)
            if not name:
                continue
            parent = _enclosing_class(tree.source, node, class_types)
            if not parent and language == "go" and node.type == "method_declaration":
                parent = _go_receiver_name(tree.source, node)
            kind = "method" if parent else "function"
            qualified = f"{module}.{parent}.{name}" if parent else f"{module}.{name}"
            decl = _decl_line(tree.source, node)
            exported = is_exported(language, name, decl)
            if language in ("typescript", "javascript") and name in ts_exported:
                exported = True
            result.symbols.append(SymbolRef(name=name, kind=kind,
                                            line=node.start_point[0] + 1,
                                            parent=parent, qualified=qualified,
                                            is_exported=exported))

    # ---- 3. 调用候选 ----
    for node in walk(tree.root):
        if node.type not in call_types:
            continue
        expr = _callee_expr(tree.source, node, language)
        if not expr:
            continue
        owner = _enclosing_symbol(tree.source, node, class_types | func_types, module)
        result.calls.append(CallRef(
            caller=owner, callee_expr=expr, line=node.start_point[0] + 1))

    return result


# ----------------------------------------------------------------------
def _node_name(source: bytes, node) -> str:
    for child in node.children:
        if child.type in ("identifier", "type_identifier", "field_identifier",
                          "property_identifier", "name"):
            return node_text(source, child)
    return ""


def _go_receiver_name(source: bytes, node) -> str:
    """取 Go 方法 receiver 的类型名，例如 `func (t *T) M()` → `T`。"""
    recv = node.child_by_field_name("receiver")
    if recv is None:
        return ""
    text = node_text(source, recv)
    # 泛型 receiver：func (t *T[K]) M()；去掉方括号内容后再找最后一个标识符
    text = re.sub(r"\[[^\]]*\]", "", text)
    names = re.findall(r"[A-Za-z_]\w*", text)
    return names[-1] if names else ""


def _decl_line(source: bytes, node) -> str:
    """取声明所在行的文本，用于判断 public/export 等修饰符。

    Java 的 public 常写在注解之外的行上，因此向上多看 3 行。
    """
    lines = source.decode("utf-8", errors="replace").splitlines()
    idx = node.start_point[0]
    start = max(0, idx - 3)
    return " ".join(lines[start:idx + 1])


def _enclosing_class(source: bytes, node, class_types: set[str]) -> str:
    cur = node.parent
    name = ""
    while cur is not None:
        if cur.type in class_types:
            name = _node_name(source, cur)
            if name:
                break
        cur = cur.parent
    return name


def _enclosing_symbol(source: bytes, node, def_types: set[str], module: str) -> str:
    """找到调用所在的「类.方法」或「模块.函数」。"""
    cur = node.parent
    func_name = ""
    cls_name = ""
    while cur is not None:
        if not func_name and cur.type in def_types:
            func_name = _node_name(source, cur)
            if cur.type in ("method_definition",):
                cls_name = _enclosing_class(source, cur, {"class_declaration",
                                                          "class_definition"})
        elif not cls_name and cur.type in ("class_declaration", "class_definition"):
            cls_name = _node_name(source, cur)
        cur = cur.parent
    if cls_name and func_name:
        return f"{module}.{cls_name}.{func_name}"
    if func_name:
        return f"{module}.{func_name}"
    return module


def _callee_expr(source: bytes, node, language: str) -> str:
    """取出被调用方的表达式文本。"""
    if language == "java" and node.type == "object_creation_expression":
        return "new " + node_text(source, node).split("(")[0].replace("new", "").strip()
    for field_name in ("function", "name", "method"):
        child = node.child_by_field_name(field_name)
        if child is not None:
            return node_text(source, child)
    # 兜底：取第一个子节点
    if node.children:
        return node_text(source, node.children[0])
    return ""


def _parse_python_import(text: str, line: int) -> list[ImportRef]:
    out: list[ImportRef] = []
    text = text.strip()
    if text.startswith("from"):
        m = re.match(r"from\s+([\w\.]+)\s+import\s+(.+)", text, re.S)
        if m:
            target, names = m.group(1), m.group(2)
            names = names.strip().strip("()")
            for raw in names.split(","):
                name = raw.strip().split(" as ")[0].strip()
                if name and name != "*":
                    out.append(ImportRef(target=target, symbol=name, line=line, kind="from"))
                elif name == "*":
                    out.append(ImportRef(target=target, line=line, kind="from"))
    elif text.startswith("import"):
        body = text[len("import"):]
        for raw in body.split(","):
            name = raw.strip().split(" as ")[0].strip()
            if name:
                out.append(ImportRef(target=name, line=line, kind="import"))
    return out


def _extract_import_target(text: str, language: str) -> str:
    """从 import 语句里抽出被依赖的模块/包。"""
    text = text.strip()
    if language == "java":
        # import com.x.OrderService;
        m = re.search(r"import\s+(?:static\s+)?([\w\.]+)\s*;", text)
        return m.group(1) if m else ""
    if language in ("typescript", "javascript"):
        m = re.search(r"from\s+['\"]([^'\"]+)['\"]", text) or \
            re.search(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)", text)
        return m.group(1) if m else ""
    if language == "go":
        m = re.search(r'"([^"]+)"', text)
        return m.group(1) if m else ""
    return ""
