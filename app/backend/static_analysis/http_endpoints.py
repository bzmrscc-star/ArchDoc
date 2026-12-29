"""HTTP 接口抽取与 URL 级对账（P-04 的代码侧实现）。

要解决的问题：
    前端用 `axios.get('/api/order/list')` 调后端，后端用
    `@GetMapping("/api/order/list")` 暴露接口。两边在语法树上**没有任何引用关系**
    ——一个是字符串字面量，一个是注解参数。静态调用图看不见这条链路，
    于是分区会把前后端切成两个互不相识的区，对账也不会报任何矛盾。

做法（纯程序、可回读、带行号）：
    1. 从后端源码抽「接口表」：HTTP 方法 + 路径 + 处理函数 + 行号
    2. 从前端源码抽「调用表」：HTTP 方法 + URL 字面量 + 行号
    3. 两张表做字符串对账，得到三类结果：
         配对成功     → 一条「接口契约边」，用来把两个模块区缝起来
         后端有前端没调 → 疑似死接口
         前端调后端没有 → 接口不存在 / 拼写错误

刻意用正则而不是语法树：这里要匹配的就是「注解参数」和「字符串字面量」，
正则足够且不依赖额外 grammar；而每条结果都带行号，仍可回读核对。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict

# ----------------------------------------------------------------------
# 数据结构
# ----------------------------------------------------------------------
@dataclass
class Route:
    """后端暴露的一个 HTTP 接口。"""

    method: str          # GET / POST / ... 或 ANY
    path: str            # 归一化后的路径，如 /api/order/list
    handler: str         # 处理函数名
    file: str
    line: int
    framework: str = ""  # spring | flask | fastapi

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class HttpCall:
    """前端发起的一次 HTTP 调用。"""

    method: str          # GET / POST / ANY（识别不出时）
    url: str             # 原始字符串
    path: str            # 归一化后的路径
    file: str
    line: int
    client: str = ""     # axios | fetch | request | http

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class HttpLink:
    """一条成功配对的接口契约边。"""

    method: str
    path: str
    backend_file: str
    backend_line: int
    frontend_file: str
    frontend_line: int
    match: str = "exact"   # exact | suffix

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class HttpLinkResult:
    routes: list[Route] = field(default_factory=list)
    calls: list[HttpCall] = field(default_factory=list)
    links: list[HttpLink] = field(default_factory=list)
    dead_endpoints: list[Route] = field(default_factory=list)     # 后端有、前端没调
    missing_endpoints: list[HttpCall] = field(default_factory=list)  # 前端调、后端没有

    @property
    def summary(self) -> dict:
        return {
            "routes": len(self.routes),
            "calls": len(self.calls),
            "linked": len(self.links),
            "deadEndpoints": len(self.dead_endpoints),
            "missingEndpoints": len(self.missing_endpoints),
        }

    def to_dict(self) -> dict:
        return {
            "summary": self.summary,
            "routes": [r.to_dict() for r in self.routes],
            "calls": [c.to_dict() for c in self.calls],
            "links": [l.to_dict() for l in self.links],
            "deadEndpoints": [r.to_dict() for r in self.dead_endpoints],
            "missingEndpoints": [c.to_dict() for c in self.missing_endpoints],
        }


# ----------------------------------------------------------------------
# 归一化
# ----------------------------------------------------------------------
_HTTP_METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS")


def normalize_path(raw: str) -> str:
    """把各种写法的路径归一成 /a/b 形式。

    - 去掉协议域名：http://x/api/a → /api/a
    - 去掉查询串与锚点
    - 模板变量 ${id}、{id}、:id 统一成 *
    - 去掉多余斜杠与结尾斜杠
    """
    if not raw:
        return ""
    p = raw.strip().strip("'\"`")
    p = re.sub(r"^https?://[^/]+", "", p)
    p = p.split("?")[0].split("#")[0]
    p = re.sub(r"\$\{[^}]*\}", "*", p)
    p = re.sub(r"\{[^}]*\}", "*", p)
    p = re.sub(r"(?<=/):[A-Za-z_][A-Za-z0-9_]*", "*", p)
    p = re.sub(r"/{2,}", "/", p)
    if p and not p.startswith("/"):
        p = "/" + p
    if len(p) > 1 and p.endswith("/"):
        p = p[:-1]
    return p


# ----------------------------------------------------------------------
# 后端：注解 / 装饰器 → 接口表
# ----------------------------------------------------------------------
_JAVA_MAPPING = re.compile(
    r"@(Get|Post|Put|Delete|Patch)Mapping\s*\(\s*(?:value\s*=\s*|path\s*=\s*)?"
    r"[\"']([^\"']*)[\"']",
)
_JAVA_REQUEST = re.compile(
    r"@RequestMapping\s*\(([^)]*)\)",
    re.S,
)
_JAVA_CLASS = re.compile(r"(?:public\s+)?(?:final\s+)?(?:abstract\s+)?class\s+([A-Za-z_]\w*)")
_JAVA_METHOD = re.compile(
    r"(?:public|protected|private)\s+[\w<>\[\],\s\.\?]+\s+([A-Za-z_]\w*)\s*\(",
)

_PY_ROUTE = re.compile(
    r"@\s*([A-Za-z_]\w*)\s*\.\s*"
    r"(route|get|post|put|delete|patch)\s*\(\s*[\"']([^\"']+)[\"']"
    r"(?:\s*,\s*methods\s*=\s*\[([^\]]*)\])?",
)
# APIRouter(prefix="/items") / Blueprint(..., url_prefix="/api")。FastAPI 的
# include_router(prefix="/api/v1") 在别的文件里，静态抽取不跨文件拼全局前缀；
# 这里先补本文件 Router 自带的局部前缀，跨文件全局前缀由覆盖率按后缀映射。
_PY_ROUTER_DEF = re.compile(
    r"(?m)^[ \t]*([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*"
    r"(?:APIRouter|Blueprint)\s*\(([^)]*)\)",
)
_PY_DEF = re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(", re.M)


def _java_method_from_request(args: str) -> str:
    m = re.search(r"RequestMethod\.(GET|POST|PUT|DELETE|PATCH)", args)
    return m.group(1) if m else "ANY"


def extract_backend_routes(path: str, text: str, language: str) -> list[Route]:
    """从后端源码抽接口表。支持 Spring（Java）与 Flask / FastAPI（Python）。"""
    if language == "java":
        return _extract_spring(path, text)
    if language == "python":
        return _extract_python(path, text)
    return []


def _extract_spring(path: str, text: str) -> list[Route]:
    lines = text.splitlines()
    routes: list[Route] = []

    # 先找类级前缀：@RequestMapping("/base") 紧挨着 class 声明
    class_prefix: dict[int, str] = {}     # 行号 -> 前缀
    for m in _JAVA_REQUEST.finditer(text):
        start_line = text.count("\n", 0, m.start()) + 1
        tail = text[m.end(): m.end() + 400]
        cm = _JAVA_CLASS.search(tail)
        if cm and "RequestMethod." not in m.group(1):
            pm = re.search(r"[\"']([^\"']*)[\"']", m.group(1))
            if pm:
                class_prefix[start_line] = normalize_path(pm.group(1))

    def prefix_for(line_no: int) -> str:
        """取所在类的前缀：选行号在其之前、最近的一个。"""
        best = ""
        best_line = -1
        for ln, pref in class_prefix.items():
            if ln <= line_no and ln > best_line:
                best_line, best = ln, pref
        return best

    # 再逐行找方法级注解，并在其后若干行内找方法名
    for idx, line in enumerate(lines, 1):
        for m in _JAVA_MAPPING.finditer(line):
            verb, sub = m.group(1).upper(), m.group(2)
            handler = ""
            mname = ""
            for j in range(idx, min(idx + 6, len(lines) + 1)):
                mm = _JAVA_METHOD.search(lines[j - 1])
                if mm:
                    mname = mm.group(1)
                    break
            handler = mname or f"{path}#L{idx}"
            prefix = prefix_for(idx)
            routes.append(Route(
                method=verb,
                path=normalize_path(f"{prefix}{sub}"),
                handler=f"{path.rsplit('/', 1)[-1]}::{handler}",
                file=path, line=idx, framework="spring",
            ))
        for m in _JAVA_REQUEST.finditer(line):
            if "RequestMethod." not in m.group(1) and "value" in m.group(1):
                continue
            pm = re.search(r"[\"']([^\"']*)[\"']", m.group(1))
            if not pm:
                continue
            verb = _java_method_from_request(m.group(1))
            # 类级前缀已在上面处理，这里只收方法级的
            if idx in class_prefix:
                continue
            handler = ""
            for j in range(idx, min(idx + 6, len(lines) + 1)):
                mm = _JAVA_METHOD.search(lines[j - 1])
                if mm:
                    handler = mm.group(1)
                    break
            prefix = prefix_for(idx)
            routes.append(Route(
                method=verb,
                path=normalize_path(f"{prefix}{pm.group(1)}"),
                handler=f"{path.rsplit('/', 1)[-1]}::{handler or '#' + str(idx)}",
                file=path, line=idx, framework="spring",
            ))
    return routes


def _extract_python(path: str, text: str) -> list[Route]:
    lines = text.splitlines()
    routes: list[Route] = []

    # 同一文件里 Router 的局部前缀，例如 router = APIRouter(prefix="/items")
    prefixes: dict[str, str] = {}
    for rm in _PY_ROUTER_DEF.finditer(text):
        var = rm.group(1)
        pm = re.search(r"(?:url_)?prefix\s*=\s*[\"']([^\"']*)[\"']", rm.group(2))
        if pm:
            prefixes[var] = pm.group(1)

    for m in _PY_ROUTE.finditer(text):
        obj, kind, raw_path, methods = m.group(1), m.group(2), m.group(3), m.group(4)
        if kind == "route":
            verb = "ANY"
            if methods:
                found = re.search(r"[\"']([A-Za-z]+)[\"']", methods)
                if found:
                    verb = found.group(1).upper()
        else:
            verb = kind.upper()
        line_no = text.count("\n", 0, m.start()) + 1
        # 装饰器后面紧跟的 def 就是处理函数
        handler = ""
        for j in range(line_no + 1, min(line_no + 6, len(lines) + 1)):
            dm = _PY_DEF.match(lines[j - 1])
            if dm:
                handler = dm.group(1)
                break
        framework = "fastapi" if re.search(r"\.(get|post|put|delete|patch)\s*\(", m.group(0)) else "flask"
        local_prefix = prefixes.get(obj, "")
        full_path = f"{local_prefix.rstrip('/')}/{raw_path.lstrip('/')}"
        routes.append(Route(
            method=verb,
            path=normalize_path(full_path),
            handler=f"{path.rsplit('/', 1)[-1]}::{handler or '#' + str(line_no)}",
            file=path, line=line_no, framework=framework,
        ))
    return routes


# ----------------------------------------------------------------------
# 前端：HTTP 客户端调用 → 调用表
# ----------------------------------------------------------------------
_AXIOS_CALL = re.compile(
    r"(?:axios|http|request|api|client|service)\s*\.\s*(get|post|put|delete|patch)\s*"
    r"\(\s*([\"'`])([^\"'`]+)\2",
    re.I,
)
_AXIOS_OBJ = re.compile(
    r"(?:axios|http|request)\s*\(\s*\{\s*url\s*:\s*([\"'`])([^\"'`]+)\1",
    re.I,
)
_FETCH = re.compile(r"fetch\s*\(\s*([\"'`])([^\"'`]+)\1([^)]*)\)", re.S)
_METHOD_IN_OPTS = re.compile(r"method\s*:\s*[\"']([A-Za-z]+)[\"']", re.I)


def extract_http_calls(path: str, text: str, language: str) -> list[HttpCall]:
    """从前端源码抽 HTTP 调用表。"""
    if language not in ("typescript", "javascript", "python"):
        return []
    calls: list[HttpCall] = []

    for m in _AXIOS_CALL.finditer(text):
        calls.append(HttpCall(
            method=m.group(1).upper(),
            url=m.group(3),
            path=normalize_path(m.group(3)),
            file=path,
            line=text.count("\n", 0, m.start()) + 1,
            client="axios",
        ))

    for m in _AXIOS_OBJ.finditer(text):
        # 对象写法：从紧随其后的片段里找 method
        tail = text[m.end(): m.end() + 200]
        mm = _METHOD_IN_OPTS.search(tail)
        calls.append(HttpCall(
            method=(mm.group(1).upper() if mm else "ANY"),
            url=m.group(2),
            path=normalize_path(m.group(2)),
            file=path,
            line=text.count("\n", 0, m.start()) + 1,
            client="axios",
        ))

    for m in _FETCH.finditer(text):
        opts = m.group(3) or ""
        mm = _METHOD_IN_OPTS.search(opts)
        calls.append(HttpCall(
            method=(mm.group(1).upper() if mm else "GET"),
            url=m.group(2),
            path=normalize_path(m.group(2)),
            file=path,
            line=text.count("\n", 0, m.start()) + 1,
            client="fetch",
        ))

    # python 端的 requests 调用（脚本 / 测试里常见）
    if language == "python":
        for m in re.finditer(
                r"requests\s*\.\s*(get|post|put|delete|patch)\s*\(\s*([\"'])([^\"']+)\2", text, re.I):
            calls.append(HttpCall(
                method=m.group(1).upper(),
                url=m.group(3),
                path=normalize_path(m.group(3)),
                file=path,
                line=text.count("\n", 0, m.start()) + 1,
                client="requests",
            ))
    return calls


# ----------------------------------------------------------------------
# 对账
# ----------------------------------------------------------------------
def link(routes: list[Route], calls: list[HttpCall]) -> HttpLinkResult:
    """两张表做字符串对账。

    匹配优先级：先精确匹配（路径 + 方法），再退化为「前缀后缀」匹配
    （前端常写相对路径，后端带 class 级前缀）。
    """
    result = HttpLinkResult(routes=list(routes), calls=list(calls))
    used_routes: set[int] = set()
    used_calls: set[int] = set()

    def method_ok(a: str, b: str) -> bool:
        return a == b or a == "ANY" or b == "ANY"

    # 第一轮：精确
    for ci, call in enumerate(calls):
        for ri, route in enumerate(routes):
            if ri in used_routes:
                continue
            if call.path == route.path and method_ok(call.method, route.method):
                result.links.append(HttpLink(
                    method=route.method if route.method != "ANY" else call.method,
                    path=route.path,
                    backend_file=route.file, backend_line=route.line,
                    frontend_file=call.file, frontend_line=call.line,
                    match="exact",
                ))
                used_routes.add(ri)
                used_calls.add(ci)
                break

    # 第二轮：后缀匹配（前端写 /order/list，后端是 /api/order/list）
    for ci, call in enumerate(calls):
        if ci in used_calls:
            continue
        for ri, route in enumerate(routes):
            if ri in used_routes:
                continue
            if not method_ok(call.method, route.method):
                continue
            a, b = call.path, route.path
            if len(a) > 2 and (b.endswith(a) or a.endswith(b)):
                result.links.append(HttpLink(
                    method=route.method if route.method != "ANY" else call.method,
                    path=route.path,
                    backend_file=route.file, backend_line=route.line,
                    frontend_file=call.file, frontend_line=call.line,
                    match="suffix",
                ))
                used_routes.add(ri)
                used_calls.add(ci)
                break

    result.dead_endpoints = [r for i, r in enumerate(routes) if i not in used_routes]
    result.missing_endpoints = [c for i, c in enumerate(calls) if i not in used_calls]
    return result
