"""提示词模板。

约束（SRS 4.2 可维护性）：提示词与解析代码必须从同一份 Schema 生成，
避免「提示词要 5 个字段、解析器要 6 个字段」两处不一致。

因此这里的字段清单直接读 contracts/explorer_output.schema.json。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from ..models.contract import ModuleDescription
from ..models.zone import ModuleZone, Skeleton

CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contracts" / "explorer_output.schema.json"


@lru_cache(maxsize=1)
def load_contract_schema() -> dict:
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def _field_list() -> str:
    schema = load_contract_schema()
    props = schema.get("properties", {})
    lines = []
    for name, spec in props.items():
        desc = spec.get("description", "")
        lines.append(f"- {name}: {desc}")
    return "\n".join(lines)


# 一个最小但完整的样例。模型对「嵌套对象里到底叫什么键」最没把握，
# 光给 schema 还不够，给一份能照抄的样例最有效。
EXPLORER_EXAMPLE = """{
  "duty": "该模块负责订单创建与库存扣减，向上提供下单入口。",
  "abstractions": [
    {"name": "OrderHandler", "kind": "class",
     "duty": "接收下单请求并组装订单", "file": "shop/api/handlers.py", "line": 7}
  ],
  "apis": [
    {"signature": "OrderHandler.create_order(order_id, lines)",
     "kind": "method", "file": "shop/api/handlers.py", "line": 12}
  ],
  "callEdges": [
    {"caller": "shop.api.handlers.OrderHandler.create_order",
     "callee": "shop.storage.memory_store.MemoryStore.take",
     "type": "direct",
     "evidenceFile": "shop/api/handlers.py",
     "evidenceLine": 15}
  ],
  "uncertain": [
    {"subject": "store 的具体实现", "reason": "通过构造参数注入，静态看不到实参",
     "kind": "di", "file": "shop/api/handlers.py", "line": 9}
  ],
  "dataFlow": ["请求行 → 扣减库存 → 组装订单行"]
}"""


GAP_FILL_SYSTEM = """你是一名资深架构师，正在做“架构覆盖率补漏”。
已有模块描述已经覆盖了部分符号；现在只补写下面清单里遗漏的导出符号。

硬性要求：
1. 只依据给出的代码和符号清单，不得推测未提供的代码，不得编造调用关系。
2. 清单中每一个符号都必须给出且只给出一条描述：
   - 类 / 接口 / 枚举 / trait / 结构体：放入 abstractions，包含 name、kind、duty、file、line；
   - 函数 / 方法 / 属性 / 常量：放入 apis，包含 signature、kind、file、line；signature 必须以该符号名开头；
     如果该符号是 HTTP 路由处理函数，写成“处理函数名: 请求方法 完整路径 -> 返回类型”，
     例如 read_items: GET /api/v1/items/ -> ItemsPublic；
   - duty 用一句话说明该符号在代码中实际承担的职责，必须来自给定代码，不能写“核心函数”“业务逻辑”等空话。
3. file 和 line 必须原样照抄符号清单中的路径与行号。
4. 不要重复已有 abstractions / apis 中已经出现的符号；不要输出 callEdges、uncertain、dataFlow。
5. 只输出 JSON：{"abstractions":[...],"apis":[...]}，不要 markdown 代码围栏，不要输出解释文字。
"""


def gap_fill_user(zone: ModuleZone, existing: ModuleDescription,
                  missing: list, excerpts: list[dict]) -> str:
    """组装覆盖率补漏消息：已有描述摘要 + 精确的缺失符号清单 + 相关代码。"""
    parts = [
        f"## 模块区\n名称：{zone.name}\n规模：{len(zone.files)} 个文件 / {zone.lines} 行",
        "## 已有模块职责\n" + (existing.duty or "（无）"),
        "## 已有 abstractions（不要重复）",
        "\n".join(f"- {a.name}（{a.file}:{a.line}）"
                  for a in existing.abstractions) or "（无）",
        "## 已有 apis（不要重复）",
        "\n".join(f"- {a.signature}" for a in existing.apis) or "（无）",
        f"## 必须补写的遗漏导出符号（共 {len(missing)} 个）",
    ]
    for e in missing:
        parts.append(f"- kind={e.kind} | qualified={e.qualified} | name={e.name} | {e.file}:{e.line}")
    parts.append(
        "## 说明\n"
        "上列每个符号都必须出现在输出 JSON 中。类/接口放 abstractions，函数/方法放 apis；"
        "file/line 原样使用清单里的值。只依据下面给出的代码片段写实际职责。")
    parts.append("## 代码（行首数字为文件真实行号）")
    for doc in excerpts:
        parts.append(f"### 文件 {doc['path']}（共 {doc['lines']} 行）")
        parts.append("```" + doc.get("language", ""))
        parts.append(doc["content"])
        parts.append("```")
    parts.append("请补写上述遗漏符号，只输出 JSON。")
    return "\n\n".join(parts)


EXPLORER_SYSTEM = """你是一名资深架构师，负责阅读一个代码模块并输出结构化的模块描述。

