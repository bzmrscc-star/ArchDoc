# ArchDoc —— 陌生代码库架构文档生成系统

一次分析产出四份交付物：**架构文档（docx / md）、调用图（json / dot）、矛盾清单（md / docx）、分区结果（zones.json）**。

前端与后端分离在两个文件夹、两个端口，通过 HTTP 通信；两者都用 Python 编写。

前端支持两种宿主：**桌面窗口（PyWebView）** 与 **浏览器**，共用同一份 UI 代码。

---

## 一、目录结构

```
app/
├── run.py                       浏览器模式入口（后端 8000 + 前端 5000）
├── desktop.py                   ★ 桌面窗口模式入口（PyWebView）
├── requirements.txt             浏览器模式依赖
├── requirements-desktop.txt     桌面模式额外依赖（含 pywebview）
├── .env.example
│
├── backend/                     ★ 后端：只做分析，不提供页面
│   ├── settings.py              唯一配置入口（预算 / 并发 / 模型 / 忽略规则）
│   ├── errors.py                领域异常（区分可重试与不可重试）
│   │
│   ├── models/                  领域模型（纯数据）
│   │   ├── repo.py              FileInfo / RepoInfo
│   │   ├── zone.py              ModuleZone / Skeleton / PartitionResult
│   │   ├── contract.py          CallEdge / ModuleDescription（结构化契约）
│   │   ├── contradiction.py     Contradiction（含裁决四字段）
│   │   ├── task.py              Stage / TaskState
│   │   └── cost.py              CostRecord / CostSummary
│   │
│   ├── contracts/               ★ 结构化契约
│   │   ├── explorer_output.schema.json   提示词与校验共用同一份 Schema
│   │   └── __init__.py          三层校验：字段齐全 / 行号可定位 / 语义
│   │
│   ├── llm/                     ★ LLM 调用（与业务代码隔离）
│   │   ├── base.py              抽象 + JSON 兜底解析
│   │   ├── openai_compat.py     OpenAI 兼容端点
│   │   ├── local.py             全离线（Ollama）
│   │   ├── null.py              降级客户端
│   │   ├── factory.py           工厂
│   │   ├── prompts.py           提示词（字段清单从 Schema 生成）
│   │   └── tokens.py            token 估算
│   │
│   ├── agents/                  ★ 每个 Agent 一个文件
│   │   ├── base.py              公共逻辑（重试 / 记账 / 异常翻译）
│   │   ├── explorer_agent.py    探索 Agent —— 一区一实例
│   │   ├── arbitrator_agent.py  交叉校验 Agent —— 一条矛盾一次裁决
│   │   └── composer_agent.py    汇总 Agent —— 一次分析一次统稿
│   │
│   ├── static_analysis/         静态分析（不做语义理解）
│   │   ├── languages.py         语言注册表（Java/Python/TS/JS/Go）
│   │   ├── parser.py            tree-sitter 封装
│   │   ├── extractor.py         import / 符号 / 调用候选边
│   │   └── graph.py             依赖图 + 图算法（入口点、环、fan-in、目标函数）
│   │
│   ├── services/                ★ 普通后端代码（无模型调用）
│   │   ├── repo_indexer.py      扫描、忽略规则、L1/L2 建图
│   │   ├── skeleton_builder.py  共享骨架
│   │   ├── partitioner.py       分区（七步，含最小割与合并）
│   │   ├── symbol_splitter.py   超预算单文件的 tree-sitter 符号级切块（Python/Java/Go/TS/JS）
│   │   ├── reconciler.py        对账 + 四类矛盾检出
│   │   ├── coverage.py          覆盖率与缺口分类
│   │   ├── cost_report.py       成本报表
│   │   ├── cache.py             结果缓存（内容+契约版本+模型）
│   │   ├── incremental.py       增量计划
│   │   ├── task_store.py        任务与产物落盘（断点续跑）
│   │   ├── exporter.py          docx / md / json / dot 导出
│   │   └── pipeline.py          ★ 七阶段编排器
│   │
│   └── api/                     HTTP 接口
│       ├── manager.py           任务管理器（内存跑 + 落盘存）
│       └── server.py            FastAPI 路由
│
└── frontend/                    ★ 前端：只做展示，不含分析逻辑
    ├── app.py                   Flask：页面 + /api 反向代理
    ├── desktop_api.py           ★ 桌面模式 JS 桥（打开导出文件 / 目录）
    ├── templates/index.html     单页结构（与原型一致）
    └── static/
        ├── css/app.css          从原型原样抽取（22KB，样式完全一致）
        └── js/app.js            取数据 + 渲染 + 事件
```

---

## 二、运行方式

