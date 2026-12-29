"""静态分析层。

只做「读结构」，不做语义理解——后者交给 Agent。
分两级：
    L1 文件级 import 图  → 用于分区、增量指纹（覆盖全、几乎无漏）
    L2 方法级调用图      → 用于对账、交付（会漏，所以每条边必须带证据行号）
"""
from __future__ import annotations

from .extractor import CallRef, FileAnalysis, ImportRef, SymbolRef, analyze_file
from .graph import DependencyGraph
from .languages import SUPPORTED, language_of, supported_languages

__all__ = [
    "CallRef", "FileAnalysis", "ImportRef", "SymbolRef", "analyze_file",
    "DependencyGraph",
    "SUPPORTED", "language_of", "supported_languages",
]