硬性要求：
1. 只能依据给定的代码得出结论，不得推测未提供的代码。
2. 每一条调用边都必须给出证据行号；行号必须指向真实存在的代码行，且该行附近必须真的出现被调用方。
   callee 必须是函数 / 方法 / 类的名字（如 `Formatter`、`Contract`、`self.dict_class`），
   不能写成模块路径（如 `scrapy.core._spidermw`）；如果写不出具体符号，就不要写这条边。
   若调用是 `super().__init__()`，callee 写基类名（如 `Formatter`、`Contract`），
   evidenceLine 填 `super().__init__()` 所在行，不要填成模块路径。
3. 拿不准的调用（反射、依赖注入、动态拼装、SPI）不要猜，写进 uncertain 字段并说明原因。
4. 不要重复描述 sharedSkeleton 中已列出的桥接符号，只需在 callEdges 中引用它们。
5. 只输出 JSON，不要输出任何解释性文字、不要用 ``` 包裹。
6. 覆盖本区所有对外符号：每个公开的类、函数、方法、属性（包括 @property、抽象基类方法、协议方法）都应在 abstractions 或 apis 中出现，不能只列“关键”的几个；确实无行为的常量/类型也请在 apis 中给出名称与一句话职责。

【最重要的约束】callEdges 是数组，数组里每个对象的键名必须严格是：
    caller / callee / type / evidenceFile / evidenceLine
不得使用 from、to、source、target、callType、line、file 之类的别名。
type 只能取 direct / indirect / dynamic 之一。

字段说明：
{fields}

完整 JSON Schema（键名以这里为准）：
{schema_json}

可直接照抄结构的样例：
{example}
"""


ARBITRATOR_SYSTEM = """你是一名代码仲裁者。有两条关于同一代码事实的互相冲突的主张，
你需要回读给出的代码片段，判断哪一方成立。

要求：
1. 只依据给出的代码片段判断，不依赖先验印象。
2. 必须给出裁决（A / B）或明确写 "unknown"。
3. 必须给出理由，并指出支撑结论的行号。
4. 只输出 JSON：{{"verdict": "A|B|unknown", "reason": "...", "evidenceLines": [12, 13]}}
"""


COMPOSER_SYSTEM = """你是一名技术文档作者。基于已验证的调用图和各模块的权威描述，
统稿生成一份连贯的架构文档。

要求：
1. 只使用给定材料，不得引入材料之外的信息。
2. 章节固定为：总览、逐模块说明、跨模块关键路径、附录。
3. "总览"的第一个 block 必须是 paragraph，且文本以"核心功能："开头：用 2~4 句话概括该软件/系统总体最核心的功能、用途和关键能力，让第一次阅读的人一眼抓住重点；之后再用段落补充仓库规模、模块划分和整体架构。不得把仓库统计、模块列表或客套话放在核心功能之前。
4. 关键路径必须从调用图中真实的跨模块边推导，不得虚构。
5. 已知缺口必须如实说明，不得掩饰。
6. 只输出 JSON，结构：{{"sections": [{{"id": "overview", "title": "...", "blocks": [...]}}]}}
   block 类型支持：paragraph / table / list / note。
"""


def explorer_user(zone: ModuleZone, skeleton: Skeleton, file_excerpts: list[dict]) -> str:
    """组装探索 Agent 的用户消息。

    只给三样东西：区内的代码、共享骨架、桥接符号清单。
    别的模块区的任何内容都不提供——这是「对等并行」的前提，也是对账存在的原因。
    """
    parts = [
        f"## 模块区\n名称：{zone.name}\n规模：{len(zone.files)} 个文件 / {zone.lines} 行",
        "## 共享骨架\n" + json.dumps({
            "topDirs": skeleton.top_dirs,
            "buildFiles": skeleton.build_files,
            "entryPoints": skeleton.entry_points,
            "readmeExcerpt": skeleton.readme_excerpt[:1200],
        }, ensure_ascii=False, indent=2),
        "## 桥接符号（已被其他模块区认领，只需引用）\n" + (
            "\n".join(f"- {b.symbol}（{', '.join(b.used_by_zones)}）"
                      for b in skeleton.bridge_symbols) or "（无）"),
        "## 代码",
        "（代码块每行行首的「行号|」是该文件中的真实行号；"
        "输出 callEdges 时，evidenceLine 必须直接使用这个行号，不要自行估算；"
        "callee 只写函数/方法/基类名，不要写模块路径；"
        "evidenceLine 所在行或相邻行必须真的出现 callee 的标识符；"
        "如果某段代码只提供了文件的部分行范围，未出现的行号不可引用。）",
    ]
    for doc in file_excerpts:
        range_note = ""
        ranges = doc.get("ranges") or []
        if ranges:
            range_note = "；本次只提供行范围 " + "、".join(
                (f"{s}" if s == e else f"{s}-{e}") for s, e in ranges)
        parts.append(f"### 文件 {doc['path']}（共 {doc['lines']} 行{range_note}）")
        outline = doc.get("outline") or []
        if outline:
            parts.append("本文件符号大纲（跨分块参考，不是代码证据；不要用大纲行号替代代码证据行号）：")
            parts.append("\n".join(outline))
        parts.append("```" + doc.get("language", ""))
        parts.append(doc["content"])
        parts.append("```")
    parts.append("\n请按约定的 JSON 结构输出该模块区的描述。")
    return "\n\n".join(parts)


