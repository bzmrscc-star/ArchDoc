"""语言注册表。

SRS 2.2：首版支持 Java、Python、JavaScript/TypeScript、Go 四种，
其他语言降级为「仅文本级读取，不提供调用边」。
"""
from __future__ import annotations

from pathlib import PurePosixPath

# 语言标识 -> {扩展名, tree-sitter grammar 名, 是否有调用边}
SUPPORTED: dict[str, dict] = {
    "python": {
        "exts": (".py",),
        "grammar": "python",
        "call_edges": True,
    },
    "java": {
        "exts": (".java",),
        "grammar": "java",
        "call_edges": True,
    },
    "typescript": {
        "exts": (".ts", ".tsx"),
        "grammar": "typescript",
        "call_edges": True,
    },
    "javascript": {
        "exts": (".js", ".jsx", ".mjs", ".cjs"),
        "grammar": "javascript",
        "call_edges": True,
    },
    "go": {
        "exts": (".go",),
        "grammar": "go",
        "call_edges": True,
    },
}

_EXT_INDEX: dict[str, str] = {}
for _lang, _cfg in SUPPORTED.items():
    for _ext in _cfg["exts"]:
        _EXT_INDEX[_ext] = _lang


def language_of(path: str) -> str:
    """返回语言标识；不支持的语言返回 'other'（降级处理）。"""
    return _EXT_INDEX.get(PurePosixPath(path).suffix.lower(), "other")


def supported_languages() -> list[str]:
    return sorted(SUPPORTED)


def has_call_edges(language: str) -> bool:
    return bool(SUPPORTED.get(language, {}).get("call_edges"))


def grammar_name(language: str) -> str | None:
    return SUPPORTED.get(language, {}).get("grammar")
