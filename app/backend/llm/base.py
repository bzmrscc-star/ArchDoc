"""LLM 客户端抽象。

设计要点：
1. 只暴露一个 complete()，参数里带 JSON Schema —— 结构化输出是契约的基础；
2. 失败一律抛 LLMResponseError / LLMUnavailableError，由上层决定重试还是降级；
3. 明确记录 token 消耗，供 cost.CostSummary 记账。
"""
from __future__ import annotations

import abc
import json
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Message:
    role: str          # system | user | assistant
    content: str

    def to_dict(self) -> dict:
        return {"role": self.role, "content": self.content}


@dataclass
class LLMResponse:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # 缓存命中 / 未命中的输入 token（DeepSeek、OpenAI 等都在 usage 里给）
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    model: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def __post_init__(self) -> None:
        # 端点没给缓存信息时，把全部输入 token 视为未命中，避免低估成本
        if not self.cache_hit_tokens and not self.cache_miss_tokens and self.prompt_tokens:
            self.cache_miss_tokens = self.prompt_tokens


class LLMClient(abc.ABC):
    """模型客户端接口。"""

    def __init__(self, model: str, *, timeout: int = 180, temperature: float = 0.0):
        self.model = model
        self.timeout = timeout
        self.temperature = temperature

    @abc.abstractmethod
    async def complete(
        self,
        messages: list[Message],
        *,
        json_schema: dict[str, Any] | None = None,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        """发起一次补全。实现方负责把 json_schema 转成自己的「结构化输出」参数。"""

    @property
    def available(self) -> bool:
        """是否可用。不可用时上层降级为「仅静态分析」模式（SRS 2.3 假设 2）。"""
        return True

    # ------------------------------------------------------------------
    # 兜底解析：模型返回非法 JSON 时不得中断任务（SRS 4.2 可靠性约束）
    # ------------------------------------------------------------------
    @staticmethod
    def extract_json(text: str) -> dict[str, Any]:
        from ..errors import LLMResponseError

        if not text or not text.strip():
            raise LLMResponseError("模型返回空内容")

        # 1) 直接解析
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass

        # 2) 去掉 ```json 围栏
        fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
        if fenced:
            try:
                obj = json.loads(fenced.group(1).strip())
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass

        # 3) 截取第一个平衡的 { ... } 片段
        start = text.find("{")
        if start != -1:
            depth = 0
            in_str = False
            esc = False
            for i in range(start, len(text)):
                ch = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(text[start:i + 1])
                            if isinstance(obj, dict):
                                return obj
                        except json.JSONDecodeError:
                            break

        raise LLMResponseError("模型输出无法解析为 JSON")
