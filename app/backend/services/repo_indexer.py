"""仓库摄取与索引（F-1-01、F-1-02、F-1-03、F-1-04）。

只读！本模块不含任何写入目标仓库的代码路径（SRS 4.2 安全约束）。
克隆使用 --depth 1 缩短耗时，克隆到临时目录，绝不提交、绝不执行目标代码。
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

from ..errors import RepoAccessError, RepoTooLargeError, UnstructuredRepoError
from ..llm.tokens import estimate_tokens, language_of
from ..models.repo import FileInfo, RepoInfo
from ..settings import PartitionSettings, RuntimeSettings
from ..static_analysis import DependencyGraph, analyze_file
from ..static_analysis.languages import has_call_edges, supported_languages

BUILD_FILE_NAMES = (
    "pom.xml", "build.gradle", "build.gradle.kts", "package.json",
    "go.mod", "pyproject.toml", "setup.py", "Cargo.toml", "Makefile",
)


class RepoIndexer:
    """把一个仓库变成「文件清单 + L1 依赖图 + L2 调用候选图」。"""

    def __init__(self, partition: PartitionSettings, runtime: RuntimeSettings):
        self.partition = partition
        self.runtime = runtime
        self._tmpdir: str | None = None

    # ------------------------------------------------------------------
    def prepare(self, repo_path: str, source: str = "local") -> Path:
        """准备本地目录。git 源先克隆到临时目录（不污染使用者环境）。"""
        if source == "git":
            return self._clone(repo_path)
        p = Path(repo_path).expanduser()
        if not p.exists() or not p.is_dir():
            raise RepoAccessError(f"目录不存在或不可读: {repo_path}")
        return p

    def _clone(self, url: str) -> Path:
        self._tmpdir = tempfile.mkdtemp(prefix="archdoc-")
        # 用仓库名作为临时目录名，文档标题会显示 itsdangerous 而不是 repo
        slug = url.rstrip("/\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if slug.endswith(".git"):
            slug = slug[:-4]
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", slug).strip("._") or "repo"
        target = Path(self._tmpdir) / slug
        try:
            subprocess.run(
                ["git", "clone", "--depth", "1", url, str(target)],
                check=True, capture_output=True, timeout=600,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except subprocess.CalledProcessError as exc:
            raise RepoAccessError(f"克隆失败: {exc.stderr.decode(errors='replace')[:300]}")
        except subprocess.TimeoutExpired as exc:
            raise RepoAccessError("克隆超时") from exc
        return target

    def cleanup(self) -> None:
        if self._tmpdir:
            import shutil
            import stat

            def _force_remove(func, path, exc_info):
                # Windows 下 git clone 出的 .git/objects/pack/*.idx 是只读文件，
                # shutil.rmtree 默认会 PermissionError；清掉只读位后再删一次。
                try:
                    os.chmod(path, stat.S_IWRITE)
                    func(path)
                except OSError:
                    pass

            shutil.rmtree(self._tmpdir, onerror=_force_remove)
            self._tmpdir = None

    # ------------------------------------------------------------------
    def scan(self, root: Path) -> RepoInfo:
        """扫描文件、统计规模、应用忽略规则。"""
        info = RepoInfo(root=str(root), source="git" if self._tmpdir else "local")
        lang_lines: dict[str, int] = {}
        skipped: list[dict] = []

        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()

            # 构建文件不是源码，但要记下来供骨架使用——必须在跳过判断之前收集
            if path.name in BUILD_FILE_NAMES:
                info.build_files.append(rel)

            reason = self._skip_reason(rel, path)
            if reason:
                skipped.append({"path": rel, "reason": reason})
                continue
            language = language_of(rel)
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                skipped.append({"path": rel, "reason": "读取失败"})
                continue
            lines = text.count("\n") + 1
            raw = text.encode("utf-8")
            fi = FileInfo(
                path=rel, language=language, lines=lines,
                bytes=len(raw),
                tokens=estimate_tokens(len(text), language, self.partition),
                content_hash=hashlib.sha256(raw).hexdigest()[:16],
            )
            info.files.append(fi)
            lang_lines[language] = lang_lines.get(language, 0) + lines

        info.languages = dict(sorted(lang_lines.items(), key=lambda kv: -kv[1]))
        info.skipped = skipped

        if info.total_files == 0:
            raise RepoAccessError("未找到任何可分析的源文件")
        if info.total_lines > self.runtime.max_repo_lines:
            raise RepoTooLargeError(
                f"代码规模 {info.total_lines} 行，超出上限 {self.runtime.max_repo_lines} 行，"
                f"请收窄目录范围")
        if not info.build_files and len({f.path.split('/')[0] for f in info.files}) > 5:
            # 无构建文件且顶层目录很多 → 可能是无结构散文件堆（SRS 2.3 假设 1）
            raise UnstructuredRepoError("未识别到构建配置且顶层目录过多，分区质量不可保证")
        return info

    def _skip_reason(self, rel: str, path: Path) -> str:
        parts = rel.split("/")
        for seg in self.partition.ignore_path_segments:
            if seg in parts:
                return f"忽略规则命中: {seg}"
        language = language_of(rel)
        if language == "other":
            return "非源码文件"
        lowered = rel.lower()
        if self.partition.skip_tests and (
                "test" in parts or "/tests/" in lowered
                or path.name.startswith("test_") or path.name.endswith("_test.py")):
            return "测试代码"
        if self.partition.skip_generated:
            try:
                head = path.read_text(encoding="utf-8", errors="replace")[:600]
            except OSError:
                head = ""
            for marker in self.partition.generated_markers:
                if marker.lower() in head.lower():
                    return "生成代码"
        return ""

    # ------------------------------------------------------------------
    def build_graphs(self, root: Path, info: RepoInfo) -> tuple[DependencyGraph, DependencyGraph, dict]:
        """构建 L1（文件 import 图）与 L2（符号调用图）。

        返回 (file_graph, call_graph, analyses)。analyses 供后续取文件摘要与证据行号。
        """
        file_graph = DependencyGraph()
        call_graph = DependencyGraph()
        analyses: dict[str, object] = {}

        path_set = {f.path for f in info.files}
        module_index = {f.path: f.path[:-3].replace("/", ".") if f.path.endswith(".py")
                        else f.path for f in info.files}

        # ---- 第一遍：解析所有文件，建立「叶子名 → 全限定名」符号表 ----
        # 必须先有这张表，第二遍才能把 `self.store.take` 这类表达式解析成
        # `shop.storage.memory_store.MemoryStore.take`，否则同一调用会出现两个节点。
        symbols_by_leaf: dict[str, list[str]] = {}
        for fi in info.files:
            file_graph.add_node(fi.path)
            if not has_call_edges(fi.language):
                continue
            try:
                text = (root / fi.path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            fa = analyze_file(fi.path, text, module_name=module_index[fi.path])
            analyses[fi.path] = fa
            for sym in fa.symbols:
                if sym.qualified:
                    symbols_by_leaf.setdefault(sym.name, []).append(sym.qualified)

        # ---- 第二遍：建边 ----
        dropped = 0
        for fi in info.files:
            fa = analyses.get(fi.path)
            if fa is None:
                continue

            # L1：import → 文件边
            for imp in fa.imports:
                target_file = self._resolve_import(imp.target, path_set)
                if target_file:
                    file_graph.add_edge(fi.path, target_file, line=imp.line)
                else:
                    file_graph.add_edge(fi.path, f"<external>:{imp.target}", line=imp.line)

            # L2：调用 → 符号边。解析不出的一律丢弃，
            # 宁可少一条边，也不要把 `self.store.take`、`round`、`dataclass`
            # 这类表达式当成图节点塞进去——那会让调用图看起来比实际复杂一倍。
            for call in fa.calls:
                callee = call.callee or self._resolve_callee(
                    call.callee_expr, call.caller, symbols_by_leaf)
                if not callee:
                    dropped += 1
                    continue
                call_graph.add_edge(call.caller, callee, line=call.line)

        info.entry_points = file_graph.entry_points()[:50]
        # 供上层报告「有多少调用无法消歧」
        self.last_dropped_calls = dropped
        return file_graph, call_graph, analyses

    # 内置函数、装饰器、常见无接收者调用：都不该成为调用图节点
    _IGNORE_CALLEES = {
        "print", "len", "range", "str", "int", "float", "bool", "list", "dict",
        "set", "tuple", "sum", "min", "max", "abs", "round", "sorted", "enumerate",
        "zip", "any", "all", "isinstance", "issubclass", "getattr", "setattr",
        "hasattr", "super", "type", "id", "repr", "format", "open", "iter", "next",
        "dataclass", "field", "property", "staticmethod", "classmethod",
        "abstractmethod", "override", "Optional", "List", "Dict", "Tuple", "Union",
    }

    @classmethod
    def _resolve_callee(cls, expr: str, caller: str,
                        symbols_by_leaf: dict[str, list[str]]) -> str:
        """把调用表达式解析成全限定名；解析不出返回空串。

        处理三类写法：
            self.store.take(...)   → 去掉 self，按叶子名 take 查表
            handler.check(...)     → 按叶子名 check 查表（局部变量接收者）
            Item(...)              → 构造函数，按叶子名 Item 查表
        """
        if not expr:
            return ""
        text = expr.strip().split("(")[0].strip()
        if not text:
            return ""

        parts = [p for p in text.split(".") if p]
        if not parts:
            return ""
        # 去掉 self / this / const / super 这类前缀
        while parts and parts[0] in ("self", "this", "cls", "super"):
            parts.pop(0)
        if not parts:
            return ""

        leaf = parts[-1]
        if leaf in cls._IGNORE_CALLEES:
            return ""

        candidates = symbols_by_leaf.get(leaf) or []
        if not candidates:
            return ""
        if len(candidates) == 1:
            return candidates[0]

        # 同名符号有多个：优先同类，其次同模块，再次按接收者限定
        caller_cls = ".".join(caller.split(".")[:-1])
        same_cls = [c for c in candidates if c.startswith(caller_cls + ".")]
        if len(same_cls) == 1:
            return same_cls[0]

        caller_mod = caller.rsplit(".", 1)[0]
        same_mod = [c for c in candidates if c.startswith(caller_mod + ".")]
        if len(same_mod) == 1:
            return same_mod[0]

        if len(parts) >= 2:
            owner = parts[-2]
            owned = [c for c in candidates if f".{owner}." in c or c.endswith(f".{owner}")]
            if len(owned) == 1:
                return owned[0]

        # 仍有歧义：宁可不画这条边，也不瞎连
        return ""

    @staticmethod
    def _resolve_import(target: str, path_set: set[str]) -> str:
        """把 import 目标映射到仓库内文件；映射不到返回空（视为仓库外依赖）。"""
        normalized = target.replace(".", "/")
        for suffix in (".py", ".java", ".ts", ".tsx", ".js", ".jsx", ".go"):
            candidate = f"{normalized}{suffix}"
            if candidate in path_set:
                return candidate
        # 同目录相对 import
        for p in path_set:
            stem = p.rsplit(".", 1)[0].replace("/", ".")
            if stem.endswith(target) or target.endswith(stem):
                return p
        return ""