前端有两种宿主，**互不冲突，同一份 UI 代码**：

> 模型价格：内置 DeepSeek / OpenAI / Claude / Gemini / Qwen 等主流模型的三档参考价
> （缓存命中 / 未命中 / 输出），未收录的模型自动回退到 DeepSeek 价格；实际费用以 API 账单为准。
> 价目表在 `backend/llm/pricing.py`，可按需修改。

> 启动时页面从空白开始，不自动加载上一次任务；历史任务仍保留在磁盘。未配置 API-Key 时，
> 点击「开始分析」会被前端提示并在后端再次拦截（`/api/tasks` 返回 400），不会产生空跑任务。
> 右上角「历史」可手动载入 `data/tasks` 中的历史任务；也可以填入一个历史 `output` 目录。
> 新版本 output 会附带 `history.json` 快照，可独立恢复六视图；旧 output 则通过 `callgraph.json`
> 的 `project` 路径和调用图规模关联到本机任务记录。

### 方式 1：桌面窗口（推荐演示用）

```bash
cd app
pip install -r requirements-desktop.txt

python desktop.py          # 弹出原生窗口，无地址栏
```

启动后点击右上角「模型/Key」，即可填写或更换 API-Key、接口地址、探索模型与校验/统稿模型；
保存后仅对本机生效。也可以用环境变量覆盖：

```bash
export ARCHDOC_API_KEY=sk-xxx
export ARCHDOC_LLM_BASE_URL=https://api.deepseek.com/v1
```

一个进程内跑三样东西：主线程的 PyWebView 窗口 + 两个后台线程（后端 FastAPI、前端 Flask）。
窗口加载的是 `http://127.0.0.1:<fe_port>/`，所以 `index.html / app.css / app.js` **一行都不用改**，样式与原型 100% 一致。

- 依赖系统 WebView：Windows 用 WebView2（Win10/11 一般已预装），macOS 用 WKWebView，Linux 需 GTK+WebKit2GTK。
- 端口自动分配，不会和已有服务冲突。
- 导出改为「Python 直接打开产物文件」，走 `frontend/desktop_api.py` 的 JS 桥；浏览器模式下仍走 HTTP 下载。

### 方式 2：浏览器访问

```bash
cd app
pip install -r requirements.txt

python run.py
# 打开 http://127.0.0.1:5000
# 首次使用点右上角「模型/Key」填写 API-Key 与模型
```

也可以继续用环境变量注入（对测试/CI 方便）：

```bash
export ARCHDOC_API_KEY=sk-xxx
export ARCHDOC_LLM_BASE_URL=https://api.deepseek.com/v1
export ARCHDOC_EXPLORE_MODEL=deepseek-chat
export ARCHDOC_REASON_MODEL=deepseek-chat
```

对照 SRS 4.2「不依赖本地 GPU」：模型全部走 API；也可用 `ARCHDOC_LLM_PROVIDER=local` 接本地 Ollama。

### 两种模式的区别

| | 桌面窗口 | 浏览器 |
|---|---|---|
| 入口 | `desktop.py` | `run.py` |
| 额外依赖 | `pywebview` | 无 |
| 渲染 | 系统 WebView | 浏览器 |
| 导出 | Python 打开本地文件 | HTTP 下载 |
| 进程 | 1 个进程 3 个线程 | 2 个进程 |
| 前后端分离 | 仍是独立端口、HTTP 通信 | 同左 |

> 前后端分离在两种模式下都成立：`frontend/` 与 `backend/` 仍是不同文件夹、不同端口、通过 HTTP 通信。桌面模式只是把「浏览器」换成了「内嵌 WebView」，没有把后端塞进前端。


---

## 三、七个阶段

| # | 阶段 | 组件 | 产出 |
|---|---|---|---|
| 1 | 仓库接入与扫描 | `repo_indexer` | 文件清单、语言分布、L1/L2 图 |
| 2 | 共享骨架提取 | `skeleton_builder` | 顶层目录、构建文件、入口点、README 摘要 |
| 3 | 智能分区 | `partitioner` | `zones.json`（9 类字段） |
| 4 | 并行模块探索 | `explorer_agent` × N | 各区的 `ModuleDescription` |
| 5 | 调用边对账 | `reconciler` | 合并调用图 + 4 类矛盾 |
| 6 | 矛盾交叉校验 | `arbitrator_agent` | 裁决结果 + 证据行号 |
| 7 | 统稿与输出 | `composer_agent` + `exporter` | 文档、调用图、矛盾清单 |

---

## 四、与说明书的对应

功能编号（SRS 3.1）与代码位置一一对应：

