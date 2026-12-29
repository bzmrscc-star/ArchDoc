"""结果缓存（F-3-05）。

缓存键 = 模块区内容指纹 + 契约版本 + 模型标识。
三者任一变化都必须重跑——只按内容哈希会让「换了模型还复用旧结果」，
这是 SRS 里没有说清的一点（见问题清单 P-05）。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..settings import RuntimeSettings

# 契约版本：契约字段或校验规则发生不兼容变化时 +1，
# 使所有旧缓存自动失效（P-05 的一部分）。
#   1.0 初版
#   1.1 增加「证据行内容核实」，旧的探索结果可能不满足新规则
CONTRACT_VERSION = "1.1"


class ResultCache:
    def __init__(self, runtime: RuntimeSettings, model: str):
        self.dir = runtime.cache_path
        self.model = model
        self._contract_version = CONTRACT_VERSION

    # ------------------------------------------------------------------
    def key(self, zone_fingerprint: str, content_hash: str) -> str:
        """缓存键 = 模块区指纹 + 文件内容哈希 + 契约版本 + 模型标识。

        P-05：模型标识必须进键。否则「同样的代码换了模型」会被判定为缓存命中，
        使用者看到的是上一个模型的输出，文档里混着两个模型的结论而无人知晓。
        """
        payload = f"{zone_fingerprint}|{content_hash}|{self._contract_version}|{self.model}"
        return hashlib.sha256(payload.encode()).hexdigest()[:32]

    def _path(self, key: str) -> Path:
        return self.dir / f"{key}.json"

    def get(self, key: str) -> dict | None:
        p = self._path(key)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key: str, payload: dict) -> None:
        p = self._path(key)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)

    def invalidate_model(self, new_model: str) -> None:
        """切换模型。因为模型标识已进缓存键，旧键自然失效，无需清空目录；
        本方法只负责更新当前模型标识，保证之后算出的键是新模型的。"""
        self.model = new_model

    # ------------------------------------------------------------------
    @staticmethod
    def content_hash(files: dict[str, str]) -> str:
        """按文件路径 + 内容计算哈希。files: path -> 文本内容。"""
        h = hashlib.sha256()
        for path in sorted(files):
            h.update(path.encode())
            h.update(b"\0")
            h.update(files[path].encode("utf-8", errors="replace"))
            h.update(b"\0")
        return h.hexdigest()[:32]
