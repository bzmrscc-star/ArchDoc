"""客户端工厂：业务代码只调这里，不直接 new 具体适配器。"""
from __future__ import annotations

from ..settings import LLMSettings
from .base import LLMClient
from .local import LocalClient
from .mock import MockClient
from .null import NullClient
from .openai_compat import OpenAICompatClient


def _build(cfg: LLMSettings, model: str) -> LLMClient:
    provider = (cfg.provider or "openai_compat").lower()
    if provider == "null":
        return NullClient(model)
    if provider == "mock":
        # 联调/演示用：不联网，用静态分析合成合法输出（不可作为真实文档使用）
        return MockClient(model or "mock")
    if provider == "local":
        return LocalClient(model, timeout=cfg.timeout_seconds, temperature=cfg.temperature)
    return OpenAICompatClient(
        model,
        base_url=cfg.base_url,
        api_key=cfg.resolve_api_key(),
        timeout=cfg.timeout_seconds,
        temperature=cfg.temperature,
        max_retries=cfg.max_retries,
        enable_thinking=cfg.enable_thinking,
    )


def build_client(cfg: LLMSettings) -> LLMClient:
    """探索用客户端（低价模型）。"""
    return _build(cfg, cfg.explore_model)


def build_reason_client(cfg: LLMSettings) -> LLMClient:
    """校验与统稿用客户端（强模型）。"""
    return _build(cfg, cfg.reason_model)