| 功能 | 位置 |
|---|---|
| F-1-01 仓库接入 | `services/repo_indexer.py: prepare()` |
| F-1-02 规模统计 | `services/repo_indexer.py: scan()` |
| F-1-03 调用关系抽取 | `static_analysis/extractor.py` |
| F-1-04 依赖图构建 | `static_analysis/graph.py` |
| F-1-05 共享骨架 | `services/skeleton_builder.py` |
| F-2-01～04 分区 | `services/partitioner.py` |
| F-3-01～03 探索 | `agents/explorer_agent.py` |
| F-3-04 并发与重试 | `services/pipeline.py: _stage_explore()` |
| F-3-05 结果缓存 | `services/cache.py` |
| F-4-01～03 对账 | `services/reconciler.py` |
| F-4-04 交叉校验 | `agents/arbitrator_agent.py` |
| F-4-05 覆盖率 | `services/coverage.py` |
| F-5-01 统稿 | `agents/composer_agent.py` |
| F-5-02～04 导出 | `services/exporter.py` |
| F-6-01～02 增量 | `services/incremental.py` |
| F-7-01 进度 | `frontend/static/js/app.js: renderOverlay()` |
| F-7-02 成本 | `services/cost_report.py` |
| F-7-03 参数配置 | `backend/settings.py` + 前端「参数」浮层 |

---

## 五、需求评审后的 9 项修订（P-01 ~ P-09）

说明书的定义与代码同步做了如下修订，编号沿用评审问题清单：

| 编号 | 问题 | 文档修改位置 | 代码修改位置 |
|---|---|---|---|
| P-01 | 覆盖率口径未定义 | 3.1 F-4-05 描述、4.6 期望满足第 1 条 | `services/coverage.py`（分母=静态索引的导出符号）、`static_analysis/extractor.py: is_exported()` |
| P-02 | 分区缺拆分终止条件 | 3.1 F-2-03 描述、2.2 性能与资源约束第 3 条 | `services/partitioner.py: _split_oversized()` |
| P-03 | 「不足则合并」缺判据 | 3.1 F-2-02 描述（目标函数 + 阈值） | `services/partitioner.py: _merge_small()` |
| P-04 | 前后端 HTTP 链路不可见 | 2.2 功能约束第 4 条、3.1 新增 F-1-06、功能总数 22→23 | 新增 `static_analysis/http_endpoints.py`、`services/http_linker.py`，接入 `pipeline` 与 `coverage` |
| P-05 | 缓存键未含模型标识 | 3.1 F-3-05 描述、4.2 可靠性约束第 4 条 | `services/cache.py`（键含四要素，契约版本升到 1.1） |
| P-06 | 「部分失败」未量化 | 3.3 状态模型段落（阈値 50%） | `settings.py: max_failed_zone_ratio`、`pipeline._finalize()` |
| P-07 | 契约校验只验格式不验事实 | 3.1 F-3-02 描述（第 3 层内容核实） | `contracts/__init__.py: validate_evidence_content()`、`agents/explorer_agent.py`、`pipeline` 传入逐行内容 |
| P-08 | 矛盾类型缺「遗漏」 | 3.1 F-4-03 描述（四类） | `services/reconciler.py`（missing_edge，按符号索引过滤噪声） |
| P-09 | 用例编号与功能编号无映射 | 3.2 末尾新增「用例—功能」对照表 | —— |

---

## 六、安全边界（SRS 4.2）

- 目标仓库**只读**：`repo_indexer` 无任何写入路径；Git 源克隆到临时目录，结束后清理。
- **不执行**被分析代码：全程只有 `read_text` 与 `git clone`。
- API 密钥**不在源码中硬编码**。用户可在界面右上角「模型/Key」中填写 API-Key、接口地址与模型，
  保存到本机 `app/data/llm_user_settings.json`（已在 `.gitignore` 中忽略）；也可用环境变量 `ARCHDOC_API_KEY` 注入，
  环境变量优先。密钥不回显、不进日志、不出现在 `/api/llm/config`、`/api/settings` 等响应里。
- 发送至模型的内容限于模块区代码 + 骨架，绝不整库上传。

---

## 七、打包成 exe

`desktop.py` 是**唯一打包入口**（单进程三线程：窗口 / 后端 / 前端）。

```powershell
cd app
pyinstaller archdoc.spec --noconfirm
# 产物：dist\ArchDoc\ArchDoc.exe
```

`archdoc.spec` 已经处理了四件容易翻车的事：

| 问题 | 处理方式 |
|---|---|
| 窗口打开是空白页 | `frontend/templates`、`frontend/static` 作为数据文件打进 `frontend/` 下 |
| 启动即 `FileNotFoundError` | `explorer_output.schema.json` 一并打包 |
| tree-sitter 找不到 grammar | 对 5 个 grammar 包逐个 `collect_all` |
| pywebview 缺 JS 桥文件 | `collect_all("webview")` |

