"""流水线编排器 —— 系统的主动脉。

七个阶段（与原型「分析中」遮罩、SRS 3.3 顺序图一致）：
    ingest → skeleton → partition → explore → reconcile → arbitrate → compose

设计约束：
1. 阶段之间单向推进，任一步失败都落盘，支持断点续跑；
2. 单模块区失败不中断整体：整体以 PARTIAL 结束，缺口如实标注（SRS 4.2）；
3. 探索阶段对等并行：各 Agent 不共享上下文、不互相等待（SRS 3.3）；
4. 模型不可用时降级为「仅静态分析」，而不是整体失败（SRS 2.3）。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Callable

from ..agents import (AgentResult, ArbitratorAgent, ArbitratorInput,
                      ComposerAgent, ComposerInput, ExplorerAgent, ExplorerInput,
                      GapFillAgent, GapFillInput)
from ..contracts import build_description
from ..errors import (ContractViolation, LLMUnavailableError, RepoAccessError,
                      TaskAborted)
from ..llm import build_client, build_reason_client
from ..llm.pricing import price_for_model
from ..llm.tokens import estimate_tokens, language_of
from ..models.contract import ModuleDescription
from ..models.cost import CostSummary
from ..models.task import StageState, TaskState, TaskStatus
from ..settings import Settings
from ..static_analysis import DependencyGraph
from .cache import ResultCache
from .cost_report import build_cost_report
from .coverage import (build_route_targets, build_symbol_index, compute_coverage,
                       merge_gap_payload, missing_symbols_by_zone)
from .exporter import Exporter
from .http_linker import HttpLinker
from .incremental import plan_incremental
from .partitioner import Partitioner
from .reconciler import Reconciler
from .repo_indexer import RepoIndexer
from .skeleton_builder import SkeletonBuilder
from .symbol_splitter import merge_chunk_payloads, split_file_for_exploration
from .task_store import TaskStore

# 单次探索最多塞入的代码字符数，防止一个区把上下文撑爆
MAX_EXCERPT_CHARS = 120_000


class Pipeline:
    """一次分析 = 一个 Pipeline 实例。"""

    def __init__(self, settings: Settings, task_id: str | None = None):
        self.s = settings
        self.task_id = task_id or uuid.uuid4().hex[:12]
        self.store = TaskStore(settings.runtime)
        self.exporter = Exporter(settings.runtime)
        self.indexer = RepoIndexer(settings.partition, settings.runtime)
        self.partitioner = Partitioner(settings.partition)
        self.skeleton_builder = SkeletonBuilder(settings.partition)
        self.reconciler = Reconciler()
        self.http_linker = HttpLinker()

        # P-04：接口契约抽取结果，供分区后缝合前后端、以及覆盖率缺口使用
        self._http_result = None
        # P-01：导出符号索引（覆盖率分母）
        self._analyses: dict = {}
        self._symbol_index: dict = {}

        self.explore_client = build_client(settings.llm)
        self.reason_client = build_reason_client(settings.llm)
        self.cache = ResultCache(settings.runtime, settings.llm.explore_model)
        self.cost = CostSummary()

        self._abort = asyncio.Event()
        self._listener: Callable[[dict], None] | None = None

        # 增量 / 重试所需的上下文，由调用方（API 层）注入
        self.previous_zones: dict[str, str] | None = None   # 上次 {区名: 指纹}
        self.previous_task_id: str | None = None            # 上次任务目录（复用描述）
        self.only_zone: str | None = None                   # 只重跑这一个区

    # ------------------------------------------------------------------
    def on_progress(self, fn: Callable[[dict], None]) -> None:
        """注册进度回调（API 层用来推事件）；不注册则纯落盘。"""
        self._listener = fn

    def abort(self) -> None:
        self._abort.set()

    def _emit(self, task: TaskState) -> None:
        self.store.save_task(task)
        if self._listener:
            try:
                self._listener(task.to_dict())
            except Exception:  # noqa: BLE001 - 进度回调失败不能影响主流程
                pass

    def _check_abort(self, task: TaskState) -> None:
        if self._abort.is_set():
            task.status = TaskStatus.ABORTED
            task.finished_at = time.time()
            self._emit(task)
            raise TaskAborted()

    # ==================================================================
    async def run(self, repo_path: str, *, source: str = "local",
                  mode: str = "full",
                  previous_zones: dict[str, str] | None = None,
                  previous_task_id: str | None = None,
                  only_zone: str | None = None) -> TaskState:
        self.previous_zones = previous_zones
        self.previous_task_id = previous_task_id
        self.only_zone = only_zone

        task = TaskState(id=self.task_id, repo_path=repo_path,
                         repo_source=source, mode=mode)
        task.status = TaskStatus.RUNNING
        task.started_at = time.time()
        self._emit(task)

        try:
            root = self.indexer.prepare(repo_path, source)

            # ---- 1. 仓库接入与扫描 ----
            info, file_graph, call_graph, analyses = await self._stage_ingest(task, root)

            # ---- 2. 共享骨架 ----
            await self._stage_skeleton(task, root, info, file_graph)

            # ---- 3. 智能分区 ----
            partition, incremental = await self._stage_partition(task, info, file_graph, mode)

            # ---- 4. 并行模块探索 ----
            descriptions, failed = await self._stage_explore(task, root, partition, incremental, analyses)

            # ---- 5. 调用边对账 ----
            # merged 保留符号级边的完整信息供统稿使用；display_graph 是给界面/导出
            # 看的文件级调用图（文件为节点、同一对文件只保留一条边）。
            merged, display_graph, contradictions = await self._stage_reconcile(
                task, descriptions, call_graph, partition)

            # ---- 6. 矛盾交叉校验 ----
            await self._stage_arbitrate(task, root, contradictions, partition, descriptions)

            # ---- 7. 统稿与输出 ----
            # P-01：覆盖率分母来自静态索引的导出符号，不再是「描述过的数量」
            symbol_index = self._symbol_index or build_symbol_index(analyses)
            http_gaps = (HttpLinker.gap_items(self._http_result)
                         if self._http_result is not None else [])
            coverage = compute_coverage(
                info=info, partition=partition, descriptions=descriptions,
                symbol_index=symbol_index,
                failed_zone_ids=[z.id for z in partition.zones if z.id in failed],
                external_refs=sum(1 for n in file_graph.nodes if n.startswith("<external>")),
                http_gaps=http_gaps,
                routes=(self._http_result.routes if self._http_result is not None else None),
            )
            document = await self._stage_compose(task, info, partition, descriptions,
                                                merged, contradictions, coverage)

            # ---- 收尾 ----
            await self._finalize(task, info, partition, display_graph, contradictions,
                                 coverage, document)

        except TaskAborted:
            task.status = TaskStatus.ABORTED
            task.error = "任务已中止，中间结果已落盘，支持断点续跑"
        except LLMUnavailableError as exc:
            task.status = TaskStatus.FAILED
            task.error = f"模型服务不可用：{exc}"
        except RepoAccessError as exc:
            task.status = TaskStatus.FAILED
            task.error = str(exc)
        except Exception as exc:  # noqa: BLE001 - 兜底，保证状态一定落盘
            task.status = TaskStatus.FAILED
            task.error = f"{type(exc).__name__}: {exc}"
        finally:
            task.finished_at = task.finished_at or time.time()
            self.indexer.cleanup()
            self._emit(task)

        return task

    # ==================================================================
    # 阶段 1：接入与扫描
    # ==================================================================
    async def _stage_ingest(self, task: TaskState, root: Path):
        task.mark("ingest", StageState.RUNNING, "校验路径并统计规模")
        self._emit(task)
        await asyncio.sleep(0)

        info = self.indexer.scan(root)
        file_graph, call_graph, analyses = self.indexer.build_graphs(root, info)
        self._analyses = analyses
        # P-01：导出符号索引在这里就建好，覆盖率与对账都要用
        self._symbol_index = build_symbol_index(analyses)
        task.repo_summary = info.to_dict()
        self.store.save_json(task.id, "repo", info.to_dict())

        # P-04：接口契约抽取（前后端之间是 HTTP，静态调用图看不到）
        try:
            self._http_result = self.http_linker.run(root, info)
            self.store.save_json(task.id, "http_links", self._http_result.to_dict())
            http_detail = (f"，接口 {self._http_result.summary['routes']} 个 / "
                           f"配对 {self._http_result.summary['linked']} 条")
        except Exception as exc:  # noqa: BLE001 - 接口抽取失败不应中断主流程
            self._http_result = None
            http_detail = f"，接口抽取失败（{type(exc).__name__}）"

        task.mark("ingest", StageState.DONE,
                  f"{info.total_files} 文件 / {info.total_lines} 行 / "
                  f"{len(info.languages)} 种语言{http_detail}")
        self._emit(task)
        self._check_abort(task)
        return info, file_graph, call_graph, analyses

    # ==================================================================
    # 阶段 2：共享骨架
    # ==================================================================
    async def _stage_skeleton(self, task: TaskState, root: Path, info, file_graph):
        task.mark("skeleton", StageState.RUNNING, "抽取顶层目录、构建配置与入口点")
        self._emit(task)
        await asyncio.sleep(0)

        # 桥接符号要等分区之后才算得准，这里先建一个空壳，分区后再补
        skeleton = self.skeleton_builder.build(root, info, file_graph, [])
        self.store.save_json(task.id, "skeleton-pre", skeleton.to_dict())
        task.mark("skeleton", StageState.DONE,
                  f"{len(skeleton.top_dirs)} 个顶层目录 / "
                  f"{len(skeleton.entry_points)} 个入口点")
        self._emit(task)
        self._check_abort(task)

    # ==================================================================
    # 阶段 3：分区
    # ==================================================================
    async def _stage_partition(self, task: TaskState, info, file_graph, mode):
        task.mark("partition", StageState.RUNNING, "按包边界切分并校验预算")
        self._emit(task)
        await asyncio.sleep(0)

        # 先估一个骨架 token（用 pre 骨架的规模），作为预算的一部分
        pre = self.store.load_json(task.id, "skeleton-pre") or {}
        skeleton_tokens = int(pre.get("tokens") or 0)

        partition = self.partitioner.partition(info, file_graph,
                                               skeleton_tokens=skeleton_tokens)

        # P-04：把接口契约边挂到对应模块区，缝合「前端区 ↔ 后端区」
        if self._http_result is not None:
            try:
                HttpLinker.attach_to_zones(self._http_result, partition.zones)
            except Exception:  # noqa: BLE001 - 缝合失败不影响分区结果
                pass

        self.store.save_json(task.id, "zones", partition.to_dict())
        task.zone_ids = [z.id for z in partition.zones]

        # 增量判定：必须要有上一次的基线才算「增量」，
        # 否则 fingerprint 无从比对，只能退化为全量（这是之前一直全量的原因）。
        if mode == "retry" and self.only_zone:
            incremental = {
                "mode": "retry",
                "dirtyZoneIds": [self.only_zone],
                "cachedZoneIds": [z.id for z in partition.zones if z.id != self.only_zone],
                "removedZoneIds": [],
                "reason": "仅重跑指定模块区",
                "savedRatio": round(
                    (len(partition.zones) - 1) / max(len(partition.zones), 1), 3),
            }
        elif mode == "incremental":
            incremental = plan_incremental(self.previous_zones, partition)
        else:
            incremental = plan_incremental(None, partition)

        task.counts["incremental"] = {
            "mode": incremental["mode"],
            "dirty": len(incremental["dirtyZoneIds"]),
            "cached": len(incremental["cachedZoneIds"]),
            "reason": incremental["reason"][:120],
        }

        detail = (f"{len(partition.zones)} 个模块区 / 最大 {partition.stats.get('maxTokens', 0)} tok"
                  f" / 切断 {partition.stats.get('cutEdges', 0)} 条边")
        if partition.stats.get("oversizedZones"):
            detail += f" / {partition.stats['oversizedZones']} 区超限已标记"
        if mode == "incremental":
            detail += f" / 变更 {len(incremental['dirtyZoneIds'])} 区、复用 {len(incremental['cachedZoneIds'])} 区"
        task.mark("partition", StageState.DONE, detail)
        self._emit(task)
        self._check_abort(task)
        return partition, incremental

    # ==================================================================
    # 阶段 4：并行探索（对等并行，各区不通信）
    # ==================================================================
    async def _stage_explore(self, task: TaskState, root: Path, partition,
                             incremental: dict, analyses: dict):
        task.mark("explore", StageState.RUNNING, "并发探索各模块区")
        self._emit(task)

        agent = ExplorerAgent(
            self.explore_client, self.cost,
            price=price_for_model(self.s.llm.explore_model, self.s.llm.price_explore),
            max_attempts=self.s.runtime.contract_max_attempts,
        )
        sem = asyncio.Semaphore(max(1, self.s.runtime.explore_concurrency))
        descriptions: list[ModuleDescription] = []
        failed_ids: list[str] = []
        dirty = set(incremental.get("dirtyZoneIds") or [z.id for z in partition.zones])

        async def run_zone(zone) -> None:
            async with sem:
                if self._abort.is_set():
                    return
                # 非受影响区：直接复用已有描述。
                # 优先读上一次任务的描述（增量 / 重试跨任务复用），再退回本任务目录。
                if zone.id not in dirty:
                    cached = None
                    if self.previous_task_id and self.previous_task_id != task.id:
                        cached = self.store.load_description(self.previous_task_id, zone.id)
                    if cached is None:
                        cached = self.store.load_description(task.id, zone.id)
                    if cached:
                        descriptions.append(ModuleDescription.from_dict(
                            cached, zone_id=zone.id, zone_name=zone.name))
                        zone.status = "cached"
                        zone.pct = 100
                        task.mark("explore", StageState.RUNNING,
                                  f"{zone.name} 复用上一次结果")
                        self._emit(task)
                        return
                    # 没有可复用结果，只能当作受影响区处理

                # P1：超预算的单文件先按 tree-sitter 符号边界切块，再逐块探索。
                # 这样 30k token 的单文件不会再整个丢给一次模型调用。
                chunk_plan: list[dict] = []
                chunk_rel = ""
                outline_lines: list[str] = []
                if len(zone.files) == 1 and zone.status == "oversized":
                    chunk_rel = zone.files[0]
                    outline_lines, outline_tokens = self._file_symbol_outline(chunk_rel)
                    budget = self.s.partition.max_zone_tokens - partition.skeleton.tokens
                    if budget > 0:
                        chunk_plan = split_file_for_exploration(
                            root / chunk_rel, chunk_rel,
                            budget_tokens=budget, cfg=self.s.partition,
                            overhead_tokens=outline_tokens)
                if chunk_plan:
                    text = (root / chunk_rel).read_text(encoding="utf-8", errors="replace")
                    line_counts = {chunk_rel: text.count("\n") + 1}
                    excerpts = []
                else:
                    excerpts, line_counts = self._gather_excerpts(root, zone)
                if not excerpts and not chunk_plan:
                    zone.status, zone.note = "skipped", "无可读源码"
                    failed_ids.append(zone.id)
                    return

                # 缓存键：区指纹 + 内容哈希 + 契约版本 + 模型
                if chunk_plan:
                    key_data = {f"{chunk_rel}#{i}": c["content"]
                                for i, c in enumerate(chunk_plan)}
                    if outline_lines:
                        key_data["__outline__"] = "\n".join(outline_lines)
                    content_hash = ResultCache.content_hash(key_data)
                else:
                    content_hash = ResultCache.content_hash(
                        {d["path"]: d["content"] for d in excerpts})
                ckey = self.cache.key(zone.fingerprint, content_hash)
                hit = self.cache.get(ckey)
                if hit:
                    desc = ModuleDescription.from_dict(hit, zone_id=zone.id,
                                                       zone_name=zone.name)
                    descriptions.append(desc)
                    self.store.save_description(task.id, zone.id, hit)
                    if chunk_plan:
                        self._mark_chunked_zone(zone, partition, len(chunk_plan))
                    return

                # P-07：取区内文件的逐行内容，供证据行内容核实
                file_lines = {
                    rel: (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
                    for rel in zone.files
                    if (root / rel).exists()
                }

                try:
                    if chunk_plan:
                        chunk_excerpts = [
                            {"path": chunk_rel,
                             "language": chunk_rel.rsplit(".", 1)[-1],
                             "lines": line_counts[chunk_rel],
                             "content": c["content"],
                             "ranges": c["ranges"]}
                            for c in chunk_plan
                        ]
                        result = await self._explore_file_chunks(
                            agent, zone, chunk_excerpts, partition,
                            file_lines, line_counts, outline_lines)
                    else:
                        result = await asyncio.wait_for(
                            agent.run(ExplorerInput(zone=zone, skeleton=partition.skeleton,
                                                    excerpts=excerpts,
                                                    file_line_counts=line_counts,
                                                    file_lines=file_lines,
                                                    verify_content=self.s.runtime.verify_evidence_content,
                                                    evidence_window=self.s.runtime.evidence_window)),
                            timeout=self.s.runtime.explore_timeout_seconds,
                        )
                except asyncio.TimeoutError:
                    zone.status, zone.note = "partial", "探索超时"
                    failed_ids.append(zone.id)
                    task.counts["failedZones"] = len(failed_ids)
                    self._emit(task)
                    return

                if result.ok and result.payload:
                    descriptions.append(ModuleDescription.from_dict(
                        result.payload, zone_id=zone.id, zone_name=zone.name))
                    self.store.save_description(task.id, zone.id, result.payload)
                    self.cache.put(ckey, result.payload)
                    if chunk_plan:
                        self._mark_chunked_zone(zone, partition, len(chunk_plan))
                else:
                    zone.status = "partial"
                    zone.note = result.error or "契约校验失败"
                    failed_ids.append(zone.id)
                    # 把模型最后一次的原始输出落盘，便于复盘「为什么校验不过」
                    if result.payload:
                        try:
                            self.store.save_json(
                                task.id, f"descriptions/{zone.id}.failed",
                                {"zone": zone.name, "error": result.error,
                                 "raw": result.payload})
                        except Exception:  # noqa: BLE001
                            pass

                task.counts["failedZones"] = len(failed_ids)
                done = len(descriptions)
                task.mark("explore", StageState.RUNNING,
                          f"{done}/{len(partition.zones)} 区完成")
                self._emit(task)

        await asyncio.gather(*(run_zone(z) for z in partition.zones))
        self._check_abort(task)

        # 覆盖率补漏（二次探索）：首次探索成功后，对仍未描述的导出符号做定向补写。
        fill_stats = await self._fill_coverage_gaps(
            task, root, partition, descriptions, failed_ids)

        # 探索会改变各区的 status（partial / skipped），必须重新落盘，
        # 否则 API 读到的 zones.json 里失败区仍显示 ready，前端看不到缺口。
        self.store.save_json(task.id, "zones", partition.to_dict())

        state = StageState.WARN if failed_ids else StageState.DONE
        detail = (f"{len(descriptions)} 区完成"
                  + (f"，{len(failed_ids)} 区失败" if failed_ids else ""))
        if fill_stats.get("calls"):
            detail += (f"；覆盖补漏 +{fill_stats.get('added', 0)} 符号"
                       f"（{fill_stats['calls']} 次调用，剩余 {fill_stats.get('remaining', 0)}）")
        if incremental["mode"] != "full":
            detail += f"（重跑 {len(dirty)} 区，复用 {len(partition.zones) - len(dirty)} 区）"
        task.mark("explore", state, detail)
        self._emit(task)
        return descriptions, set(failed_ids)

    async def _fill_coverage_gaps(self, task: TaskState, root: Path,
                                  partition, descriptions: list[ModuleDescription],
                                  failed_ids: list[str]) -> dict:
        """覆盖率补漏：只对漏写的导出符号做定向二次探索。

        - 与覆盖率使用同一匹配规则（含 HTTP 路由 → 处理函数映射）；
        - 按缺失符号清单分批调用模型，不重跑整区，也不产出新的 callEdges；
        - 模型不可用/响应异常时保留原描述，不把成功的模块区判失败。
        """
        stats = {"rounds": 0, "calls": 0, "added": 0, "remaining": 0}
        if self._abort.is_set() or not descriptions:
            return stats
        rt = self.s.runtime
        max_rounds = max(0, int(getattr(rt, "coverage_gap_fill_rounds", 2)))
        if not getattr(rt, "coverage_gap_fill", True) or max_rounds <= 0:
            return stats
        symbol_index = self._symbol_index or {}
        if not symbol_index:
            return stats
        batch = max(1, int(getattr(rt, "coverage_gap_fill_batch", 30)))
        routes = self._http_result.routes if self._http_result is not None else None
        route_targets = build_route_targets(routes or [], symbol_index)
        zone_by_id = {z.id: z for z in partition.zones}
        desc_by_id = {d.zone_id: d for d in descriptions
                      if d.contract_ok and d.zone_id not in failed_ids}
        if not desc_by_id:
            return stats

        for rnd in range(1, max_rounds + 1):
            missing_by_zone = missing_symbols_by_zone(
                partition=partition, descriptions=descriptions,
                symbol_index=symbol_index, failed_zone_ids=failed_ids,
                routes=routes)
            missing_by_zone = {zid: syms for zid, syms in missing_by_zone.items()
                               if zid in desc_by_id and syms}
            if not missing_by_zone:
                break
            stats["rounds"] = rnd
            added_before = stats["added"]
            task.mark("explore", StageState.RUNNING,
                      f"覆盖率补漏：{sum(len(v) for v in missing_by_zone.values())} 个符号待补"
                      f"（第 {rnd} 轮）")
            self._emit(task)

            agent = GapFillAgent(
                self.explore_client, self.cost,
                price=price_for_model(self.s.llm.explore_model,
                                      self.s.llm.price_explore),
                max_attempts=self.s.runtime.contract_max_attempts,
            )
            sem = asyncio.Semaphore(max(1, self.s.runtime.explore_concurrency))

            async def fill_zone(zid: str, missing: list) -> None:
                zone = zone_by_id.get(zid)
                desc = desc_by_id.get(zid)
                if zone is None or desc is None or not missing:
                    return
                files = sorted({e.file for e in missing})
                excerpts, _ = self._gather_excerpts(root, zone, only_files=files)
                if not excerpts:
                    return
                chunks = [missing[i:i + batch] for i in range(0, len(missing), batch)]
                for chunk in chunks:
                    async with sem:
                        if self._abort.is_set():
                            return
                        try:
                            res = await asyncio.wait_for(
                                agent.run(GapFillInput(
                                    zone=zone, existing=desc,
                                    missing=chunk, excerpts=excerpts)),
                                timeout=self.s.runtime.explore_timeout_seconds,
                            )
                        except asyncio.TimeoutError:
                            continue
                        except LLMUnavailableError:
                            return
                        except Exception:  # noqa: BLE001 - 单个补漏失败不影响主流程
                            continue
                    stats["calls"] += 1
                    task.counts["coverageFill"] = dict(stats)
                    if not res.ok or not res.payload:
                        continue
                    try:
                        added = merge_gap_payload(
                            desc, res.payload, chunk, route_targets)
                    except Exception:  # noqa: BLE001 - 补漏合并失败保持原描述
                        added = 0
                    if added:
                        stats["added"] += added
                        task.counts["coverageFill"] = dict(stats)
                        self.store.save_description(task.id, zid, desc.to_dict())

            await asyncio.gather(*(fill_zone(zid, syms)
                                   for zid, syms in missing_by_zone.items()))
            self._check_abort(task)

            # 若本轮模型没有补进任何新符号就提前结束，避免空转
            if stats["added"] == added_before:
                break

        remaining = missing_symbols_by_zone(
            partition=partition, descriptions=descriptions,
            symbol_index=symbol_index, failed_zone_ids=failed_ids,
            routes=routes)
        stats["remaining"] = sum(len(v) for v in remaining.values())
        task.counts["coverageFill"] = dict(stats)
        return stats

    def _gather_excerpts(self, root: Path, zone,
                         only_files: list[str] | None = None) -> tuple[list[dict], dict[str, int]]:
        """按 token 预算收集区内代码。超预算时截断并记录，不静默丢弃。"""
        out: list[dict] = []
        line_counts: dict[str, int] = {}
        budget = MAX_EXCERPT_CHARS
        for rel in (only_files if only_files is not None else zone.files):
            path = root / rel
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            line_counts[rel] = text.count("\n") + 1
            if budget <= 0:
                continue
            chunk = text[:budget]
            budget -= len(chunk)
            # 把真实行号写进代码块：模型只能看到这里的内容，
            # 没有行号就只能猜，证据行校验必然失败（实测在真实项目上 3 区全挂）。
            numbered = "\n".join(
                f"{i:>4}|{line}"
                for i, line in enumerate(chunk.splitlines(), 1)
            )
            out.append({
                "path": rel,
                "language": rel.rsplit(".", 1)[-1],
                "lines": line_counts[rel],
                "content": numbered + ("\n# …（已截断）" if len(chunk) < len(text) else ""),
            })
        return out, line_counts

    def _file_symbol_outline(self, rel: str) -> tuple[list[str], int]:
        """为跨分块推理准备本文件符号大纲（类/方法/函数名 + 行号）。

        同一文件被切成多个 chunk 后，模型看不到其他 chunk 的代码；
        给出导出符号清单可以提示它“同文件还有哪些可被引用/调用”。
        大纲只是上下文，不参与证据行核实。
        """
        entries = sorted(
            (e for e in self._symbol_index.values() if e.file == rel),
            key=lambda e: (e.line, e.qualified),
        )
        lines: list[str] = []
        for e in entries:
            parts = (e.qualified or "").split(".")
            label = e.name
            if e.kind == "method" and len(parts) >= 2:
                label = ".".join(parts[-2:])
            lines.append(f"L{e.line} {e.kind} {label}")
        text = "\n".join(lines)
        tokens = estimate_tokens(len(text), language_of(rel), self.s.partition)
        return lines, tokens

    @staticmethod
    def _mark_chunked_zone(zone, partition, count: int) -> None:
        """符号切块全部成功后，把原 oversized 区恢复为 ready。"""
        zone.status = "ready"
        zone.note = f"文件超预算，已按符号切块 {count} 段探索"
        partition.unassigned = [
            u for u in partition.unassigned if u.get("zone") != zone.name
        ]
        try:
            partition.stats["oversizedZones"] = sum(
                1 for z in partition.zones if z.status == "oversized")
        except Exception:  # noqa: BLE001
            pass

    async def _explore_file_chunks(self, agent, zone, chunk_excerpts,
                                   partition, file_lines, line_counts,
                                   outline_lines: list[str] | None = None) -> AgentResult:
        """逐块探索一个大文件，并在全部分块通过后合并成一个模块描述。"""
        started = time.time()
        payloads: list[dict] = []
        total_tokens = 0
        attempts = 0
        bridge = {b.symbol for b in partition.skeleton.bridge_symbols}

        for i, excerpt in enumerate(chunk_excerpts, 1):
            if outline_lines:
                excerpt = dict(excerpt)
                excerpt["outline"] = outline_lines
            try:
                res = await asyncio.wait_for(
                    agent.run(ExplorerInput(
                        zone=zone, skeleton=partition.skeleton,
                        excerpts=[excerpt], file_line_counts=line_counts,
                        file_lines=file_lines,
                        verify_content=self.s.runtime.verify_evidence_content,
                        evidence_window=self.s.runtime.evidence_window,
                    )),
                    timeout=self.s.runtime.explore_timeout_seconds,
                )
            except asyncio.TimeoutError:
                return AgentResult(
                    ok=False, error=f"第 {i}/{len(chunk_excerpts)} 段探索超时",
                    attempts=attempts, tokens=total_tokens,
                    elapsed=time.time() - started)
            attempts += res.attempts
            total_tokens += res.tokens
            if not res.ok or not res.payload:
                return AgentResult(
                    ok=False,
                    error=f"第 {i}/{len(chunk_excerpts)} 段：{res.error or '契约校验失败'}",
                    attempts=attempts, tokens=total_tokens,
                    elapsed=time.time() - started)
            payloads.append(res.payload)

        merged = merge_chunk_payloads(
            payloads, zone_id=zone.id, zone_name=zone.name)
        try:
            desc = build_description(
                merged, zone_id=zone.id, zone_name=zone.name,
                file_line_counts=line_counts, file_lines=file_lines,
                bridge_symbols=bridge,
                verify_content=self.s.runtime.verify_evidence_content,
                evidence_window=self.s.runtime.evidence_window,
            )
        except ContractViolation as exc:
            return AgentResult(
                ok=False, error=f"分块合并后契约校验失败：{exc}",
                attempts=attempts, tokens=total_tokens,
                elapsed=time.time() - started)

        desc.model = agent.client.model
        desc.tokens_used = total_tokens
        desc.attempts = max(1, attempts)
        return AgentResult(
            ok=True, payload=desc.to_dict(), attempts=max(1, attempts),
            tokens=total_tokens, elapsed=time.time() - started)

    # ==================================================================
    # 阶段 5：对账
    # ==================================================================
    def _file_call_graph(self, graph: DependencyGraph) -> DependencyGraph:
        """把符号级调用图折叠成文件级调用图。

        - 节点：源文件路径（只保留在调用中出现过的文件）；
        - 边：同一对文件无论有多少个符号调用，只保留一条边；
        - callee/caller 无法映射到本仓库文件的外部引用直接去掉；
        - 解析不到文件且全仓库有多个同名候选的边也去掉，避免误连。
        """
        exact: dict[str, str] = {}
        leaves: dict[str, set[str]] = {}
        for path, fa in self._analyses.items():
            for sym in getattr(fa, "symbols", []):
                q = sym.qualified or sym.name
                exact[q] = path
                leaves.setdefault(sym.name, set()).add(path)

        def resolve(node: str) -> str | None:
            if node in exact:
                return exact[node]
            if node in self._analyses:
                return node
            leaf = node.rsplit(".", 1)[-1]
            files = leaves.get(leaf)
            if files and len(files) == 1:
                return next(iter(files))
            return None

        out = DependencyGraph()
        # (srcFile, dstFile) -> 该文件对之间的去重调用行号/调用次数
        pair_data: dict[tuple[str, str], dict] = {}
        for src in graph.nodes:
            fsrc = resolve(src)
            if not fsrc:
                continue
            for e in graph.out_edges(src):
                fdst = resolve(e.dst)
                if not fdst or fsrc == fdst:
                    continue
                key = (fsrc, fdst)
                cell = pair_data.setdefault(key, {"lines": set(), "no_line": 0})
                lines = [int(x) for x in (e.lines or []) if x]
                if lines:
                    # 同一行被模型/静态重复声明时只算一次调用
                    cell["lines"].update(lines)
                else:
                    cell["no_line"] += 1

        for (fsrc, fdst), cell in sorted(pair_data.items()):
            # 边的 weight = 两个文件之间去重后的调用次数（不同调用行）
            count = len(cell["lines"]) + cell["no_line"]
            first_line = min(cell["lines"]) if cell["lines"] else 0
            out.add_edge(fsrc, fdst, line=first_line, weight=float(max(1, count)))
        return out

    def _symbol_file_index(self, display_graph: DependencyGraph) -> dict[str, str]:
        """文件级调用图附带的符号→文件映射，供文档里的符号点击后定位到文件节点。"""
        files = set(display_graph.nodes)
        mapping: dict[str, str] = {}
        for e in self._symbol_index.values():
            if e.file in files and e.name not in mapping:
                mapping[e.name] = e.file
        return mapping

    async def _stage_reconcile(self, task: TaskState, descriptions, call_graph,
                               partition=None):
        task.mark("reconcile", StageState.RUNNING, "去重合并调用边并检出矛盾")
        self._emit(task)
        await asyncio.sleep(0)

        merged, contradictions, stats = self.reconciler.reconcile(
            descriptions, call_graph,
            known_symbols={e.name for e in self._symbol_index.values()})
        display_graph = self._file_call_graph(merged)
        graph_payload = display_graph.to_json()
        graph_payload["symbolIndex"] = self._symbol_file_index(display_graph)
        # 界面调用图需要知道每个文件属于哪个模块区；
        # zones 里的 files 给出 file → zone 映射，历史任务没有时前端回退用任务区表。
        if partition is not None:
            graph_payload["zones"] = [z.to_dict() for z in partition.zones]
        self.store.save_json(task.id, "callgraph", graph_payload)
        self.store.save_json(task.id, "contradictions",
                             [c.to_dict() for c in contradictions])
        task.counts["contradictions"] = len(contradictions)
        task.counts["edges"] = display_graph.edge_count

        task.mark("reconcile", StageState.DONE,
                  f"{display_graph.edge_count} 条文件调用边 / {len(contradictions)} 条矛盾")
        self._emit(task)
        self._check_abort(task)
        return merged, display_graph, contradictions

    # ==================================================================
    # 阶段 6：交叉校验（只对互斥矛盾触发）
    # ==================================================================
    async def _stage_arbitrate(self, task: TaskState, root: Path,
                               contradictions, partition,
                               descriptions=None):
        # 没有模块区描述就没有可裁决的对象（矛盾全是对账在空描述下的噪声），
        # 此时调模型纯属浪费成本。
        if not descriptions:
            task.mark("arbitrate", StageState.SKIPPED, "无模块区描述，无可裁决")
            self._emit(task)
            return

        # 只有「双方主张互相冲突」的才值得回读代码裁决。
        # 孤立节点是「没人描述」，回读代码也判不出归属，应当留给人看，
        # 否则每条都要花一次模型调用，纯属浪费。
        arbitrable_kinds = {"mutex_call", "conflict_duty"}
        pending = [c for c in contradictions
                   if c.state.value == "pending" and c.kind.value in arbitrable_kinds]
        human_only = [c for c in contradictions
                      if c.state.value == "pending" and c.kind.value not in arbitrable_kinds]
        if human_only:
            print(f"[ArchDoc] {len(human_only)} 条矛盾不属于互斥类型，直接留给人工复核")
        if not pending:
            task.mark("arbitrate", StageState.SKIPPED,
                      f"无可自动裁决的矛盾（{len(human_only)} 条待人工复核）")
            self._emit(task)
            return

        task.mark("arbitrate", StageState.RUNNING, f"{len(pending)} 条矛盾待裁决")
        self._emit(task)

        agent = ArbitratorAgent(self.reason_client, self.cost,
                                price=price_for_model(self.s.llm.reason_model, self.s.llm.price_reason),
                                max_attempts=2)
        sem = asyncio.Semaphore(max(1, self.s.runtime.explore_concurrency // 2))

        async def arbitrate(c) -> None:
            async with sem:
                if self._abort.is_set():
                    return
                snippet, location = self._read_snippet(root, c)
                if not snippet:
                    c.state = c.state.__class__("pending")
                    c.verdict = "待人工复核"
                    c.reason = "未能定位证据代码，无法自动裁决"
                    c.resolved_by = "system"
                    return
                await agent.run(ArbitratorInput(contradiction=c,
                                                code_snippet=snippet,
                                                snippet_location=location))

        await asyncio.gather(*(arbitrate(c) for c in pending))
        self.store.save_json(task.id, "contradictions",
                             [c.to_dict() for c in contradictions])

        resolved = sum(1 for c in contradictions if c.state.value == "resolved")
        task.mark("arbitrate", StageState.DONE,
                  f"{resolved} 条已裁决 / {len(contradictions) - resolved} 条待复核")
        self._emit(task)
        self._check_abort(task)

    @staticmethod
    def _read_snippet(root: Path, c, *, context: int = 25) -> tuple[str, str]:
        """回读矛盾相关代码片段（F-4-04）。"""
        if not c.evidence_file:
            return "", ""
        path = root / c.evidence_file
        if not path.exists():
            return "", ""
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return "", ""
        line = max(1, c.evidence_line or 1)
        start = max(1, line - context)
        end = min(len(lines), line + context)
        snippet = "\n".join(f"{i:>5}| {lines[i - 1]}" for i in range(start, end + 1))
        return snippet, f"{c.evidence_file}:{start}-{end}"

    # ==================================================================
    # 阶段 7：统稿
    # ==================================================================
    async def _stage_compose(self, task, info, partition, descriptions,
                             merged, contradictions, coverage) -> dict:
        task.mark("compose", StageState.RUNNING, "生成总览与逐模块说明")
        self._emit(task)

        edges = []
        for src in sorted(merged.nodes):
            for e in merged.out_edges(src):
                edges.append({"caller": e.src, "callee": e.dst,
                              "evidence": [f"L{n}" for n in e.lines[:3]]})

        counting = {"resolved": 0, "pending": 0, "retry": 0}
        for c in contradictions:
            counting[c.state.value] = counting.get(c.state.value, 0) + 1

        agent = ComposerAgent(self.reason_client, self.cost,
                              price=price_for_model(self.s.llm.reason_model, self.s.llm.price_reason),
                              max_attempts=2)
        result = await agent.run(ComposerInput(
            repo_summary=info.to_dict(),
            descriptions=descriptions,
            call_edges=edges,
            contradiction_summary=counting,
            coverage=coverage,
        ))

        document = {
            "title": f"{Path(info.root).name} 架构说明",
            "sections": (result.payload or {}).get("sections", []),
            "meta": {
                "repo": info.root,
                "lines": info.total_lines,
                "zones": len(partition.zones),
                "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                "model": self.s.llm.reason_model,
            },
        }
        self.store.save_json(task.id, "document", document)
        task.mark("compose", StageState.DONE,
                  f"{len(document['sections'])} 个章节")
        self._emit(task)
        return document

    def _write_history_snapshot(self, task, out: Path) -> None:
        """在 output 里放一份可独立载入的历史快照（done / partial 任务才写）。"""
        if task.status not in (TaskStatus.DONE, TaskStatus.PARTIAL):
            return
        payload = {
            "version": 1,
            "task": task.to_dict(),
            "repo": self.store.load_json(task.id, "repo") or {},
            "zones": self.store.load_json(task.id, "zones") or {},
            "descriptions": self.store.all_descriptions(task.id),
            "document": self.store.load_json(task.id, "document") or {},
            "contradictions": self.store.load_json(task.id, "contradictions") or [],
            "coverage": self.store.load_json(task.id, "coverage") or {},
            "cost": self.store.load_json(task.id, "cost") or {},
            "callgraph": self.store.load_json(task.id, "callgraph") or {},
        }
        try:
            out.mkdir(parents=True, exist_ok=True)
            (out / "history.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            # 历史快照是附加能力，写失败不能影响刚刚完成的交付物
            pass

    # ==================================================================
    async def _finalize(self, task, info, partition, merged, contradictions,
                        coverage, document) -> None:
        # ---- P-06：部分失败的量化判定 ----
        # 规则：失败区占比 ≤ max_failed_zone_ratio → 部分失败（结果照常交付）
        #       超过该比例            → 整体失败（结果不足以支撑结论）
        # 这条阈值写进 SRS 3.3 状态模型，避免「9 个区坏 8 个也叫部分失败」。
        failed = [z for z in partition.zones if z.status in ("partial", "skipped")]
        total_zones = max(1, len(partition.zones))
        failed_ratio = len(failed) / total_zones
        threshold = self.s.runtime.max_failed_zone_ratio

        if not failed:
            task.status = TaskStatus.DONE
        elif failed_ratio <= threshold:
            task.status = TaskStatus.PARTIAL
        else:
            task.status = TaskStatus.FAILED
            first_note = next((z.note for z in failed if z.note), "")
            task.error = (f"{len(failed)}/{total_zones} 个模块区失败"
                          f"（{failed_ratio:.0%} > 阈值 {threshold:.0%}），"
                          f"产出不足以支撑结论，整体判定为失败"
                          + (f"；失败原因：{first_note}" if first_note else ""))

        for z in partition.zones:
            if z.status in ("partial", "skipped"):
                task.counts["partialZones"] = task.counts.get("partialZones", 0) + 1
        task.counts["failedRatio"] = round(failed_ratio, 3)

        cost_report = build_cost_report(cost=self.cost, partition=partition,
                                        llm=self.s.llm)
        self.store.save_json(task.id, "coverage", coverage)
        self.store.save_json(task.id, "cost", cost_report)

        # 交付物（F-5-02、F-5-03、F-5-04）
        out = self.s.runtime.output_path
        self.exporter.document_markdown(document, document.get("meta", {}),
                                        out / "architecture.md")
        self.exporter.document_docx(document, document.get("meta", {}),
                                    out / "architecture.docx")
        self.exporter.callgraph_json(
            merged, partition, out / "callgraph.json",
            http_links=(self._http_result.to_dict()
                        if self._http_result is not None else None),
            symbol_index=self._symbol_file_index(merged))
        self.exporter.callgraph_dot(merged, partition, out / "callgraph.dot")
        self.exporter.contradictions_markdown(contradictions, out / "contradictions.md")
        self.exporter.contradictions_docx(contradictions, out / "contradictions.docx")

        task.counts["zones"] = len(partition.zones)
        task.counts["coveragePct"] = coverage.get("pct", 0)
        task.counts["costYuan"] = cost_report["totals"]["yuan"]
        if self._http_result is not None:
            task.counts["httpLinks"] = self._http_result.summary["linked"]
        self._write_history_snapshot(task, out)
        self._emit(task)
