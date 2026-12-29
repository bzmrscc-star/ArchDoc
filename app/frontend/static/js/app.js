/* ArchDoc 前端逻辑
 *
 * 数据全部来自后端 API（经前端 Flask 代理转发），页面结构与样式沿用原型。
 * 本文件不包含任何分析逻辑，只做「取数据 + 渲染 + 事件」。
 */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const fmt = n => (n == null ? "—" : Number(n).toLocaleString("en-US"));
const fmtK = n => (n == null ? "—" : n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n));
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
}[c]));

/* 分段按钮取值：桌面 WebView 里原生 <select> 弹层渲染不稳定，统一用分段按钮 */
const segVal = (id, fallback = "") => {
  const el = document.getElementById(id);
  const on = el && el.querySelector("button.on");
  return on ? on.dataset.v : fallback;
};

const STATE = {
  view: "doc",
  taskId: null,
  status: null,        // /api/tasks/{id}
  zones: [],
  selectedZone: null,
  contraFilter: "all",
  graphMode: "g",
  graphScale: null,        // null = 适配窗口；数字 = 固定缩放比例
  graphCrossOnly: false,   // 只画跨列的边（骨架级视图）
  graphHighlight: null,    // G-4：从文档点符号跳转过来时高亮的节点
  running: false,
  pollTimer: null,
  source: "local",
  analyzed: false,
};

/* ------------------------------------------------------------------ */
/* API                                                                */
/* ------------------------------------------------------------------ */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.error || body.detail || detail;
      if (Array.isArray(detail)) {
        detail = detail.map(x => x.msg || JSON.stringify(x)).join("；");
      }
    } catch (_) { /* ignore */ }
    throw new Error(detail);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("json") ? res.json() : res.text();
}

/* ------------------------------------------------------------------ */
/* 提示                                                                */
/* ------------------------------------------------------------------ */
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.remove("show"), 2600);
}

/* ------------------------------------------------------------------ */
/* 空状态                                                              */
/* ------------------------------------------------------------------ */
function setEmpty(on) {
  STATE.analyzed = !on;
  $$(".view").forEach(v => v.classList.toggle("empty", on));
  ["cntMod", "cntContra", "cntCov", "cntCost"].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle("hide", on);
  });
  $("#btnIncr").disabled = on || STATE.running;
  $("#btnRun").textContent = on ? "开始分析" : "重新分析";
}

/* ------------------------------------------------------------------ */
/* 视图切换                                                            */
/* ------------------------------------------------------------------ */
function switchView(v) {
  STATE.view = v;
  $$("#tabbar .tab").forEach(b => b.classList.toggle("on", b.dataset.v === v));
  $$(".view").forEach(s => s.classList.toggle("on", s.dataset.v === v));
}

/* ------------------------------------------------------------------ */
/* 启动                                                                */
/* ------------------------------------------------------------------ */
async function bootstrap() {
  try {
    const health = await api("/api/health");
    $("#backendState").textContent = health.llmAvailable
      ? `后端已连接 · ${health.llmProvider}`
      : `后端已连接 · 模型未配置（仅静态分析）`;
  } catch (err) {
    $("#backendState").textContent = "后端未连接";
    setEmpty(true);
    return;
  }

  // 目录选择按钮只在桌面壳里可用（浏览器拿不到绝对路径）。
  // 注意：pywebview 是页面加载完成后才注入 window.pywebview.api 的，
  // 这里只做一次「尽力而为」的检查，真正的启用交给 pywebviewready 事件 + 重试。
  enableDesktopPickers();

  // 读取用户保存的模型 / API-Key 配置并填入设置浮层
  try {
    await loadLlmConfig();
  } catch (_) { /* 老版本后端没有该接口，忽略 */ }

  try {
    const p = await api("/api/paths");
    if (p && p.outputDir && !$("#pOutDir").value) $("#pOutDir").value = p.outputDir;
  } catch (_) { /* 老版本后端没有该接口，忽略 */ }

  // 不自动恢复上一次任务：每次打开软件都从空白开始，避免演示/交付时
  // 直接显示旧仓库的结果。历史任务仍保留在磁盘上，但需要新分析生成。
  setEmpty(true);
}

/* 桌面按钮状态：按钮始终可见，只是浏览器模式下点击会提示无法使用。
 * 之前这里是「检测不到桥就 hidden」，但 pywebview 注入桥的时机晚于脚本执行，
 * 结果按钮永久消失。改成默认可见 + 状态提示，不会再「不见」。 */
function setBackendState(cfg) {
  const el = $("#backendState");
  if (!cfg) { el.textContent = "后端未连接"; return; }
  el.textContent = cfg.offline
    ? `后端已连接 · ${cfg.provider}`
    : (cfg.apiKeyConfigured ? `后端已连接 · ${cfg.provider}` : "后端已连接 · 模型未配置（请填写 API-Key）");
}

async function loadLlmConfig() {
  const cfg = await api("/api/llm/config");
  STATE.llm = cfg;
  if ($("#llmBaseUrl")) $("#llmBaseUrl").value = cfg.baseUrl || "";
  if ($("#llmExploreModel")) $("#llmExploreModel").value = cfg.exploreModel || "";
  if ($("#llmReasonModel")) $("#llmReasonModel").value = cfg.reasonModel || "";
  if ($("#llmApiKey")) {
    $("#llmApiKey").value = "";
    $("#llmApiKey").placeholder = cfg.apiKeyConfigured ? "已配置，留空表示不修改" : "请输入 API-Key";
  }
  if ($("#llmApiState")) {
    $("#llmApiState").textContent = cfg.apiKeyConfigured ? "API-Key 已配置（不回显）" : "尚未配置 API-Key";
  }
  setBackendState(cfg);
  return cfg;
}

