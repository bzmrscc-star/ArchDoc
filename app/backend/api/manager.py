"""任务管理器：持有正在运行的任务，负责启停、参数覆盖、增量基线与单区重试。

单进程内存里的任务表 + 落盘的任务目录，两者配合：
- 内存：正在跑的任务对象（可 abort）
- 落盘：历史任务、断点续跑、增量基线、单区复用
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any

from ..models.task import TaskStatus
from ..services import Pipeline, TaskStore
from ..settings import Settings, app_root, get_settings


class TaskManager:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()
        self.store = TaskStore(self.settings.runtime)
        self._running: dict[str, Pipeline] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------------
    # 任务级参数覆盖（UC-12）
    # ------------------------------------------------------------------
    @staticmethod
    def apply_options(settings: Settings, options: dict | None) -> Settings:
        """把前端传来的参数落到一份 settings 副本上。

        之前 create_task 收到 options 却直接丢掉，导致界面上的
        「并发数 / 分区上限 / 模型」改了也不生效。
        """
        s = copy.deepcopy(settings)
        if not options:
            return s

        def _int(key: str):
            try:
                return int(options.get(key))
            except (TypeError, ValueError):
                return None

        v = _int("maxZoneTokens")
        if v and v > 0:
            s.partition.max_zone_tokens = v
        v = _int("minZoneTokens")
        if v is not None and v >= 0:
            s.partition.min_zone_tokens = v
        v = _int("concurrency")
        if v and v > 0:
            s.runtime.explore_concurrency = max(1, min(8, v))
        v = _int("timeoutSeconds")
        if v and v > 0:
            s.runtime.explore_timeout_seconds = v

        model = (options.get("exploreModel") or "").strip()
        if model:
            s.llm.explore_model = model
        model = (options.get("reasonModel") or "").strip()
        if model:
            s.llm.reason_model = model

        if options.get("offline"):
            s.llm.provider = "local"

        out_dir = (options.get("outputDir") or "").strip()
        if out_dir:
            s.runtime.output_dir = out_dir

        return s

    # ------------------------------------------------------------------
    def _find_baseline(self, repo_path: str, exclude_task_id: str | None = None) -> dict | None:
        """找同一仓库最近一次成功的任务，返回 {taskId, zones:{区名:指纹}}。

        这是增量更新能成立的前提：没有基线就只能全量。
        """
        target = str(repo_path).strip().rstrip("\\/").lower()
        for item in self.store.list_tasks(200):
            if item.get("id") == exclude_task_id:
                continue
            if str(item.get("repoPath", "")).strip().rstrip("\\/").lower() != target:
                continue
            if item.get("status") not in ("done", "partial"):
                continue
            zones_raw = self.store.load_json(item["id"], "zones") or {}
            zones = zones_raw.get("zones") or []
            if not zones:
                continue
            return {
                "taskId": item["id"],
                "zones": {z["name"]: z.get("fingerprint", "") for z in zones},
            }
        return None

    # ------------------------------------------------------------------
    async def start(self, repo_path: str, *, source: str = "local",
                    mode: str = "full", options: dict | None = None) -> str:
        settings = self.apply_options(self.settings, options)
        pipeline = Pipeline(settings)
        task_id = pipeline.task_id
        self._running[task_id] = pipeline

        baseline = self._find_baseline(repo_path) if mode == "incremental" else None

        async def _runner() -> None:
            try:
                await pipeline.run(
                    repo_path, source=source, mode=mode,
                    previous_zones=(baseline or {}).get("zones"),
                    previous_task_id=(baseline or {}).get("taskId"),
                )
            finally:
                self._running.pop(task_id, None)
                self._tasks.pop(task_id, None)

        self._tasks[task_id] = asyncio.create_task(_runner())
        return task_id

    # ------------------------------------------------------------------
    async def retry_zone(self, task_id: str, zone_id: str,
                         options: dict | None = None) -> bool:
        """只重跑一个模块区（UC-07）。

        复用同一任务目录：其余区的描述还在盘上，直接拿来用，
        只有目标区重新走一遍探索，然后重新对账、统稿、导出。
        """
        task = self.store.load_task(task_id)
        if task is None or not task.repo_path:
            return False
        if task_id in self._running:
            return False

        settings = self.apply_options(self.settings, options)
        pipeline = Pipeline(settings, task_id=task_id)
        self._running[task_id] = pipeline

        async def _runner() -> None:
            try:
                await pipeline.run(
                    task.repo_path, source=task.repo_source, mode="retry",
                    only_zone=zone_id, previous_task_id=task_id,
                )
            finally:
                self._running.pop(task_id, None)
                self._tasks.pop(task_id, None)

        self._tasks[task_id] = asyncio.create_task(_runner())
        return True

    def abort(self, task_id: str) -> bool:
        pipeline = self._running.get(task_id)
        if pipeline is None:
            return False
        pipeline.abort()
        return True

    def is_running(self, task_id: str) -> bool:
        return task_id in self._running

    # ------------------------------------------------------------------
    def status(self, task_id: str) -> dict[str, Any] | None:
        task = self.store.load_task(task_id)
        if task is None:
            return None
        payload = task.to_dict()
        payload["running"] = self.is_running(task_id)
        payload["coverage"] = self.store.load_json(task_id, "coverage")
        payload["cost"] = self.store.load_json(task_id, "cost")
        payload["zones"] = (self.store.load_json(task_id, "zones") or {}).get("zones", [])
        payload["contradictions"] = self.store.load_json(task_id, "contradictions") or []
        payload["repo"] = self.store.load_json(task_id, "repo")
        return payload

    def list_tasks(self, limit: int = 50) -> list[dict]:
        return self.store.list_tasks(limit)

    def latest_task_id(self) -> str | None:
        items = self.list_tasks(1)
        return items[0]["id"] if items else None

    @staticmethod
    def _norm_path(value: str) -> str:
        if not value:
            return ""
        try:
            return os.path.normcase(
                os.path.normpath(str(value).strip())).rstrip("\\/")
        except (OSError, ValueError):
            return str(value).strip().rstrip("\\/").lower()

    def find_task_for_output(self, output_dir: str) -> str | None:
        """把用户选的 output 目录关联回本机历史任务。

        旧版 output 只有 md/docx/json/dot 六类产物，没有完整六视图所需的
        zones/descriptions/coverage/cost；任务 JSON 仍保存在 data/tasks。
        这里用 callgraph.json 里的 project 路径去匹配任务的 repo.root，
        再优先选择调用图规模一致的那条任务记录。
        """
        out = Path(output_dir).expanduser()
        if not out.exists() or not out.is_dir():
            return None
        cg_path = out / "callgraph.json"
        if not cg_path.exists():
            return None
        try:
            cg = json.loads(cg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        target = self._norm_path(cg.get("project", ""))
        if not target:
            return None
        out_nodes = len(cg.get("nodes") or [])
        out_edges = len(cg.get("edges") or [])

        best: tuple[int, str] | None = None
        for item in self.store.list_tasks(500):
            if item.get("status") not in ("done", "partial"):
                continue
            repo = self.store.load_json(item["id"], "repo") or {}
            roots = {
                self._norm_path(repo.get("root", "")),
                self._norm_path(item.get("repoPath", "")),
            }
            if target not in roots:
                continue
            score = 0
            task_cg = self.store.load_json(item["id"], "callgraph") or {}
            if len(task_cg.get("nodes") or []) == out_nodes:
                score += 2
            if len(task_cg.get("edges") or []) == out_edges:
                score += 2
            if best is None or score > best[0]:
                best = (score, item["id"])
        return best[1] if best else None

    def import_output(self, output_dir: str) -> str | None:
        """优先用 output/history.json 独立恢复；旧目录再按任务路径匹配。"""
        out = Path(output_dir).expanduser()
        if not out.exists() or not out.is_dir():
            return None
        bundle = out / "history.json"
        if bundle.exists():
            task_id = self.store.import_history(bundle)
            if task_id:
                return task_id
        return self.find_task_for_output(output_dir)

    # ------------------------------------------------------------------
    @staticmethod
    def _force_rmtree(path: Path) -> None:
        def _onerror(func, p, _exc_info):
            try:
                os.chmod(p, stat.S_IWRITE)
                func(p)
            except OSError:
                pass
        shutil.rmtree(path, onerror=_onerror)

    def _source_delete_problem(self, path: Path) -> str | None:
        """源文件夹删除保护：拒绝磁盘根、应用/工作区/主目录及其上级目录等。"""
        try:
            p = path.resolve()
        except OSError as exc:
            return f"源文件夹路径不可解析：{exc}"
        if p.parent == p:
            return "不允许删除磁盘根目录"
        app = Path(app_root()).resolve()
        workspace = app.parent
        home = Path.home().resolve()
        data_path = self.settings.runtime.data_path.resolve()
        out_path = self.settings.runtime.output_path.resolve()

        def inside(child: Path, parent: Path) -> bool:
            try:
                child.relative_to(parent)
                return True
            except ValueError:
                return False

        if p == app or inside(p, app) or inside(app, p):
            return "不允许删除应用目录或其上级目录"
        if p == workspace or inside(workspace, p):
            return "不允许删除工作区根目录或其上级目录"
        if p == home or inside(home, p):
            return "不允许删除用户主目录或其上级目录"
        for q, label in ((data_path, "数据目录"), (out_path, "产物目录")):
            if p == q or inside(p, q) or inside(q, p):
                return f"不允许删除应用{label}"
        return None

    def delete_task(self, task_id: str, *, delete_source: bool = False) -> dict:
        """删除历史任务记录；可选同时删除其本地源文件夹。"""
        if self.is_running(task_id):
            return {"ok": False, "code": 409, "error": "任务正在运行，无法删除"}
        task = self.store.load_task(task_id)
        if task is None:
            return {"ok": False, "code": 404, "error": "任务不存在"}
        repo = self.store.load_json(task_id, "repo") or {}
        source_kind = str(repo.get("source") or task.repo_source or "local").lower()
        source_raw = str(repo.get("root") or "").strip()
        if not source_raw and source_kind == "local":
            source_raw = str(task.repo_path or "").strip()

        source_path: Path | None = None
        source_note = ""
        if delete_source:
            if source_kind != "local":
                source_note = "源为 Git 仓库，临时克隆已清理，无需删除本地源文件夹"
            elif not source_raw:
                source_note = "任务没有记录本地源文件夹"
            else:
                sp = Path(source_raw).expanduser()
                if sp.is_symlink():
                    return {"ok": False, "code": 400, "error": "源文件夹是符号链接，拒绝删除"}
                if not sp.exists():
                    source_note = "源文件夹不存在，无需删除"
                elif not sp.is_dir():
                    source_note = "源路径不是文件夹，未删除"
                else:
                    resolved = sp.resolve()
                    problem = self._source_delete_problem(resolved)
                    if problem:
                        return {"ok": False, "code": 400, "error": problem}
                    source_path = resolved

        if not self.store.delete_task(task_id):
            return {"ok": False, "code": 404, "error": "历史任务记录不存在或无法删除"}

        snapshot_removed = False
        snap = self.settings.runtime.output_path / "history.json"
        if snap.exists():
            try:
                raw_snap = json.loads(snap.read_text(encoding="utf-8"))
                if str((raw_snap.get("task") or {}).get("id") or "") == task_id:
                    snap.unlink()
                    snapshot_removed = True
            except (OSError, ValueError):
                pass

        source_deleted = False
        if source_path is not None:
            try:
                self._force_rmtree(source_path)
                source_deleted = True
                source_note = f"已删除源文件夹：{source_path}"
            except OSError as exc:
                source_note = f"历史记录已删除，但源文件夹删除失败：{exc}"

        message = "已删除历史记录" + ("和源文件夹" if source_deleted else "")
        if source_note:
            message += "；" + source_note
        return {
            "ok": True, "deleted": True, "taskId": task_id,
            "sourceDeleted": source_deleted,
            "sourcePath": str(source_path) if source_path else "",
            "sourceNote": source_note,
            "outputSnapshotRemoved": snapshot_removed,
            "message": message,
        }

    # ------------------------------------------------------------------
    def zone_detail(self, task_id: str, zone_id: str) -> dict | None:
        zones_raw = self.store.load_json(task_id, "zones") or {}
        zone = next((z for z in zones_raw.get("zones", [])
                     if z.get("id") == zone_id), None)
        if zone is None:
            return None
        desc = self.store.load_description(task_id, zone_id)
        return {"zone": zone, "description": desc,
                "skeleton": zones_raw.get("sharedSkeleton", {})}

    def document(self, task_id: str) -> dict | None:
        return self.store.load_json(task_id, "document")

    def contradictions(self, task_id: str) -> list[dict]:
        return self.store.load_json(task_id, "contradictions") or []

    def coverage(self, task_id: str) -> dict | None:
        return self.store.load_json(task_id, "coverage")

    def cost(self, task_id: str) -> dict | None:
        return self.store.load_json(task_id, "cost")

    def graph(self, task_id: str) -> dict | None:
        return self.store.load_json(task_id, "callgraph")

    def partitions(self, task_id: str) -> dict | None:
        return self.store.load_json(task_id, "zones")

    # ------------------------------------------------------------------
    async def shutdown(self) -> None:
        for pipeline in list(self._running.values()):
            pipeline.abort()
        for t in list(self._tasks.values()):
            t.cancel()
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)


_manager: TaskManager | None = None


def get_manager() -> TaskManager:
    global _manager
    if _manager is None:
        _manager = TaskManager()
    return _manager
