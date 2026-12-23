/* datamask desktop frontend — Rune-style workbench (vanilla JS, no deps) */
(function () {
  "use strict";

  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const icon = (n, extra) => `<svg class="icon${extra ? " " + extra : ""}"><use href="#i-${n}"/></svg>`;
  const esc = (v) => String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  const fmtNum = (v) => Number(v || 0).toLocaleString("en-US");
  const shortTime = (v) => {
    const m = String(v || "").match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
    return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : String(v || "");
  };
  const fmtSize = (n) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`);
  const FAMILY_LABEL = { datetime: "日期", numeric: "数值", text: "文本" };
  const PROVIDERS = {
    deepseek: { label: "DeepSeek", base_url: "https://api.deepseek.com/v1", models: ["deepseek-chat", "deepseek-reasoner"] },
    opencode: { label: "OpenCode", base_url: "https://opencode.ai/zen/v1", models: ["kimi-k2", "glm-4.6", "qwen3-coder", "grok-code"] },
    glm: { label: "GLM（智谱）", base_url: "https://open.bigmodel.cn/api/paas/v4", models: ["glm-4.6", "glm-4.5-air"] },
    kimi: { label: "Kimi（Moonshot）", base_url: "https://api.moonshot.cn/v1", models: ["kimi-latest", "moonshot-v1-32k"] },
    qwen: { label: "Qwen（通义千问）", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", models: ["qwen-plus", "qwen-max", "qwen-turbo"] },
  };

  const state = {
    boot: null, settings: null, kindOptions: [], kindMap: {}, commands: [], runs: [], sidebarExpanded: false,
    view: "new", upload: null, states: {}, selectedSheets: new Set(), outputName: "",
    doc: { upload: null, fields: [], outputName: "" },
    result: null, resultOrigin: "mask", activeRunId: null, previewTab: null,
    settingsTab: "prefs", busy: false, dragDepth: 0, toastTimer: null,
    agent: { drafts: [], attachments: [], thread: null, sending: false, menu: null },
    workspaceFiles: null, files: [], fileFilter: "all", fileQuery: "",
    restoreTab: "run", restoreRunId: null, restoreOutputName: "", processed: null, restoreResult: null,
    policyYaml: "", auditEvents: [], auditQuery: "",
  };

  async function api(path, options) {
    const res = await fetch(path, options || {});
    const type = res.headers.get("content-type") || "";
    let data = null;
    if (type.includes("application/json")) data = await res.json().catch(() => null);
    if (!res.ok) throw new Error((data && data.error) || `请求失败（${res.status}）`);
    return data;
  }
  function toast(msg, ms) {
    const n = $("#toast"); if (!n) return;
    n.textContent = msg; n.classList.remove("hidden");
    n.style.animation = "none"; void n.offsetWidth; n.style.animation = "";
    if (state.toastTimer) clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => n.classList.add("hidden"), ms || 4600);
  }
  function triggerDownload(url) {
    if (!url) return;
    const a = document.createElement("a"); a.href = url; a.download = ""; document.body.appendChild(a); a.click(); a.remove();
  }
  async function refreshRuns() {
    try { const d = await api("/api/runs"); state.runs = (d && d.runs) || []; renderSidebarRuns(); renderAllRuns(($("#all-search") || {}).value || ""); }
    catch (e) { toast(e.message || "刷新任务失败"); }
  }
  function upsertRun(run) {
    const rest = state.runs.filter((r) => r.id !== run.id);
    state.runs = [run, ...rest].sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
    renderSidebarRuns(); renderAllRuns(($("#all-search") || {}).value || "");
  }

  // ------------------------------------------------------------------ navigation
  function renderSidebarRuns() {
    const wrap = $("#sidebar-runs"); if (!wrap) return;
    const parts = [];
    const newActive = state.view === "new" || state.view === "agent" || state.view === "mask" || state.view === "workspace" || state.view === "doc";
    parts.push(`<button type="button" class="session-item${newActive ? " active" : ""}" data-side-new>${icon("edit")}<span class="session-label">新建任务</span></button>`);
    const visible = state.sidebarExpanded ? state.runs : state.runs.slice(0, 5);
    for (const run of visible) {
      const active = state.view === "result" && state.activeRunId === run.id;
      const label = run.masked_filename || run.source_filename || run.id;
      parts.push(`<button type="button" class="session-item${active ? " active" : ""}" data-run-id="${esc(run.id)}" title="${esc(run.source_filename || label)}">${icon("target")}<span class="session-label">${esc(label)}</span></button>`);
    }
    wrap.innerHTML = parts.join("");
    const more = $("#sidebar-show-more");
    if (more) { more.style.display = state.runs.length > 5 ? "" : "none"; more.textContent = state.sidebarExpanded ? "收起" : "显示更多"; }
  }
  function navForView(view) {
    if (["new", "agent"].includes(view)) return "new";
    if (["mask", "workspace", "doc"].includes(view)) return "mask";
    if (["restore"].includes(view)) return "restore";
    if (view === "result") return state.resultOrigin === "restore" ? "restore" : state.resultOrigin === "doc" ? "mask" : "files";
    return view;
  }
  function setView(view) {
    state.view = view;
    const all = ["new", "agent", "mask", "workspace", "doc", "restore", "result", "files", "all", "policy", "audit", "settings"];
    for (const name of all) { const n = $("#view-" + name); if (n) n.classList.toggle("hidden", name !== view); }
    const nav = navForView(view);
    $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.nav === nav));
    const showHeader = ["agent", "workspace", "doc", "result"].includes(view);
    const header = $("#main-header"); if (header) header.classList.toggle("hidden", !showHeader);
    const crumb = $("#crumb-title");
    if (crumb) {
      if (view === "workspace") crumb.textContent = state.upload ? state.upload.filename : "";
      else if (view === "doc") crumb.textContent = state.doc.upload ? state.doc.upload.filename : "";
      else if (view === "agent") crumb.textContent = "脱敏分析会话";
      else if (view === "result" && state.result) crumb.textContent = state.result.output_name || state.result.saved_name || "";
    }
    const dock = $("#action-dock"); if (dock) dock.classList.toggle("hidden", !["workspace", "doc"].includes(view));
    closeHeaderMenu(); closeComposerMenu();
    renderSidebarRuns();
    if (view === "restore") renderRestore();
    if (view === "files") loadFiles();
    if (view === "all") renderAllRuns(($("#all-search") || {}).value || "");
    if (view === "policy") loadPolicy();
    if (view === "audit") loadAudit();
    if (view === "settings") renderSettings();
    const sc = $("#content-scroll"); if (sc) sc.scrollTop = 0;
  }
  function goNav(target) {
    if (target === "new") resetNewTask();
    else if (target === "mask") { if (state.upload) setView("workspace"); else if (state.doc.upload) setView("doc"); else setView("mask"); }
    else if (target === "restore") { setView("restore"); renderRestore(); }
    else if (target === "files") { setView("files"); loadFiles(); }
    else if (target === "all") { setView("all"); renderAllRuns(($("#all-search") || {}).value || ""); }
    else if (target === "policy") { setView("policy"); loadPolicy(); }
    else if (target === "audit") { setView("audit"); loadAudit(); }
    else if (target === "settings") { setView("settings"); renderSettings(); }
    else if (target === "workspace") setView("workspace");
    else if (target === "doc") setView("doc");
  }
  function resetNewTask() {
    state.agent = { drafts: [], attachments: [], thread: null, sending: false, menu: null };
    const ta = $("#agent-input"); if (ta) ta.value = "";
    renderComposerChips();
    setView("new");
  }

  // ------------------------------------------------------------------ modal
  function openModal(title, html) {
    $("#modal-title").textContent = title;
    $("#modal-body").innerHTML = html;
    $("#modal").classList.remove("hidden");
  }
  function closeModal() { $("#modal").classList.add("hidden"); $("#modal-body").innerHTML = ""; }

  // ------------------------------------------------------------------ agent composer
  function updateModelLabel() {
    const llm = (state.settings && state.settings.llm) || {};
    const el = $("#agent-model-label"); if (!el) return;
    if (llm.mock) el.textContent = "Mock 离线分析";
    else if (llm.has_api_key) el.textContent = (llm.model || "API") + (llm.mode === "direct" ? " · 直出" : " · 代码");
    else el.textContent = "未配置 API";
    const wl = $("#workspace-label");
    if (wl && state.settings) wl.textContent = "本地工作区 · " + String(state.settings.workspace_dir || "").split(/[\\/]/).filter(Boolean).pop();
  }
  function renderComposerChips() {
    const wrap = $("#composer-attachments"); if (!wrap) return;
    const items = state.agent.attachments.map((f) =>
      `<span class="chip file-chip">${icon("table")}<span>${esc(f.name || f.path)}</span><button type="button" class="chip-x" data-remove-attachment="${esc(f.path)}" title="移除">${icon("x")}</button></span>`
    );
    wrap.innerHTML = items.join("");
    wrap.classList.toggle("hidden", !items.length);
  }
  async function ensureWorkspaceFiles(force) {
    if (state.workspaceFiles && !force) return state.workspaceFiles;
    try { const d = await api("/api/workspace/files"); state.workspaceFiles = d.files || []; }
    catch (e) { state.workspaceFiles = []; }
    return state.workspaceFiles;
  }
  function closeComposerMenu() {
    const menu = $("#composer-menu"); if (menu) { menu.classList.add("hidden"); menu.innerHTML = ""; }
    state.agent.menu = null;
  }
  async function updateComposerMenu() {
    const ta = $("#agent-input"); const menu = $("#composer-menu"); if (!ta || !menu) return;
    const before = ta.value.slice(0, ta.selectionStart);
    const slash = before.match(/(^|\s)\/([^\s/]*)$/);
    const at = before.match(/(^|\s)@([^\s@]*)$/);
    if (slash) {
      const q = slash[2].toLowerCase();
      const start = before.lastIndexOf("/");
      const cmds = state.commands.filter((c) => c.name.toLowerCase().includes(q));
      if (!cmds.length) { closeComposerMenu(); return; }
      state.agent.menu = { type: "command", start, end: ta.selectionStart };
      menu.innerHTML = cmds.map((c) => `<button type="button" class="menu-row" data-insert-command="${esc(c.name)}"><span class="menu-icon">/</span><span class="menu-main"><b>/${esc(c.name)}</b><small>${esc(c.desc)}</small></span></button>`).join("");
      menu.classList.remove("hidden"); return;
    }
    if (at) {
      const q = at[2].toLowerCase();
      const start = before.lastIndexOf("@");
      const files = await ensureWorkspaceFiles();
      const matched = files.filter((f) => (f.name + " " + f.path).toLowerCase().includes(q)).slice(0, 12);
      state.agent.menu = { type: "file", start, end: ta.selectionStart };
      menu.innerHTML = matched.length
        ? matched.map((f) => `<button type="button" class="menu-row" data-insert-file="${esc(f.path)}"><span class="menu-icon">${icon("files")}</span><span class="menu-main"><b>${esc(f.name)}</b><small>${esc(f.path)}</small></span></button>`).join("")
        : `<div class="menu-empty">工作区没有匹配的文件，可点击 + 上传，或到「文件与下载」查看现有文件。</div>`;
      menu.classList.remove("hidden"); return;
    }
    closeComposerMenu();
  }
  function insertComposerText(text) {
    const ta = $("#agent-input"); if (!ta) return;
    const menu = state.agent.menu;
    const start = menu ? menu.start : ta.selectionStart;
    const end = menu ? menu.end : ta.selectionStart;
    const value = ta.value.slice(0, start) + text + ta.value.slice(end);
    ta.value = value;
    const pos = start + text.length;
    ta.setSelectionRange(pos, pos); ta.focus();
    closeComposerMenu();
  }
  async function uploadFileToWorkspace(file) {
    const res = await api("/api/workspace/upload", { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, body: file });
    state.workspaceFiles = null;
    return res;
  }
  async function handleAgentFile(file) {
    if (!file) return;
    const ext = (file.name.split(".").pop() || "").toLowerCase();
    try {
      if (ext === "docx" || ext === "pdf") {
        toast("检测到文档文件，正在打开字段级脱敏…");
        await handleDocFile(file);
        return;
      }
      if (!["xlsx", "xls", "csv"].includes(ext)) { toast("Agent 分析支持 .xlsx / .xls / .csv；文档请到「脱敏」页处理。"); return; }
      const res = await uploadFileToWorkspace(file);
      state.agent.attachments = state.agent.attachments.filter((a) => a.path !== res.path);
      state.agent.attachments.push({ path: res.path, name: res.name });
      renderComposerChips();
      toast(`已上传 ${res.name}，输入你的需求后发送即可（会先脱敏再分析）。`);
    } catch (e) { toast(e.message || "上传失败"); }
    finally { const inp = $("#agent-file-input"); if (inp) inp.value = ""; }
  }
  function extractMentionPaths(text) {
    const paths = [];
    const re = /@([^\s@]+)/g; let m;
    while ((m = re.exec(text))) {
      const token = m[1].replace(/[，。,.；;：:]+$/, "");
      if (token) paths.push(token);
    }
    return paths;
  }
  function resolveMentionedPaths(tokens) {
    const files = state.workspaceFiles || [];
    const resolved = [];
    for (const tok of tokens) {
      const exact = files.find((f) => f.path === tok);
      if (exact) { resolved.push(exact.path); continue; }
      const byName = files.filter((f) => f.name === tok || f.path.endsWith("/" + tok));
      if (byName.length) resolved.push(byName[0].path);
      else if (/\.(xlsx|xls|csv)$/i.test(tok)) resolved.push(tok.startsWith("uploads/") ? tok : tok);
    }
    return Array.from(new Set(resolved));
  }
  async function executeCommand(raw) {
    const parts = raw.trim().split(/\s+/); const name = (parts.shift() || "").toLowerCase(); const rest = parts.join(" ");
    if (name === "mask") { goNav("mask"); return true; }
    if (name === "restore") { goNav("restore"); return true; }
    if (name === "files") { goNav("files"); return true; }
    if (name === "policy") { goNav("policy"); return true; }
    if (name === "audit") { goNav("audit"); return true; }
    if (name === "model") { state.settingsTab = "api"; goNav("settings"); return true; }
    if (name === "workspace") {
      if (rest) { try { const s = await updateSettings({ workspace_dir: rest }); toast(`工作区已切换：${s.workspace_dir}`); refreshRuns(); } catch (e) { toast(e.message); } }
      else { state.settingsTab = "workspace"; goNav("settings"); }
      return true;
    }
    if (name === "clear") { resetNewTask(); toast("已清空当前会话"); return true; }
    if (name === "help" || name === "analyze") { return false; }
    toast(`未知命令 /${name}，输入 /help 查看可用命令`);
    return true;
  }
  async function sendAgent() {
    if (state.agent.sending) return;
    const ta = $("#agent-input"); let text = (ta ? ta.value : "").trim();
    if (!text && !state.agent.attachments.length) { toast("请输入分析需求，或先用 @ 引用 / 上传一个文件。"); return; }
    if (text.startsWith("/")) {
      const m = text.match(/^\/([^\s]+)\s*([\s\S]*)$/);
      const cmd = (m ? m[1] : "").toLowerCase();
      if (cmd !== "analyze" && cmd !== "help") { await executeCommand(text.slice(1)); return; }
      if (cmd === "help") {
        const commands = state.commands.map((c) => `<li><b>/${esc(c.name)}</b> — ${esc(c.desc)} <span class="muted">${esc(c.usage)}</span></li>`).join("");
        state.agent.thread = { prompt: text, paths: [], result: null, help: `<div class="msg assistant"><div class="msg-role">datamask</div><ul class="help-list">${commands}</ul><p class="muted">输入 @ 可引用工作区文件；上传或引用表格后输入需求，将自动先脱敏再用脱敏数据进行分析。</p></div>` };
        if (ta) ta.value = ""; setView("agent"); renderAgentThread(); return;
      }
      text = m && m[2] ? m[2].trim() : "";
      if (!text) { toast("请在 /analyze 后输入你的分析需求。"); return; }
    }
    const mentionTokens = extractMentionPaths(text);
    await ensureWorkspaceFiles();
    const mentionPaths = resolveMentionedPaths(mentionTokens);
    const paths = Array.from(new Set([...state.agent.attachments.map((a) => a.path), ...mentionPaths]));
    const question = text.replace(/@[^\s@]+/g, "").trim();
    if (!question) { toast("请补充你的分析需求，例如“按部门汇总金额”。"); return; }
    if (!paths.length) {
      state.agent.thread = { prompt: text, paths: [], result: null, error: "请先用 @ 引用工作区中的数据文件，或点击 + 上传 .xlsx / .xls / .csv 文件。" };
      setView("agent"); renderAgentThread(); return;
    }
    state.agent.sending = true; state.agent.thread = { prompt: text, paths, result: null, loading: true };
    if (ta) ta.value = ""; state.agent.attachments = []; renderComposerChips(); closeComposerMenu();
    updateAgentSendState(); setView("agent"); renderAgentThread();
    try {
      const res = await api("/api/agent/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ paths, question }) });
      state.agent.thread = { prompt: text, paths, result: res, loading: false };
      if (res.masked && res.masked.run_id) { state.workspaceFiles = null; refreshRuns(); }
    } catch (e) {
      state.agent.thread = { prompt: text, paths, result: null, error: e.message || "分析失败", loading: false };
    } finally {
      state.agent.sending = false; updateAgentSendState(); state.workspaceFiles = null; renderAgentThread();
    }
  }
  function updateAgentSendState() {
    const b = $("#btn-agent-send"); if (!b) return;
    b.disabled = state.agent.sending;
    const sp = b.querySelector("span"); if (sp) sp.textContent = state.agent.sending ? "分析中…" : "发送";
  }
  function previewTableHtml(preview) {
    if (!preview || !preview.columns) return "";
    const head = preview.columns.map((c) => `<th>${esc(c)}</th>`).join("");
    const body = (preview.rows || []).map((r) => `<tr>${r.map((c) => `<td title="${esc(c)}">${esc(c)}</td>`).join("")}</tr>`).join("");
    return `<div class="table-wrap"><table class="preview-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
  }
  function renderAgentThread() {
    const wrap = $("#agent-thread"); const t = state.agent.thread; if (!wrap) return;
    if (!t) { wrap.innerHTML = ""; return; }
    let html = `<div class="msg user"><div class="msg-role">你</div><div class="msg-text">${esc(t.prompt)}</div>${t.paths && t.paths.length ? `<div class="chips pad">${t.paths.map((p) => `<span class="chip file-chip">${icon("table")}<span>${esc(p)}</span></span>`).join("")}</div>` : ""}</div>`;
    if (t.help) html += t.help;
    else if (t.loading) html += `<div class="msg assistant"><div class="msg-role">datamask</div><div class="thinking">${icon("shield")} 正在先脱敏，再用脱敏数据进行分析…</div></div>`;
    else if (t.error) html += `<div class="msg assistant error"><div class="msg-role">datamask</div><div class="msg-text">${esc(t.error)}</div></div>`;
    else if (t.result) {
      const r = t.result; const m = r.masked; const a = r.analysis;
      const summaryChips = Object.entries(m.summary || {}).filter(([, v]) => Number(v) > 0).map(([k, v]) => `<span class="summary-chip"><strong>${fmtNum(v)}</strong> 列 ${esc(kindLabel(k, true))}</span>`).join("");
      html += `<div class="msg assistant"><div class="msg-role">datamask</div>` +
        `<div class="agent-step"><div class="step-head">${icon("shield")}<span>步骤 1 · 已先完成脱敏</span></div><div class="step-body"><div class="summary-chips tight">${summaryChips}</div><div class="inline-actions"><button type="button" class="secondary-btn small" data-download-url="${esc(m.download_url)}">${icon("download")}下载脱敏副本</button><span class="muted">已写入 vault，后续分析仅使用脱敏数据</span></div></div></div>` +
        `<div class="agent-step"><div class="step-head">${icon("target")}<span>步骤 2 · 基于脱敏数据的分析结果（${esc(a.provider)}${a.provider === "mock" ? "" : " · " + esc(a.model)} · ${a.mode === "direct" ? "直出" : "代码"}模式）</span></div><div class="step-body">`;
      const narratives = a.narratives || {};
      for (const [sheet, text] of Object.entries(narratives)) {
        html += `<div class="narrative"><div class="narrative-sheet">${esc(sheet)}</div><div class="narrative-text">${esc(text).replace(/\n/g, "<br>")}</div></div>`;
      }
      if (a.result_preview) html += `<div class="card-subtitle">还原后的结果预览（前 ${a.result_preview.rows.length} 行）</div>${previewTableHtml(a.result_preview)}`;
      html += `<div class="inline-actions"><button type="button" class="primary-btn small-btn" data-download-url="${esc(a.download_url)}">${icon("download")}下载分析报告</button><button type="button" class="secondary-btn small" data-go-files>${icon("files")}查看文件与下载</button></div></div></div></div>`;
    }
    wrap.innerHTML = html;
  }

  // ------------------------------------------------------------------ workbook masking
  async function handleMaskFile(file) {
    if (!file) return;
    const low = file.name.toLowerCase();
    try {
      if (low.endsWith(".docx") || low.endsWith(".pdf")) { await handleDocFile(file); return; }
      if (!low.endsWith(".xlsx") && !low.endsWith(".xls")) { toast("请选择 .xlsx / .xls 工作簿，或 .docx / .pdf 文档。"); return; }
      const placeholder = $("#agent-input"); // no-op placeholder
      toast(low.endsWith(".xls") ? "正在转换 .xls 并读取工作簿…" : "正在读取工作簿…");
      const resp = await api("/api/inspect", { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, body: file });
      state.upload = resp; state.states = JSON.parse(JSON.stringify(resp.states || {}));
      state.selectedSheets = new Set((resp.sheets || []).map((s) => s.sheet));
      state.outputName = resp.output_name || ""; state.activeRunId = null; state.result = null; state.workspaceFiles = null;
      renderWorkspace(); setView("workspace");
    } catch (e) { toast(e.message || "读取文件失败"); }
    finally { const i = $("#file-input"); if (i) i.value = ""; }
  }
  function renderWorkspace() {
    const u = state.upload; if (!u) return;
    const totalRows = u.sheets.reduce((s, x) => s + Number(x.rows || 0), 0);
    const totalCols = u.sheets.reduce((s, x) => s + Number(x.cols || 0), 0);
    $("#ws-filename").textContent = u.filename;
    $("#ws-filemeta").textContent = `${u.sheets.length} 个工作表 · ${fmtNum(totalRows)} 行 · ${fmtNum(totalCols)} 列 · 仅在本机处理`;
    $("#output-name").value = state.outputName || u.output_name || "";
    $("#sheet-sections").innerHTML = u.sheets.map((sheet) => {
      const included = state.selectedSheets.has(sheet.sheet);
      const rows = sheet.columns.map((col) => {
        const policy = (state.states[sheet.sheet] && state.states[sheet.sheet][col.name]) || { kind: col.kind };
        const modified = policy.kind !== col.kind;
        const family = FAMILY_LABEL[col.family] || "文本";
        const sample = col.sample ? `<span class="sample-tag">示例</span>${esc(col.sample)}` : `<span class="sample-tag">示例</span>—`;
        const opts = state.kindOptions.map((o) => {
          const allowed = (col.allowed || []).includes(o.value); const sel = o.value === policy.kind;
          return `<option value="${esc(o.value)}"${sel ? " selected" : ""}${allowed ? "" : " disabled"}>${esc(o.label)}</option>`;
        }).join("");
        return `<div class="policy-row${modified ? " modified" : ""}"><div class="col-main"><div class="col-name-line"><span class="col-name">${esc(col.name)}</span><span class="col-type">${esc(family)}</span></div><div class="col-sample" title="${esc(col.sample)}">${sample}</div></div><div class="select-wrap"><select class="policy-select" data-sheet="${esc(sheet.sheet)}" data-col="${esc(col.name)}">${opts}</select></div></div>`;
      }).join("");
      return `<div class="sheet-card${included ? "" : " excluded"}" data-sheet-card="${esc(sheet.sheet)}"><div class="sheet-head"><label class="checkbox" title="包含此工作表"><input type="checkbox" class="sheet-check" data-sheet="${esc(sheet.sheet)}"${included ? " checked" : ""}><span class="box">${icon("check")}</span></label><div class="sheet-title">${esc(sheet.sheet)}</div><div class="sheet-meta">${fmtNum(sheet.rows)} 行 × ${fmtNum(sheet.cols)} 列</div><span class="sheet-excluded-tag${included ? " hidden" : ""}">已排除</span></div><div class="policy-list">${rows}</div></div>`;
    }).join("");
    updateWorkspaceSummary();
  }
  function updateWorkspaceSummary() {
    if (state.view === "doc" && state.doc.upload) { updateDocSummary(); return; }
    if (!state.upload) return;
    const selected = state.upload.sheets.filter((s) => state.selectedSheets.has(s.sheet));
    let masked = 0, kept = 0;
    for (const info of selected) for (const col of info.columns) { const k = ((state.states[info.sheet] || {})[col.name] || {}).kind || col.kind; if (k === "keep") kept++; else masked++; }
    const title = $("#action-title"), sub = $("#action-sub"), btn = $("#btn-run-mask");
    if (title) title.textContent = state.busy ? "正在本地脱敏…" : "准备就绪";
    if (sub) sub.textContent = selected.length ? `${masked} 列将脱敏 · ${kept} 列保留原值 · ${selected.length} 个工作表` : "请至少选择一个工作表";
    if (btn) { btn.disabled = state.busy || !selected.length; const sp = btn.querySelector("span"); if (sp) sp.textContent = state.busy ? "正在脱敏…" : "开始脱敏"; }
  }
  async function runMask() {
    if (state.busy || !state.upload) return;
    const selected = Array.from(state.selectedSheets);
    if (!selected.length) { toast("请至少选择一个工作表。"); return; }
    const outputName = ($("#output-name").value || "").trim();
    if (!outputName) { toast("请填写输出文件名。"); return; }
    state.outputName = outputName; state.busy = true; updateWorkspaceSummary();
    try {
      const res = await api("/api/mask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file_id: state.upload.file_id, selected_sheets: selected, states: state.states, output_name: outputName }) });
      state.result = res; state.resultOrigin = "mask"; state.activeRunId = res.run_id; if (res.run) upsertRun(res.run); else await refreshRuns();
      state.previewTab = Object.keys(res.previews || {})[0] || null; state.workspaceFiles = null;
      renderResult(); setView("result");
    } catch (e) { toast(e.message || "脱敏失败"); }
    finally { state.busy = false; updateWorkspaceSummary(); }
  }

  // ------------------------------------------------------------------ document masking
  async function handleDocFile(file, preloaded) {
    if (!file && !preloaded) return;
    try {
      toast("正在读取文档…");
      const resp = preloaded || await api("/api/doc/inspect", { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, body: file });
      state.doc = { upload: resp, fields: [], outputName: resp.output_name || "" };
      state.workspaceFiles = null; renderDoc(); setView("doc");
    } catch (e) { toast(e.message || "读取文档失败"); }
    finally { const i = $("#doc-input"); if (i) i.value = ""; }
  }
  function renderDoc() {
    const u = state.doc.upload; if (!u) return;
    const info = u.info || {};
    $("#doc-filename").textContent = u.filename;
    const ocr = info.ocr_applied || info.ocr_used ? " · 已自动 OCR" : "";
    $("#doc-filemeta").textContent = `${u.file_kind === "word" ? "Word 文档" : "PDF 文档"}${ocr} · 仅在本机处理`;
    $("#doc-output-name").value = state.doc.outputName || u.output_name || "";
    const cands = info.candidates || info.fields || [];
    const candWrap = $("#doc-candidates");
    candWrap.innerHTML = cands.length ? cands.map((c) => {
      const val = typeof c === "string" ? c : (c.value || c.text || c.label || "");
      const cnt = typeof c === "object" && c.count != null ? ` · ${c.count}` : "";
      const label = typeof c === "object" && c.label && c.label !== val ? `${c.label}：${val}` : val;
      return val ? `<button type="button" class="chip clickable" data-doc-candidate="${esc(val)}">${esc(label)}${esc(cnt)}</button>` : "";
    }).join("") : `<span class="muted pad-inline">未自动识别到候选字段，请在下方手动添加。</span>`;
    if (info.ocr_error) candWrap.insertAdjacentHTML("beforeend", `<div class="warn-line">${esc(info.ocr_error)}</div>`);
    renderDocFields();
  }
  function renderDocFields() {
    const wrap = $("#doc-fields"); if (!wrap) return;
    if (!state.doc.fields.length) { wrap.innerHTML = `<div class="empty-inline pad-inline">还没有脱敏字段，点击右上角「+ 添加字段」或选择上方候选字段。</div>`; }
    else {
      wrap.innerHTML = state.doc.fields.map((f, idx) => `<div class="doc-field-row"><input class="text-input" data-doc-field-value="${idx}" value="${esc(f.value)}" placeholder="要脱敏的文本，如公司名 / 手机号" spellcheck="false"><div class="select-wrap"><select class="policy-select" data-doc-field-kind="${idx}"><option value="token"${f.kind === "token" ? " selected" : ""}>Token（可还原）</option><option value="mask"${f.kind === "mask" ? " selected" : ""}>▇ 打码（不可还原）</option></select></div><button type="button" class="icon-button" data-doc-field-remove="${idx}" title="删除">${icon("x")}</button></div>`).join("");
    }
    updateDocSummary();
  }
  function updateDocSummary() {
    const title = $("#action-title"), sub = $("#action-sub"), btn = $("#btn-run-mask");
    const count = state.doc.fields.filter((f) => String(f.value || "").trim()).length;
    if (title) title.textContent = state.busy ? "正在本地脱敏…" : "准备就绪";
    if (sub) sub.textContent = `${count} 个脱敏字段 · ${state.doc.upload ? state.doc.upload.file_kind === "word" ? "Word 文档" : "PDF 文档" : ""}`;
    if (btn) { btn.disabled = state.busy || !count; const sp = btn.querySelector("span"); if (sp) sp.textContent = state.busy ? "正在脱敏…" : "开始脱敏"; }
  }
  async function runDocMask() {
    if (state.busy || !state.doc.upload) return;
    const fields = state.doc.fields.map((f) => ({ value: String(f.value || "").trim(), kind: f.kind || "token" })).filter((f) => f.value);
    if (!fields.length) { toast("请至少添加一个脱敏字段。"); return; }
    const outputName = ($("#doc-output-name").value || "").trim();
    if (!outputName) { toast("请填写输出文件名。"); return; }
    state.doc.outputName = outputName; state.busy = true; updateDocSummary();
    try {
      const res = await api("/api/doc/mask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file_id: state.doc.upload.file_id, fields, output_name: outputName }) });
      state.result = res; state.resultOrigin = "doc"; state.activeRunId = res.run_id; if (res.run) upsertRun(res.run); else await refreshRuns();
      state.workspaceFiles = null; renderResult(); setView("result");
    } catch (e) { toast(e.message || "文档脱敏失败"); }
    finally { state.busy = false; updateDocSummary(); }
  }

  // ------------------------------------------------------------------ result view
  function kindLabel(kind, short) { const i = state.kindMap[kind]; return i ? (short ? i.short || i.label : i.label) : kind || ""; }
  function pill(kind) { const cls = ["token", "text_redact", "affine", "scale", "date_shift", "keep"].includes(kind) ? kind : ""; return `<span class="pill ${cls}">${esc(kindLabel(kind, true))}</span>`; }
  function renderResult() {
    const r = state.result; if (!r) return;
    const title = $("#result-title"), sub = $("#result-subtitle"), cards = [];
    let origin = state.resultOrigin;
    if (r.kind === "restored") {
      title.textContent = "还原完成";
      sub.textContent = `已按本机 vault 规则还原并保存为 ${r.output_name}。`;
      const chips = [
        `<span class="summary-chip green">${icon("check")}<strong>已替换 ${fmtNum(r.replaced_tokens)} 处 Token</strong></span>`,
        `<span class="summary-chip"><strong>${fmtNum(r.total_restored_cells != null ? r.total_restored_cells : r.changed_cells)}</strong> 格变更</span>`,
      ];
      if (r.restored_numbers != null) chips.push(`<span class="summary-chip"><strong>${fmtNum(r.restored_numbers)}</strong> 格数值</span>`);
      if (r.restored_dates != null) chips.push(`<span class="summary-chip"><strong>${fmtNum(r.restored_dates)}</strong> 格日期</span>`);
      if (r.unresolved_tokens) chips.push(`<span class="summary-chip warn"><strong>${fmtNum(r.unresolved_tokens)}</strong> 个未还原 Token</span>`);
      cards.push(`<div class="result-card"><div class="card-title">还原摘要</div><div class="summary-chips">${chips.join("")}</div></div>`);
      if (r.restored_columns && r.restored_columns.length) {
        const rows = r.restored_columns.map((c) => `<tr><td>${esc(c.column || "")}</td><td>${esc(c.source || "")}</td><td>${pill(c.kind)}</td><td>${esc(c.agg || "")}</td><td>${fmtNum(c.cells)}</td></tr>`).join("");
        cards.push(`<div class="result-card"><div class="card-title">已还原列</div><div class="table-wrap" style="border-top:1px solid var(--line)"><table class="result-table"><thead><tr><th>输出列</th><th>来源列</th><th>方式</th><th>聚合</th><th>格数</th></tr></thead><tbody>${rows}</tbody></table></div></div>`);
      }
      if (r.preview && r.preview.sheets && r.preview.sheets.length) {
        cards.push(`<div class="result-card"><div class="card-title">还原后预览（${esc(r.preview.sheets[0].sheet)}）</div>${previewTableHtml(r.preview.sheets[0])}</div>`);
      }
    } else if (r.file_type) {
      title.textContent = "文档脱敏完成";
      sub.textContent = `已生成脱敏文档 ${r.output_name}，并在本机保存加密 vault 与任务记录。`;
      const chips = [
        `<span class="summary-chip"><strong>${fmtNum(r.total_replacements)}</strong> 处替换</span>`,
        `<span class="summary-chip"><strong>${fmtNum(r.token_count)}</strong> 个 Token 写入 vault</span>`,
        `<span class="summary-chip green">${icon("lock")}<strong>加密 vault 已保存</strong></span>`,
      ];
      cards.push(`<div class="result-card"><div class="card-title">脱敏摘要</div><div class="summary-chips">${chips.join("")}</div></div>`);
      if (r.field_stats && r.field_stats.length) {
        const rows = r.field_stats.map((f) => `<tr><td class="col-strong">${esc(f.value || f.field || "")}</td><td>${esc(f.kind || "")}</td><td>${fmtNum(f.count != null ? f.count : f.replacements || 0)}</td></tr>`).join("");
        cards.push(`<div class="result-card"><div class="card-title">字段命中</div><div class="table-wrap" style="border-top:1px solid var(--line)"><table class="result-table"><thead><tr><th>字段</th><th>方式</th><th>替换次数</th></tr></thead><tbody>${rows}</tbody></table></div></div>`);
      }
      cards.push(`<div class="result-card"><div class="card-title">脱敏文件</div><div class="summary-chips"><span class="summary-chip">${icon("doc")}<strong>${esc(r.output_name)}</strong></span><span class="summary-chip">${icon("lock")}可在「还原」中还原文档</span></div></div>`);
    } else {
      title.textContent = "脱敏完成";
      sub.textContent = "已生成脱敏副本，并在本机保存加密 vault 与任务记录。原文件未被修改。";
      const counts = r.summary || {}; const run = r.run || {};
      const rows = Number(run.rows || Object.values(r.sheet_rows || {}).reduce((a, b) => a + Number(b || 0), 0));
      const cols = Number(run.columns || (r.policy_rows || []).length);
      const sheetCount = (run.sheets && run.sheets.length) || Object.keys(r.sheet_rows || {}).length || 1;
      const chips = [`<span class="summary-chip">${icon("table")}<strong>${fmtNum(sheetCount)}</strong> 个工作表</span>`, `<span class="summary-chip"><strong>${fmtNum(rows)}</strong> 行</span>`, `<span class="summary-chip"><strong>${fmtNum(cols)}</strong> 列</span>`];
      for (const k of ["token", "text_redact", "affine", "scale", "date_shift", "keep"]) { const n = Number(counts[k] || 0); if (n) chips.push(`<span class="summary-chip${k === "keep" ? "" : " green"}"><strong>${fmtNum(n)}</strong> 列 ${esc(kindLabel(k, true))}</span>`); }
      chips.push(`<span class="summary-chip green">${icon("lock")}<strong>加密 vault 已保存</strong></span>`);
      cards.push(`<div class="result-card"><div class="card-title">脱敏摘要</div><div class="summary-chips">${chips.join("")}</div></div>`);
      const policyRows = r.policy_rows || [];
      if (policyRows.length) {
        const rowsHtml = policyRows.map((row) => `<tr><td>${esc(row.sheet)}</td><td class="col-strong">${esc(row.column)}</td><td>${pill(row.kind)}</td></tr>`).join("");
        cards.push(`<div class="result-card"><div class="card-title">脱敏策略</div><div class="table-wrap" style="border-top:1px solid var(--line)"><table class="result-table"><thead><tr><th>工作表</th><th>列名</th><th>脱敏方式</th></tr></thead><tbody>${rowsHtml}</tbody></table></div></div>`);
      }
      const previews = r.previews || {}; const sheets = Object.keys(previews);
      if (sheets.length) {
        const sheet = sheets.includes(state.previewTab) ? state.previewTab : sheets[0]; state.previewTab = sheet;
        const tabs = sheets.map((n) => `<button type="button" class="preview-tab${n === sheet ? " active" : ""}" data-preview-sheet="${esc(n)}">${esc(n)}</button>`).join("");
        const pv = previews[sheet] || { columns: [], rows: [] };
        cards.push(`<div class="result-card"><div class="card-title-row"><div class="card-title">脱敏后预览</div><div class="preview-tabs">${tabs}</div></div>${previewTableHtml(pv)}<div class="card-foot">仅展示前 ${pv.rows.length} 行（${esc(sheet)}）；完整内容请下载脱敏副本。</div></div>`);
      }
    }
    $("#result-cards").innerHTML = cards.join("");
    const dl = $("#btn-download"); dl.disabled = !r.download_url;
    dl.onclick = () => triggerDownload(state.result && state.result.download_url);
  }
  function openRunDetail(runId) {
    state.activeRunId = runId; state.resultOrigin = "files";
    api(`/api/runs/${encodeURIComponent(runId)}`).then((detail) => {
      const run = detail.run;
      state.result = { run_id: run.id, run, source_filename: run.source_filename, output_name: run.masked_filename, previews: detail.previews || {}, policy_rows: detail.policy_rows || [], summary: null, download_url: detail.download_url, from_history: true, meta: detail.meta || {} };
      state.previewTab = Object.keys(state.result.previews || {})[0] || null; state.resultOrigin = "files"; renderResult(); setView("result");
    }).catch((e) => toast(e.message || "打开任务失败"));
  }

  // ------------------------------------------------------------------ restore
  function renderRestore() {
    const panel = $("#restore-panel"); if (!panel) return;
    $$(".seg-tab").forEach((b) => b.classList.toggle("active", b.dataset.restoreTab === state.restoreTab));
    if (state.restoreTab === "run") renderRestoreRun(panel);
    else renderRestoreProcessed(panel);
  }
  function defaultRestoreName(source) {
    const stem = String(source || "数据").replace(/\.[^.]+$/, "");
    const ext = (String(source).match(/\.[^.]+$/) || [".xlsx"])[0];
    return `${stem}_restored${ext}`;
  }
  function renderRestoreRun(panel) {
    if (!state.runs.length) { panel.innerHTML = `<div class="result-card"><div class="empty-inline pad-inline">还没有脱敏记录。先完成一次脱敏后再来还原。</div></div>`; return; }
    const rows = state.runs.map((run) => `<div class="list-row"><div class="list-main"><div class="list-title">${esc(run.masked_filename)}</div><div class="list-sub">源文件 ${esc(run.source_filename)} · ${shortTime(run.created_at)} · ${(run.sheets || []).length || 1} 个表/文档 · ${run.restorable_count} 个可还原项</div></div><button type="button" class="primary-btn small-btn" data-restore-run="${esc(run.id)}"><span>还原</span></button></div>`).join("");
    panel.innerHTML = `<div class="result-card"><div class="card-title">选择脱敏记录</div><div class="list">${rows}</div></div>`;
  }
  async function restoreRun(runId) {
    const run = state.runs.find((r) => r.id === runId); if (!run) return;
    const output = defaultRestoreName(run.source_filename);
    try {
      toast("正在还原…");
      const res = await api("/api/restore/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ run_id: runId, output_name: output }) });
      state.result = res; state.resultOrigin = "restore"; state.activeRunId = null; state.workspaceFiles = null;
      renderResult(); setView("result"); toast(`已还原并保存：${res.output_name}`);
    } catch (e) { toast(e.message || "还原失败"); }
  }
  function renderRestoreProcessed(panel) {
    const p = state.processed;
    let html = `<div class="result-card"><div class="card-title-row"><div class="card-title">处理后表格还原</div><button type="button" class="secondary-btn small" id="btn-processed-pick">${icon("upload")}选择 .xlsx</button><input type="file" id="processed-input" accept=".xlsx" hidden></div><div class="card-foot">支持筛选、分类汇总、透视等处理后的 .xlsx；按 Token 命中与列名自动匹配历史 vault，还原 Token 与可逆数值/日期列。</div></div>`;
    if (p) {
      const runs = p.runs || [];
      if (!runs.length) html += `<div class="result-card"><div class="empty-inline pad-inline">找到 ${fmtNum(p.tokens_found)} 个 Token，但没有可匹配的脱敏记录。请确认处理后表格与当前工作区的脱敏记录来自同一工作区。</div></div>`;
      else {
        const options = runs.map((r) => `<option value="${esc(r.id)}"${state.restoreRunId === r.id ? " selected" : ""}>${esc(r.masked_filename)}（Token 命中 ${r.token_hits} · 列命中 ${r.column_hits}）</option>`).join("");
        html += `<div class="result-card"><div class="card-title">匹配结果 · 找到 ${fmtNum(p.tokens_found)} 个 Token</div><div class="form-grid pad"><label>处理后的文件</label><div class="form-value">${esc(p.filename)}</div><label>匹配的脱敏记录</label><div class="select-wrap"><select class="policy-select" id="processed-run-select">${options}</select></div><label>输出文件名</label><input class="text-input" id="processed-output-name" value="${esc(state.restoreOutputName || p.output_name || "")}"></div><div class="inline-actions pad"><button type="button" class="primary-btn" id="btn-processed-apply"><span>开始还原</span>${icon("arrow-right")}</button></div></div>`;
      }
    }
    panel.innerHTML = html;
  }
  async function processedInspect(file) {
    if (!file) return;
    try {
      toast("正在扫描处理后的表格…");
      const res = await api("/api/restore/processed/inspect", { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, body: file });
      state.processed = res; state.restoreRunId = res.runs && res.runs.length ? res.runs[0].id : null; state.restoreOutputName = res.output_name || "";
      renderRestore();
    } catch (e) { toast(e.message || "扫描失败"); }
  }
  async function processedApply() {
    if (!state.processed) return;
    const runId = ($("#processed-run-select") || {}).value; if (!runId) { toast("请选择匹配的脱敏记录"); return; }
    const output = (($("#processed-output-name") || {}).value || "").trim();
    state.restoreRunId = runId; state.restoreOutputName = output;
    try {
      toast("正在还原处理后表格…");
      const res = await api("/api/restore/processed/apply", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ file_id: state.processed.file_id, run_id: runId, output_name: output }) });
      state.result = res; state.resultOrigin = "restore"; state.activeRunId = null; state.workspaceFiles = null;
      renderResult(); setView("result"); toast(`已还原并保存：${res.output_name}`);
    } catch (e) { toast(e.message || "还原失败"); }
  }

  // ------------------------------------------------------------------ files / downloads
  async function loadFiles() {
    try { const d = await api("/api/workspace/files"); state.files = d.files || []; state.workspaceFiles = d.files || []; const w = $("#files-workspace"); if (w) w.textContent = "工作区：" + d.workspace_dir; }
    catch (e) { toast(e.message || "读取文件列表失败"); state.files = []; }
    renderFiles();
  }
  function renderFiles() {
    const wrap = $("#files-list"); if (!wrap) return;
    const q = state.fileQuery.toLowerCase();
    const items = state.files.filter((f) => (state.fileFilter === "all" || f.kind === state.fileFilter) && (!q || (f.name + f.path).toLowerCase().includes(q)));
    if (!items.length) { wrap.innerHTML = `<div class="empty-inline pad-inline">暂无符合条件的文件。完成脱敏或还原后会出现在这里。</div>`; return; }
    wrap.innerHTML = items.map((f) => `<div class="file-row"><span class="file-kind-icon">${icon(f.kind === "upload" ? "upload" : f.kind === "restored" ? "undo" : f.kind === "report" ? "clipboard" : f.kind === "masked" ? "shield" : "files")}</span><div class="list-main"><div class="list-title">${esc(f.name)}</div><div class="list-sub">${esc(f.kind_label)} · ${fmtSize(f.size)} · ${shortTime(f.modified_at)} · ${esc(f.path)}</div></div><div class="row-actions"><button type="button" class="secondary-btn small" data-preview-path="${esc(f.path)}">${icon("eye")}预览</button><button type="button" class="secondary-btn small" data-download-url="${esc(f.download_url)}">${icon("download")}下载</button></div></div>`).join("");
  }
  async function previewWorkspaceFile(path) {
    try {
      const preview = await api("/api/workspace/file/preview?" + new URLSearchParams({ path }));
      let html = "";
      if (preview.kind === "xlsx") {
        for (const sheet of preview.sheets || []) html += `<div class="card-subtitle">${esc(sheet.sheet)}（前 ${sheet.rows.length} 行）</div>${previewTableHtml(sheet)}`;
      } else if (preview.kind === "text" || preview.kind === "docx") {
        html = `<pre class="preview-text">${esc(preview.text || "")}</pre>`;
      } else html = `<div class="empty-inline">${esc(preview.note || "请下载查看。")}</div>`;
      html += `<div class="inline-actions pad"><button type="button" class="primary-btn small-btn" data-download-url="/api/workspace/file?${new URLSearchParams({ path, download: "1" })}">${icon("download")}下载文件</button></div>`;
      openModal(preview.name || path, html);
    } catch (e) { toast(e.message || "预览失败"); }
  }

  // ------------------------------------------------------------------ policy / audit
  async function loadPolicy() {
    try { const d = await api("/api/policy"); state.policyYaml = d.yaml || ""; const ta = $("#policy-yaml"); if (ta) ta.value = state.policyYaml; const p = $("#policy-path"); if (p) p.textContent = "保存位置：" + (d.saved_path || ""); }
    catch (e) { toast(e.message || "读取策略失败"); }
  }
  async function savePolicy() {
    const ta = $("#policy-yaml"); if (!ta) return;
    try {
      const d = await api("/api/policy/import", { method: "POST", headers: { "Content-Type": "application/x-yaml" }, body: ta.value });
      state.policyYaml = d.yaml || ta.value; toast("策略已保存，对新读取的文件生效。");
    } catch (e) { toast(e.message || "保存策略失败"); }
  }
  async function loadAudit() {
    try { const d = await api("/api/audit?limit=500"); state.auditEvents = d.events || []; const p = $("#audit-path"); if (p) p.textContent = "日志文件：" + (d.path || ""); const a = $("#btn-audit-download"); if (a) a.href = d.download_url || "/api/audit/download"; }
    catch (e) { toast(e.message || "读取审计日志失败"); state.auditEvents = []; }
    renderAudit();
  }
  function auditSummary(e) {
    const keys = ["source_filename", "masked_filename", "output_name", "run_id", "fields", "replacements", "replaced_tokens", "unresolved_tokens", "changed_cells", "rows", "columns", "file_type"];
    return keys.filter((k) => e[k] != null && e[k] !== "").map((k) => `${k}: ${e[k]}`).join(" · ");
  }
  function renderAudit() {
    const wrap = $("#audit-list"); if (!wrap) return;
    const q = state.auditQuery.toLowerCase();
    const items = state.auditEvents.filter((e) => !q || JSON.stringify(e).toLowerCase().includes(q));
    if (!items.length) { wrap.innerHTML = `<div class="empty-inline pad-inline">暂无审计记录。</div>`; return; }
    wrap.innerHTML = items.map((e) => `<div class="list-row"><span class="pill event-pill">${esc(e.event || "event")}</span><div class="list-main"><div class="list-title">${esc(auditSummary(e) || e.run_id || e.event || "")}</div><div class="list-sub">${esc(e.timestamp || "")}${e.user ? " · " + esc(e.user) : ""}${e.source ? " · " + esc(e.source) : ""}</div></div></div>`).join("");
  }

  // ------------------------------------------------------------------ settings
  async function updateSettings(patch) {
    const res = await api("/api/settings", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patch) });
    state.settings = res.settings; state.workspaceFiles = null; updateModelLabel(); return res.settings;
  }
  function providerFromBase(url) {
    for (const [key, p] of Object.entries(PROVIDERS)) if (String(url || "").startsWith(p.base_url.replace(/\/v1$/, ""))) return key;
    return "deepseek";
  }
  function renderSettings() {
    const wrap = $("#settings-right"); if (!wrap || !state.settings) return;
    $$(".settings-subitem").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.settingsTab));
    const s = state.settings; const tab = state.settingsTab;
    if (tab === "about") {
      const version = (state.boot && state.boot.app && state.boot.app.version) || "0.4.0";
      wrap.innerHTML = `<h1>关于</h1><p class="settings-desc">datamask 桌面版 · 本地优先的脱敏、还原与 Agent 分析工作台，界面与交互参考 OpenCode Rune。</p><div class="settings-section-title">应用信息</div><div class="settings-card"><div class="setting-row"><div class="setting-title">版本</div><div class="setting-desc">datamask 桌面版 v${esc(version)}</div></div><div class="setting-row"><div class="setting-title">已内置功能</div><div class="setting-desc">Excel（.xlsx/.xls）策略脱敏、Word/PDF（含扫描版 OCR）字段脱敏、脱敏记录还原、处理后表格还原、文件与下载、策略配置、审计日志、Agent 脱敏后分析。</div></div><div class="setting-row"><div class="setting-title">项目仓库</div><div class="setting-value">github.com/renengade/datamask</div></div></div>`;
    } else if (tab === "prefs") {
      wrap.innerHTML = `<h1>偏好设置</h1><p class="settings-desc">自定义 datamask 桌面版的默认行为</p><div class="settings-section-title">常规</div><div class="settings-card"><div class="setting-row"><div class="setting-title">关闭窗口时的行为</div><div class="setting-desc">选择点击窗口关闭按钮后，是仅隐藏窗口让后台继续运行，还是直接退出整个程序（含后台守护进程）。</div><div class="form-inline"><select class="policy-select" id="set-close-behavior"><option value="background"${s.close_behavior === "background" ? " selected" : ""}>关闭窗口，后台继续运行</option><option value="quit"${s.close_behavior === "quit" ? " selected" : ""}>直接退出程序（停止后台）</option></select><button type="button" class="primary-btn small-btn" id="btn-save-prefs"><span>保存</span></button></div></div><div class="setting-row"><div class="setting-title">默认策略建议</div><div class="setting-desc">日期 → 日期平移；文本 → 一致性 Token；数值 → 保留原值。可在「策略」页修改。</div></div><div class="setting-row"><div class="setting-title">本地处理</div><div class="setting-desc">文件只在本机工作区与本地守护进程中处理，不上传云端；只有 Agent 分析会把脱敏后的数据发送给你配置的 LLM API。</div></div></div>`;
    } else if (tab === "workspace") {
      const d = s.daemon || {};
      wrap.innerHTML = `<h1>工作区与后台</h1><p class="settings-desc">设置本地工作区目录（上传、脱敏副本、还原文件、下载、vault、任务记录、审计日志都保存在这里）。</p><div class="settings-section-title">本地工作区</div><div class="settings-card"><div class="setting-row"><div class="setting-title">工作区目录</div><div class="setting-desc">切换后任务记录与文件列表会读取新目录；旧目录数据不会被删除。</div><div class="form-inline"><input class="text-input" id="set-workspace" value="${esc(s.workspace_dir || "")}" spellcheck="false"><button type="button" class="primary-btn small-btn" id="btn-save-workspace"><span>保存并切换</span></button></div></div><div class="setting-row"><div class="setting-title">当前目录</div><div class="setting-value">${esc(s.workspace_dir || "")}</div></div></div><div class="settings-section-title">后台守护进程</div><div class="settings-card"><div class="setting-row"><div class="setting-title">状态：运行中</div><div class="setting-desc">PID ${esc(d.pid || "-")} · ${esc(d.url || "")} · 启动于 ${esc(shortTime(d.started_at))}</div><div class="form-inline"><button type="button" class="secondary-btn small" id="btn-stop-daemon">停止后台守护进程</button><span class="muted">命令行也可执行 ./datamask-desktop --quit</span></div></div></div>`;
    } else if (tab === "api") {
      const llm = s.llm || {}; const active = providerFromBase(llm.base_url);
      const provChips = Object.entries(PROVIDERS).map(([k, p]) => `<button type="button" class="chip clickable${k === active ? " active" : ""}" data-provider="${k}" title="${esc(p.base_url)}">${esc(p.label)}</button>`).join("");
      wrap.innerHTML = `<h1>API 连接</h1><p class="settings-desc">参考 OpenCode 的 API 方式配置 OpenAI 兼容模型服务。默认提供 DeepSeek、OpenCode、GLM、Kimi、Qwen；Agent 分析只会把脱敏后的数据发送给该 API。</p><div class="settings-section-title">模型提供商</div><div class="chips pad" id="provider-chips">${provChips}</div><div class="settings-card"><div class="setting-row"><div class="setting-title">Base URL</div><input class="text-input" id="set-llm-base" value="${esc(llm.base_url || "")}" spellcheck="false"></div><div class="setting-row"><div class="setting-title">模型</div><input class="text-input" id="set-llm-model" value="${esc(llm.model || "")}" list="model-suggestions" spellcheck="false"><datalist id="model-suggestions"></datalist></div><div class="setting-row"><div class="setting-title">API Key</div><input class="text-input" id="set-llm-key" type="password" placeholder="${llm.has_api_key ? "已保存（留空保持不变）" : "输入 API Key"}" autocomplete="off"><div class="setting-desc" style="margin-top:6px">Key 只保存在本机设置文件（权限 0600），不会回显。</div></div><div class="setting-row"><div class="setting-title">调用模式与参数</div><div class="form-inline wrap"><div class="select-wrap"><select class="policy-select" id="set-llm-mode"><option value="code"${llm.mode !== "direct" ? " selected" : ""}>code · 本地执行（推荐）</option><option value="direct"${llm.mode === "direct" ? " selected" : ""}>direct · 直出结果</option></select></div><input class="text-input short" id="set-llm-temp" type="number" step="0.1" min="0" max="2" value="${esc(llm.temperature != null ? llm.temperature : 0.2)}" title="temperature"><input class="text-input short" id="set-llm-timeout" type="number" min="5" step="5" value="${esc(llm.timeout != null ? llm.timeout : 120)}" title="timeout"><label class="check-line"><input type="checkbox" id="set-llm-mock"${llm.mock ? " checked" : ""}> 离线 Mock（不调用 API）</label></div></div></div><div class="inline-actions" style="margin-top:14px"><button type="button" class="primary-btn" id="btn-save-api"><span>保存 API 配置</span>${icon("check")}</button></div>`;
      const updateModels = () => {
        const key = providerFromBase(($("#set-llm-base") || {}).value || "");
        const dl = $("#model-suggestions"); if (dl && PROVIDERS[key]) dl.innerHTML = PROVIDERS[key].models.map((m) => `<option value="${esc(m)}"></option>`).join("");
      };
      updateModels();
    }
  }
  async function savePrefs() {
    try { const v = $("#set-close-behavior").value; await updateSettings({ close_behavior: v }); toast("偏好已保存"); }
    catch (e) { toast(e.message); }
  }
  async function saveWorkspace() {
    const val = ($("#set-workspace") || {}).value || "";
    try { const s = await updateSettings({ workspace_dir: val }); toast(`工作区已切换到：${s.workspace_dir}`); await refreshRuns(); renderSettings(); }
    catch (e) { toast(e.message || "切换工作区失败"); }
  }
  async function saveApi() {
    try {
      const patch = {
        base_url: ($("#set-llm-base") || {}).value || "",
        model: ($("#set-llm-model") || {}).value || "",
        mode: ($("#set-llm-mode") || {}).value || "code",
        temperature: Number(($("#set-llm-temp") || {}).value || 0.2),
        timeout: Number(($("#set-llm-timeout") || {}).value || 120),
        mock: Boolean(($("#set-llm-mock") || {}).checked),
      };
      const key = (($("#set-llm-key") || {}).value || "").trim(); if (key) patch.api_key = key;
      await updateSettings({ llm: patch }); toast("API 连接配置已保存"); renderSettings();
    } catch (e) { toast(e.message || "保存失败"); }
  }

  // ------------------------------------------------------------------ header menu / all runs
  function closeHeaderMenu() { const m = $("#header-menu"); if (m) m.remove(); }
  function toggleHeaderMenu() {
    if ($("#header-menu")) { closeHeaderMenu(); return; }
    const menu = document.createElement("div"); menu.id = "header-menu"; menu.className = "popover-menu";
    menu.innerHTML = `<button type="button" class="popover-item" data-menu-action="download">${icon("download")}下载当前文件</button><button type="button" class="popover-item" data-menu-action="files">${icon("files")}文件与下载</button><button type="button" class="popover-item" data-menu-action="new">${icon("edit")}新建任务</button>`;
    $("#main-panel").appendChild(menu);
    menu.addEventListener("click", (e) => {
      const t = e.target.closest("[data-menu-action]"); if (!t) return; const act = t.dataset.menuAction; closeHeaderMenu();
      if (act === "download" && state.result) triggerDownload(state.result.download_url);
      else if (act === "files") goNav("files"); else if (act === "new") resetNewTask();
    });
  }
  function renderAllRuns(query) {
    const wrap = $("#all-runs-list"); if (!wrap) return;
    const q = String(query || "").trim().toLowerCase();
    const runs = state.runs.filter((run) => !q || [run.source_filename, run.masked_filename, run.id, (run.sheets || []).join(" ")].join(" ").toLowerCase().includes(q));
    if (!runs.length) { wrap.innerHTML = `<div class="empty-inline">${q ? "没有找到匹配的任务。" : "还没有任务，新建一次脱敏后会出现在这里。"}</div>`; return; }
    wrap.innerHTML = runs.map((run) => `<button type="button" class="task-row" data-run-id="${esc(run.id)}"><span class="task-icon">${icon("target")}</span><span class="task-row-main"><span class="task-title">${esc(run.masked_filename || run.source_filename || run.id)}</span><span class="task-sub">源文件 ${esc(run.source_filename)} · ${(run.sheets || []).length || 1} 个工作表 · ${fmtNum(run.rows)} 行</span></span><span class="task-date">${esc(shortTime(run.created_at))}</span></button>`).join("");
  }

  // ------------------------------------------------------------------ drag/drop
  function hasFiles(e) { const t = e.dataTransfer && e.dataTransfer.types; return Boolean(t && Array.from(t).includes("Files")); }
  function showDrag(show) { const o = $("#drag-overlay"); if (o) o.classList.toggle("hidden", !show); const dt = $("#drag-text"); if (dt) dt.textContent = state.view === "restore" ? "释放以载入处理后的 .xlsx 表格" : state.view === "mask" ? "释放以载入 .xlsx / .xls / .docx / .pdf" : "释放以上传文件（先脱敏再分析）"; }

  // ------------------------------------------------------------------ events
  function bindEvents() {
    $$(".nav-item").forEach((b) => b.addEventListener("click", () => goNav(b.dataset.nav)));
    $$("[data-nav-aux]").forEach((b) => b.addEventListener("click", () => goNav(b.dataset.navAux)));
    const toggleSidebar = () => $("#app").classList.toggle("sidebar-collapsed");
    $("#btn-menu").addEventListener("click", toggleSidebar); $("#btn-panel").addEventListener("click", toggleSidebar);
    $("#btn-filter-runs").addEventListener("click", () => goNav("all"));
    $("#sidebar-show-more").addEventListener("click", () => { state.sidebarExpanded = !state.sidebarExpanded; renderSidebarRuns(); });
    $("#sidebar-runs").addEventListener("click", (e) => {
      const rb = e.target.closest("[data-run-id]"); if (rb) { openRunDetail(rb.dataset.runId); return; }
      if (e.target.closest("[data-side-new]")) resetNewTask();
    });
    $("#all-runs-list").addEventListener("click", (e) => { const rb = e.target.closest("[data-run-id]"); if (rb) openRunDetail(rb.dataset.runId); });
    $("#all-project-new").addEventListener("click", resetNewTask);
    $("#all-search").addEventListener("input", (e) => renderAllRuns(e.target.value));
    $("#btn-header-more").addEventListener("click", toggleHeaderMenu);
    document.addEventListener("click", (e) => {
      if (!e.target.closest("#header-menu") && !e.target.closest("#btn-header-more")) closeHeaderMenu();
      if (!e.target.closest("#composer") && !e.target.closest("#composer-menu")) closeComposerMenu();
    });
    document.addEventListener("click", (e) => {
      const dl = e.target.closest("[data-download-url]"); if (dl) { triggerDownload(dl.dataset.downloadUrl); return; }
      if (e.target.closest("[data-go-files]")) goNav("files");
      const rm = e.target.closest("[data-remove-attachment]"); if (rm) { state.agent.attachments = state.agent.attachments.filter((a) => a.path !== rm.dataset.removeAttachment); renderComposerChips(); }
      const pv = e.target.closest("[data-preview-path]"); if (pv) previewWorkspaceFile(pv.dataset.previewPath);
      const rr = e.target.closest("[data-restore-run]"); if (rr) restoreRun(rr.dataset.restoreRun);
    });

    // agent composer
    const agentInput = $("#agent-input");
    agentInput.addEventListener("input", () => { closeComposerMenu(); updateComposerMenu(); });
    agentInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendAgent(); }
      else if (e.key === "Escape") closeComposerMenu();
    });
    $("#composer-menu").addEventListener("mousedown", (e) => e.preventDefault());
    $("#composer-menu").addEventListener("click", (e) => {
      const cmd = e.target.closest("[data-insert-command]"); if (cmd) { insertComposerText("/" + cmd.dataset.insertCommand + " "); return; }
      const f = e.target.closest("[data-insert-file]"); if (f) insertComposerText("@" + f.dataset.insertFile + " ");
    });
    $("#btn-agent-upload").addEventListener("click", () => $("#agent-file-input").click());
    $("#agent-file-input").addEventListener("change", (e) => { const f = e.target.files[0]; if (f) handleAgentFile(f); });
    $("#btn-agent-send").addEventListener("click", sendAgent);
    $("#btn-agent-new").addEventListener("click", resetNewTask);
    $("#btn-agent-files").addEventListener("click", () => goNav("files"));

    // mask pickers
    $("#pick-xlsx").addEventListener("click", () => $("#file-input").click());
    $("#pick-doc").addEventListener("click", () => $("#doc-input").click());
    const maskInp = $("#file-input"); maskInp.setAttribute("accept", ".xlsx,.xls");
    maskInp.addEventListener("change", (e) => { const f = e.target.files[0]; if (f) handleMaskFile(f); });
    $("#doc-input").addEventListener("change", (e) => { const f = e.target.files[0]; if (f) handleDocFile(f); });
    $("#btn-replace").addEventListener("click", () => maskInp.click());
    $("#btn-doc-replace").addEventListener("click", () => $("#doc-input").click());
    $("#output-name").addEventListener("input", (e) => { state.outputName = e.target.value; });
    $("#doc-output-name").addEventListener("input", (e) => { state.doc.outputName = e.target.value; });
    $("#sheet-sections").addEventListener("change", (e) => {
      const t = e.target;
      if (t.matches("select.policy-select")) {
        const sheet = t.dataset.sheet, col = t.dataset.col; if (state.states[sheet] && state.states[sheet][col]) state.states[sheet][col].kind = t.value;
        const info = state.upload.sheets.find((s) => s.sheet === sheet); const ci = info && info.columns.find((c) => c.name === col); const row = t.closest(".policy-row"); if (row && ci) row.classList.toggle("modified", t.value !== ci.kind); updateWorkspaceSummary();
      } else if (t.matches("input.sheet-check")) {
        const sheet = t.dataset.sheet; if (t.checked) state.selectedSheets.add(sheet); else state.selectedSheets.delete(sheet);
        const card = t.closest(".sheet-card"); if (card) { card.classList.toggle("excluded", !t.checked); const tag = card.querySelector(".sheet-excluded-tag"); if (tag) tag.classList.toggle("hidden", t.checked); } updateWorkspaceSummary();
      }
    });
    $("#btn-run-mask").addEventListener("click", () => { if (state.view === "doc") runDocMask(); else runMask(); });
    $("#btn-new-mask").addEventListener("click", resetNewTask);
    $("#btn-result-files").addEventListener("click", () => goNav("files"));
    $("#result-cards").addEventListener("click", (e) => { const t = e.target.closest("[data-preview-sheet]"); if (t) { state.previewTab = t.dataset.previewSheet; renderResult(); } });

    // doc fields
    $("#btn-doc-add-field").addEventListener("click", () => { state.doc.fields.push({ value: "", kind: "token" }); renderDocFields(); const inputs = $$("[data-doc-field-value]"); if (inputs.length) inputs[inputs.length - 1].focus(); });
    $("#doc-fields").addEventListener("input", (e) => { const t = e.target; if (t.matches("[data-doc-field-value]")) { state.doc.fields[Number(t.dataset.docFieldValue)].value = t.value; updateDocSummary(); } });
    $("#doc-fields").addEventListener("change", (e) => { const t = e.target; if (t.matches("[data-doc-field-kind]")) { state.doc.fields[Number(t.dataset.docFieldKind)].kind = t.value; } });
    $("#doc-fields").addEventListener("click", (e) => { const rm = e.target.closest("[data-doc-field-remove]"); if (rm) { state.doc.fields.splice(Number(rm.dataset.docFieldRemove), 1); renderDocFields(); } });
    $("#doc-candidates").addEventListener("click", (e) => { const c = e.target.closest("[data-doc-candidate]"); if (!c) return; const val = c.dataset.docCandidate; if (!state.doc.fields.some((f) => f.value === val)) state.doc.fields.push({ value: val, kind: "token" }); renderDocFields(); });

    // restore
    $$(".seg-tab").forEach((b) => b.addEventListener("click", () => { state.restoreTab = b.dataset.restoreTab; state.processed = null; state.restoreResult = null; renderRestore(); }));
    $("#restore-panel").addEventListener("click", (e) => {
      if (e.target.closest("#btn-processed-pick")) { const inp = document.createElement("input"); inp.type = "file"; inp.accept = ".xlsx"; inp.onchange = () => processedInspect(inp.files[0]); inp.click(); return; }
      if (e.target.closest("#btn-processed-apply")) processedApply();
    });
    $("#restore-panel").addEventListener("change", (e) => { if (e.target.id === "processed-run-select") state.restoreRunId = e.target.value; if (e.target.id === "processed-output-name") state.restoreOutputName = e.target.value; });

    // files
    $("#files-search").addEventListener("input", (e) => { state.fileQuery = e.target.value; renderFiles(); });
    $("#files-filters").addEventListener("click", (e) => { const b = e.target.closest("[data-file-kind]"); if (!b) return; state.fileFilter = b.dataset.fileKind; $$("#files-filters [data-file-kind]").forEach((x) => x.classList.toggle("active", x === b)); renderFiles(); });
    $("#btn-files-refresh").addEventListener("click", loadFiles);

    // policy
    $("#btn-policy-save").addEventListener("click", savePolicy);
    $("#btn-policy-reset").addEventListener("click", async () => { try { const d = await api("/api/policy/reset", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); state.policyYaml = d.yaml || ""; $("#policy-yaml").value = state.policyYaml; toast("已恢复默认策略"); } catch (e) { toast(e.message); } });
    $("#btn-policy-export").addEventListener("click", () => triggerDownload("/api/policy/export"));
    $("#btn-policy-import").addEventListener("click", () => $("#policy-import-input").click());
    $("#policy-import-input").addEventListener("change", async (e) => { const f = e.target.files[0]; if (!f) return; try { const text = await f.text(); const d = await api("/api/policy/import", { method: "POST", headers: { "Content-Type": "application/x-yaml" }, body: text }); state.policyYaml = d.yaml || text; $("#policy-yaml").value = state.policyYaml; toast("策略 YAML 已导入并保存"); } catch (err) { toast(err.message || "导入失败"); } finally { e.target.value = ""; } });

    // audit
    $("#audit-search").addEventListener("input", (e) => { state.auditQuery = e.target.value; renderAudit(); });
    $("#btn-audit-refresh").addEventListener("click", loadAudit);

    // settings
    $("#settings-back").addEventListener("click", resetNewTask);
    $("#settings-subnav").addEventListener("click", (e) => { const b = e.target.closest("[data-tab]"); if (!b) return; state.settingsTab = b.dataset.tab; renderSettings(); });
    $("#settings-right").addEventListener("click", async (e) => {
      if (e.target.closest("#btn-save-prefs")) savePrefs();
      else if (e.target.closest("#btn-save-workspace")) saveWorkspace();
      else if (e.target.closest("#btn-stop-daemon")) { if (confirm("确定停止后台守护进程？当前页面将无法继续使用，直到再次运行 ./datamask-desktop。")) { try { await api("/api/shutdown", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }); toast("后台守护进程正在停止…"); } catch (err) { toast(err.message); } } }
      else if (e.target.closest("#btn-save-api")) saveApi();
      else { const p = e.target.closest("[data-provider]"); if (p) { const key = p.dataset.provider; const prov = PROVIDERS[key]; if (prov) { $("#set-llm-base").value = prov.base_url; $("#set-llm-model").value = prov.models[0]; $$("#provider-chips [data-provider]").forEach((x) => x.classList.toggle("active", x === p)); const dl = $("#model-suggestions"); if (dl) dl.innerHTML = prov.models.map((m) => `<option value="${esc(m)}"></option>`).join(""); } } }
    });
    $("#settings-right").addEventListener("change", (e) => { if (e.target.id === "set-llm-base") { const key = providerFromBase(e.target.value); const dl = $("#model-suggestions"); if (dl && PROVIDERS[key]) dl.innerHTML = PROVIDERS[key].models.map((m) => `<option value="${esc(m)}"></option>`).join(""); } });

    // modal
    $("#modal-close").addEventListener("click", closeModal);
    $("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") { closeHeaderMenu(); closeComposerMenu(); closeModal(); showDrag(false); state.dragDepth = 0; } });

    // drag/drop
    window.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); state.dragDepth++; showDrag(true); });
    window.addEventListener("dragover", (e) => { if (!hasFiles(e)) return; e.preventDefault(); if (e.dataTransfer) e.dataTransfer.dropEffect = "copy"; });
    window.addEventListener("dragleave", (e) => { if (!hasFiles(e)) return; state.dragDepth = Math.max(0, state.dragDepth - 1); if (!state.dragDepth) showDrag(false); });
    window.addEventListener("drop", (e) => {
      if (!hasFiles(e)) return; e.preventDefault(); state.dragDepth = 0; showDrag(false);
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]; if (!file) return;
      if (state.view === "restore") processedInspect(file);
      else if (state.view === "mask" || state.view === "workspace" || state.view === "doc") handleMaskFile(file);
      else handleAgentFile(file);
    });
  }

  async function init() {
    bindEvents();
    try {
      const boot = await api("/api/bootstrap");
      state.boot = boot; state.settings = boot.settings || {}; state.kindOptions = boot.kind_options || []; state.commands = boot.commands || [];
      state.kindMap = Object.fromEntries(state.kindOptions.map((k) => [k.value, k])); state.runs = boot.runs || [];
      updateModelLabel(); renderComposerChips(); renderSidebarRuns(); renderAllRuns(""); renderSettings(); setView("new");
    } catch (e) { toast(e.message || "无法连接到本地服务"); }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
