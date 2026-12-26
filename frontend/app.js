/* 合同审核助手（法度）v3.1 — 原生 JS 零构建前端
   视图：工作台 / 任务详情 / 专家团队 / 知识库；WS 实时事件驱动刷新。 */
"use strict";

/* ================================================================ 基础工具 */
const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const fmtTime = (s) => (s || "").replace("T", " ").slice(5, 16);

let toastTimer = null;
function toast(msg, isErr = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.className = "toast" + (isErr ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

/* ================================================================ API 层 */
async function api(path, opts = {}) {
  const r = await fetch("/api" + path, opts);
  let j = null;
  try { j = await r.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!r.ok || !j || j.ok === false) {
    throw new Error((j && j.error) || ("HTTP " + r.status));
  }
  return j.data;
}
function postJSON(path, body) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
}

/* ================================================================ Markdown 渲染（零依赖） */
function inline(s) {
  s = esc(s);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  return s;
}
function tableHtml(rows) {
  const isSep = (s) => /^\|?[\s:|-]+\|?$/.test(s) && s.includes("-");
  const parse = (s) => s.replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => inline(c.trim()));
  let head = null; const body = [];
  for (const r of rows) {
    if (isSep(r)) continue;
    if (!head) head = parse(r); else body.push(parse(r));
  }
  if (!head) return "";
  let h = "<table><thead><tr>" + head.map((c) => `<th>${c}</th>`).join("") + "</tr></thead><tbody>";
  for (const r of body) h += "<tr>" + r.map((c) => `<td>${c}</td>`).join("") + "</tr>";
  return h + "</tbody></table>";
}
function md2html(src) {
  const fences = [];
  src = String(src || "").replace(/```([\s\S]*?)```/g, (m, code) => {
    fences.push("<pre><code>" + esc(code.replace(/^\w*\n/, "")) + "</code></pre>");
    return "\u0000F" + (fences.length - 1) + "\u0000";
  });
  const lines = src.split("\n");
  let html = ""; const stack = []; let para = []; let quote = []; let tbl = [];
  const closeList = () => { while (stack.length) html += `</${stack.pop()}>`; };
  const flushPara = () => { if (para.length) { html += "<p>" + inline(para.join(" ")) + "</p>"; para = []; } };
  const flushQuote = () => { if (quote.length) { html += "<blockquote>" + quote.map(inline).join("<br>") + "</blockquote>"; quote = []; } };
  const flushTable = () => { if (tbl.length) { html += tableHtml(tbl); tbl = []; } };
  const flushAll = () => { flushPara(); flushQuote(); closeList(); flushTable(); };
  for (const raw of lines) {
    const t = raw.trim();
    if (t.startsWith("|") && t.endsWith("|")) { flushPara(); flushQuote(); closeList(); tbl.push(t); continue; }
    flushTable();
    let m;
    if ((m = t.match(/^(#{1,6})\s+(.*)/))) { flushAll(); const lv = m[1].length; html += `<h${lv}>` + inline(m[2]) + `</h${lv}>`; continue; }
    if (/^(-{3,}|\*{3,})$/.test(t)) { flushAll(); html += "<hr>"; continue; }
    if ((m = t.match(/^>\s?(.*)/))) { flushPara(); closeList(); quote.push(m[1]); continue; }
    flushQuote();
    if ((m = t.match(/^\u0000F(\d+)\u0000$/))) { flushAll(); html += fences[+m[1]]; continue; }
    if ((m = t.match(/^[-*]\s+(.*)/))) { flushPara(); if (stack[stack.length - 1] !== "ul") { closeList(); html += "<ul>"; stack.push("ul"); } html += "<li>" + inline(m[1]) + "</li>"; continue; }
    if ((m = t.match(/^\d+[.)]\s+(.*)/))) { flushPara(); if (stack[stack.length - 1] !== "ol") { closeList(); html += "<ol>"; stack.push("ol"); } html += "<li>" + inline(m[1]) + "</li>"; continue; }
    if (t === "") { flushAll(); continue; }
    para.push(t);
  }
  flushAll();
  return html;
}

/* ================================================================ 全局状态 */
const EXPERT_ORDER = ["legal", "regulator", "eco", "reviewer"];
const WEIGHT_ICON = { core: "●●●", primary: "●●", support: "●", none: "○" };
const WEIGHT_LABEL = { core: "核心承办", primary: "重要参与", support: "辅助参与", none: "未介入" };
const WEIGHT_RANK = { core: 0, primary: 1, support: 2, none: 3 };
const TL_STEPS = [["planning", "排班规划"], ["executing", "专家审查"], ["synthesizing", "综合集成"], ["ready", "交付就绪"]];

let CFG = null;           // /api/config 缓存
let curTaskId = null;     // 当前详情页任务号
let D = null;             // 当前详情数据
let curTab = "final";     // 当前报告 Tab
let chatLog = {};         // taskId -> [{q,a}]
let askSteps = {};        // taskId -> [ask_step 事件]（追问直播缓冲，页内会话级）
let chatPending = null;   // {taskId, q, steps} 追问进行中的直播状态
let reportCache = {};     // taskId -> content_md
let liveSteps = {};       // taskId -> [react_step 事件]（办案直播缓冲，页内会话级）
let taskFilter = "all";
let kFilter = "all";

/* ================================================================ WS 事件总线 */
let ws = null, wsRetry = 0;
function connectWS() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => { wsRetry = 0; $("#ws-dot").classList.remove("off"); };
  ws.onclose = () => {
    $("#ws-dot").classList.add("off");
    setTimeout(connectWS, Math.min(15000, 1000 * 2 ** wsRetry++));
  };
  ws.onerror = () => { try { ws.close(); } catch (e) { /* noop */ } };
  ws.onmessage = (e) => { try { handleEvent(JSON.parse(e.data)); } catch (err) { /* ignore */ } };
}
let reloadTimer = null;
function scheduleReload(delay = 1200) {
  clearTimeout(reloadTimer);
  reloadTimer = setTimeout(() => {
    if (curTaskId) loadDetail(curTaskId); else loadTasks();
  }, delay);
}
function handleEvent(ev) {
  const t = ev.type;
  if (t === "hello") { setLlm(ev.llm_ready); return; }
  if (t === "task_update") {
    if (curTaskId === ev.task_id && $("#view-task").classList.contains("hidden") === false) {
      scheduleReload(ev.status === "ready" || ev.status === "failed" ? 300 : 900);
    } else {
      loadTasks();
    }
    return;
  }
  if (t === "expert_status") {
    if (document.getElementById("view-workbench").classList.contains("hidden") === false) {
      const card = document.querySelector(`.task-card[data-id="${CSS.escape(ev.task_id)}"]`);
      const dot = card && card.querySelector(`.e-dot[data-expert="${ev.expert}"]`);
      if (dot) dot.className = "e-dot " + (ev.status === "running" ? "running" : ev.status === "done" ? "done" : "failed");
    }
    if (curTaskId === ev.task_id) updateExpertStrip(ev);
    return;
  }
  if (t === "react_step") {
    liveSteps[ev.task_id] = liveSteps[ev.task_id] || [];
    liveSteps[ev.task_id].push(ev);
    if (liveSteps[ev.task_id].length > 60) liveSteps[ev.task_id].shift();
    if (curTaskId === ev.task_id) renderReactLive();
    return;
  }
  if (t === "ask_step") {
    (askSteps[ev.task_id] = askSteps[ev.task_id] || []).push(ev);
    if (askSteps[ev.task_id].length > 30) askSteps[ev.task_id].shift();
    if (chatPending && chatPending.taskId === ev.task_id) {
      chatPending.steps = askSteps[ev.task_id];
      renderChat();
    }
    return;
  }
  if (t === "run_done") {
    let msg = `任务 ${ev.task_id} 审核完成`;
    if (ev.knowledge_candidates) msg += `；新增 ${ev.knowledge_candidates} 条知识候选待确认`;
    toast(msg);
    if (curTaskId === ev.task_id) loadDetail(ev.task_id);
    if (document.getElementById("view-workbench").classList.contains("hidden") === false) loadTasks();
    return;
  }
  if (t === "run_error") {
    toast("运行失败：" + (ev.error || "未知错误"), true);
    if (curTaskId === ev.task_id) loadDetail(ev.task_id);
  }
}
function setLlm(ready) {
  const b = $("#mode-badge");
  b.textContent = ready ? "大模型已接入" : "未接入大模型";
  b.className = "mode-badge" + (ready ? " live" : " warn");
}

/* ================================================================ 路由 */
function route() {
  const h = location.hash || "#/";
  const m = h.match(/^#\/task\/(.+)$/);
  const views = { workbench: "#/", experts: "#/experts", knowledge: "#/knowledge" };
  curTaskId = null;
  document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
  document.querySelectorAll(".nav-link").forEach((a) => a.classList.remove("active"));
  if (m) {
    $("#view-task").classList.remove("hidden");
    document.querySelector('[data-nav="workbench"]').classList.add("active");
    curTaskId = decodeURIComponent(m[1]);
    loadDetail(curTaskId);
    return;
  }
  if (h.startsWith("#/experts")) {
    $("#view-experts").classList.remove("hidden");
    document.querySelector('[data-nav="experts"]').classList.add("active");
    loadExperts();
    return;
  }
  if (h.startsWith("#/knowledge")) {
    $("#view-knowledge").classList.remove("hidden");
    document.querySelector('[data-nav="knowledge"]').classList.add("active");
    loadKnowledge();
    return;
  }
  $("#view-workbench").classList.remove("hidden");
  document.querySelector('[data-nav="workbench"]').classList.add("active");
  loadTasks();
}
window.addEventListener("hashchange", route);

/* ================================================================ 工作台 */
async function loadTasks() {
  if (document.getElementById("view-workbench").classList.contains("hidden")) return;
  let cards;
  try { cards = await api("/tasks?limit=100"); } catch (e) { return toast(e.message, true); }
  renderFilters(cards);
  renderTasks(cards);
}
function renderFilters(cards) {
  const box = $("#status-filters");
  const counts = { all: cards.length };
  for (const c of cards) counts[c.status] = (counts[c.status] || 0) + 1;
  const items = [["all", "全部"]].concat(
    Object.keys(CFG.status_labels).filter((s) => counts[s]).map((s) => [s, CFG.status_labels[s]]));
  box.innerHTML = items.map(([k, label]) =>
    `<span class="chip ${taskFilter === k ? "active" : ""}" data-f="${k}">${label}${counts[k] ? " " + counts[k] : ""}</span>`).join("");
  box.querySelectorAll(".chip").forEach((el) => {
    el.onclick = () => { taskFilter = el.dataset.f; loadTasks(); };
  });
}
function renderTasks(cards) {
  const kw = $("#task-search").value.trim().toLowerCase();
  let list = cards;
  if (taskFilter !== "all") list = list.filter((c) => c.status === taskFilter);
  if (kw) list = list.filter((c) => (c.title + c.id).toLowerCase().includes(kw));
  $("#task-empty").classList.toggle("hidden", list.length > 0);
  $("#task-grid").innerHTML = list.map((c) => {
    const runs = {};
    for (const r of c.runs) runs[r.expert] = r;
    const dots = EXPERT_ORDER.map((k) => {
      const r = runs[k];
      const cls = !r ? "skipped" : r.status;
      return `<span class="e-dot ${cls}" data-expert="${k}" title="${r ? (r.name || k) + "·" + WEIGHT_LABEL[r.weight] : k + "·未介入"}"></span>`;
    }).join("");
    return `<div class="task-card" data-id="${c.id}" onclick="location.hash='#/task/${c.id}'">
      <div class="tc-top"><span class="tc-scenario">${esc(c.scenario_label)}</span><span class="tc-id">${c.id}</span></div>
      <div class="tc-title">${esc(c.title)}</div>
      <div class="tc-brief">${esc(c.brief_head)}</div>
      <div class="tc-foot">
        <span class="badge ${c.status}">${c.running ? "运行中…" : c.status_label}</span>
        <span class="expert-dots">${dots}</span>
      </div>
    </div>`;
  }).join("");
}

/* ================================================================ 新建审核向导（三步：选场景 → 写任务 → 确认） */
const SCENARIO_DESC = {
  contract: "商事合同条款风险审查、谈判要点与修改建议",
};
/* 待开发场景：只展示、不可选（与首页「功能进度」表对应） */
const TODO_SCENARIOS = [
  ["上会议题审核", "上会议题 / 重大决策的合法性、可行性与风险评估"],
  ["制度审核", "规章制度的上位法符合性、程序与责任条款审查"],
  ["诉讼应对", "争议焦点梳理、证据评估、应诉策略与结果预测"],
];
const WIZ = { step: 1, scenario: null, files: [] };
function openWizard() {
  WIZ.step = 1; WIZ.scenario = null; WIZ.files = [];
  $("#wiz-title").value = ""; $("#wiz-desc").value = ""; $("#wiz-files").innerHTML = "";
  renderScenarios(); gotoStep(1);
  $("#wiz-llm-hint").classList.toggle("hidden", !!(CFG && CFG.llm_ready));
  $("#wizard-mask").classList.remove("hidden");
}
function closeWizard() { $("#wizard-mask").classList.add("hidden"); }
function renderScenarios() {
  const online = Object.entries(CFG.scenarios || {}).map(([k, label]) =>
    `<div class="sc-card" data-sc="${k}">
      <div class="sc-head"><span class="sc-name">${esc(label)}</span><span class="sc-tag on">已上线</span></div>
      <div class="sc-desc">${esc(SCENARIO_DESC[k] || "")}</div>
    </div>`).join("");
  const todo = TODO_SCENARIOS.map(([label, desc]) =>
    `<div class="sc-card disabled" aria-disabled="true" title="待开发，敬请期待">
      <div class="sc-head"><span class="sc-name">${esc(label)}</span><span class="sc-tag off">待开发 · 敬请期待</span></div>
      <div class="sc-desc">${esc(desc)}</div>
    </div>`).join("");
  $("#scenario-grid").innerHTML = online + todo;
  document.querySelectorAll(".sc-card[data-sc]").forEach((el) => {
    el.onclick = () => {
      WIZ.scenario = el.dataset.sc;
      document.querySelectorAll(".sc-card").forEach((c) => c.classList.toggle("sel", c === el));
    };
  });
}
function gotoStep(n) {
  WIZ.step = n;
  for (let i = 1; i <= 3; i++) $("#wiz-" + i).classList.toggle("hidden", i !== n);
  $("#wiz-steps").innerHTML = ["选场景", "写任务", "确认开始"].map((s, i) => {
    const cls = i + 1 === n ? "cur" : i + 1 < n ? "past" : "";
    return `<span class="ws-item ${cls}">${i + 1} ${s}</span>`;
  }).join("");
  $("#wiz-prev").style.visibility = n === 1 ? "hidden" : "visible";
  $("#wiz-next").textContent = n === 3 ? "✓ 创建并启动审核" : "下一步";
  if (n === 3) renderSummary();
}
function renderSummary() {
  const files = WIZ.files.map((f) => `${f.name}（${(f.size / 1024).toFixed(1)} KB）`).join("、") || "（无，全部结论将基于任务描述并标注假设）";
  $("#wiz-summary").innerHTML = md2html(
    `**任务标题**：${$("#wiz-title").value.trim() || "（未填写）"}\n\n` +
    `**业务场景**：${(CFG.scenarios && CFG.scenarios[WIZ.scenario]) || WIZ.scenario || ""}\n\n` +
    `**任务说明**（${($("#wiz-desc").value || "").length} 字）：\n\n> ${( $("#wiz-desc").value || "（未填写）").slice(0, 500)}\n\n` +
    `**随任务上传材料**：${files}\n\n` +
    `点击「创建并启动审核」后，总管将按合同审核矩阵排班，四位专家并行审查，完成后产出综合审核意见。`);
}
async function wizNext() {
  if (WIZ.step === 1) {
    if (!WIZ.scenario) return toast("请先选择业务场景（当前仅开放「合同审核」）", true);
    return gotoStep(2);
  }
  if (WIZ.step === 2) {
    if (!$("#wiz-title").value.trim()) return toast("请填写任务标题", true);
    if (!$("#wiz-desc").value.trim()) return toast("请填写任务说明（这决定分析质量）", true);
    return gotoStep(3);
  }
  if (!CFG || !CFG.llm_ready) {
    toast("尚未接入大模型：请先在设置中填写 API Key 并保存", true);
    return openSettings();
  }
  // step3 → 创建 + 上传 + 启动
  const btn = $("#wiz-next");
  btn.disabled = true;
  try {
    const t = await postJSON("/tasks", {
      title: $("#wiz-title").value.trim(),
      scenario: WIZ.scenario,
      brief: $("#wiz-desc").value.trim(),
    });
    for (const f of WIZ.files) {
      const fd = new FormData();
      fd.append("file", f);
      await api(`/tasks/${t.id}/files`, { method: "POST", body: fd });
    }
    await postJSON(`/tasks/${t.id}/run`);
    closeWizard();
    location.hash = "#/task/" + t.id;
    toast("任务已创建，专家团开始办案");
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

/* ================================================================ 任务详情 */
async function loadDetail(id) {
  if (curTaskId !== id) return;
  try { D = await api("/tasks/" + encodeURIComponent(id)); }
  catch (e) { toast(e.message, true); return; }
  renderDetail();
  if (D.task.status === "ready" && !reportCache[id]) {
    try {
      const r = await api(`/tasks/${id}/report`);
      reportCache[id] = r.content_md;
      if (curTaskId === id) renderReportBody();
    } catch (e) { /* 报告可能尚未生成 */ }
  }
  let mem = null;
  try { mem = await api(`/tasks/${id}/memory`); } catch (e) { /* noop */ }
  if (mem && curTaskId === id) {
    const row = document.createElement("div");
    row.className = "info-row";
    row.innerHTML = `<span class="info-k">会话记忆</span><span class="info-v">${mem.window_turns} 轮追问${mem.has_summary ? "（已压缩摘要）" : ""}</span>`;
    $("#task-info").appendChild(row);
  }
}
function updateExpertStrip(ev) {
  const badge = document.querySelector(`#report-tabs .tab[data-tab="${ev.expert}"] .w`);
  if (!badge) return;
  if (ev.status === "running") badge.textContent = "办案中…";
  else if (ev.status === "done") badge.textContent = (ev.rounds ?? 0) + "轮";
  else if (ev.status === "failed") badge.textContent = "失败";
}
function renderDetail() {
  const t = D.task;
  // 头部
  const src = (t.plan_json && t.plan_json.source) || "";
  const srcLabel = { llm: "排班：LLM 规划", template: "排班：保底模板" }[src] || "";
  $("#task-head").innerHTML = `
    <h2>${esc(t.title)}</h2>
    <div class="th-meta">
      <span class="tc-scenario">${esc(CFG.scenarios[t.scenario] || t.scenario)}</span>
      <span class="badge ${t.status}">${D.running ? "运行中…" : (CFG.status_labels[t.status] || t.status)}</span>
      ${srcLabel ? `<span class="badge">${srcLabel}</span>` : ""}
      <span class="badge">${t.id}</span>
    </div>
    <div class="th-actions">${headActions(t)}</div>`;
  bindHeadActions(t);
  // 时间线：ready/archived 全部完成；failed 停在办案节点；运行态高亮当前步
  let tlCls;
  if (t.status === "ready" || t.status === "archived") tlCls = () => "done";
  else if (t.status === "failed") tlCls = (i) => (i === 0 ? "done" : i === 1 ? "fail" : "");
  else if (t.status === "draft") tlCls = () => "";
  else {
    const si = ["planning", "executing", "synthesizing"].indexOf(t.status);
    tlCls = (i) => (i < si ? "done" : i === si ? "active" : "");
  }
  $("#task-timeline").innerHTML = TL_STEPS.map(([, label], i) =>
    `<div class="tl-step ${tlCls(i)}">${label}</div>`).join("");
  // Tabs：综合报告 + 各介入专家
  const runs = [...D.runs].filter((r) => r.status !== "skipped")
    .sort((a, b) => (WEIGHT_RANK[a.role_weight] ?? 3) - (WEIGHT_RANK[b.role_weight] ?? 3));
  $("#report-tabs").innerHTML =
    `<button class="tab ${curTab === "final" ? "active" : ""}" data-tab="final">综合决策意见</button>` +
    runs.map((r) => `<button class="tab ${curTab === r.expert ? "active" : ""}" data-tab="${r.expert}">
      ${esc(r.name || r.expert)}<span class="w">${WEIGHT_ICON[r.role_weight] || ""} ${r.status === "done" ? (r.rounds ?? 0) + "轮" : r.status === "running" ? "办案中…" : r.status === "failed" ? "失败" : ""}</span>
    </button>`).join("");
  document.querySelectorAll("#report-tabs .tab").forEach((el) => {
    el.onclick = () => { curTab = el.dataset.tab; renderDetail(); };
  });
  renderReportBody();
  // 信息面板
  $("#task-info").innerHTML = `
    <div class="info-row"><span class="info-k">任务编号</span><span class="info-v">${t.id}</span></div>
    <div class="info-row"><span class="info-k">状态</span><span class="info-v">${D.running ? "运行中…" : (CFG.status_labels[t.status] || t.status)}</span></div>
    <div class="info-row"><span class="info-k">介入专家</span><span class="info-v">${runs.length ? runs.map((r) => esc(r.name || r.expert)).join("、") : "—"}</span></div>
    <div class="info-row"><span class="info-k">创建</span><span class="info-v">${fmtTime(t.created_at)}</span></div>
    <div class="info-row"><span class="info-k">最近更新</span><span class="info-v">${fmtTime(t.updated_at)}</span></div>
    ${t.feedback ? `<div class="info-row"><span class="info-k">驳回意见</span><span class="info-v" style="color:var(--cinnabar-bright)">${esc(t.feedback)}</span></div>` : ""}
    <div class="info-row"><span class="info-k">任务说明</span></div>
    <div style="font-size:12px;color:var(--text-dim);line-height:1.7;margin-top:4px">${esc((t.brief || "").slice(0, 300))}</div>`;
  // 材料
  renderFiles();
  // 追问
  renderChat();
  $("#feedback-in").disabled = D.running;
  renderReactLive();
}
function headActions(t) {
  const btns = [];
  if (t.status === "draft") btns.push(`<button class="btn primary" id="btn-run">▶ 启动办案</button>`);
  if (t.status === "failed") btns.push(`<button class="btn primary" id="btn-run">↻ 重新运行</button>`);
  if (t.status === "ready" || t.status === "archived") {
    btns.push(`<a class="btn gold" href="/api/tasks/${t.id}/report/download"><下载综合报告</a>`);
    if (t.status === "ready") btns.push(`<button class="btn" id="btn-archive">归档任务</button>`);
  }
  return btns.join("");
}
function bindHeadActions(t) {
  const run = $("#btn-run");
  if (run) run.onclick = async () => {
    try { await postJSON(`/tasks/${t.id}/run`); toast("已启动，专家团开始办案"); }
    catch (e) { toast(e.message, true); }
  };
  const arc = $("#btn-archive");
  if (arc) arc.onclick = async () => {
    try { await postJSON(`/tasks/${t.id}/archive`); toast("任务已归档"); loadDetail(t.id); }
    catch (e) { toast(e.message, true); }
  };
}
function reactStepHtml(s) {
  const args = JSON.stringify(s.args || {});
  return `<div class="rs">
    <div class="rs-head"><b class="rs-no">第 ${s.step} 步</b><span class="rs-ts">${esc(s.ts || "")}</span></div>
    <div class="rs-th">💭 ${esc(s.thought || "")}</div>
    <div class="rs-ac">🛠 行动 <code>${esc(s.action)}</code><span class="rs-args">${esc(args.length > 160 ? args.slice(0, 160) + "…" : args)}</span></div>
    <div class="rs-ob">👁 观察 ${esc(String(s.observation || "").slice(0, 240))}</div>
  </div>`;
}
function renderReactLive() {
  const box = $("#react-live");
  if (!box) return;
  const steps = liveSteps[curTaskId] || [];
  if (!D || !D.running || !steps.length) { box.classList.add("hidden"); box.innerHTML = ""; return; }
  box.classList.remove("hidden");
  box.innerHTML = `<div class="rl-title">⚡ ReAct 办案直播<span class="rl-n">已进行 ${steps.length} 步</span></div>`
    + steps.slice(-12).map((ev) => {
        const r = (D.runs || []).find((x) => x.expert === ev.expert);
        const s = ev.step || {};
        return `<div class="rl-row"><span class="rs-expert">${esc(r ? r.name : ev.expert)}</span>`
          + `<span class="rl-act">🛠 ${esc(s.action || "")}</span>`
          + `<span class="rl-th">${esc(String(s.thought || "").slice(0, 90))}</span></div>`;
      }).join("");
}
function renderReportBody() {
  const box = $("#report-body");
  if (curTab === "final") {
    const md = reportCache[curTaskId];
    box.innerHTML = md ? md2html(md)
      : `<div class="empty">${D.running ? "专家团正在办案中，综合报告将在完成后自动呈现…" : "暂无综合报告"}</div>`;
    return;
  }
  const r = D.runs.find((x) => x.expert === curTab);
  if (!r) { box.innerHTML = '<div class="empty">该专家未介入本任务</div>'; return; }
  const meta = `<blockquote>${esc(r.name || r.expert)} ｜ 介入深度：${WEIGHT_LABEL[r.role_weight] || r.role_weight} ｜ 状态：${r.status === "done" ? `完成（ReAct ${r.rounds ?? 0} 轮 / 感知 ${r.trace_steps ?? 0} 步）` : r.status === "running" ? "办案中…" : "失败"}</blockquote>`;
  const tr = Array.isArray(r.trace_json) ? r.trace_json : [];
  const traceHtml = tr.length
    ? `<details class="react-trace"><summary>⚡ ReAct 办案轨迹 · ${r.rounds ?? 0} 轮 / ${tr.length} 步（点击展开，逐步审计思考→行动→观察）</summary>${tr.map(reactStepHtml).join("")}</details>`
    : "";
  box.innerHTML = meta + (r.report_md ? md2html(r.report_md)
    : `<div class="empty">${r.status === "failed" ? "执行失败：" + esc(r.error || "未知错误") : "分报告生成中…"}</div>`)
    + traceHtml;
}
function renderFiles() {
  $("#file-list").innerHTML = (D.files || []).map((f) => {
    const ok = f.parsed_status === "parsed";
    return `<div class="file-item">
      <span class="file-name" title="${esc(f.name)}">${esc(f.name)}</span>
      <span class="${ok ? "p-ok" : "p-bad"}">${ok ? "已解析" : f.parsed_status}</span>
      <span class="file-size">${(f.size / 1024).toFixed(1)} KB</span>
    </div>`;
  }).join("") || '<div class="empty" style="padding:12px 0">尚无材料</div>';
}
async function uploadToTask(file) {
  const fd = new FormData();
  fd.append("file", file);
  try {
    const r = await api(`/tasks/${curTaskId}/files`, { method: "POST", body: fd });
    if (r.parsed_status === "parsed") {
      toast(`材料「${r.name}」已上传并解析（${r.chars} 字）`);
    } else {
      toast(`材料「${r.name}」无法解析为文本，请改传 docx 或纯文本格式`, true);
    }
    loadDetail(curTaskId);
  } catch (e) { toast("上传失败：" + e.message, true); }
}
/* 追问 */
function renderChat() {
  const log = chatLog[curTaskId] || [];
  let html = log.map((m) =>
    `<div class="chat-msg user"><span class="who">我</span><div class="bubble">${esc(m.q)}</div></div>
     <div class="chat-msg"><span class="who">总管</span><div class="bubble">${md2html(m.a)}</div></div>`).join("");
  if (chatPending && chatPending.taskId === curTaskId) {
    html += `<div class="chat-msg user"><span class="who">我</span><div class="bubble">${esc(chatPending.q)}</div></div>
      <div class="chat-msg"><span class="who">总管</span><div class="bubble chat-pending">
        <div class="ask-live-title">⚡ ReAct 追问直播<span class="rl-n">已进行 ${chatPending.steps.length} 步</span></div>
        ${chatPending.steps.slice(-8).map((ev) => {
          const s = ev.step || {};
          return `<div class="rl-row"><span class="rl-act">🛠 ${esc(s.action || "")}</span>`
            + `<span class="rl-th">${esc(String(s.thought || "").slice(0, 90))}</span></div>`;
        }).join("") || '<div class="ask-wait">总管正在思考，准备调取工具…</div>'}
      </div></div>`;
  }
  $("#chat-box").innerHTML = html
    || '<div class="empty" style="padding:8px 0">就报告内容向总管追问，支持多轮。</div>';
  $("#chat-box").scrollTop = $("#chat-box").scrollHeight;
}
async function sendChat() {
  const q = $("#chat-in").value.trim();
  if (!q) return;
  if (D && D.task.status === "draft") return toast("任务尚未运行，暂无报告可追问", true);
  $("#chat-in").value = "";
  $("#chat-send").disabled = true;
  chatPending = { taskId: curTaskId, q, steps: [] };
  askSteps[curTaskId] = [];
  renderChat();
  try {
    const r = await postJSON(`/tasks/${curTaskId}/ask`, { question: q });
    (chatLog[curTaskId] = chatLog[curTaskId] || []).push({ q, a: r.answer });
    chatPending = null;
    askSteps[curTaskId] = [];
    renderChat();
  } catch (e) {
    chatPending = null;
    renderChat();
    toast(e.message, true);
  }
  finally { $("#chat-send").disabled = false; }
}

/* ================================================================ 专家团队 */
async function loadExperts() {
  let data;
  try { data = await api("/experts"); } catch (e) { return toast(e.message, true); }
  const steward = `<div class="exp-card steward">
    <div class="exp-head"><span class="exp-name">总管</span><span class="exp-tag">调度 · 集成 · 答疑</span></div>
    <div class="exp-line"><b>职责：</b>任务排班（专家×介入度矩阵）、四专家分报告综合集成、质量校验、报告多轮追问、知识候选提炼。</div>
    <div class="exp-line"><b>原则：</b>质量校验与报告结论均以工具核实结果为准，法条引用须标注核验状态；涉及正式法律结论一律提示由企业法律合规部门或外部律师复核。</div>
  </div>`;
  const cards = data.roster.map((ex) => `<div class="exp-card">
    <div class="exp-head"><span class="exp-name">${esc(ex.name)}</span><span class="exp-tag">${esc(ex.tagline)}</span></div>
    <div class="exp-line"><b>职责：</b></div>
    <ul class="exp-duties">${ex.duties.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>
    <div class="exp-line"><b>方法：</b>${esc(ex.method)}</div>
    <div class="exp-line"><b>交付物：</b>${esc(ex.deliverable)}</div>
    <div class="exp-line"><b>工具授权：</b><br>${ex.tools.map((t) => `<span class="tool-chip">${esc(t)}</span>`).join("")}</div>
  </div>`).join("");
  $("#expert-cards").innerHTML = steward + cards;
  const steps = data.weight_steps || {};
  $("#weight-legend").innerHTML = Object.keys(WEIGHT_LABEL).map((w) =>
    `<span><b>${WEIGHT_ICON[w]} ${WEIGHT_LABEL[w]}</b>：ReAct 上限 ${steps[w] || "—"} 轮${w === "none" ? "（不参与运行）" : ""}</span>`).join("");
}

/* ================================================================ 知识库 */
async function loadKnowledge() {
  const qs = kFilter === "all" ? "" : "?status=" + kFilter;
  let rows;
  try { rows = await api("/knowledge" + qs); } catch (e) { return toast(e.message, true); }
  const labels = { all: "全部", candidate: "待确认候选", confirmed: "已入库", rejected: "已驳回" };
  $("#k-filters").innerHTML = Object.keys(labels).map((k) =>
    `<span class="chip ${kFilter === k ? "active" : ""}" data-k="${k}">${labels[k]}</span>`).join("");
  document.querySelectorAll("#k-filters .chip").forEach((el) => {
    el.onclick = () => { kFilter = el.dataset.k; loadKnowledge(); };
  });
  const kinds = CFG.knowledge_kinds || {};
  $("#k-list").innerHTML = rows.map((r) => {
    const acts = r.status === "candidate"
      ? `<button class="btn small gold" onclick="kStatus('${r.id}','confirmed')">确认入库</button>
         <button class="btn small danger" onclick="kStatus('${r.id}','rejected')">驳回</button>`
      : r.status === "rejected"
        ? `<button class="btn small" onclick="kStatus('${r.id}','candidate')">回退候选</button>` : "";
    return `<div class="k-card">
      <div class="k-top">
        <span class="k-kind">${esc(kinds[r.kind] || r.kind)}</span>
        <span class="k-status ${r.status}">${{ candidate: "候选待确认", confirmed: "已入库", rejected: "已驳回" }[r.status] || r.status}</span>
        <span class="k-title">${esc(r.title || "（无标题）")}</span>
        <span class="k-actions">${acts}</span>
      </div>
      <div class="k-content">${esc(r.content)}</div>
      <div class="k-meta">来源：${esc(r.source_task || "手动入库")} ｜ ${fmtTime(r.created_at)}</div>
    </div>`;
  }).join("") || '<div class="empty">暂无知识条目。任务完成后机器会自动提炼候选，也可手动入库。</div>';
}
async function kStatus(id, status) {
  try { await postJSON(`/knowledge/${id}/status`, { status }); toast("已更新"); loadKnowledge(); }
  catch (e) { toast(e.message, true); }
}
function openKAdd() {
  $("#k-kind").innerHTML = Object.entries(CFG.knowledge_kinds || {}).map(([k, v]) =>
    `<option value="${k}">${esc(v)}</option>`).join("");
  $("#k-title").value = ""; $("#k-content").value = "";
  $("#kadd-mask").classList.remove("hidden");
}
function closeKAdd() { $("#kadd-mask").classList.add("hidden"); }
async function submitKnowledge() {
  const content = $("#k-content").value.trim();
  if (!content) return toast("请填写知识内容", true);
  try {
    await postJSON("/knowledge", { kind: $("#k-kind").value, title: $("#k-title").value.trim(), content });
    closeKAdd(); toast("已入库（手动入库直接生效）"); loadKnowledge();
  } catch (e) { toast(e.message, true); }
}

/* ================================================================ 设置 */
async function openSettings() {
  try { CFG = await api("/config"); } catch (e) { return toast(e.message, true); }
  setLlm(CFG.llm_ready);
  $("#set-mode").innerHTML = CFG.llm_ready
    ? `大模型：<b style="color:var(--green)">已接入</b>（${esc(CFG.provider)} · ${esc(CFG.model)}），可以发起审核任务`
    : `大模型：<b style="color:var(--cinnabar-bright)">未接入</b> —— 必须填写 API Key 才能运行（DeepSeek / 通义 / 智谱等 OpenAI 兼容端点均可）`;
  $("#set-key").value = "";
  $("#set-model").value = CFG.model || "";
  $("#set-base").value = CFG.base_url || "";
  $("#set-tavily").value = "";
  $("#set-tavily-state").innerHTML = CFG.tavily_enabled
    ? `联网检索：<b style="color:var(--green)">已启用</b>（Tavily，单次最多 ${CFG.tavily_max_results || 5} 条结果）`
    : `联网检索：<b style="color:var(--gold)">未启用</b> —— 填入 Tavily Key 后专家可用 web_search 查最新法规/政策动态（<a href="https://tavily.com" target="_blank" style="color:var(--gold)">tavily.com</a> 免费注册，约 1000 次/月）`;
  $("#settings-mask").classList.remove("hidden");
}
function closeSettings() { $("#settings-mask").classList.add("hidden"); }
async function saveSettings() {
  const body = {};
  if ($("#set-key").value.trim()) body.api_key = $("#set-key").value.trim();
  if ($("#set-model").value.trim()) body.model = $("#set-model").value.trim();
  if ($("#set-base").value.trim()) body.base_url = $("#set-base").value.trim();
  if ($("#set-tavily").value.trim()) body.tavily_api_key = $("#set-tavily").value.trim();
  try {
    const cfg = await postJSON("/config", body);
    CFG = cfg; setLlm(cfg.llm_ready);
    closeSettings();
    toast(cfg.llm_ready ? `已保存：大模型已接入（${cfg.model}）` : "已保存，但尚未接入大模型：请填写有效 API Key", !cfg.llm_ready);
  } catch (e) { toast(e.message, true); }
}

/* ================================================================ 拖拽上传 */
const ACCEPT_EXT = [".docx", ".txt", ".md", ".csv", ".json", ".log", ".py"];
function splitSupported(files) {
  const ok = [], bad = [];
  for (const f of files) {
    const low = f.name.toLowerCase();
    (ACCEPT_EXT.some((e) => low.endsWith(e)) ? ok : bad).push(f);
  }
  if (bad.length) {
    toast(`暂不支持的格式已跳过：${bad.map((f) => f.name).join("、")}（仅支持 docx 与 txt/md/csv/json/log 文本）`, true);
  }
  return ok;
}
function bindDrop(zoneId, inputId, onFiles) {
  const zone = $(zoneId), input = $(inputId);
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("over"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault(); zone.classList.remove("over");
    onFiles([...e.dataTransfer.files]);
  });
  input.addEventListener("change", () => { onFiles([...input.files]); input.value = ""; });
}
function wizAddFiles(files) {
  for (const f of files) {
    if (f.size > 5 * 1024 * 1024) { toast(`「${f.name}」超过 5MB，跳过`, true); continue; }
    WIZ.files.push(f);
  }
  $("#wiz-files").innerHTML = WIZ.files.map((f, i) =>
    `<span class="wf-chip">${esc(f.name)}<span class="x" data-i="${i}">✕</span></span>`).join("");
  document.querySelectorAll("#wiz-files .x").forEach((el) => {
    el.onclick = () => { WIZ.files.splice(+el.dataset.i, 1); wizAddFiles([]); };
  });
}

/* ================================================================ 启动 */
async function boot() {
  try {
    CFG = await api("/config");
    const h = await api("/health");
    setLlm(h.llm_ready);
    if (!h.llm_ready) toast("尚未接入大模型：请先在右上角「设置」填写 API Key，未接入不允许运行", true);
  } catch (e) {
    toast("无法连接后端服务：" + e.message, true);
  }
  connectWS();
  bindDrop("#dropzone", "#file-input", (fs) => splitSupported(fs).forEach(uploadToTask));
  bindDrop("#wiz-drop", "#wiz-file", (fs) => wizAddFiles(splitSupported(fs)));
  $("#wiz-next").onclick = wizNext;
  $("#wiz-prev").onclick = () => gotoStep(Math.max(1, WIZ.step - 1));
  $("#task-search").addEventListener("input", () => loadTasks());
  $("#chat-send").onclick = sendChat;
  $("#chat-in").addEventListener("keydown", (e) => { if (e.key === "Enter") sendChat(); });
  $("#btn-rerun").onclick = async () => {
    const fb = $("#feedback-in").value.trim();
    try {
      await postJSON(`/tasks/${curTaskId}/rerun`, { feedback: fb });
      $("#feedback-in").value = "";
      toast(fb ? "已带驳回意见重审" : "已重新运行");
    } catch (e) { toast(e.message, true); }
  };
  route();
}
boot();