另外 `paths.py` 区分了两个根目录：
- **只读资源**（模板、静态文件、schema、grammar）走 `resource_root()`，打包后是 `sys._MEIPASS`
- **可写产物**（`data/`、`output/`）走 `app_root()`，打包后是 **exe 所在目录**

这一点很关键：如果产物写进 `_MEIPASS`，程序一退出就被清空了。

崩溃排查：GUI 模式没有控制台，未捕获异常会弹窗提示，并把完整堆栈写到 exe 同级的 `archdoc-error.log`。

---

## 八、桌面窗口起不来的排查

Windows 上 pywebview 默认走 WinForms 后端（edgechromium），它依赖 **pythonnet + .NET**。若报：

```
RuntimeError: Failed to resolve Python.Runtime.Loader.Initialize
    from ...\pythonnet\runtime\Python.Runtime.dll
```

这是 .NET Framework 与 pythonnet 3.x 的 CLR 不匹配，**和 WebView2 无关**。三选一：

| 方案 | 命令 / 操作 | 说明 |
|---|---|---|
| **用 Qt 后端（推荐）** | `pip install PyQt6 PyQt6-WebEngine` | 自带 Chromium，不依赖 .NET；`desktop.py` 会自动优先选它 |
| 装 .NET 运行时 | 安装 .NET Desktop Runtime 8.0，设 `PYTHONNET_RUNTIME=coreclr` | 保留默认后端 |
| 先用浏览器 | `python run.py` | 功能完全一样，只是没有独立窗口 |

`desktop.py` 现在的选择顺序是：

1. 环境变量 `ARCHDOC_WEBVIEW_GUI` 指定（如 `qt`）
2. 有 PyQt6 / PySide6 / PyQt5 的 WebEngine → 用 `qt`
3. 都没有 → 交给 pywebview 自选（Windows 上即 WinForms）

窗口起不来时不会静默退出：会弹窗说明原因、写 `archdoc-error.log`，并**自动改用系统浏览器打开**，服务继续运行。

### 窗口太大 / 拖不动 / 看不到最小化关闭按钮

原因是窗口尺寸超过了屏幕：标题栏被顶到屏幕外，所以既看不到按钮也拖不动。
高 DPI 笔记本上尤其容易触发——Qt 用逻辑像素，直接写死 1500x940 会被 DPI 放大。

现在会自动按屏幕逻辑尺寸计算（88% 宽 × 84% 高，居中，并留出任务栏余量）。
如需强制指定：

```powershell
$env:ARCHDOC_WINDOW_SIZE="1280x800"
python app\desktop.py
```

窗口卡住关不掉时：`Alt + F4`，或在启动它的终端里按 `Ctrl + C`。

### 终端刷 `Failed to create GLES3 context` 之类的 ERROR

```
ERROR:gpu_channel_manager.cc(966)] Failed to create GLES3 context, fallback to GLES2.
ERROR:gpu_channel_manager.cc(977)] ContextResult::kFatalFailure: Failed to create shared context for virtualization.
```

这是 QtWebEngine 拿不到 OpenGL 上下文——虚拟机、远程桌面、无独显机器上很常见，
**不是你的代码问题**。程序已经默认强制软件渲染（SwiftShader），这几行通常只是噪声。

判断窗口到底是正常还是白屏，看这一行：

```
[ArchDoc] 页面渲染  正常（已收到前端握手信号）
```

- 打印了这行 → 页面真的渲染出来了，ERROR 可以无视
- 打印 `⚠ 窗口 12 秒内未渲染出页面，判断为白屏，改用浏览器` → 软件渲染也没成功，程序会自动关掉窗口并打开浏览器

想自己调参数：

```powershell
$env:ARCHDOC_CHROMIUM_FLAGS="--disable-gpu --use-gl=swiftshader --enable-unsafe-swiftshader --no-sandbox"
$env:ARCHDOC_RENDER_TIMEOUT="20"
python app\desktop.py
```

---

## 九、已知限制


1. `services/pipeline.py` 的增量模式目前每次仍全量重扫（分区结果未持久化到上一任务）。
2. `frontend` 的「重试本模块」按钮目前只提示，未接单区重跑 API。
3. `coverage.py` 的分母用「描述过的符号数」近似，真实实现应取自 `extractor` 的符号表。
4. `graphSvg()` 是简易分层布局，超大图（>60 节点）只画前 60 个。
5. 未做鉴权与多用户——按 SRS 5.6「个人或小团队使用的离线工具」定位。
