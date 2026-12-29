"""Agent 层。

每个 Agent 一个文件：
    explorer_agent.py    探索 Agent —— 一个模块区一个实例
    arbitrator_agent.py  交叉校验 Agent —— 一条矛盾一次裁决
    composer_agent.py    汇总 Agent —— 一次分析一次统稿

它们之间不直接调用，全部由 services/pipeline.py 编排。
"""
from __future__ import annotations

from .arbitrator_agent import ArbitratorAgent, ArbitratorInput
from .base import AgentResult, BaseAgent
from .composer_agent import ComposerAgent, ComposerInput
from .explorer_agent import ExplorerAgent, ExplorerInput
from .gap_fill_agent import GapFillAgent, GapFillInput

__all__ = [
    "AgentResult", "BaseAgent",
    "ExplorerAgent", "ExplorerInput",
    "ArbitratorAgent", "ArbitratorInput",
    "ComposerAgent", "ComposerInput",
    "GapFillAgent", "GapFillInput",
]
