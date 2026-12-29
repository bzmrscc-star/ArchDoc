"""token 估算。

没有引入 tiktoken：目标仓库多为非 OpenAI 模型，tokenizer 不一致，
用「字符数 / 比例」的保守估算即可满足预算控制的精度要求（F-2-03）。
"""
from __future__ import annotations

from pathlib import PurePosixPath

from ..settings import PartitionSettings

# 不同语言的字符/token 经验比例（代码比自然语言更「密」）
_RATIO_BY_LANG = {
    "python": 3.4,
    "java": 3.2,
    "typescript": 3.3,
    "javascript": 3.3,
    "go": 3.2,
    "other": 4.0,
}


def estimate_tokens(text_len: int, language: str = "other",
                    cfg: PartitionSettings | None = None) -> int:
    ratio = _RATIO_BY_LANG.get(language, (cfg.chars_per_token if cfg else 4.0))
    if cfg and ratio <= 0:
        ratio = cfg.chars_per_token
    return max(1, int(text_len / ratio))


def estimate_text_tokens(text: str, cfg: PartitionSettings | None = None) -> int:
    return estimate_tokens(len(text), "other", cfg)


def language_of(path: str) -> str:
    """扩展名 → 语言标识。与 static_analysis/languages.py 的注册表保持同步。"""
    ext = PurePosixPath(path).suffix.lower()
    return {
        ".py": "python",
        ".java": "java",
        ".ts": "typescript", ".tsx": "typescript",
        ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
        ".go": "go",
    }.get(ext, "other")