def arbitrator_user(contradiction_title: str,
                    party_a: str, party_a_evidence: str,
                    party_b: str, party_b_evidence: str,
                    code_snippet: str, snippet_location: str) -> str:
    return (
        f"## 争议\n{contradiction_title}\n\n"
        f"## 主张 A\n{party_a}\n证据：{party_a_evidence}\n\n"
        f"## 主张 B\n{party_b}\n证据：{party_b_evidence}\n\n"
        f"## 代码片段（{snippet_location}）\n```\n{code_snippet}\n```\n\n"
        "请裁决并输出 JSON。"
    )


def composer_user(repo_summary: dict, descriptions: list[ModuleDescription],
                  call_edges: list[dict], contradiction_summary: dict,
                  coverage: dict) -> str:
    """组装统稿 Agent 的用户消息。

    注意：统稿 Agent 拿到的是「已验证的」材料，它不做事实判断，只做组织。
    """
    desc_payload = [
        {
            "zone": d.zone_name,
            "duty": d.duty,
            "abstractions": [a.name for a in d.abstractions],
            "apis": [a.signature for a in d.apis],
            "uncertain": [u.subject for u in d.uncertain],
        }
        for d in descriptions
    ]
    return (
        f"## 仓库\n{json.dumps(repo_summary, ensure_ascii=False, indent=2)}\n\n"
        f"## 各模块区描述\n{json.dumps(desc_payload, ensure_ascii=False, indent=2)}\n\n"
        f"## 已验证的跨模块调用边（最多 200 条）\n"
        f"{json.dumps(call_edges[:200], ensure_ascii=False, indent=2)}\n\n"
        f"## 矛盾与裁决概况\n{json.dumps(contradiction_summary, ensure_ascii=False, indent=2)}\n\n"
        f"## 覆盖率\n{json.dumps(coverage, ensure_ascii=False, indent=2)}\n\n"
        "请输出文档 JSON。\n\n"
        "再次强调：总览的第一个 block 必须是 paragraph，以“核心功能：”开头，"
        "用 2~4 句话先概括该软件总体实现的最主要功能与核心能力，再写其他内容。"
    )


def gap_fill_system() -> str:
    return GAP_FILL_SYSTEM


def explorer_system() -> str:
    return EXPLORER_SYSTEM.format(
        fields=_field_list(),
        schema_json=json.dumps(load_contract_schema(), ensure_ascii=False, indent=2),
        example=EXPLORER_EXAMPLE,
    )
