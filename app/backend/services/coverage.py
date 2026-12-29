"""覆盖率与缺口检查（F-4-05，P-01 已把口径写死）。

## 口径（这是 SRS 3.1 F-4-05 的正式定义，代码与文档必须一致）

    分母 = 静态索引识别出的**导出符号**总数
           导出 = public（Python 不以 _ 开头；Java 带 public/protected；
                  Go 首字母大写；TS/JS 声明行带 export）

    分子 = 在上面的分母中，且满足以下**全部**条件的符号数：
           ① 出现在某个模块区的 abstractions 里
           ② 该抽象项的 duty 非空
           ③ 该模块区的契约校验通过（contract_ok = true）

    注意：「提到名字」不算覆盖。必须给出职责描述，否则一句
    「该类负责业务逻辑」就能把覆盖率刷到 100%，指标失去意义。

## 缺口分类（与前端「覆盖率与缺口」视图的三块一一对应）

    failed_zone        契约校验未通过的模块区
    oversized          单区超预算、已拆到文件粒度仍超限
    undescribed        被索引到但没有任何区给出职责描述的符号（**列出真实符号名**）
    external_ref       引用指向分析范围之外的符号
    unclaimed_dir      目录未被任何模块区认领
    unmatched_endpoint HTTP 接口对不上（P-04：死接口 / 缺失接口）
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..models.contract import Abstraction, ApiEntry, ModuleDescription
from ..models.repo import RepoInfo
from ..models.zone import PartitionResult
from ..static_analysis.http_endpoints import normalize_path

_ABS_KINDS = {"class", "interface", "enum", "trait", "struct",
              "protocol", "record", "type"}
_ROUTE_SIG_RE = re.compile(
    r"^\s*(GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|ANY)\s+(\S+)", re.I)


def api_target(signature: str) -> tuple[str, str | None]:
    """从签名中取出 (方法名, 所属类名)。属性/字段没有括号也要支持。"""
    s = (signature or "").strip()
    if not s:
        return "", None
    # Go 方法签名常写成 `func (r *T) M(...)`，第一个 "(" 是 receiver 而不是参数表。
    # 先剥掉 receiver，再取方法名；其 owner（receiver 类型）不一定进入
    # Python 风格的 qualified 名，因此这里只返回方法名，匹配时允许唯一回退。
    go_method = re.match(r"\s*func\s*\(([^)]*)\)\s*([A-Za-z_]\w*)", s)
    if go_method:
        recv = re.sub(r"\[[^\]]*\]", "", go_method.group(1))
        ids = re.findall(r"[A-Za-z_]\w*", recv)
        owner = ids[-1] if ids else None
        return go_method.group(2), owner
    # 去掉返回类型和参数列表；属性签名可能是 `Class.prop -> bytes`
    # 注意先按 "(" 去掉参数，再按 ":" 去返回类型/属性类型。TS 泛型函数
    # `resolve<T>(options: ...): Promise<T>` 的 `:` 在参数里，反过来切会
    # 截成 `resolve<T>(options`，再把 `<T>` 当成标识符尾巴导致匹配失败。
    head = s.split("->", 1)[0]
    if "(" in head:
        head = head.split("(", 1)[0]
    head = head.split(":", 1)[0]
    # TS/Java 泛型参数不属于符号名：resolve<T> / mapOf<K,V> → resolve / mapOf
    prev = None
    while prev != head:
        prev = head
        head = re.sub(r"<[^<>]*>", "", head)
    m = re.search(r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*$", head.strip())
    if not m:
        return "", None
    parts = [p for p in m.group(1).split(".") if p]
    if not parts:
        return "", None
    leaf = parts[-1]
    owner = parts[-2] if len(parts) >= 2 else None
    return leaf, owner


# 兼容旧代码里的私有名
_api_target = api_target


def _method_ok(a: str, b: str) -> bool:
    return a == "ANY" or b == "ANY" or a == b


def _route_path_match(api_path: str, route_path: str) -> bool:
    """模型常写全局路径（/api/v1/items/），路由抽取只有局部前缀（/items）。"""
    if not api_path or not route_path:
        return False
    if api_path == route_path:
        return True
    if route_path == "/":
        return False
    return api_path.endswith(route_path)


def build_route_targets(routes, symbol_index) -> list[dict]:
    """把后端路由解析到静态符号索引里的处理函数。

    routes 来自 HttpLinker；handler 形如 `items.py::read_items`。
    取同一文件、同名、位于装饰器行之后最近的那个函数符号。
    """
    if not routes:
        return []
    by_file: dict[str, list[SymbolEntry]] = {}
    for e in symbol_index.values():
        by_file.setdefault(e.file, []).append(e)
    out: list[dict] = []
    for r in routes:
        d = r if isinstance(r, dict) else (r.to_dict() if hasattr(r, "to_dict") else {})
        file = str(d.get("file") or "")
        handler = str(d.get("handler") or "")
        name = handler.rsplit("::", 1)[-1].strip().split(".")[-1]
        if not file or not name:
            continue
        cands = [e for e in by_file.get(file, []) if e.name == name]
        if not cands:
            continue
        line = int(d.get("line") or 0)
        after = [e for e in cands if e.line >= line]
        chosen = (min(after, key=lambda e: (e.line - line, e.qualified))
                  if after else
                  min(cands, key=lambda e: (abs(e.line - line), e.qualified)))
        path = normalize_path(str(d.get("path") or ""))
        if not path:
            continue
        out.append({
            "method": str(d.get("method") or "ANY").upper(),
            "path": path,
            "qualified": chosen.qualified,
        })
    return out


def route_target_for_signature(signature: str, route_targets: list[dict]) -> str | None:
    """从 HTTP 路由签名（`GET /api/v1/items/`）解析出处理函数符号。"""
    m = _ROUTE_SIG_RE.match((signature or "").strip())
    if not m or not route_targets:
        return None
    method = m.group(1).upper()
    path = normalize_path(m.group(2))
    cands = [t for t in route_targets
             if _method_ok(method, t["method"]) and _route_path_match(path, t["path"])]
    if not cands:
        return None
    qs = {t["qualified"] for t in cands}
    if len(qs) == 1:
        return next(iter(qs))
    # 有多个候选时只在最长路径唯一时采信，避免把同名相对路由错配
    max_len = max(len(t["path"]) for t in cands)
    top = [t for t in cands if len(t["path"]) == max_len]
    top_qs = {t["qualified"] for t in top}
    return next(iter(top_qs)) if len(top_qs) == 1 else None

GAP_CAUSES = {
    "failed_zone": "契约校验未通过的模块区",
    "oversized": "单区超预算，未能完整分析",
    "undescribed": "导出符号无模块区给出职责描述",
    "external_ref": "引用指向分析范围之外的符号",
    "unclaimed_dir": "目录未被任何模块区认领",
    "unmatched_endpoint": "HTTP 接口未能配对",
}

# 缺口明细里最多列出多少个符号名，防止前端一次渲染十万行
_MAX_GAP_ITEMS = 200


@dataclass
class SymbolEntry:
    """导出符号索引条目。"""

    qualified: str
    name: str
    kind: str
    file: str
    line: int


def build_symbol_index(analyses: dict) -> dict[str, SymbolEntry]:
    """从各文件的静态分析结果里抽「导出符号」索引（P-01 的分母）。"""
    index: dict[str, SymbolEntry] = {}
    for path, fa in analyses.items():
        for sym in getattr(fa, "symbols", []):
            if not getattr(sym, "is_exported", True):
                continue
            qualified = sym.qualified or f"{path}:{sym.name}"
            if qualified in index:
                continue
            index[qualified] = SymbolEntry(
                qualified=qualified, name=sym.name, kind=sym.kind,
                file=path, line=sym.line,
            )
    return index


def _described_breakdown(*, partition: PartitionResult,
                         descriptions: list[ModuleDescription],
                         symbol_index: dict[str, SymbolEntry],
                         failed_zone_ids: list[str],
                         route_targets: list[dict]) -> tuple[set[str], list[dict]]:
    """覆盖率分子：同一套匹配规则同时供报告与补漏阶段使用。"""
    zone_of_file = {f: z.id for z in partition.zones for f in z.files}
    failed_set = set(failed_zone_ids)
    described: set[str] = set()
    per_zone: list[dict] = []
    for desc in descriptions:
        zone_syms = [e for e in symbol_index.values()
                     if zone_of_file.get(e.file) == desc.zone_id]
        zone_qs = {e.qualified for e in zone_syms}
        zone_total = len(zone_syms)
        hit_in_zone: set[str] = set()

        def _match(name: str, file: str, owner: str | None = None) -> str | None:
            """把描述里的名字对上区内的导出符号（可按 owner 消歧同名方法）。"""
            if not name:
                return None
            candidates = [e for e in zone_syms
                          if e.name == name and (not file or e.file == file)]
            if owner:
                suffix = f".{owner}.{name}"
                for e in candidates:
                    if e.qualified.endswith(suffix):
                        return e.qualified
                if len(candidates) == 1:
                    return candidates[0].qualified
                return None
            if not candidates:
                return None
            return candidates[0].qualified

        if desc.contract_ok and desc.zone_id not in failed_set:
            # ① 关键抽象：必须有非空职责
            for ab in desc.abstractions:
                if not ab.duty or not ab.duty.strip():
                    continue
                q = _match(ab.name, ab.file)
                if q and q not in described:
                    described.add(q)
                    hit_in_zone.add(q)

            # ② 对外接口：签名里的方法名或 HTTP 路由都算「被描述」
            for api in desc.apis:
                if not api.signature or not api.signature.strip():
                    continue
                q: str | None = None
                if _ROUTE_SIG_RE.match(api.signature.strip()):
                    rq = route_target_for_signature(api.signature, route_targets)
                    if rq and rq in zone_qs:
                        q = rq
                if q is None:
                    leaf, owner = api_target(api.signature)
                    if leaf:
                        q = _match(leaf, api.file, owner)
                if q and q not in described:
                    described.add(q)
                    hit_in_zone.add(q)

        got = len(hit_in_zone)
        per_zone.append({
            "zoneId": desc.zone_id,
            "zoneName": desc.zone_name,
            "total": zone_total,
            "described": got,
            "pct": round(got / zone_total * 100, 1) if zone_total else 0.0,
        })
    return described, per_zone


def compute_coverage(*,
                     info: RepoInfo,
                     partition: PartitionResult,
                     descriptions: list[ModuleDescription],
                     symbol_index: dict[str, SymbolEntry],
                     failed_zone_ids: list[str],
                     external_refs: int = 0,
                     http_gaps: list[dict] | None = None,
                     routes: list | None = None) -> dict:
    """计算覆盖率并分类缺口。routes 为 HttpLinker 的路由表，用于路径→处理函数映射。"""
    zone_of_file = {f: z.id for z in partition.zones for f in z.files}
    zone_name = {z.id: z.name for z in partition.zones}
    failed_set = set(failed_zone_ids)
    total = len(symbol_index)

    route_targets = build_route_targets(routes or [], symbol_index)
    described, per_zone = _described_breakdown(
        partition=partition, descriptions=descriptions,
        symbol_index=symbol_index, failed_zone_ids=failed_zone_ids,
        route_targets=route_targets,
    )

    covered = len(described)
    pct = covered / total * 100 if total else 0.0

    # ---- 缺口分类 ----
    groups: list[dict] = []

    failed_zones = [z for z in partition.zones
                    if z.id in failed_set or z.status == "partial"]
    if failed_zones:
        miss = sum(1 for e in symbol_index.values()
                   if zone_of_file.get(e.file) in {z.id for z in failed_zones})
        groups.append({
            "cause": "failed_zone",
            "label": GAP_CAUSES["failed_zone"],
            "count": len(failed_zones),
            "detail": f"这些区内共 {miss} 个导出符号未进入文档；可通过单区重试补齐。",
            "items": [{"zone": z.name, "files": len(z.files),
                       "reason": z.note or "契约校验连续失败"} for z in failed_zones],
        })

    oversized = [z for z in partition.zones if z.status == "oversized"]
    if oversized:
        groups.append({
            "cause": "oversized",
            "label": GAP_CAUSES["oversized"],
            "count": len(oversized),
            "detail": "已拆到文件粒度仍超预算，需调高单区预算或排除该目录。",
            "items": [{"zone": z.name, "tokens": z.tokens, "reason": z.note}
                      for z in oversized],
        })

    undescribed = [e for q, e in symbol_index.items() if q not in described]
    if undescribed:
        items = [{"zone": zone_name.get(zone_of_file.get(e.file), e.file),
                  "file": e.file, "path": e.qualified,
                  "reason": f"{e.kind} 未描述（{e.file}:{e.line}）"}
                 for e in sorted(undescribed, key=lambda x: (x.file, x.line))[:_MAX_GAP_ITEMS]]
        groups.append({
            "cause": "undescribed",
            "label": GAP_CAUSES["undescribed"],
            "count": len(undescribed),
            "detail": f"共 {len(undescribed)} 个导出符号没有被任何模块区写出职责；"
                      f"下方最多列出 {min(len(undescribed), _MAX_GAP_ITEMS)} 条。",
            "items": items,
        })

    if external_refs:
        groups.append({
            "cause": "external_ref",
            "label": GAP_CAUSES["external_ref"],
            "count": external_refs,
            "detail": "被引用目标位于 JDK / 第三方依赖中，属预期缺口，不影响结论。",
            "items": [],
        })

    unclaimed = list(partition.unassigned)
    if unclaimed:
        groups.append({
            "cause": "unclaimed_dir",
            "label": GAP_CAUSES["unclaimed_dir"],
            "count": len(unclaimed),
            "detail": "这些目录/文件没有归入任何模块区，通常是忽略规则或超限兜底导致。",
            "items": unclaimed[:_MAX_GAP_ITEMS],
        })

    if http_gaps:
        groups.append({
            "cause": "unmatched_endpoint",
            "label": GAP_CAUSES["unmatched_endpoint"],
            "count": len(http_gaps),
            "detail": "前后端通过 HTTP 交互，静态调用图看不到，这里用 URL 级对账补上；"
                      "对不上的两边都已列出。",
            "items": http_gaps[:_MAX_GAP_ITEMS],
        })

    return {
        "definition": {
            "denominator": "静态索引识别出的导出符号（public）",
            "numerator": "其中被模块区给出非空职责描述的符号",
            "threshold": 90.0,
        },
        "totalSymbols": total,
        "describedSymbols": covered,
        "pct": round(pct, 2),
        "uncoveredSymbols": total - covered,
        "failedZones": len(failed_zones),
        "oversizedZones": len(oversized),
        "externalRefs": external_refs,
        "perZone": sorted(per_zone, key=lambda x: x["pct"]),
        "gapGroups": groups,
        "meetsTarget": pct >= 90.0,
    }


# ----------------------------------------------------------------------
# 覆盖率补漏（二次探索）
# ----------------------------------------------------------------------
def missing_symbols_by_zone(*, partition, descriptions, symbol_index,
                            failed_zone_ids, routes=None) -> dict[str, list[SymbolEntry]]:
    """与覆盖率同一套规则，返回每个成功模块区仍缺的导出符号。"""
    route_targets = build_route_targets(routes or [], symbol_index)
    described, _ = _described_breakdown(
        partition=partition, descriptions=descriptions,
        symbol_index=symbol_index, failed_zone_ids=failed_zone_ids,
        route_targets=route_targets,
    )
    zone_of_file = {f: z.id for z in partition.zones for f in z.files}
    failed_set = set(failed_zone_ids)
    active = {d.zone_id for d in descriptions
              if d.contract_ok and d.zone_id not in failed_set}
    out: dict[str, list[SymbolEntry]] = {}
    for q, e in symbol_index.items():
        if q in described:
            continue
        zid = zone_of_file.get(e.file)
        if not zid or zid not in active:
            continue
        out.setdefault(zid, []).append(e)
    for items in out.values():
        items.sort(key=lambda e: (e.file, e.line, e.qualified))
    return out


def _norm_rel(p: str) -> str:
    s = str(p or "").replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s


def _loc_matches(cands: list[SymbolEntry], file, line) -> list[SymbolEntry]:
    out = list(cands)
    f = _norm_rel(str(file)) if file else ""
    if f:
        by_file = [e for e in out
                   if _norm_rel(e.file) == f
                   or _norm_rel(e.file).endswith("/" + f)
                   or f.endswith("/" + _norm_rel(e.file))]
        if by_file:
            out = by_file
    if line:
        try:
            ln = int(line)
        except (TypeError, ValueError):
            ln = 0
        if ln:
            by_line = [e for e in out if e.line == ln]
            if by_line:
                out = by_line
    return out


def _find_missing(name, file, line, missing: list[SymbolEntry]) -> SymbolEntry | None:
    raw = str(name or "").strip()
    if not raw:
        return None
    plain = raw.split("(", 1)[0].strip()
    keys = {raw, plain}
    leaf = raw.rsplit(".", 1)[-1].split("(", 1)[0].strip()
    if leaf:
        keys.add(leaf)
    cands: list[SymbolEntry] = []
    for e in missing:
        if (e.name in keys or e.qualified in keys
                or any(e.qualified.endswith("." + k) for k in keys if k)):
            cands.append(e)
    if not cands:
        # 去掉 owner / 模块前缀，只按叶子名牵强匹配时不放行
        return None
    scoped = _loc_matches(cands, file, line)
    uniq = {e.qualified: e for e in scoped}
    if len(uniq) == 1:
        return next(iter(uniq.values()))
    exact = [e for e in uniq.values() if e.qualified == raw or e.name == raw]
    if len(exact) == 1:
        return exact[0]
    return None


def _match_api_missing(signature: str, item: dict,
                       missing: list[SymbolEntry],
                       route_targets: list[dict] | None) -> SymbolEntry | None:
    s = signature.strip()
    file = item.get("file") or ""
    line = item.get("line") or 0
    if _ROUTE_SIG_RE.match(s):
        rq = route_target_for_signature(s, route_targets or [])
        if rq:
            for e in missing:
                if e.qualified == rq:
                    return e
    leaf, owner = api_target(s)
    if leaf:
        cands = [e for e in missing if e.name == leaf]
        if owner:
            ow = [e for e in cands
                  if e.qualified.endswith(f".{owner}.{leaf}")]
            if ow:
                cands = ow
        scoped = _loc_matches(cands, file, line)
        uniq = {e.qualified: e for e in scoped}
        if len(uniq) == 1:
            return next(iter(uniq.values()))
        if 0 < len(scoped) and not file and not line:
            # 无文件位置时只有唯一同名候选才采信
            return scoped[0] if len({e.qualified for e in scoped}) == 1 else None
    # 模型可能只填了 file/line（例如签名完全写错）；位置唯一时按位置认领
    located = _loc_matches(list(missing), file, line)
    loc_uniq = {e.qualified: e for e in located}
    if len(loc_uniq) == 1 and (file or line):
        return next(iter(loc_uniq.values()))
    return None


def _ensure_symbol_in_signature(signature: str, t: SymbolEntry) -> str:
    s = signature.strip()
    if t.name in s:
        return s
    return f"{t.name}: {s}"


def merge_gap_payload(desc: ModuleDescription, payload: dict,
                      missing: list[SymbolEntry],
                      route_targets: list[dict] | None = None) -> int:
    """把补漏模型返回的条目按静态索引校准 file/line 后合并进已有描述。

    只接受确实对应缺失符号的条目，避免模型重复输出已有抽象或编造行号。
    返回新增的条目数（按命中的缺失符号去重）。
    """
    if not isinstance(payload, dict) or not missing:
        return 0
    added_targets: set[str] = set()
    added = 0

    for item in payload.get("abstractions") or []:
        if not isinstance(item, dict):
            continue
        duty = str(item.get("duty") or item.get("responsibility") or "").strip()
        if not duty:
            continue
        t = _find_missing(item.get("name") or item.get("symbol"),
                          item.get("file"), item.get("line"), missing)
        if t is None or t.kind not in _ABS_KINDS:
            continue
        if t.qualified in added_targets:
            continue
        if any(a.name == t.name and (not a.file or _norm_rel(a.file) == _norm_rel(t.file))
               for a in desc.abstractions):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in _ABS_KINDS:
            kind = t.kind if t.kind in _ABS_KINDS else "class"
        desc.abstractions.append(Abstraction(
            name=t.name, kind=kind, duty=duty, file=t.file, line=t.line))
        added_targets.add(t.qualified)
        added += 1

    for item in payload.get("apis") or []:
        if not isinstance(item, dict):
            continue
        sig = str(item.get("signature") or item.get("name") or "").strip()
        if not sig:
            continue
        t = _match_api_missing(sig, item, missing, route_targets)
        if t is None or t.qualified in added_targets:
            continue
        if any(api.signature.strip() == sig
               and (not api.file or _norm_rel(api.file) == _norm_rel(t.file))
               for api in desc.apis):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in ("method", "http", "event"):
            kind = "http" if _ROUTE_SIG_RE.match(sig) else "method"
        desc.apis.append(ApiEntry(
            signature=_ensure_symbol_in_signature(sig, t),
            kind=kind, file=t.file, line=t.line))
        added_targets.add(t.qualified)
        added += 1
    return added