async function saveLlmConfig() {
  const payload = {
    baseUrl: ($("#llmBaseUrl").value || "").trim(),
    exploreModel: ($("#llmExploreModel").value || "").trim(),
    reasonModel: ($("#llmReasonModel").value || "").trim(),
  };
  const key = ($("#llmApiKey").value || "").trim();
  if (key) payload.apiKey = key;
  const cfg = await api("/api/llm/config", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  STATE.llm = cfg;
  $("#llmBaseUrl").value = cfg.baseUrl || "";
  $("#llmExploreModel").value = cfg.exploreModel || "";
  $("#llmReasonModel").value = cfg.reasonModel || "";
  $("#llmApiKey").value = "";
  $("#llmApiKey").placeholder = cfg.apiKeyConfigured ? "已配置，留空表示不修改" : "请输入 API-Key";
  $("#llmApiState").textContent = cfg.apiKeyConfigured ? "API-Key 已配置（不回显）" : "尚未配置 API-Key";
  setBackendState(cfg);
  $("#popLlm").classList.remove("on");
  toast("模型与 API-Key 已保存");
}

/* 目录选择按钮只在桌面壳里可用（浏览器拿不到绝对路径）。
 * 注意：pywebview 是页面加载完成后才注入 window.pywebview.api 的，
 * 这里只做一次「尽力而为」的检查，真正的启用交给 pywebviewready 事件 + 重试。
 * 之前这里是「检测不到桥就 hidden」，但 pywebview 注入桥的时机晚于脚本执行，
 * 结果按钮永久消失。改成默认可见 + 状态提示，不会再「不见」。 */
function syncRepoPicker() {
  const btn = $("#btnPickRepo");
  if (!btn) return;
  const bridge = window.pywebview && window.pywebview.api;
  const available = !!(bridge && typeof bridge.pick_directory === "function");
  const isGit = STATE.source === "git";
  btn.disabled = isGit;
  btn.classList.toggle("dim", !available || isGit);
  btn.title = isGit
    ? "Git 模式下请直接填写仓库地址"
    : available
      ? "选择代码库目录"
      : "浏览器模式无法弹出目录选择框，请手动输入绝对路径";
}

function enableDesktopPickers() {
  const bridge = window.pywebview && window.pywebview.api;
  const available = !!(bridge && typeof bridge.pick_directory === "function");
  const repoBtn = $("#btnPickRepo");
  const outBtn = $("#btnPickOut");
  syncRepoPicker();
  [repoBtn, outBtn].forEach(btn => {
    if (!btn) return;
    btn.hidden = false;
    if (btn.id === "btnPickRepo") return;
    btn.classList.toggle("dim", !available);
    btn.title = available
      ? "选择产物输出目录"
      : "浏览器模式无法弹出目录选择框，请手动输入绝对路径";
  });
  return available;
}

/* 桥可能晚于脚本执行才注入，用事件 + 定时重试兜底 */
function watchDesktopBridge() {
  if (enableDesktopPickers()) {
    console.log("[ArchDoc] 桌面桥已就绪，目录选择可用");
    return;
  }
  let tries = 0;
  const timer = setInterval(() => {
    tries += 1;
    if (enableDesktopPickers()) {
      clearInterval(timer);
      console.log("[ArchDoc] 桌面桥稍后就绪，目录选择已启用");
    } else if (tries >= 40) {   // 10 秒后放弃
      clearInterval(timer);
      console.log("[ArchDoc] 未检测到桌面桥，目录选择按钮保持隐藏（浏览器模式属正常）");
    }
  }, 250);
}

/* 目录选择：桌面模式调 Python 的原生对话框 */
async function pickDirectory(inputId, title) {
  if (!(window.pywebview && window.pywebview.api
        && typeof window.pywebview.api.pick_directory === "function")) {
    toast("浏览器模式无法弹出目录选择框，请手动输入绝对路径");
    return;
  }
  try {
    const res = await window.pywebview.api.pick_directory($(inputId).value || "");
    if (res && res.ok) {
      $(inputId).value = res.path;
      toast(`${title}：${res.path}`);
    } else if (res && res.error && res.error !== "用户取消") {
      toast("选择失败：" + res.error);
    }
  } catch (err) {
    toast("选择失败：" + err.message);
  }
}

/* ------------------------------------------------------------------ */
/* 发起分析                                                            */
/* ------------------------------------------------------------------ */
async function startAnalysis(mode = "full") {
  const repoPath = $("#repoInput").value.trim();
  if (!repoPath) { toast("请填写代码库路径或 Git 地址"); return; }

  // 没有 API-Key 时在发起任务前就拦住，而不是等后端跑到模型调用才失败。
  let cfg = STATE.llm;
  if (!cfg) {
    try {
      cfg = await loadLlmConfig();
    } catch (err) {
      toast("无法读取模型配置：" + err.message);
      return;
    }
  }
  const offline = $("#pOffline").checked;
  if (!offline && cfg && cfg.provider === "openai_compat" && !cfg.apiKeyConfigured) {
    $("#popParam").classList.remove("on");
    $("#popLlm").classList.add("on");
    if ($("#llmApiKey")) $("#llmApiKey").focus();
    toast("尚未配置 API-Key，请先在「模型/Key」中填写并保存");
    return;
  }

  $("#overlay").classList.add("on");
  $("#ovTitle").textContent = mode === "incremental" ? "正在增量更新" : "正在分析";
  $("#ovBody").innerHTML = `<div class="note" style="margin:0">正在初始化…</div>`;
  $("#ovFoot").textContent = "准备扫描目标仓库（只读访问）";

  try {
    const { taskId } = await api("/api/tasks", {
      method: "POST",
      body: JSON.stringify({
        repoPath,
        source: STATE.source,
        mode,
        options: {
          maxZoneTokens: Number($("#pToken").value) || 150000,
          concurrency: Number($("#pConc").value) || 4,
          offline: $("#pOffline").checked,
          outputDir: ($("#pOutDir").value || "").trim(),
        },
      }),
    });
    STATE.taskId = taskId;
    STATE.running = true;
    startPolling();
  } catch (err) {
    $("#overlay").classList.remove("on");
    toast("启动失败：" + err.message);
  }
}

/* ------------------------------------------------------------------ */
/* 轮询                                                                */
/* ------------------------------------------------------------------ */
function startPolling() {
  if (STATE.pollTimer) return;
  STATE.running = true;
  $("#btnRun").disabled = true;
  const tick = async () => {
    try {
      await refresh(false);
    } catch (err) {
      stopPolling();
      toast("获取状态失败：" + err.message);
      return;
    }
    const st = STATE.status;
    if (!st || !st.running) {
      stopPolling();
      $("#overlay").classList.remove("on");
      toast(st && st.status === "partial"
        ? "分析完成（部分失败）：存在未完成的模块区，可在模块分析中重试"
        : st && st.status === "done"
          ? "分析完成：架构文档、调用图、矛盾清单已生成"
          : st ? `任务结束：${st.status}` : "任务结束");
    }
  };
  tick();
  STATE.pollTimer = setInterval(tick, 1200);
}

function stopPolling() {
  if (STATE.pollTimer) clearInterval(STATE.pollTimer);
  STATE.pollTimer = null;
  STATE.running = false;
  $("#btnRun").disabled = false;
  $("#btnIncr").disabled = !STATE.analyzed;
}

/* ------------------------------------------------------------------ */
/* 拉取并渲染                                                          */
/* ------------------------------------------------------------------ */
async function refresh(full = true) {
  if (!STATE.taskId) return;
  const st = await api(`/api/tasks/${STATE.taskId}`);
  STATE.status = st;
  STATE.zones = st.zones || [];

  const done = st.status === "done" || st.status === "partial";
  setEmpty(!done && !st.running);
  renderOverlay(st);
  renderCounters(st);

  if (done) {
    const [doc, contra, cov, cost, graph] = await Promise.all([
      api(`/api/tasks/${STATE.taskId}/document`).catch(() => null),
      api(`/api/tasks/${STATE.taskId}/contradictions`).catch(() => []),
      api(`/api/tasks/${STATE.taskId}/coverage`).catch(() => null),
      api(`/api/tasks/${STATE.taskId}/cost`).catch(() => null),
      api(`/api/tasks/${STATE.taskId}/graph`).catch(() => null),
    ]);
    STATE.doc = doc;
    STATE.contra = contra || [];
    STATE.cov = cov;
    STATE.cost = cost;
    STATE.graph = graph;

    renderDoc();
    renderModList();
    renderModDetail();
    renderContra();
    renderCov();
    renderCost();
    renderGraph();
    markDocSymbols();      // G-4：给文档里的符号挂上跳转能力
  }
}

function renderCounters(st) {
  const set = (id, val) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = val;
    el.classList.toggle("hide", !STATE.analyzed);
  };
  set("cntMod", (st.counts && st.counts.zones) || (st.zoneIds || []).length);
  const open = (st.contradictions || []).filter(c => c.state !== "resolved").length;
  set("cntContra", open);
  set("cntCov", st.coverage ? (st.coverage.pct + "%") : "—");
  set("cntCost", st.cost ? ("¥" + st.cost.totals.yuan.toFixed(2)) : "—");
}

/* ------------------------------------------------------------------ */
/* 历史记录                                                            */
/* ------------------------------------------------------------------ */
function repoLabel(path) {
  const s = String(path || "").trim();
  if (/^https?:\/\//i.test(s)) {
    return s.replace(/\/+$/, "").split("/").pop().replace(/\.git$/i, "") || s;
  }
  return s.replace(/[\\/]+$/, "").split(/[\\/]/).pop() || s;
}

