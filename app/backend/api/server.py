"""FastAPI 应用（后端，默认 127.0.0.1:8000）。

前端不直接读文件系统，一切通过本 API —— 这是「前后端分离」的落地方式。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from ..settings import get_settings, save_user_llm_settings
from .manager import get_manager


# ---------------------------------------------------------------- 请求体
class StartRequest(BaseModel):
    repoPath: str = Field(..., description="本地目录或 Git 地址")
    source: str = Field("local", pattern="^(local|git)$")
    mode: str = Field("full", pattern="^(full|incremental|retry)$")
    options: dict = Field(default_factory=dict, description="分区上限、并发、模型等覆盖项")


class LLMConfigRequest(BaseModel):
    provider: Optional[str] = Field(None, pattern="^(openai_compat|local|mock|null)$")
    baseUrl: Optional[str] = None
    exploreModel: Optional[str] = None
    reasonModel: Optional[str] = None
    apiKey: Optional[str] = None
    enableThinking: Optional[bool] = None


class HistoryOutputRequest(BaseModel):
    path: str = Field(..., description="历史 output 目录")


def _llm_public(settings) -> dict:
    """LLM 配置的公开视图：绝不返回完整 API-Key。"""
    key = settings.llm.resolve_api_key()
    return {
        "provider": settings.llm.provider,
        "baseUrl": settings.llm.base_url,
        "exploreModel": settings.llm.explore_model,
        "reasonModel": settings.llm.reason_model,
        "enableThinking": settings.llm.enable_thinking,
        "apiKeyConfigured": bool(key),
        "offline": settings.llm.offline,
    }


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="ArchDoc API", version="0.1.0")

    # 前端与后端不同源，需要放行（生产环境应收窄为前端域名）
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5000", "http://localhost:5000"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    manager = get_manager()

    # ------------------------------------------------------------ 健康与配置
    @app.get("/api/health")
    async def health() -> dict:
        s = get_settings()
        return {
            "ok": True,
            "llmProvider": s.llm.provider,
            "llmAvailable": True if s.llm.offline else bool(s.llm.resolve_api_key()),
            "maxZoneTokens": s.partition.max_zone_tokens,
            "concurrency": s.runtime.explore_concurrency,
        }

    @app.get("/api/settings")
    async def read_settings() -> dict:
        return get_settings().to_dict()

    @app.get("/api/llm/config")
    async def read_llm_config() -> dict:
        return _llm_public(get_settings())

    @app.post("/api/llm/config")
    async def write_llm_config(req: LLMConfigRequest) -> dict:
        """保存用户在界面选择的模型与 API-Key；只写本机配置，不回显 Key。"""
        values = req.model_dump(exclude_none=True)
        # 空字符串视为“保持原 Key 不变”，避免用户只改模型时误清空 Key
        if "apiKey" in values and not (values.get("apiKey") or "").strip():
            values.pop("apiKey", None)
        save_user_llm_settings(values)
        fresh = get_settings(reload=True)
        # TaskManager 持有 settings 引用；新任务需使用刚保存的配置
        manager.settings = fresh
        return _llm_public(fresh)

    @app.get("/api/paths")
    async def paths() -> dict:
        """给前端回显当前产物目录，方便在界面上展示与修改。"""
        s = get_settings()
        return {
            "dataDir": str(s.runtime.data_path),
            "outputDir": str(s.runtime.output_path),
            "defaultRepo": str(Path.cwd()),
        }

    # ------------------------------------------------------------ 任务
    @app.post("/api/tasks")
    async def create_task(req: StartRequest) -> dict:
        current = get_settings()
        if (current.llm.provider == "openai_compat"
                and not current.llm.resolve_api_key()
                and not req.options.get("offline")):
            raise HTTPException(
                400, "尚未配置 API-Key，请先在界面右上角「模型/Key」中填写并保存")
        task_id = await manager.start(req.repoPath, source=req.source,
                                      mode=req.mode, options=req.options)
        return {"taskId": task_id}

    @app.post("/api/tasks/{task_id}/zones/{zone_id}/retry")
    async def retry_zone(task_id: str, zone_id: str) -> dict:
        """UC-07：只重跑一个模块区，其余区复用上一次的结果。"""
        ok = await manager.retry_zone(task_id, zone_id)
        if not ok:
            raise HTTPException(409, "任务不存在，或正在运行中")
        return {"retry": True, "taskId": task_id, "zoneId": zone_id}

    @app.get("/api/tasks/{task_id}/zones/{zone_id}/retry-check")
    async def retry_check(task_id: str, zone_id: str) -> dict:
        """给前端做前置校验：该区是否存在、当前状态是否允许重试。"""
        detail = manager.zone_detail(task_id, zone_id)
        if detail is None:
            raise HTTPException(404, "模块区不存在")
        zone = detail["zone"]
        return {
            "zoneId": zone_id,
            "name": zone.get("name", ""),
            "status": zone.get("status", ""),
            "retryable": zone.get("status") in ("partial", "skipped", "oversized"),
            "running": manager.is_running(task_id),
        }

    @app.get("/api/tasks")
    async def list_tasks(limit: int = 50) -> list[dict]:
        return manager.list_tasks(limit)

    @app.get("/api/tasks/latest")
    async def latest_task() -> dict:
        tid = manager.latest_task_id()
        if not tid:
            return {"taskId": None}
        return {"taskId": tid}

    @app.post("/api/history/load-output")
    async def load_history_output(req: HistoryOutputRequest) -> dict:
        task_id = manager.import_output(req.path)
        if not task_id:
            raise HTTPException(
                404,
                "未能从该 output 目录关联到历史任务。请确认路径正确，"
                "或本机仍保留生成它时的 data/tasks 记录；也可以直接从历史任务列表载入。",
            )
        return {"taskId": task_id}

    @app.get("/api/tasks/{task_id}")
    async def task_status(task_id: str) -> dict:
        payload = manager.status(task_id)
        if payload is None:
            raise HTTPException(404, "任务不存在")
        return payload

    @app.post("/api/tasks/{task_id}/stop")
    async def stop_task(task_id: str) -> dict:
        ok = manager.abort(task_id)
        return {"stopped": ok}

    @app.delete("/api/tasks/{task_id}")
    async def delete_task(task_id: str, deleteSource: bool = False) -> dict:
        """删除历史任务记录；deleteSource=true 时同时删除其本地源文件夹。"""
        result = manager.delete_task(task_id, delete_source=deleteSource)
        if not result.get("ok"):
            raise HTTPException(result.get("code", 400),
                                result.get("error", "删除失败"))
        return result

    # ------------------------------------------------------------ 各视图数据
    @app.get("/api/tasks/{task_id}/zones")
    async def zones(task_id: str) -> dict:
        data = manager.partitions(task_id)
        if data is None:
            raise HTTPException(404, "分区结果不存在")
        return data

    @app.get("/api/tasks/{task_id}/zones/{zone_id}")
    async def zone_detail(task_id: str, zone_id: str) -> dict:
        data = manager.zone_detail(task_id, zone_id)
        if data is None:
            raise HTTPException(404, "模块区不存在")
        return data

    @app.get("/api/tasks/{task_id}/document")
    async def document(task_id: str) -> dict:
        data = manager.document(task_id)
        if data is None:
            raise HTTPException(404, "文档尚未生成")
        return data

    @app.get("/api/tasks/{task_id}/contradictions")
    async def contradictions(task_id: str) -> list[dict]:
        return manager.contradictions(task_id)

    @app.get("/api/tasks/{task_id}/coverage")
    async def coverage(task_id: str) -> dict:
        data = manager.coverage(task_id)
        if data is None:
            raise HTTPException(404, "覆盖率尚未生成")
        return data

    @app.get("/api/tasks/{task_id}/cost")
    async def cost(task_id: str) -> dict:
        data = manager.cost(task_id)
        if data is None:
            raise HTTPException(404, "成本尚未生成")
        return data

    @app.get("/api/tasks/{task_id}/graph")
    async def graph(task_id: str, format: str = "json"):
        data = manager.graph(task_id)
        if data is None:
            raise HTTPException(404, "调用图尚未生成")
        if format == "dot":
            # DOT 视图直接由边表拼装，避免再落一份文件
            lines = ["digraph callgraph {", "  rankdir=LR;"]
            for e in data.get("edges", []):
                lines.append(f'  "{e["from"]}" -> "{e["to"]}";')
            lines.append("}")
            return PlainTextResponse("\n".join(lines))
        return data

    # ------------------------------------------------------------ 导出
    @app.get("/api/tasks/{task_id}/export/{kind}")
    async def export(task_id: str, kind: str):
        out = get_settings().runtime.output_path
        mapping = {
            "docx": ("architecture.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            "md": ("architecture.md", "text/markdown"),
            "callgraph": ("callgraph.json", "application/json"),
            "dot": ("callgraph.dot", "text/plain"),
            "contra-md": ("contradictions.md", "text/markdown"),
            "contra-docx": ("contradictions.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            "zones": ("zones.json", "application/json"),
        }
        if kind not in mapping:
            raise HTTPException(400, f"不支持的导出类型: {kind}")
        filename, media = mapping[kind]
        path = Path(out) / filename

        # zones.json 单独生成（分区阶段就落盘在任务目录里）
        if kind == "zones":
            data = manager.partitions(task_id)
            if data is None:
                raise HTTPException(404, "分区结果不存在")
            return JSONResponse(data)

        if not path.exists():
            raise HTTPException(404, f"文件不存在: {filename}，请先完成任务")
        return FileResponse(str(path), media_type=media, filename=filename)

    return app


app = create_app()
