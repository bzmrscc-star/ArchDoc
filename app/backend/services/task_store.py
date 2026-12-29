"""任务持久化（SRS 4.2 可靠性约束、3.3 状态图）。

要求：所有中间结果必须落盘，支持断点续跑；进程中断后可从「扫描中/探索中/对账中」恢复。
落盘布局：
    data/tasks/<task_id>/
        task.json          任务状态与阶段
        repo.json          扫描结果
        zones.json         分区结果
        descriptions/<zone_id>.json   各模块区描述（逐区落盘，便于单区重跑）
        contradictions.json
        callgraph.json
        coverage.json
        cost.json
        document.json
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
from pathlib import Path
from typing import Any

from ..models.task import StageState, TaskState, TaskStatus
from ..settings import RuntimeSettings


class TaskStore:
    def __init__(self, runtime: RuntimeSettings):
        self.root = runtime.tasks_path

    # ------------------------------------------------------------------
    def task_dir(self, task_id: str) -> Path:
        p = self.root / task_id
        p.mkdir(parents=True, exist_ok=True)
        (p / "descriptions").mkdir(exist_ok=True)
        return p

    # ---------------- 任务状态 ----------------
    def save_task(self, task: TaskState) -> None:
        self._write(self.task_dir(task.id) / "task.json", task.to_dict())

    def load_task(self, task_id: str) -> TaskState | None:
        raw = self._read(self.task_dir(task_id) / "task.json")
        if not raw:
            return None
        task = TaskState(id=raw["id"], repo_path=raw["repoPath"],
                         repo_source=raw.get("repoSource", "local"),
                         mode=raw.get("mode", "full"))
        task.status = TaskStatus(raw.get("status", "queued"))
        task.created_at = raw.get("createdAt", time.time())
        task.started_at = raw.get("startedAt", 0.0)
        task.finished_at = raw.get("finishedAt", 0.0)
        task.error = raw.get("error", "")
        task.repo_summary = raw.get("repo", {})
        task.zone_ids = raw.get("zoneIds", [])
        task.counts = raw.get("counts", {})
        for stage_raw, stage in zip(raw.get("stages", []), task.stages):
            stage.state = StageState(stage_raw.get("state", "pending"))
            stage.detail = stage_raw.get("detail", "")
        return task

    def list_tasks(self, limit: int = 50) -> list[dict]:
        out: list[dict] = []
        for d in sorted(self.root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True) \
                if self.root.exists() else []:
            if not d.is_dir():
                continue
            raw = self._read(d / "task.json")
            if not raw:
                continue
            out.append({
                "id": raw["id"],
                "repoPath": raw.get("repoPath", ""),
                "status": raw.get("status", ""),
                "mode": raw.get("mode", ""),
                "createdAt": raw.get("createdAt", 0),
                "elapsed": raw.get("elapsed", 0),
                "counts": raw.get("counts", {}),
            })
            if len(out) >= limit:
                break
        return out

    # ---------------- 历史快照 ----------------
    def import_history(self, bundle_path: Path) -> str | None:
        """把一个 output/history.json 恢复成本机任务记录。

        旧版 output 没有 history.json 时由 manager 走「按项目路径匹配任务」的兜底。
        """
        raw = self._read(bundle_path)
        if not isinstance(raw, dict):
            return None
        task = dict(raw.get("task") or {})
        if task.get("status") not in ("done", "partial"):
            return None
        old_id = str(task.get("id") or "").strip()
        if old_id and (self.root / old_id / "task.json").exists():
            return old_id
        basis = old_id or str((raw.get("repo") or {}).get("root") or task.get("repoPath") or "")
        if not basis:
            return None
        new_id = "h" + hashlib.sha1(basis.encode("utf-8")).hexdigest()[:11]
        if (self.root / new_id / "task.json").exists():
            return new_id

        task["id"] = new_id
        directory = self.task_dir(new_id)
        self._write(directory / "task.json", task)
        self._write(directory / "repo.json", raw.get("repo") or {})
        self._write(directory / "zones.json", raw.get("zones") or {})
        self._write(directory / "document.json", raw.get("document") or {})
        self._write(directory / "contradictions.json", raw.get("contradictions") or [])
        self._write(directory / "coverage.json", raw.get("coverage") or {})
        self._write(directory / "cost.json", raw.get("cost") or {})
        self._write(directory / "callgraph.json", raw.get("callgraph") or {})
        for desc in raw.get("descriptions") or []:
            zone_id = desc.get("zoneId")
            if zone_id:
                self.save_description(new_id, zone_id, desc)
        return new_id

    # ---------------- 中间产物 ----------------
    def save_json(self, task_id: str, name: str, payload: Any) -> None:
        self._write(self.task_dir(task_id) / f"{name}.json", payload)

    def load_json(self, task_id: str, name: str) -> Any:
        return self._read(self.task_dir(task_id) / f"{name}.json")

    def save_description(self, task_id: str, zone_id: str, payload: dict) -> None:
        self._write(self.task_dir(task_id) / "descriptions" / f"{zone_id}.json", payload)

    def load_description(self, task_id: str, zone_id: str) -> dict | None:
        return self._read(self.task_dir(task_id) / "descriptions" / f"{zone_id}.json")

    def all_descriptions(self, task_id: str) -> list[dict]:
        d = self.task_dir(task_id) / "descriptions"
        return [raw for p in sorted(d.glob("*.json"))
                for raw in [self._read(p)] if raw]

    def has_description(self, task_id: str, zone_id: str) -> bool:
        return (self.task_dir(task_id) / "descriptions" / f"{zone_id}.json").exists()

    def delete_task(self, task_id: str) -> bool:
        """删除单个历史任务目录（只允许 tasks/ 的直接子目录，防路径穿越）。"""
        if not task_id or "/" in task_id or "\\" in task_id or task_id in (".", ".."):
            return False
        root = self.root.resolve()
        target = (self.root / task_id).resolve()
        if target.parent != root or not target.is_dir():
            return False

        def _force(func, path, _exc_info):
            try:
                os.chmod(path, stat.S_IWRITE)
                func(path)
            except OSError:
                pass

        shutil.rmtree(target, onerror=_force)
        return True

    # ------------------------------------------------------------------
    @staticmethod
    def _write(path: Path, payload: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _read(path: Path) -> Any:
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