function histTime(ts) {
  if (!ts) return "—";
  const d = new Date(Number(ts) * 1000);
  const p = n => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

async function loadHistoryList() {
  const box = $("#histList");
  if (!box) return;
  box.innerHTML = `<div class="hist-empty">加载中…</div>`;
  try {
    const all = await api("/api/tasks?limit=50");
    const tasks = (all || []).filter(t => t.status === "done" || t.status === "partial").slice(0, 30);
    if (!tasks.length) {
      box.innerHTML = `<div class="hist-empty">暂无已完成的历史任务</div>`;
      return;
    }
    box.innerHTML = tasks.map(t => {
      const c = t.counts || {};
      const zones = Number(c.zones ?? t.zoneIds?.length ?? 0);
      const cov = Number(c.coveragePct ?? 0);
      const cost = Number(c.costYuan ?? 0);
      const current = t.id === STATE.taskId ? `<span class="hist-current">当前</span>` : "";
      const tag = t.status === "partial"
        ? `<span class="hist-tag partial">部分完成</span>`
        : `<span class="hist-tag">完成</span>`;
      return `<div class="hist-item">
        <div class="hist-main">
          <div class="hist-name" title="${esc(t.repoPath || "")}">${esc(repoLabel(t.repoPath))}</div>
          <div class="hist-meta">${esc(histTime(t.createdAt))} · ${zones} 区 · 覆盖 ${cov.toFixed(1)}% · ¥${cost.toFixed(2)}</div>
        </div>
        ${tag}${current}
        <button class="btn sm" data-hid="${esc(t.id)}">载入</button>
        <button class="btn sm hist-del" data-del="${esc(t.id)}" title="删除该历史记录">删除</button>
      </div>`;
    }).join("");
  } catch (err) {
    box.innerHTML = `<div class="hist-empty">读取历史失败：${esc(err.message)}</div>`;
  }
}

async function loadHistoryTask(taskId, source = "history") {
  if (!taskId) return;
  if (STATE.running) {
    toast("当前任务正在分析，等结束后再载入历史记录");
    return;
  }
  $("#popHistory").classList.remove("on");
  $("#overlay").classList.remove("on");
  stopPolling();

  STATE.taskId = taskId;
  STATE.status = null;
  STATE.zones = [];
  STATE.selectedZone = null;
  STATE.zoneDetail = null;
  STATE.doc = null;
  STATE.contra = [];
  STATE.cov = null;
  STATE.cost = null;
  STATE.graph = null;
  STATE.graphHighlight = null;
  STATE.graphMode = "g";
  STATE.graphScale = null;
  setEmpty(true);

  try {
    await refresh(true);
    if (STATE.status && STATE.status.running) startPolling();
    switchView("doc");
    toast(source === "output" ? "已从 output 目录载入历史记录" : "已载入历史记录");
  } catch (err) {
    toast("载入历史失败：" + err.message);
  }
}

async function loadHistoryOutput() {
  const path = ($("#histOutPath").value || "").trim();
  if (!path) { toast("请填写历史 output 目录"); return; }
  const btn = $("#btnLoadOutput");
  btn.disabled = true;
  btn.textContent = "读取中…";
  try {
    const res = await api("/api/history/load-output", {
      method: "POST",
      body: JSON.stringify({ path }),
    });
    await loadHistoryTask(res.taskId, "output");
  } catch (err) {
    toast("载入 output 失败：" + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "载入";
  }
}

let _histDeleteTaskId = null;

function closeDeleteDialog() {
  $("#delModal").classList.remove("on");
  _histDeleteTaskId = null;
}

async function openDeleteDialog(taskId) {
  let st;
  try {
    st = await api(`/api/tasks/${taskId}`);
  } catch (err) {
    toast("读取历史任务失败：" + err.message);
    return;
  }
  _histDeleteTaskId = taskId;
  $("#delTaskName").textContent = repoLabel(st.repoPath || (st.repo && st.repo.root) || "") || taskId;
  const zones = (st.counts && st.counts.zones) || (st.zones || []).length;
  $("#delTaskMeta").textContent =
    `任务 ${taskId} · ${st.status || ""} · ${zones} 个模块区 · ` +
    `${st.repoSource === "git" ? "Git 仓库" : "本地目录"}`;
  const isLocal = (st.repoSource || (st.repo && st.repo.source) || "local") !== "git";
  const sourcePath = (st.repo && st.repo.root) || (isLocal ? st.repoPath : "") || "";
  const row = $("#delSourceRow");
  const chk = $("#delSource");
  chk.checked = false;
  if (isLocal && sourcePath) {
    row.style.display = "block";
    $("#delSourcePath").textContent = sourcePath;
    $("#delHint").textContent = "不勾选时仅删除历史记录；勾选后会同时删除上面的源文件夹，操作不可恢复。";
  } else {
    row.style.display = "none";
    $("#delHint").textContent = isLocal
      ? "该任务没有记录源文件夹，将只删除历史记录。"
      : "源为 Git 仓库（临时克隆在分析结束后已清理），无需删除源文件夹。";
  }
  $("#delModal").classList.add("on");
}

async function confirmHistoryDelete() {
  const taskId = _histDeleteTaskId;
  if (!taskId) return;
  const btn = $("#btnDelConfirm");
  const withSource = $("#delSource").checked;
  btn.disabled = true;
  btn.textContent = "删除中…";
  try {
    const res = await api(
      `/api/tasks/${encodeURIComponent(taskId)}?deleteSource=${withSource ? "true" : "false"}`,
      { method: "DELETE" });
    const wasCurrent = taskId === STATE.taskId;
    closeDeleteDialog();
    toast(res.message || "历史记录已删除");
    if (wasCurrent) {
      setTimeout(() => location.reload(), 600);
      return;
    }
    $("#popHistory").classList.add("on");
    await loadHistoryList();
  } catch (err) {
    toast("删除失败：" + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "确认删除";
  }
}

/* ------------------------------------------------------------------ */
/* 分析中遮罩                                                          */
/* ------------------------------------------------------------------ */
function renderOverlay(st) {
  const stages = st.stages || [];
  const doneCount = stages.filter(s => ["done", "warn", "cache", "skipped"].includes(s.state)).length;
  const running = stages.find(s => s.state === "running") || stages[doneCount];
  $("#ovStage").textContent = running
    ? `阶段 ${Math.min(doneCount + 1, 7)} / 7 · ${running.label}`
    : `阶段 ${doneCount} / 7`;

  const zones = st.zones || [];
  if (zones.length) {
    $("#ovBody").innerHTML = zones.map((z, idx) => {
      const state = z.status === "done" ? "done"
        : z.status === "partial" || z.status === "skipped" ? "failed"
          : z.status === "cached" ? "cache" : "run";
      const label = { done: "完成", failed: "失败", cache: "缓存", run: "运行" }[state];
      const pct = state === "done" || state === "cache" ? 100 : state === "failed" ? 60 : 40;
      return `<div class="ov-row">
        <div class="nm">模块 ${idx + 1} · ${esc(z.name)}</div>
        <div class="st ${state}">${label}</div>
        <div class="st">${fmtK(z.tokens)}</div>
        <div class="ov-bar"><i class="${state}" style="width:${pct}%"></i></div>
      </div>`;
    }).join("");
  } else if (running) {
    $("#ovBody").innerHTML = `<div class="note" style="margin:0">${esc(running.detail || "处理中…")}</div>`;
  }
  $("#ovFoot").textContent = (running && running.detail) || "各模块区按包边界切分，逐区并行探索";
}

/* ------------------------------------------------------------------ */
/* 架构文档                                                            */
/* ------------------------------------------------------------------ */
function renderDoc() {  const doc = STATE.doc;
  const cov = STATE.cov;
  const body = $("#docBody");
  body.dataset.marked = "";       // 切换历史任务后允许重新给符号挂跳转
  if (cov) {
    $("#covTxt").textContent = `${fmt(cov.describedSymbols)} / ${fmt(cov.totalSymbols)}`;
    $("#covPct").textContent = cov.pct.toFixed(1) + "%";
    $("#covBar").style.width = Math.min(cov.pct, 100) + "%";
  }
  if (!doc || !doc.sections) {
    body.innerHTML = `<div class="doc-title">架构文档</div>
      <div class="doc-sub">文档尚未生成</div>`;
    $("#tocList").innerHTML = "";
    return;
  }

  const meta = doc.meta || {};
  body.innerHTML = `
    <div class="doc-title">${esc(doc.title || "架构文档")}</div>
    <div class="doc-sub">${esc(meta.repo || "")} · ${fmt(meta.lines)} 行 ·
      ${meta.zones || 0} 个模块区 · 生成于 ${esc(meta.generatedAt || "—")}</div>
    ${doc.sections.map((sec, i) => `
      <section class="doc-sec" id="sec-${esc(sec.id)}">
        <h2>${i + 1}&nbsp;&nbsp;${esc(sec.title)}<span class="chev">▾</span></h2>
        <div class="sec-body">${(sec.blocks || []).map(blockHtml).join("")}</div>
      </section>`).join("")}`;

  $("#tocList").innerHTML = doc.sections.map((sec, i) =>
    `<a data-t="sec-${esc(sec.id)}" class="${i === 0 ? "on" : ""}">${i + 1}. ${esc(sec.title)}</a>`
  ).join("");

  $$("#tocList a").forEach(a => a.onclick = () => {
    const el = document.getElementById(a.dataset.t);
    if (el) el.scrollIntoView({ block: "start", behavior: "smooth" });
    $$("#tocList a").forEach(x => x.classList.toggle("on", x === a));
  });
  $$(".doc-sec > h2").forEach(h => h.onclick = () => h.parentElement.classList.toggle("collapsed"));

  // 文档整体重渲染后，旧的搜索高亮已经不存在了，
  // 输入框里的文字也要一并清掉，否则会误以为「高亮还在但看不见」。
  const searchInput = $("#docSearch");
  if (searchInput) searchInput.value = "";
  const clearBtn = $("#btnClearSearch");
  if (clearBtn) clearBtn.hidden = true;

  $("#outHint").textContent = STATE.status && STATE.status.status === "partial"
    ? "输出目录 output/ · 文档已标注缺口"
    : "输出目录 output/ · architecture.docx";
}

function blockHtml(b) {
  switch (b.type) {
    case "paragraph":
      return `<p>${esc(b.text)}</p>`;
    case "note":
      return `<p><span class="tag warn">说明</span> ${esc(b.text)}</p>`;
    case "list":
      return `<ul class="path-list">${(b.items || []).map(it => `<li>${esc(it)}</li>`).join("")}</ul>`;
    case "table":
      return `<table><thead><tr>${(b.headers || []).map(hh => `<th>${esc(hh)}</th>`).join("")}</tr></thead>
        <tbody>${(b.rows || []).map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
    default:
      return "";
  }
}

/* ------------------------------------------------------------------ */
/* G-4：文档里的符号可点击，跳转到调用图并高亮                            */
/* ------------------------------------------------------------------ */
function escapeRe(s) {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function markDocSymbols() {
  const root = $("#docBody");
  const g = STATE.graph;
  if (!root || !g || !(g.nodes || []).length) return 0;
  if (root.dataset.marked === "1") return 0;

  // 调用图节点现在是文件路径；优先使用后端给出的 symbolIndex（符号名 → 文件），
  // 让文档里的符号点击后高亮它所在的文件节点。旧数据仍保留符号级回退逻辑。
  const lookup = new Map();
  const nodeSet = new Set(g.nodes || []);
  if (g.symbolIndex && Object.keys(g.symbolIndex).length) {
    for (const [name, file] of Object.entries(g.symbolIndex)) {
      if (!name || name.length < 4 || !nodeSet.has(file)) continue;
      if (!lookup.has(name)) lookup.set(name, file);
    }
  } else {
    for (const n of g.nodes) {
      const leaf = String(n).split(".").pop() || "";
      if (leaf.length < 4) continue;
      if (!lookup.has(leaf)) lookup.set(leaf, n);
    }
  }
  if (!lookup.size) return 0;

  const names = [...lookup.keys()].sort((a, b) => b.length - a.length);
  const pattern = new RegExp("\\b(" + names.map(escapeRe).join("|") + ")\\b", "g");

  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const textNodes = [];
  while (walker.nextNode()) textNodes.push(walker.currentNode);

  let count = 0;
  for (const node of textNodes) {
    const text = node.textContent || "";
    if (text.length < 4) continue;
    const parent = node.parentElement;
    if (parent && parent.classList.contains("sym")) continue;

    pattern.lastIndex = 0;
    if (!pattern.test(text)) continue;
    pattern.lastIndex = 0;

    const frag = document.createDocumentFragment();
    let last = 0;
    let m;
    while ((m = pattern.exec(text)) !== null) {
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
      const span = document.createElement("span");
      span.className = "sym";
      span.dataset.sym = lookup.get(m[1]) || "";
      span.title = "在调用图中定位";
      span.textContent = m[1];
      frag.appendChild(span);
      last = m.index + m[1].length;
      count++;
    }
    if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
    node.parentNode.replaceChild(frag, node);
  }
  root.dataset.marked = "1";
  return count;
}

function jumpToSymbol(nodeId) {
  const g = STATE.graph;
  if (!g || !(g.nodes || []).includes(nodeId)) {
    toast("该符号不在调用图中（可能属于未完成探索的模块区，或未形成调用边）");
    return;
  }
  STATE.graphHighlight = nodeId;
  STATE.graphMode = "g";
  switchView("graph");
  renderGraph();
  const label = String(nodeId).split(/[\\/]/).pop();
  toast(`已在调用图中高亮：${label}`);
}

/* ------------------------------------------------------------------ */
/* 模块分析                                                            */
/* ------------------------------------------------------------------ */
function renderModList() {
  const zones = STATE.zones || [];
  $("#modCount").textContent = zones.length + " 个";
  if (!zones.length) {
    $("#modList").innerHTML = `<div class="empty-note">尚无模块区</div>`;
    return;
  }
  if (!STATE.selectedZone) STATE.selectedZone = zones[0].id;

  $("#modList").innerHTML = zones.map((z, idx) => {
    const failed = z.status === "partial" || z.status === "skipped";
    const dot = failed ? "failed" : z.status === "oversized" ? "pending" : "";
    const pct = z.status === "oversized" ? "超限" : failed ? "失败" : "100%";
    return `<div class="mrow ${STATE.selectedZone === z.id ? "on" : ""}" data-id="${esc(z.id)}">
      <div class="mrow-n"><i class="${dot}"></i>模块 ${idx + 1} · ${esc(z.name)}</div>
      <div class="pct">${pct}</div>
      <div class="mrow-m">${fmt(z.lines)} 行 · ${z.files.length} 文件 · ${fmtK(z.tokens)} tok</div>
    </div>`;
  }).join("");

  $$("#modList .mrow").forEach(el => el.onclick = async () => {
    STATE.selectedZone = el.dataset.id;
    renderModList();
    await loadZoneDetail(el.dataset.id);
  });
}

async function loadZoneDetail(zoneId) {
  if (!STATE.taskId || !zoneId) return;
  try {
    const data = await api(`/api/tasks/${STATE.taskId}/zones/${zoneId}`);
    STATE.zoneDetail = data;
    renderModDetail();
  } catch (err) {
    toast("读取模块区失败：" + err.message);
  }
}

/* 调用边归属判定：优先用文件/静态符号索引，再按模块区前缀兜底。
   返回模块对象 {no, zone, files}，找不到时返回 null（外部/第三方）。 */
function buildEdgeScopeResolver(zone, desc, graph, orderedZones) {
  const zoneFiles = new Set(zone.files || []);
  const symbolIndex = (graph && graph.symbolIndex) || {};
  const hasSymbolIndex = Object.keys(symbolIndex).length > 0;
  const localNames = new Set();

  const addLocal = (name) => {
    const s = String(name || "").trim();
    if (!s) return;
    localNames.add(s);
    const tail = s.split(".").pop();
    if (tail) localNames.add(tail);
  };
  (desc.abstractions || []).forEach(a => addLocal(a.name));
  (desc.apis || []).forEach(a => {
    const sig = String(a.signature || "");
    if (!sig) return;
    const head = sig.split("->")[0].trim();
    const beforeParen = head.split("(")[0].replace(/:.*$/, "").trim();
    if (beforeParen) addLocal(beforeParen);
    const afterCall = head.match(/\)\s*\.\s*([\w$]+)/);
    if (afterCall) addLocal(afterCall[1]);
  });

  const modules = (orderedZones || []).map((z, idx) => ({
    no: idx + 1,
    zone: z,
    files: new Set(z.files || []),
  }));
  const currentModule = modules.find(m => m.zone.id === zone.id) || {
    no: Math.max(1, (orderedZones || []).findIndex(z => z.id === zone.id) + 1),
    zone,
    files: zoneFiles,
  };

  const prefixesOf = (name) => {
    const out = [];
    const s = String(name || "").trim();
    if (!s) return out;
    const noHash = s.replace(/#\d+$/, "");
    [s, noHash].forEach(x => {
      if (!x) return;
      out.push(x);
      out.push(x.replace(/\//g, "."));
      const parts = x.split("/").filter(Boolean);
      if (parts.length > 1) out.push(parts.slice(1).join("."));
    });
    return out;
  };
  const prefixEntries = [];
  modules.forEach(m => {
    prefixesOf(m.zone.name).forEach(prefix => prefixEntries.push({ prefix, module: m }));
  });
  prefixEntries.sort((a, b) => b.prefix.length - a.prefix.length);

  const resolveFile = (symbol) => {
    const s = String(symbol || "").trim();
    if (!s) return null;
    if (symbolIndex[s]) return symbolIndex[s];
    const noCall = s.replace(/\(.*$/, "").trim();
    if (symbolIndex[noCall]) return symbolIndex[noCall];
    const tail = noCall.split(".").pop();
    return tail && symbolIndex[tail] ? symbolIndex[tail] : null;
  };
  const moduleForZoneId = (id) => modules.find(m => m.zone.id === id) || null;
  const moduleForFile = (file) => {
    if (!file) return null;
    const matches = modules.filter(m => m.files.has(file));
    if (!matches.length) return null;
    return matches.find(m => m.zone.id === zone.id) || matches[0];
  };
  const moduleForPrefix = (symbol) => {
    const s = String(symbol || "");
    if (!s) return null;
    for (const item of prefixEntries) {
      if (s === item.prefix || s.startsWith(item.prefix + ".")
          || s.startsWith(item.prefix + "/")) {
        return item.module;
      }
    }
    return null;
  };
  const localMatch = (symbol) => {
    const s = String(symbol || "");
    if (!s) return false;
    const noCall = s.replace(/\(.*$/, "").trim();
    return localNames.has(s) || localNames.has(noCall)
      || localNames.has(noCall.split(".").pop());
  };
  const moduleForSymbol = (symbol) => {
    const file = resolveFile(symbol);
    if (file) {
      const byFile = moduleForFile(file);
      if (byFile) return byFile;
    }
    const byPrefix = moduleForPrefix(symbol);
    if (byPrefix) return byPrefix;
    if (!hasSymbolIndex && localMatch(symbol)) return currentModule;
    return null;
  };
  const moduleForCaller = (edge) => {
    const byZone = edge && edge.zone ? moduleForZoneId(edge.zone) : null;
    if (byZone) return byZone;
    const byFile = edge ? moduleForFile(edge.evidenceFile) : null;
    if (byFile) return byFile;
    const bySymbol = edge ? moduleForSymbol(edge.caller) : null;
    return bySymbol || currentModule;
  };

  return {
    callerModule: moduleForCaller,
    calleeModule: moduleForSymbol,
    callerInZone: (edge) => {
      const m = moduleForCaller(edge);
      return !!m && m.zone.id === zone.id;
    },
    calleeInZone: (symbol) => {
      const m = moduleForSymbol(symbol);
      return !!m && m.zone.id === zone.id;
    },
  };
}

function renderModDetail() {
  const detail = STATE.zoneDetail;
  const zone = detail && detail.zone;
  if (!zone) {
    const zones = STATE.zones || [];
    const z = zones.find(x => x.id === STATE.selectedZone);
    if (!z) { $("#modDetail").innerHTML = ""; return; }
    const zNo = zones.findIndex(x => x.id === z.id) + 1;
    $("#modDetail").innerHTML = `<div class="mod-hd"><div class="mod-title">${zNo ? `模块 ${zNo} · ` : ""}${esc(z.name)}</div>
      <div class="mod-stats"><span>代码规模 <b>${fmt(z.lines)}</b> 行</span>
      <span>文件 <b>${z.files.length}</b> 个</span>
      <span>探索 token <b>${fmtK(z.tokens)}</b></span></div></div>
      <div class="mod-body"><div class="note">正在读取该模块区的描述…</div></div>`;
    return;
  }

  const desc = detail.description || {};
  const failed = zone.status === "partial" || zone.status === "skipped";
  const abstractions = desc.abstractions || [];
  const apis = desc.apis || [];
  const edges = desc.callEdges || [];
  const unsure = desc.uncertain || [];

  const failHtml = failed ? `<div class="note warn" style="margin-top:12px">
      <b>${esc(zone.note || "该模块区未完成探索")}</b>
      <div class="act">
        <button class="btn sm" id="btnRetryZone">重试本模块</button>
        <span style="font-size:11px;color:var(--muted)">重试只影响该模块区，其余区复用缓存</span>
      </div></div>` : "";

  const zones = STATE.zones || [];
  const zoneNo = zones.findIndex(x => x.id === zone.id) + 1;
  const edgeModTag = (m) => !m
    ? `<span class="tag" title="第三方依赖，或未被模块区收录的生成文件/符号">外部/未归入</span>`
    : `<span class="tag blue" title="${esc(m.zone.name)}">模块 ${m.no || "?"}</span>`;
  const edgeScope = buildEdgeScopeResolver(zone, desc, STATE.graph, zones);
  const edgeRows = edges.map(e => {
    const callerMod = edgeScope.callerModule(e) || { no: zoneNo || "?", zone };
    const calleeMod = edgeScope.calleeModule(e.callee);
    return `<tr>
      <td><div class="edge-mod">${esc(shortMod(e.caller))} ${edgeModTag(callerMod)}</div>
        <div class="edge-file">${esc(e.caller)}</div></td>
      <td class="arw">→</td>
      <td><div class="edge-mod">${esc(shortMod(e.callee))} ${edgeModTag(calleeMod)}</div>
        <div class="edge-file">${esc(e.callee)}</div></td>
      <td>${esc(e.type)}</td>
      <td><span class="ev">L${e.evidenceLine || 0}</span></td>
    </tr>`;
  }).join("");

  // P-04：跨区接口契约边（静态调用图看不到的前后端链路）
  const httpEdges = (zone.crossZoneCalls || []).filter(e => e.kind === "http");

  $("#modDetail").innerHTML = `
    <div class="mod-hd">
      <div class="mod-title">${zoneNo ? `模块 ${zoneNo} · ` : ""}${esc(zone.name)}
        ${failed ? `<span class="tag bad">部分失败</span>` : `<span class="tag ok">已校验</span>`}
      </div>
      <div class="mod-stats">
        <span>代码规模 <b>${fmt(zone.lines)}</b> 行</span>
        <span>文件 <b>${zone.files.length}</b> 个</span>
        <span>导出符号 <b>${abstractions.length + apis.length}</b></span>
        <span>探索 token <b>${fmtK(zone.tokens)}</b></span>
        <span>指纹 <b class="mono">${esc((zone.fingerprint || "").slice(0, 8))}</b></span>
      </div>
    </div>
    <div class="mod-body">
      ${failHtml}
      <div class="msec"><h3>模块职责</h3><p>${esc(desc.duty || "（无描述）")}</p></div>
      <div class="msec"><h3>关键抽象</h3>
        ${abstractions.length ? `<div class="abs">${abstractions.map(a => `
          <div class="abs-it"><div class="abs-n">${esc(a.name)}</div>
          <div class="abs-d">${esc(a.duty || "")}</div></div>`).join("")}</div>`
        : `<div class="note">未产出关键抽象</div>`}
      </div>
      <div class="msec"><h3>对外接口</h3>
        ${apis.length ? `<ul class="mono-list">${apis.map(a => `<li>${esc(a.signature)}<div class="edge-file">来源：${esc(a.file || "未知文件")} <span class="ev">L${a.line || 0}</span></div></li>`).join("")}</ul>`
        : `<div class="note">未产出对外接口</div>`}
      </div>
      <div class="msec"><h3>包含的代码 <span class="badge">${zone.files.length} 文件 · ${fmt(zone.lines)} 行</span></h3>
        <ul class="mono-list">${zone.files.slice(0, 40).map(f => `<li>${esc(f)}</li>`).join("")}</ul>
        ${zone.files.length > 40 ? `<div class="edge-note">仅列出前 40 个文件，完整清单见 output/zones.json</div>` : ""}
      </div>
      <div class="msec"><h3>调用边</h3>
        ${edges.length ? `<div class="edge-note">箭头方向为调用方向；标签标出该端符号所属的来源模块，「外部/未归入」表示第三方依赖或未被模块区收录的符号。</div>
        <table class="t"><thead><tr><th style="width:40%">调用方</th><th style="width:40px"></th>
        <th style="width:40%">被调用方</th><th style="width:78px">调用类型</th><th style="width:62px">证据</th></tr></thead>
        <tbody>${edgeRows}</tbody></table>` : `<div class="note">本区尚未产出调用边</div>`}
      </div>
      ${httpEdges.length ? `<div class="msec"><h3>跨区接口契约 <span class="badge">${httpEdges.length} 条</span></h3>
        <div class="edge-note">前后端通过 HTTP 交互，静态调用图看不到，这里由 URL 级对账补出。</div>
        <table class="t"><thead><tr><th style="width:120px">方法</th><th>路径</th>
        <th style="width:34%">另一端</th><th style="width:70px">证据</th></tr></thead><tbody>
        ${httpEdges.map(e => `<tr>
          <td><span class="tag blue">${esc(e.method || "")}</span></td>
          <td class="p">${esc(e.path || "")}</td>
          <td class="p">${esc(e.to || "")}<div class="edge-file">${esc(e.symbol || "")}</div></td>
          <td><span class="ev">${esc(e.evidence || "")}</span></td></tr>`).join("")}
        </tbody></table></div>` : ""}
      ${unsure.length ? `<div class="msec"><h3>不确定事项</h3>
        ${unsure.map(u => `<div class="note warn" style="margin-bottom:6px">
          <b>${esc(u.subject)}</b>：${esc(u.reason)}</div>`).join("")}</div>` : ""}
    </div>`;

  const btn = $("#btnRetryZone");
  if (btn) btn.onclick = () => retryZone(zone.id);
}

function shortMod(symbol) {
  const parts = String(symbol || "").split(".");
  return parts.length > 2 ? parts.slice(0, -1).join(".") : (parts[0] || "");
}

async function retryZone(zoneId) {
  if (!STATE.taskId) { toast("没有可重试的任务"); return; }
  if (STATE.running) { toast("任务运行中，请稍候"); return; }
  try {
    const chk = await api(`/api/tasks/${STATE.taskId}/zones/${zoneId}/retry-check`);
    if (!chk.retryable) {
      toast(`该模块区当前状态为「${chk.status}」，无需重试`);
      return;
    }
    $("#overlay").classList.add("on");
    $("#ovTitle").textContent = "重试模块区";
    $("#ovStage").textContent = "阶段 4 / 7 · 并行模块探索";
    $("#ovFoot").textContent = `仅重跑 ${chk.name}，其余模块区复用已有结果`;
    $("#ovBody").innerHTML = `<div class="ov-row" style="grid-template-columns:1fr 70px 64px">
        <div class="nm">${esc(chk.name)}</div><div class="st run">运行</div><div class="st"></div>
        <div class="ov-bar"><i style="width:40%"></i></div></div>`;

    await api(`/api/tasks/${STATE.taskId}/zones/${zoneId}/retry`, { method: "POST" });
    startPolling();
  } catch (err) {
    $("#overlay").classList.remove("on");
    toast("重试失败：" + err.message);
  }
}

/* ------------------------------------------------------------------ */
/* 矛盾清单                                                            */
/* ------------------------------------------------------------------ */
function renderContra() {
  const items = STATE.contra || [];
  const counts = { all: items.length, resolved: 0, pending: 0, retry: 0 };
  items.forEach(c => { counts[c.state] = (counts[c.state] || 0) + 1; });

  $$("#cfilters .f").forEach(b => {
    b.classList.toggle("on", b.dataset.f === STATE.contraFilter);
    const n = b.querySelector(".n");
    if (n) n.textContent = counts[b.dataset.f] ?? 0;
  });
  $("#cntContra").textContent = (counts.pending || 0) + (counts.retry || 0);

  const list = STATE.contraFilter === "all"
    ? items : items.filter(c => c.state === STATE.contraFilter);

  if (!list.length) {
    $("#cList").innerHTML = `<div class="note">${items.length
      ? "该分组下暂无条目" : "对账阶段检出互斥矛盾后在此列出。"}</div>`;
    return;
  }

  const label = { resolved: "已裁决", pending: "待人工复核", retry: "待重试" };
  const kindLabel = {
    mutex_call: "互斥调用边", conflict_duty: "冲突职责描述",
    orphan: "孤立节点", missing_edge: "遗漏调用边",
  };

  $("#cList").innerHTML = list.map(c => `
    <div class="ct" data-id="${esc(c.id)}">
      <div class="ct-hd">
        <span class="ct-dot ${c.state}"></span>
        <span class="ct-id">${esc(c.id)}</span>
        <span class="ct-type">${esc(kindLabel[c.kind] || c.kind)}</span>
        <span class="ct-ti">${esc(c.title)}</span>
        <span class="ct-mod">${esc((c.zones || []).join(", ") || "—")}</span>
        <span class="ct-st ${c.state}">${label[c.state] || c.state}</span>
      </div>
      <div class="ct-bd">
        <div class="claim"><div class="claim-k">主张 A</div>
          <div>${esc(c.partyA)} <span class="ev">${esc(c.partyAEvidence || "—")}</span></div></div>
        <div class="claim"><div class="claim-k">主张 B</div>
          <div>${esc(c.partyB)} <span class="ev">${esc(c.partyBEvidence || "—")}</span></div></div>
        <div class="verdict ${c.state}"><b>${esc(c.verdict || "未裁决")}</b> — ${esc(c.reason || "")}</div>
      </div>
    </div>`).join("");

  $$("#cList .ct").forEach(el => el.onclick = () => {
    el.classList.toggle("open");
  });
}

/* ------------------------------------------------------------------ */
/* 覆盖率与缺口                                                        */
/* ------------------------------------------------------------------ */
function renderCov() {
  const cov = STATE.cov;
  if (!cov) return;
  $("#covBadge").textContent = `${fmt(cov.describedSymbols)} / ${fmt(cov.totalSymbols)} · ${cov.pct.toFixed(1)}%`;
  $("#covBars").innerHTML = (cov.perZone || []).map(z => {
    const pct = Math.min(100, z.pct || 0);
    return `<div class="bar-row">
      <div class="nm">${esc(z.zoneName)}</div>
      <div class="bar"><i class="${pct < 90 ? "warn" : ""}" style="width:${pct}%"></i></div>
      <div class="vv">${z.described} / ${z.total} · ${pct.toFixed(1)}%</div>
    </div>`;
  }).join("") || `<div class="note">暂无数据</div>`;

  const groups = cov.gapGroups || [];
  $("#gapBadge").textContent = groups.length + " 类";
  $("#gapGroups").innerHTML = groups.map((g, i) => `
    <div class="gap-group">
      <div class="gap-hd"><span class="gap-no">${i + 1}</span>
        <span class="gap-t">${esc(g.label)}</span>
        <span class="gap-c">${fmt(g.count)}</span></div>
      <div class="gap-d">${esc(g.detail || defaultGapDetail(g.cause))}</div>
      ${(g.items && g.items.length) ? `<table class="t"><thead><tr>
        <th>对象</th><th style="width:130px">数值</th><th style="width:46%">原因</th></tr></thead><tbody>
        ${g.items.slice(0, 20).map(it => `<tr>
          <td class="p">${esc(it.path || it.zone || it.file || "—")}
            ${it.path && (it.zone || it.file) ? `<div class="edge-file">${esc(it.zone || it.file)}</div>` : ""}</td>
          <td class="n">${it.tokens != null ? fmt(it.tokens) : (it.files != null ? fmt(it.files) : (it.count != null ? fmt(it.count) : "—"))}</td>
          <td>${esc(it.reason || "")}</td></tr>`).join("")}
        </tbody></table>` : ""}
    </div>`).join("") || `<div class="note">无缺口</div>`;
}

function defaultGapDetail(cause) {
  return {
    failed_zone: "契约校验未通过的模块区，可通过重试补齐，不涉及人工判断。",
    oversized: "单区超预算且已拆至文件粒度，需调高预算或排除该目录。",
    external_ref: "引用指向 JDK 或第三方依赖，属预期缺口，不影响结论。",
    unclaimed_dir: "目录未被任何模块区认领，通常是忽略规则导致。",
    undescribed: "符号被索引到但没有模块区给出职责描述。",
  }[cause] || "";
}

/* ------------------------------------------------------------------ */
/* 调用图                                                              */
/* ------------------------------------------------------------------ */
function renderGraph() {
  const mode = STATE.graphMode;
  $$("#gTabs .gt").forEach(b => b.classList.toggle("on", b.dataset.p === mode));
  const stage = $("#graphStage");
  const g = STATE.graph;

  if (!g) {
    stage.innerHTML = `<div class="graph-canvas"><div class="note">调用图尚未生成</div></div>`;
    return;
  }

  const nodes = g.nodes || [];
  const edges = g.edges || [];
  $("#graphBadge").textContent = `${fmt(nodes.length)} 节点 · ${fmt(edges.length)} 边`;
  if (mode === "json") {
    stage.innerHTML = `<pre class="graph-pre"></pre>`;
    stage.firstChild.textContent = JSON.stringify(g, null, 2).slice(0, 200000);
    return;
  }
  if (mode === "dot") {
    const lines = ["digraph callgraph {", "  rankdir=LR;"];
    edges.forEach(e => lines.push(`  "${e.from}" -> "${e.to}";`));
    lines.push("}");
    stage.innerHTML = `<pre class="graph-pre"></pre>`;
    stage.firstChild.textContent = lines.join("\n");
    return;
  }
  if (mode === "stat") {
    const zoneCount = (g.zones || []).length;
    stage.innerHTML = `<div class="gstat"><table class="t">
      <thead><tr><th style="width:220px">指标</th><th style="width:150px">数值</th><th>说明</th></tr></thead>
      <tbody>
        <tr><td>节点</td><td class="n">${fmt(nodes.length)}</td><td>去重后的文件级节点</td></tr>
        <tr><td>调用边</td><td class="n">${fmt(edges.length)}</td><td>同一对文件只保留一条调用边</td></tr>
        <tr><td>模块区</td><td class="n">${zoneCount}</td><td>分区结果</td></tr>
        <tr><td>未解析引用</td><td class="n">${fmt((g.unresolved || []).length)}</td><td>指向分析范围外或无法消歧</td></tr>
      </tbody></table></div>`;
    return;
  }

  stage.innerHTML = `<div class="graph-canvas">${graphSvg(
    nodes, edges,
    (g.zones && g.zones.length) ? g.zones : (STATE.zones || []))}</div>`;
  applyGraphZoom();
  updateZoomButtons();
}

function updateZoomButtons() {
  $$("#gZoom .gt").forEach(b => {
    const z = b.dataset.z;
    let on = false;
    if (z === "fit") on = STATE.graphScale === null;
    else if (z === "1") on = STATE.graphScale === 1;
    else if (z === "cross") on = STATE.graphCrossOnly;
    b.classList.toggle("on", on);
  });
}

function graphSvg(nodes, edges, zones) {
  /* 自适应布局：
   *   节点少（≤ 18）→ 按模块区排成一列一列的窄网格，边短、可读
   *   节点多        → 自动增加列数、缩小间距，并只保留度数最高的前 N 个节点
   * 同时支持「仅跨列」简化：只画跨越不同列的边，视觉噪声立刻下降一个量级。
   */
  const MAX_NODES = 80;

  // 节点（文件）→ 所属模块区。调用图 JSON 自带 zones[].files；
  // 旧数据若缺 files，可用边的 fromZone 兜底。
  const zoneOf = {};
  const zoneColor = {};
  const ZONE_COLORS = ["#2563eb", "#0f766e", "#b45309", "#7c3aed",
                       "#be123c", "#0369a1", "#4d7c0f", "#a16207"];
  (zones || []).forEach((z, i) => {
    const name = z.name || z.id || "";
    if (!name) return;
    if (!zoneColor[name]) zoneColor[name] = ZONE_COLORS[i % ZONE_COLORS.length];
    (z.files || []).forEach(f => { zoneOf[f] = name; });
  });
  edges.forEach(e => {
    if (!zoneOf[e.from] && e.fromZone) {
      zoneOf[e.from] = e.fromZone;
      if (!zoneColor[e.fromZone]) {
        zoneColor[e.fromZone] =
          ZONE_COLORS[Object.keys(zoneColor).length % ZONE_COLORS.length];
      }
    }
  });

  // 度数排序，超限时保留最重要的节点
  const deg = {};
  edges.forEach(e => {
    deg[e.from] = (deg[e.from] || 0) + 1;
    deg[e.to] = (deg[e.to] || 0) + 1;
  });
  const ranked = [...nodes].sort((a, b) => (deg[b] || 0) - (deg[a] || 0) || a.localeCompare(b));
  const shown = ranked.slice(0, MAX_NODES);
  const hidden = nodes.length - shown.length;

  // 列数随规模自适应；节点越多列越多，避免一张图纵向拉太长
  const n = Math.max(1, shown.length);
  const cols = Math.max(1, Math.min(6, Math.ceil(Math.sqrt(n * 0.9))));
  const perCol = Math.ceil(n / cols);

  const maxLen = shown.reduce((m, s) => Math.max(m, s.length), 10);
  const NW = Math.max(130, Math.min(240, maxLen * 7.2 + 18));
  const NH = 44;      // 两行：文件名 + 所属模块区
  const GX = n > 40 ? 28 : 44;

  // 垂直间距按「边密度」自适应：边越多，行距越大，
  // 否则密集的连线会糊成一片（这是之前调用图看起来乱的主要原因）。
  // 6 个文件时是 3 列 × 2 行：上方、上下两排之间、下方都额外留白，
  // 让回边和调用次数标签有空间，避免 12 条边挤在中间。
  const density = edges.length / Math.max(n, 1);
  const baseGY = density >= 3 ? 48 : density >= 2 ? 56 : density >= 1.2 ? 44 : 30;
  const GY = perCol === 2 ? Math.max(baseGY, 64) : baseGY;
  const PAD_X = 32;
  const PAD_TOP = 48;
  const PAD_BOTTOM = 72;

  const W = PAD_X * 2 + cols * NW + (cols - 1) * GX;
  const H = PAD_TOP + perCol * NH + Math.max(0, perCol - 1) * GY + PAD_BOTTOM;

  const pos = {};
  shown.forEach((node, i) => {
    const c = Math.floor(i / perCol);
    const r = i % perCol;
    pos[node] = { x: PAD_X + c * (NW + GX), y: PAD_TOP + r * (NH + GY), col: c };
  });

  const vis = edges.filter(e => pos[e.from] && pos[e.to]);
  const crossOnly = STATE.graphCrossOnly;
  const useEdges = crossOnly ? vis.filter(e => pos[e.from].col !== pos[e.to].col) : vis;

  // ---- 高亮（G-4：从文档里点符号跳过来）----
  const hl = STATE.graphHighlight;
  const hasHL = !!(hl && pos[hl]);
  const hlNeighbor = new Set();
  if (hasHL) {
    hlNeighbor.add(hl);
    useEdges.forEach(e => {
      if (e.from === hl) hlNeighbor.add(e.to);
      if (e.to === hl) hlNeighbor.add(e.from);
    });
  }

  const dense = useEdges.length > 90;
  const showCounts = useEdges.length <= 200;
  const stroke = dense ? "rgba(160,170,185,.45)" : "#b9c3cf";
  const sw = dense ? "1" : "1.3";

  // 同一调用方的多条边在控制点上做扇形偏移，避免全部重叠成一根粗线
  const fan = {};
  const edgeLabels = [];
  const paths = useEdges.slice(0, 600).map(e => {
    const s = pos[e.from], t = pos[e.to];
    const key = e.from;
    const idx = (fan[key] = (fan[key] || 0) + 1) - 1;
    const off = ((idx % 5) - 2) * 3;

    const x1 = s.x + NW, y1 = s.y + NH / 2;
    const x2 = t.x, y2 = t.y + NH / 2;
    let sx = x1, sy = y1, ex = x2, ey = y2;
    let c1x, c1y, c2x, c2y;
    if (t.col > s.col) {
      const mx = (x1 + x2) / 2;
      sy = y1 + off;
      c1x = mx; c1y = sy; c2x = mx; c2y = y2;
    } else if (t.col < s.col) {
      // 向左的回边：绕到上方，避免横穿节点
      const top = Math.min(s.y, t.y) - 18 - Math.abs(off);
      ex = x2 - 4;
      c1x = x1 + 30; c1y = top; c2x = x2 - 30; c2y = top;
    } else {
      const side = s.x + NW + 14 + Math.abs(off);
      ex = x2 - 4;
      c1x = side; c1y = y1; c2x = side; c2y = y2;
    }
    const d = `M${sx},${sy} C${c1x},${c1y} ${c2x},${c2y} ${ex},${ey}`;

    let sColor = stroke, sWidth = sw, opacity = 1;
    if (hasHL) {
      const incident = e.from === hl || e.to === hl;
      sColor = incident ? "#2563eb" : "#d8dee6";
      sWidth = incident ? "2.1" : "1";
      opacity = incident ? 1 : 0.35;
    }

    const count = Math.max(1, Math.round(Number(e.weight) || 1));
    if (showCounts) {
      // 三次贝塞尔曲线在 t=0.5 处的点，作为边上的调用次数标签位置
      const mx = (sx + 3 * c1x + 3 * c2x + ex) / 8;
      const my = (sy + 3 * c1y + 3 * c2y + ey) / 8;
      edgeLabels.push(`<text x="${mx}" y="${my - 3}" text-anchor="middle"
        font-size="9" font-family="ui-monospace,Consolas,monospace"
        fill="#475467" stroke="#fff" stroke-width="2.5" paint-order="stroke"
        opacity="${opacity}">×${count}</text>`);
    }

    return `<path d="${d}" fill="none" stroke="${sColor}" stroke-width="${sWidth}"
      opacity="${opacity}" marker-end="url(#arw)"><title>${count} 次调用</title></path>`;
  }).join("");

  const boxes = shown.map(node => {
    const p = pos[node];
    const base = String(node).split(/[\\/]/).pop() || String(node);
    const label = base.length > 34 ? "…" + base.slice(-33) : base;
    const zoneName = zoneOf[node] || "未分区";
    const zoneTextRaw = "模块: " + zoneName;
    // 第二行按框宽裁剪；完整模块区名放在 title 提示里
    const zoneText = zoneTextRaw.length > 34
      ? "模块: …" + zoneName.slice(-28) : zoneTextRaw;
    const zc = zoneOf[node] ? (zoneColor[zoneName] || "#667085") : "#98a2b3";

    let fill = "#fff", border = "#cdd3da", bw = 1.1, opacity = 1, textFill = "#1b1f24";
    if (hasHL) {
      if (node === hl) {
        fill = "#eff5ff"; border = "#2563eb"; bw = 2.4;
      } else if (hlNeighbor.has(node)) {
        border = "#8fb3f0"; bw = 1.6;
      } else {
        opacity = 0.3; textFill = "#8b939c";
      }
    }

    return `<g opacity="${opacity}"><title>${esc(node)} · 模块区：${esc(zoneName)}</title>
      <rect x="${p.x}" y="${p.y}" width="${NW}" height="${NH}" rx="4"
      ry="4" fill="${fill}" stroke="${hasHL ? border : (zoneOf[node] ? zc : border)}" stroke-width="${bw}"/>
      <rect x="${p.x + 0.6}" y="${p.y + 3}" width="3" height="${NH - 6}" rx="1.5"
        fill="${zc}" opacity="${hasHL && node !== hl && !hlNeighbor.has(node) ? 0.35 : 0.9}"/>
      <text x="${p.x + 9}" y="${p.y + 17}" font-size="11"
        font-family="ui-monospace,Consolas,monospace" fill="${textFill}">${esc(label)}</text>
      <text x="${p.x + 9}" y="${p.y + 34}" font-size="9"
        font-family="system-ui,-apple-system,'Segoe UI',sans-serif" fill="${zc}">${esc(zoneText)}</text></g>`;
  }).join("");

  const note = (hidden > 0 || crossOnly || hasHL || (showCounts && useEdges.length)
                || Object.keys(zoneColor).length)
    ? `<text x="${PAD_X}" y="${H - 10}" font-size="10" fill="#8b939c">
        ${hidden > 0 ? `仅显示度数最高的 ${shown.length}/${nodes.length} 个节点；` : ""}
        ${crossOnly ? `仅跨列边 ${useEdges.length}/${vis.length} 条；` : `共 ${useEdges.length} 条边；`}
        ${showCounts && useEdges.length ? "边上 ×N 表示调用次数；" : ""}
        ${Object.keys(zoneColor).length ? "节点下方为所属模块区；" : ""}
        ${hasHL ? `已高亮 ${hl.split(/[\\/]/).pop()} 及其相邻节点` : ""}
       </text>`
    : "";

  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet"
    xmlns="http://www.w3.org/2000/svg" data-w="${W}" data-h="${H}">
    <defs><marker id="arw" markerWidth="7" markerHeight="7" refX="6" refY="3"
      orient="auto"><path d="M0,0 L6,3 L0,6 z" fill="${dense ? "#aab3c0" : "#b9c3cf"}"/></marker></defs>
    ${paths}${edgeLabels.join("")}${boxes}${note}</svg>`;
}

function applyGraphZoom() {
  const stage = $("#graphStage");
  const svg = stage.querySelector("svg");
  if (!svg) return;
  const w = Number(svg.dataset.w || 0);
  const s = STATE.graphScale;
  if (!s) {
    svg.style.width = "100%";
    svg.style.height = "auto";
  } else {
    svg.style.width = Math.round(w * s) + "px";
    svg.style.height = "auto";
  }
  const canvas = stage.querySelector(".graph-canvas");
  if (canvas) canvas.style.overflow = "auto";
}

/* ------------------------------------------------------------------ */
/* 成本统计                                                            */
/* ------------------------------------------------------------------ */
function renderCost() {
  const c = STATE.cost;
  if (!c) return;
  $("#costBd").textContent = `合计 ¥${c.totals.yuan.toFixed(2)} · ${fmt(c.totals.tokens)} tok`;

  $("#costTable").innerHTML = `<table class="t">
    <thead><tr><th>模块区</th><th style="width:96px">行数</th>
      <th style="width:120px">探索 token</th><th style="width:86px">费用</th>
      <th style="width:150px">占比</th></tr></thead><tbody>
    ${(c.rows || []).map(r => `<tr>
      <td class="p">${esc(r.zoneName)}</td>
      <td class="n">${fmt(r.lines)}</td>
      <td class="n">${fmt(r.tokens)}</td>
      <td class="n">¥${r.yuan.toFixed(2)}</td>
      <td><div class="bar" style="height:6px"><i style="width:${r.pct}%"></i></div></td>
    </tr>`).join("")}
    <tr><td><b>合计</b></td><td class="n"><b>${fmt(c.totals.lines)}</b></td>
      <td class="n"><b>${fmt(c.totals.tokens)}</b></td>
      <td class="n"><b>¥${c.totals.yuan.toFixed(2)}</b></td><td></td></tr>
    </tbody></table>`;

  const yuan = n => {
    const v = Number(n || 0);
    return "¥" + (v > 0 && v < 0.01 ? v.toFixed(4) : v.toFixed(2));
  };

  $("#costBreakdown").innerHTML = `
    ${(c.breakdown || []).map(b => {
      const hitPct = b.promptTokens ? (b.cacheHitTokens / b.promptTokens * 100) : 0;
      return `<div class="cost-line">
        <span class="k">${esc(b.label)}</span>
        <span class="n">${fmt(b.tokens)} tok · 命中 ${hitPct.toFixed(0)}%</span>
        <span class="m">${yuan(b.yuan)}</span>
      </div>`;
    }).join("")}
    <div class="cost-line">
      <span class="k">缓存命中</span>
      <span class="n">${fmt(c.totals.cacheHitTokens)} / ${fmt(c.totals.tokens)} tok</span>
      <span class="m">${(c.totals.cacheHitRate || 0).toFixed(1)}%</span>
    </div>
    <div class="total">
      <span class="big">${yuan(c.totals.yuan)}</span>
      <span class="u">合计</span>
      <span class="r mono">${fmt(c.totals.tokens)} tok</span>
    </div>
    <div style="margin-top:12px" class="bar">
      <i style="width:${Math.min(100, c.budget.pct)}%"></i>
    </div>
    <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--muted);margin-top:4px">
      <span>已用 ${yuan(c.budget.usedYuan)}</span>
      <span>预算 ${yuan(c.budget.limitYuan)}</span>
    </div>
    <div style="font-size:11px;color:var(--muted);margin-top:8px;line-height:1.7">
      计费按三档：输入·缓存命中 / 输入·未命中 / 输出，命中价通常低两个数量级。
    </div>`;
}

/* ------------------------------------------------------------------ */
/* 事件绑定                                                            */
/* ------------------------------------------------------------------ */
$("#tabbar").onclick = e => {
  const b = e.target.closest(".tab");
  if (b) switchView(b.dataset.v);
};

$("#btnRun").onclick = () => startAnalysis("full");
$("#btnIncr").onclick = () => startAnalysis("incremental");

$$(".ve-btn").forEach(b => b.onclick = () => startAnalysis("full"));

$("#btnStop").onclick = async () => {
  if (!STATE.taskId) return;
  try {
    await api(`/api/tasks/${STATE.taskId}/stop`, { method: "POST" });
    toast("已请求中止，中间结果已落盘");
  } catch (err) {
    toast("中止失败：" + err.message);
  }
};

$("#cfilters").onclick = e => {
  const b = e.target.closest(".f");
  if (!b) return;
  STATE.contraFilter = b.dataset.f;
  renderContra();
};

$("#gTabs").onclick = e => {
  const b = e.target.closest(".gt");
  if (!b) return;
  STATE.graphMode = b.dataset.p;
  renderGraph();
};

$("#gZoom").onclick = e => {
  const b = e.target.closest(".gt");
  if (!b) return;
  const z = b.dataset.z;
  if (z === "fit") STATE.graphScale = null;
  else if (z === "1") STATE.graphScale = 1;
  else if (z === "in") STATE.graphScale = Math.min(2.5, (STATE.graphScale || 1) * 1.25);
  else if (z === "out") STATE.graphScale = Math.max(0.4, (STATE.graphScale || 1) / 1.25);
  else if (z === "cross") STATE.graphCrossOnly = !STATE.graphCrossOnly;
  else if (z === "clear") STATE.graphHighlight = null;

  if (STATE.graphMode !== "g") STATE.graphMode = "g";
  renderGraph();
};

/* 文档里点击符号 → 跳到调用图并高亮（G-4） */
$("#docBody").addEventListener("click", e => {
  const s = e.target.closest(".sym");
  if (!s || !s.dataset.sym) return;
  e.preventDefault();
  jumpToSymbol(s.dataset.sym);
});

$("#btnExpand").onclick = () => {
  const anyOpen = $$(".doc-sec").some(s => !s.classList.contains("collapsed"));
  $$(".doc-sec").forEach(s => s.classList.toggle("collapsed", anyOpen));
  toast(anyOpen ? "已全部折叠" : "已全部展开");
};

/* ---------------- 文档搜索与高亮 ---------------- */
function clearDocSearch(notify = true) {
  const body = $("#docBody");
  if (body) {
    // 把所有 <mark> 还原成普通文本，并合并相邻文本节点
    $$("mark", body).forEach(m => m.replaceWith(document.createTextNode(m.textContent)));
    body.normalize();
    // 取消因搜索而隐藏的章节
    $$(".doc-sec", body).forEach(s => s.classList.remove("hidden"));
  }
  const input = $("#docSearch");
  if (input) input.value = "";
  const btn = $("#btnClearSearch");
  if (btn) btn.hidden = true;
  if (notify) toast("已清除搜索高亮");
}

function applyDocSearch(raw) {
  const q = String(raw || "").trim().toLowerCase();
  const body = $("#docBody");
  if (!body) return;

  // 每次搜索先彻底清掉上一次的高亮，避免 mark 里套 mark
  $$("mark", body).forEach(m => m.replaceWith(document.createTextNode(m.textContent)));
  body.normalize();

  const btn = $("#btnClearSearch");
  if (btn) btn.hidden = !q;

  if (!q) {
    $$(".doc-sec", body).forEach(s => s.classList.remove("hidden"));
    return;
  }

  let hits = 0;
  $$(".doc-sec", body).forEach(sec => {
    const walker = document.createTreeWalker(sec, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(node => {
      const text = node.textContent;
      if (!text) return;
      const idx = text.toLowerCase().indexOf(q);
      if (idx === -1) return;

      const frag = document.createDocumentFragment();
      let rest = text;
      let i = rest.toLowerCase().indexOf(q);
      while (i !== -1) {
        frag.appendChild(document.createTextNode(rest.slice(0, i)));
        const mk = document.createElement("mark");
        mk.textContent = rest.slice(i, i + q.length);
        frag.appendChild(mk);
        hits++;
        rest = rest.slice(i + q.length);
        i = rest.toLowerCase().indexOf(q);
      }
      frag.appendChild(document.createTextNode(rest));
      node.parentNode.replaceChild(frag, node);
    });
    sec.classList.toggle("hidden", !sec.querySelector("mark"));
  });
  toast(hits ? `命中 ${hits} 处` : "未找到匹配内容");
}

$("#docSearch").oninput = e => applyDocSearch(e.target.value);
$("#docSearch").onkeydown = e => {
  if (e.key === "Escape") {
    e.preventDefault();
    clearDocSearch();
  }
};
$("#btnClearSearch").onclick = () => clearDocSearch();

$("#srcTog").onclick = () => {
  STATE.source = STATE.source === "local" ? "git" : "local";
  $("#srcTog").textContent = STATE.source === "local" ? "本地目录" : "Git 仓库";
  $("#repoInput").placeholder = STATE.source === "local"
    ? "输入本地目录路径" : "https://github.com/owner/repo.git";
  syncRepoPicker();
};

$("#btnPickRepo").onclick = () => {
  if (STATE.source === "git") {
    toast("Git 模式下请直接填写仓库地址");
    return;
  }
  pickDirectory("#repoInput", "代码库目录");
};
$("#btnPickOut").onclick = () => pickDirectory("#pOutDir", "导出目录");

$("#btnParam").onclick = e => {
  e.stopPropagation();
  $("#popLlm").classList.remove("on");
  $("#popHistory").classList.remove("on");
  $("#popParam").classList.toggle("on");
};

$("#btnLlm").onclick = async e => {
  e.stopPropagation();
  $("#popParam").classList.remove("on");
  $("#popHistory").classList.remove("on");
  $("#popLlm").classList.toggle("on");
  if ($("#popLlm").classList.contains("on")) {
    try { await loadLlmConfig(); } catch (_) { /* 保留当前输入 */ }
  }
};

$("#btnHistory").onclick = async e => {
  e.stopPropagation();
  $("#popParam").classList.remove("on");
  $("#popLlm").classList.remove("on");
  $("#popHistory").classList.toggle("on");
  if ($("#popHistory").classList.contains("on")) {
    if (!$("#histOutPath").value) $("#histOutPath").value = $("#pOutDir").value || "";
    await loadHistoryList();
  }
};
$("#histList").onclick = e => {
  const del = e.target.closest("button[data-del]");
  if (del) {
    e.stopPropagation();
    openDeleteDialog(del.dataset.del);
    return;
  }
  const btn = e.target.closest("button[data-hid]");
  if (!btn) return;
  loadHistoryTask(btn.dataset.hid);
};
$("#btnDelCancel").onclick = closeDeleteDialog;
$("#btnDelConfirm").onclick = confirmHistoryDelete;
$("#delModal").onclick = e => {
  if (e.target.id === "delModal") closeDeleteDialog();
};
$("#btnLoadOutput").onclick = loadHistoryOutput;
$("#btnPickHistOut").onclick = () => pickDirectory("#histOutPath", "历史 output 目录");
$("#btnCloseLlm").onclick = () => $("#popLlm").classList.remove("on");
$("#btnSaveLlm").onclick = async () => {
  try { await saveLlmConfig(); }
  catch (err) { toast("保存失败：" + err.message); }
};

document.addEventListener("click", e => {
  if (!e.target.closest("#popParam") && !e.target.closest("#btnParam")) {
    $("#popParam").classList.remove("on");
  }
  if (!e.target.closest("#popLlm") && !e.target.closest("#btnLlm")) {
    $("#popLlm").classList.remove("on");
  }
  if (!e.target.closest("#popHistory") && !e.target.closest("#btnHistory")) {
    $("#popHistory").classList.remove("on");
  }
});

/* 导出：桌面窗口走 Python 打开本地文件；浏览器走 HTTP 下载 */
const download = kind => {
  if (!STATE.taskId) { toast("请先完成一次分析"); return; }

  // PyWebView 桌面模式下，由 Python 直接打开产物文件
  if (window.pywebview && window.pywebview.api && window.pywebview.api.export_file) {
    window.pywebview.api.export_file(STATE.taskId, kind).then(res => {
      if (res && res.ok) toast("已打开：" + res.path);
      else toast("导出失败：" + ((res && res.error) || "未知原因"));
    }).catch(err => toast("导出失败：" + err.message));
    return;
  }

  window.location.href = `/api/tasks/${STATE.taskId}/export/${kind}`;
};
$("#btnWord").onclick = () => download("docx");
$("#btnMd").onclick = () => download("md");
$("#btnExportGraph").onclick = () => download("callgraph");
$("#btnContraMd").onclick = () => download("contra-md");
$("#btnContraWord").onclick = () => download("contra-docx");

/* ------------------------------------------------------------------ */
/* 桌面模式握手：告诉 Python 端「页面真的渲染出来了」                    */
/*                                                                     */
/* 注意：pywebview 是在页面加载完成后才注入 window.pywebview.api 的，    */
/* 所以在脚本末尾直接调用会取不到桥。必须等 pywebviewready 事件，       */
/* 并做几次重试兜底。                                                   */
/* ------------------------------------------------------------------ */
function notifyDesktopReady(attempt = 0) {
  const bridge = window.pywebview && window.pywebview.api;
  if (bridge && typeof bridge.frontend_ready === "function") {
    try {
      bridge.frontend_ready();
      return;
    } catch (_) { /* 桥已失效，走重试 */ }
  }
  if (attempt < 20) {
    setTimeout(() => notifyDesktopReady(attempt + 1), 250);
  }
}

/* pywebview 注入桥之后，除了握手，还要把桌面专属按钮打开 */
window.addEventListener("pywebviewready", () => {
  notifyDesktopReady();
  enableDesktopPickers();
});

if (window.pywebview) {
  notifyDesktopReady();
  enableDesktopPickers();
}

// 兜底轮询：某些版本不会派发 pywebviewready，或事件早于监听注册
watchDesktopBridge();

/* ------------------------------------------------------------------ */
bootstrap();
notifyDesktopReady();
