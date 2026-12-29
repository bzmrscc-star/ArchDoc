"""仓库与文件的只读视图（F-1-01、F-1-02）。

不变量：系统对目标仓库只读，本模块不提供任何写入接口（SRS 4.2 安全约束）。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FileInfo:
    """单个源文件的索引条目。"""

    path: str                    # 相对仓库根的 POSIX 路径
    language: str                # java / python / typescript / go / other
    lines: int
    bytes: int
    tokens: int                  # 估算值，见 llm/tokens.py
    is_test: bool = False
    is_generated: bool = False
    # 内容哈希（sha256 前 16 位）。增量更新靠它判断「文件到底变没变」，
    # 用「路径 + 大小」不够：改一个字符不改大小就漏了。
    content_hash: str = ""

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "language": self.language,
            "lines": self.lines,
            "bytes": self.bytes,
            "tokens": self.tokens,
            "isTest": self.is_test,
            "isGenerated": self.is_generated,
            "hash": self.content_hash,
        }


@dataclass
class RepoInfo:
    """一次扫描的结果（F-1-02 规模统计）。"""

    root: str
    source: str = "local"                    # local | git
    origin: str = ""                         # git 地址（source=git 时）
    commit: str = ""
    files: list[FileInfo] = field(default_factory=list)
    languages: dict[str, int] = field(default_factory=dict)   # language -> 行数
    skipped: list[dict] = field(default_factory=list)         # 被忽略规则跳过的文件 + 原因
    entry_points: list[str] = field(default_factory=list)     # 从拓扑序得到的零入度节点
    build_files: list[str] = field(default_factory=list)      # pom.xml / package.json / go.mod ...

    @property
    def total_lines(self) -> int:
        return sum(f.lines for f in self.files)

    @property
    def total_tokens(self) -> int:
        return sum(f.tokens for f in self.files)

    @property
    def total_files(self) -> int:
        return len(self.files)

    def to_dict(self) -> dict:
        return {
            "root": self.root,
            "source": self.source,
            "origin": self.origin,
            "commit": self.commit,
            "files": self.total_files,
            "lines": self.total_lines,
            "tokens": self.total_tokens,
            "languages": self.languages,
            "skipped": len(self.skipped),
            "entryPoints": self.entry_points,
            "buildFiles": self.build_files,
        }
