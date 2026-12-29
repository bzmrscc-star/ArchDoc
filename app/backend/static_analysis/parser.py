"""tree-sitter 封装。

要点：
1. 语法树带 byte range 与行列号 —— 这是「证据行号」可信的来源；
2. 不要求目标仓库能编译，这是相对 CodeQL 类方案的核心差异（SRS 2.1）；
3. tree-sitter 不做名字消解，所以本层只产出「候选边」，消歧在 extractor 里做。

若未安装 tree-sitter，本模块降级为「仅文本级读取」：仍能统计行数与语言，
但不产出调用边（SRS 2.2 语言范围约束的同类处理）。
"""
from __future__ import annotations

from dataclasses import dataclass

_TS_AVAILABLE = True
try:  # pragma: no cover - 环境相关
    from tree_sitter import Language, Parser  # type: ignore
except Exception:  # noqa: BLE001
    _TS_AVAILABLE = False
    Language = object  # type: ignore
    Parser = object    # type: ignore


def available() -> bool:
    return _TS_AVAILABLE


@dataclass
class SyntaxTree:
    """解析结果的最小封装，避免把 tree-sitter 对象泄漏到上层。"""

    source: bytes
    root: object | None
    language: str
    ok: bool = True
    error: str = ""


_GRAMMAR_CACHE: dict[str, object] = {}


def load_grammar(language: str):
    """按语言加载 grammar。不同发行版的包名不一致，逐个尝试。"""
    if language in _GRAMMAR_CACHE:
        return _GRAMMAR_CACHE[language]

    module_name = {
        "python": "tree_sitter_python",
        "java": "tree_sitter_java",
        "typescript": "tree_sitter_typescript",
        "tsx": "tree_sitter_typescript",
        "javascript": "tree_sitter_javascript",
        "go": "tree_sitter_go",
    }.get(language)
    if not module_name:
        raise RuntimeError(f"没有可用的 grammar: {language}")

    import importlib

    mod = importlib.import_module(module_name)
    # tree_sitter_typescript 新版本把 TypeScript 与 TSX 分成两个入口：
    # language_typescript() / language_tsx()，没有 language()。
    if language == "typescript":
        func = getattr(mod, "language_typescript", None) or getattr(mod, "language", None)
    elif language == "tsx":
        func = getattr(mod, "language_tsx", None) or getattr(mod, "language_typescript", None)
    else:
        func = getattr(mod, "language", None)
    if func is None:
        raise RuntimeError(f"{module_name} 未提供 {language} grammar 入口")
    lang = Language(func())
    _GRAMMAR_CACHE[language] = lang
    return lang


def parse(source: bytes, language: str) -> SyntaxTree:
    """解析源码。失败不抛异常，返回 ok=False —— 单个文件解析失败不应中断整仓分析。"""
    if not _TS_AVAILABLE:
        return SyntaxTree(source=source, root=None, language=language,
                          ok=False, error="tree-sitter 未安装")
    try:
        lang = load_grammar(language)
        parser = Parser(lang)
        tree = parser.parse(source)
        return SyntaxTree(source=source, root=tree.root_node, language=language)
    except Exception as exc:  # noqa: BLE001
        return SyntaxTree(source=source, root=None, language=language,
                          ok=False, error=str(exc))


def node_text(source: bytes, node) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def walk(node):
    """深度优先遍历，产出所有节点。"""
    if node is None:
        return
    stack = [node]
    while stack:
        cur = stack.pop()
        yield cur
        stack.extend(reversed(cur.children))
