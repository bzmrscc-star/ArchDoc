"""模型调用层。

所有厂商差异都限制在本包内（SRS 4.2：禁止在业务代码中直接写死某家厂商的 SDK 调用）。
业务代码只依赖 base.LLMClient 接口。
"""
from __future__ import annotations

from .base import LLMClient, LLMResponse, Message
from .factory import build_client, build_reason_client

__all__ = ["LLMClient", "LLMResponse", "Message", "build_client", "build_reason_client"]
