# -*- coding: utf-8 -*-
"""按模型名查价的静态价目表（P-计价）。

单位：元 / 百万 token，三档分别是：
    hit   输入·缓存命中
    miss  输入·缓存未命中
    out   输出

这些是演示/估算用的静态参考价：厂商公开价会变，且同一模型在不同渠道
（官方、云厂商、OpenRouter）价格也可能不同。因此这里：
    - 收录市面常见模型，按模型名（大小写不敏感、可带 provider 前缀）匹配；
    - 找不到的模型统一回退到 DeepSeek 的价格（与项目原来的默认价一致）；
    - 真正对账仍以 API 账单为准，成本视图只做运行时估算。
"""
from __future__ import annotations

from ..settings import PriceTier

# 与项目原先的 DeepSeek 默认价保持一致；未知模型回退到这里。
DEFAULT_MODEL_PRICE = PriceTier(hit=0.02, miss=2.0, out=8.0)

# 静态参考价（元 / 百万 token）。美元价按约 1 USD ≈ 7.2 CNY 粗算。
_MODEL_PRICES: dict[str, tuple[float, float, float]] = {
    # OpenAI
    "gpt-4o": (9.0, 18.0, 72.0),
    "gpt-4o-mini": (0.54, 1.08, 4.32),
    "gpt-4.1": (3.6, 14.4, 57.6),
    "gpt-4.1-mini": (0.72, 2.88, 11.52),
    "gpt-5": (0.9, 9.0, 72.0),
    "gpt-5-mini": (0.18, 1.8, 14.4),
    "o3": (3.6, 14.4, 57.6),
    "o4-mini": (1.98, 7.92, 31.68),
    # Anthropic
    "claude-3-5-sonnet": (2.16, 21.6, 108.0),
    "claude-3-5-haiku": (0.576, 5.76, 28.8),
    "claude-sonnet-4": (2.16, 21.6, 108.0),
    "claude-sonnet-4-5": (2.16, 21.6, 108.0),
    "claude-opus-4": (10.8, 108.0, 540.0),
    "claude-opus-4-1": (10.8, 108.0, 540.0),
    # Google
    "gemini-2.5-pro": (2.25, 9.0, 72.0),
    "gemini-2.5-flash": (0.54, 2.16, 18.0),
    "gemini-2.0-flash": (0.18, 0.72, 2.88),
    # Alibaba Qwen（人民币价）
    "qwen-max": (0.24, 2.4, 9.6),
    "qwen-plus": (0.08, 0.8, 2.0),
    "qwen-turbo": (0.03, 0.3, 0.6),
    # DeepSeek 家族显式列出，便于在界面上选择；价格与默认回退一致
    "deepseek-flash": (0.02, 2.0, 8.0),
    "deepseek-chat": (0.02, 2.0, 8.0),
    "deepseek-reasoner": (0.02, 2.0, 8.0),
    # OpenCode Go 目录中的 DeepSeek V4.1 Flash：USD 0.15 / cache 0.003 / out 0.60
    # 按 1 USD ≈ 7.2 CNY 换算成元/百万 token（Go 订阅最终扣减以套餐额度为准）
    "deepseek-v4.1-flash": (0.0216, 1.08, 4.32),
}

_SORTED_KEYS = sorted(_MODEL_PRICES, key=len, reverse=True)


def normalize_model_name(model: str) -> str:
    """统一模型名：小写、去掉 provider 前缀和 :free 之类的后缀。"""
    name = (model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    if ":" in name:
        name = name.split(":", 1)[0]
    return name


def price_for_model(model: str, fallback: PriceTier | None = None) -> PriceTier:
    """按模型名返回单价；未收录的模型回退到 fallback（默认 DeepSeek）。"""
    name = normalize_model_name(model)
    for known in _SORTED_KEYS:
        if name == known or name.startswith(known):
            hit, miss, out = _MODEL_PRICES[known]
            return PriceTier(hit=hit, miss=miss, out=out)
    if fallback is not None:
        return fallback
    return DEFAULT_MODEL_PRICE


def model_price_table() -> dict[str, dict]:
    """给标签页/文档展示用的价目表副本。"""
    return {
        name: {"hit": h, "miss": m, "out": o}
        for name, (h, m, o) in sorted(_MODEL_PRICES.items())
    }
