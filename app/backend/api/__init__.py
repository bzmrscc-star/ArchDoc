"""HTTP 接口层。

只负责：接收请求、调 Pipeline、把落盘结果读出来返回。
不做任何分析逻辑——分析逻辑全在 services/ 与 agents/。
"""
from __future__ import annotations

from .manager import TaskManager, get_manager
from .server import create_app

__all__ = ["TaskManager", "get_manager", "create_app"]
