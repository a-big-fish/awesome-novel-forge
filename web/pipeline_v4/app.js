(() => {
  "use strict";
  const state = { health: null, overview: null, capabilities: null, session: "", activeBookId: "", bookDetail: null, publisherInfo: null, setup: null, settings: null, settingsBusy: false, settingsEpoch: 0, setupBusy: false, setupStatusEpoch: 0, setupDoneExpanded: false, busy: false, marketInfo: undefined, errorCatalog: [], modelsFetchedOnce: false, reviewRunId: "", reviewBundle: null, reviewShowAll: false, publisherStopNote: "", setupJobs: new Map(), setupJobOrder: [], setupJobPolls: new Set(), setupJobCallbacks: new Map(), setupJobWaiters: new Map() };
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const titles = { setup: "启动准备", desk: "书桌", proposal: "开书建议", market: "市场风向", documents: "设定与大纲", writing: "创作", review: "审稿", release: "发布资料", system: "系统诊断" };
  const docState = { bookId: "", list: null, path: "", doc: null, history: [], saved: null, impact: null, diff: null };
  const supervisorState = { bookId: "", sessions: [], loading: false, timer: null, message: "", messageKind: "" };
  const globalReviewState = { bookId: "", reviews: [], loading: false, timer: null, message: "", messageKind: "" };
  const reviewFinalState = { runId: "", loading: false, message: "", error: "" };
  const publisherSetupState = { bookId: "", installer: null, runtime: null, running: false, share: null, error: "" };
  const logState = { items: [], truncated: false };
  const marketState = { kind: "market", reports: { market: [], platform: [] }, jobs: { market: [], platform: [] }, profiles: [], resources: null, selectedReportId: "", reportSignature: "", loading: false, pendingReload: false, timer: null, starting: false, cancelling: false, resourceKey: "" };
  const renameState = { bookId: "", folder: "", busy: false, seq: 0 };
  let pendingQuote = null;
  let reviewQuotes = [];
  let reviewUndoStack = [];
  let reviewRedoStack = [];

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[char]));
  }

  function publisherEnabled() {
    const fromSettings = state.settings?.publisher_enabled;
    if (typeof fromSettings === "boolean") return fromSettings;
    return state.setup?.publisher_enabled === true;
  }

  function mdInline(text) {
    return escapeHtml(text).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/\*([^*]+)\*/g, "<em>$1</em>");
  }
  function markdownToHtml(text) {
    const lines = String(text || "").replace(/\r\n/g, "\n").split("\n");
    const out = []; let paragraph = []; let list = null; let inCode = false; let code = [];
    const inline = () => { if (paragraph.length) { out.push(`<p>${mdInline(paragraph.join("\n")).replace(/\n/g, "<br>")}</p>`); paragraph = []; } };
    const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (/^```/.test(line)) { if (inCode) { out.push(`<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`); code = []; inCode = false; } else { inline(); closeList(); inCode = true; } continue; }
      if (inCode) { code.push(line); continue; }
      if (!line.trim()) { inline(); closeList(); continue; }
      if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
        inline(); closeList(); const header = line.split("|").slice(1, -1).map((c) => mdInline(c.trim()));
        let table = `<table><thead><tr>${header.map((c) => `<th>${c}</th>`).join("")}</tr></thead><tbody>`; i += 2;
        for (; i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i]); i += 1) table += `<tr>${lines[i].split("|").slice(1, -1).map((c) => `<td>${mdInline(c.trim())}</td>`).join("")}</tr>`;
        out.push(`${table}</tbody></table>`); i -= 1; continue;
      }
      const heading = line.match(/^(#{1,6})\s+(.+)$/);
      if (heading) { inline(); closeList(); const level = heading[1].length; out.push(`<h${level}>${mdInline(heading[2])}</h${level}>`); continue; }
      if (/^\s*(?:---+|\*\*\*+)\s*$/.test(line)) { inline(); closeList(); out.push("<hr>"); continue; }
      const quote = line.match(/^\s*>\s?(.*)$/);
      if (quote) { inline(); closeList(); out.push(`<blockquote>${mdInline(quote[1])}</blockquote>`); continue; }
      const ul = line.match(/^\s*[-*]\s+(.+)$/); const ol = line.match(/^\s*\d+\.\s+(.+)$/);
      if (ul || ol) {
        inline(); const type = ul ? "ul" : "ol"; if (list !== type) { closeList(); out.push(`<${type}>`); list = type; }
        out.push(`<li>${mdInline((ul || ol)[1])}</li>`); continue;
      }
      closeList(); paragraph.push(line.trim());
    }
    if (inCode) out.push(`<pre><code>${escapeHtml(code.join("\n"))}</code></pre>`);
    inline(); closeList();
    return out.join("\n");
  }

  function requestKey() {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
    return `ui-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  }

  const consoleState = { seq: 0, timer: null, kind: "", id: "", title: "", running: false };
  let proposalEditors = [];
  let consolePinned = true;

  function renderConsoleLines(data, message = "") {
    const output = $("#task-console-output");
    const lines = data && Array.isArray(data.lines) ? data.lines : [];
    if (lines.length) {
      const stick = output.scrollHeight - output.scrollTop - output.clientHeight < 24 || consolePinned;
      output.textContent = lines.map((line) => line.text).join("\n");
      if (stick) output.scrollTop = output.scrollHeight;
      const lastCommand = [...lines].reverse().find((line) => line.kind === "command");
      const lastLine = lastCommand || lines[lines.length - 1];
      $("#task-console-command").textContent = (lastCommand ? "最后命令：" : "最近输出：") + lastLine.text.split("\n")[0].slice(0, 220);
    } else {
      output.textContent = message || "任务已启动，等待 Codex 输出第一条进度…";
    }
  }

  function readTaskConsole(kind, id, sequence) {
    clearTimeout(consoleState.timer);
    const tick = async () => {
      if (sequence !== consoleState.seq || !consoleState.running) return;
      try {
        const data = await api(`/consoles/${kind}/${encodeURIComponent(id)}`);
        if (sequence !== consoleState.seq || !consoleState.running) return;
        renderConsoleLines(data);
        consoleState.timer = setTimeout(tick, 850);
      } catch (error) {
        if (sequence === consoleState.seq) $("#task-console-output").textContent = `控制台读取失败：${error.message}`;
      }
    };
    tick();
  }

  function startTaskConsole(kind, id, title) {
    consoleState.seq += 1;
    consoleState.running = true;
    consoleState.kind = kind; consoleState.id = id; consoleState.title = title;
    const panel = $("#task-console");
    panel.hidden = false; panel.classList.add("collapsed");
    consolePinned = true;
    $("#task-console-title").textContent = title;
    $("#task-console-status").textContent = "已启动，等待真实事件…";
    $("#task-console-command").textContent = "等待真实事件…";
    $("#task-console-progress").removeAttribute("value");
    $("#task-console-stop").hidden = kind !== "writing";
    $("#task-console-stop").disabled = false;
    $("#task-console-toggle").textContent = "展开";
    renderConsoleLines(null, "已启动，等待 Codex 输出第一条进度…");
    readTaskConsole(kind, id, consoleState.seq);
  }

  function setConsoleStatus(text) {
    $("#task-console-status").textContent = text;
  }

  async function stopTaskConsole(statusText, failed = false) {
    const sequence = consoleState.seq;
    consoleState.running = false;
    clearTimeout(consoleState.timer);
    if (consoleState.kind && consoleState.id) {
      try {
        const data = await api(`/consoles/${consoleState.kind}/${encodeURIComponent(consoleState.id)}`);
        if (sequence === consoleState.seq) renderConsoleLines(data, "任务结束，但没有可显示的控制台事件。");
      } catch (_) { /* 保留已显示的最后一行 */ }
    }
    if (sequence !== consoleState.seq) return;
    $("#task-console-progress").value = 100;
    $("#task-console-status").textContent = statusText;
    $("#task-console-stop").hidden = true;
    $("#task-console").classList.toggle("failed", failed);
  }

  async function runExclusive(button, task) {
    if (state.busy) return;
    state.busy = true;
    const controls = $$("main button").filter((control) => !control.closest(".setup-jobs"));
    const previous = controls.map((control) => control.disabled);
    controls.forEach((control) => { if (control.isConnected) control.disabled = true; });
    if (button) button.setAttribute("aria-busy", "true");
    try {
      return await task();
    } finally {
      state.busy = false;
      controls.forEach((control, index) => { if (control.isConnected) control.disabled = previous[index]; });
      if (button && button.isConnected) button.removeAttribute("aria-busy");
    }
  }

  async function api(path, options = {}) {
    const method = options.method || "GET";
    const headers = {};
    let body;
    if (method !== "GET") {
      headers["Content-Type"] = "application/json";
      headers["X-Pipeline-Session"] = state.session;
      headers["Idempotency-Key"] = options.idempotencyKey || requestKey();
      body = JSON.stringify(options.body || {});
    }
    const response = await fetch("/api/pipeline" + path, { method, headers, body, cache: "no-store" });
    const data = await response.json().catch(() => ({ error: "服务返回了非 JSON 内容" }));
    if (!response.ok) {
      const error = new Error(data.error || `请求失败（HTTP ${response.status}）`);
      error.code = data.code || "";
      throw error;
    }
    return data;
  }

  let dialogResolve = null;
  let dialogPrimaryHandler = null;
  let dialogSecondaryHandler = null;
  function showAppDialog(message, title = "操作未完成") {
    return new Promise((resolve) => {
      if (dialogResolve) dialogResolve();
      dialogResolve = resolve;
      dialogPrimaryHandler = null; dialogSecondaryHandler = null;
      const text = String(message || "").toLowerCase();
      const rule = (state.errorCatalog || []).find((entry) => (entry.patterns || []).some((pattern) => text.includes(String(pattern).toLowerCase())));
      if (rule) {
        $("#app-dialog-title").textContent = rule.title;
        $("#app-dialog-message").textContent = `${rule.cause}\n\n建议：${rule.action}\n\n原始错误：\n${message}`;
      } else {
        $("#app-dialog-title").textContent = title;
        $("#app-dialog-message").textContent = message;
      }
      $("#app-dialog").hidden = false;
      $("#app-dialog-secondary").hidden = true;
      $("#app-dialog-ok").textContent = "我知道了";
      $("#app-dialog-ok").focus();
    });
  }

  function closeAppDialog() {
    $("#app-dialog").hidden = true;
    if (dialogResolve) { const done = dialogResolve; dialogResolve = null; done(); }
  }

  function openAiFinalDialog(message) {
    const body = $("#ai-final-message");
    if (!body) return;
    const text = message == null ? "" : String(message);
    body.textContent = text.trim() ? text : "该运行没有可恢复的 AI 最终回复。";
    $("#ai-final-dialog").hidden = false;
    $("#ai-final-close").focus();
  }

  function closeAiFinalDialog() {
    const dialog = $("#ai-final-dialog");
    if (dialog) dialog.hidden = true;
  }

  async function showAiFinalMessage(runId) {
    const data = await api(`/writing-runs/${runId}/final-message`);
    openAiFinalDialog(data && data.message);
  }

  function showDecisionDialog(message, { title, primaryLabel, onPrimary, secondaryLabel, onSecondary }) {
    return new Promise((resolve) => {
      if (dialogResolve) dialogResolve();
      dialogResolve = resolve;
      dialogPrimaryHandler = onPrimary || null; dialogSecondaryHandler = onSecondary || null;
      $("#app-dialog-title").textContent = title;
      $("#app-dialog-message").textContent = message;
      const primary = $("#app-dialog-ok"), secondary = $("#app-dialog-secondary");
      primary.textContent = primaryLabel;
      secondary.hidden = !secondaryLabel;
      secondary.textContent = secondaryLabel || "";
      $("#app-dialog").hidden = false;
      primary.focus();
    });
  }

  const BOOK_VIEWS = ["proposal", "documents", "writing", "review", "release"];
  let applyingRoute = false;
  function renderBookPicker() {
    const picker = $("#top-book-picker"), books = state.overview?.books || [];
    const view = document.querySelector(".view.active")?.dataset.panel;
    picker.hidden = !BOOK_VIEWS.includes(view);
    const placeholder = node("option", "", state.activeBookId ? "切换书籍…" : "请选择一本书…"); placeholder.value = "";
    picker.replaceChildren(placeholder);
    books.forEach((book) => { const option = node("option", "", `${book.title}${book.status === "directory_missing" ? "（目录缺失）" : ""}`); option.value = book.id; picker.append(option); });
    picker.value = state.activeBookId || "";
  }

  function routeForView(name) {
    if (state.activeBookId && BOOK_VIEWS.includes(name)) return `#/books/${state.activeBookId}/${name}`;
    return `#/${name}`;
  }

  function showView(name, { pushHistory = true } = {}) {
    $$(".nav-item").forEach((button) => button.classList.toggle("active", button.dataset.view === name));
    $$(".view").forEach((panel) => panel.classList.toggle("active", panel.dataset.panel === name));
    $("#page-title").textContent = titles[name] || "笔阵";
    if (name === "setup") refreshSetup({ silent: true });
    if (name === "documents") ensureDocumentsLoaded();
    if (name === "writing") { renderWriting(); loadSupervisors(); }
    if (name === "release") {
      renderRelease();
      if (publisherEnabled()) { refreshPublisherOverview(); refreshPublisherSetup(); }
    }
    if (name === "system") { loadMetrics(); loadLogs(); }
    if (name === "review") { renderReview(); loadGlobalReviews(); }
    if (name !== "review") clearTimeout(globalReviewState.timer);
    if (name !== "writing") clearTimeout(supervisorState.timer);
    if (name === "market") {
      loadMarketWorkbench();
      if (marketState.kind === "platform") loadMarketResources();
    } else {
      clearTimeout(marketState.timer);
      marketState.timer = null;
    }
    renderBookPicker();
    if (state.activeBookId) $("#back-to-desk").textContent = name === "review" ? "← 返回审稿列表" : "← 返回书桌";
    if (pushHistory && !applyingRoute && location.hash !== routeForView(name)) history.pushState(null, "", routeForView(name));
    updateNavActivity();
  }

  const NAV_ACTIVITY_TERMINAL = new Set(["SUCCEEDED", "FAILED", "CANCELLED", "STOPPED", "DONE"]);

  function navActivityFlags() {
    const setupActive = [...state.setupJobs.values()].some((job) => ["queued", "running"].includes(job.state));
    const runs = state.bookDetail?.writing_runs || [];
    const writingActive = runs.some((run) => ["queued", "running", "awaiting_gate"].includes(run.status)) ||
      (supervisorState.sessions || []).some((session) => session.status === "active");
    const reviewActive = (globalReviewState.reviews || []).some((review) => ["queued", "running"].includes(review.status));
    const operations = state.publisherInfo?.operations || [];
    const releaseActive = operations.some((operation) => !NAV_ACTIVITY_TERMINAL.has(String(operation.state || "").toUpperCase()));
    return { setup: setupActive, writing: writingActive, review: reviewActive, release: releaseActive, market: anyActiveMarketJob() };
  }

  function updateNavActivity() {
    const flags = navActivityFlags();
    $$(".nav-item").forEach((button) => {
      const dot = button.querySelector(".nav-activity-dot");
      if (!dot) return;
      const active = Boolean(flags[button.dataset.view]);
      dot.hidden = !active;
      if (active) dot.title = "有任务正在进行";
      else dot.removeAttribute("title");
    });
  }

  function metricTable(headers, rows) {
    const table = node("table", "metrics-table");
    const thead = node("thead"); const head = node("tr"); headers.forEach((label) => head.append(node("th", "", label)));
    thead.append(head); table.append(thead);
    const body = node("tbody");
    rows.forEach((values) => { const tr = node("tr"); values.forEach((value) => tr.append(node("td", "", value === null || value === undefined ? "—" : String(value)))); body.append(tr); });
    table.append(body); return table;
  }

  async function loadMetrics() {
    const panel = $("#metrics-panel");
    try {
      const data = await api("/metrics");
      panel.replaceChildren();
      panel.append(node("h4", "", `API 路由（运行 ${Math.round(data.uptime_seconds)} 秒，进程重启后清零）`));
      panel.append(metricTable(["路由", "次数", "错误", "平均 ms", "P95 ms", "最大 ms"],
        data.http.slice(0, 20).map((r) => [r.route, r.count, r.errors, r.avg_ms, r.p95_ms, r.max_ms])));
      panel.append(node("h4", "", "写作运行（最近 100 次）"));
      panel.append(metricTable(["模式", "次数", "失败/中止", "平均秒", "P95 秒", "首事件秒", "首条agent消息秒", "状态分布"],
        data.writing.map((r) => [r.mode, r.count, r.failure_or_stop, r.avg_seconds, r.p95_seconds,
          r.first_event_samples ? `${r.first_event_avg_seconds}（${r.first_event_samples}次）` : "尚未埋点",
          r.first_agent_samples ? `${r.first_agent_avg_seconds}（${r.first_agent_samples}次）` : "尚未埋点",
          Object.entries(r.statuses).map(([k, v]) => `${k}=${v}`).join(" ")])));
      panel.append(node("h4", "", "发布器桥接操作（最近 100 次，只统计终态）"));
      panel.append(metricTable(["操作", "次数", "失败", "平均秒"],
        data.publisher_operations.map((r) => [r.operation, r.count, r.failed, r.avg_seconds])));
      const performance = Array.isArray(data.performance) ? data.performance : [];
      panel.append(node("h4", "", "持久性能检测点（最近 500 条，重启不清零）"));
      if (performance.length) {
        panel.append(metricTable(["检测点", "次数", "平均 ms", "P95 ms", "最大 ms"],
          performance.map((r) => [r.name, r.count, r.avg_ms, r.p95_ms, r.max_ms])));
      } else {
        panel.append(node("p", "hint", "暂无持久性能检测点。"));
      }
      const setupRows = Array.isArray(data.setup) ? data.setup : [];
      panel.append(node("h4", "", "环境任务（本次进程内，按动作/状态聚合）"));
      if (setupRows.length) {
        panel.append(metricTable(["动作", "状态", "次数", "平均秒"],
          setupRows.map((r) => [r.action, r.state, r.count, r.avg_seconds])));
      } else {
        panel.append(node("p", "hint", "暂无环境任务。"));
      }
      const globalReviews = data.global_reviews || {};
      panel.append(node("h4", "", "全局审稿（最近 200 次）"));
      panel.append(metricTable(["指标", "值"], [
        ["总次数", globalReviews.total ?? 0],
        ["状态分布", Object.entries(globalReviews.statuses || {}).map(([k, v]) => `${k}=${v}`).join(" ") || "—"],
        ["平均秒", globalReviews.avg_seconds ?? "—"],
      ]));
      const supervisor = data.supervisor || {};
      panel.append(node("h4", "", "监督自动续写（最近 200 个会话）"));
      panel.append(metricTable(["指标", "值"], [
        ["会话数", supervisor.total ?? 0],
        ["状态分布", Object.entries(supervisor.statuses || {}).map(([k, v]) => `${k}=${v}`).join(" ") || "—"],
        ["已排队批数", supervisor.batches_started ?? 0],
        ["已排队章数", supervisor.chapters_started ?? 0],
      ]));
      panel.append(node("p", "hint", data.first_output_latency.note));
    } catch (error) {
      panel.textContent = `指标读取失败：${error.message}`;
    }
  }

  function logFieldIsSensitive(key) {
    return /(api[-_]?key|token|secret|authorization|cookie|password)/i.test(String(key));
  }

  function logFieldValue(value) {
    if (value === null || value === undefined) return "—";
    if (typeof value === "object") {
      try { return JSON.stringify(value); } catch (_) { return String(value); }
    }
    return String(value);
  }

  function renderLogs() {
    const list = $("#log-list");
    if (!list) return;
    list.replaceChildren();
    const items = [...(logState.items || [])].reverse();
    if (!items.length) {
      list.append(node("p", "hint", "暂无匹配的结构化日志。"));
      return;
    }
    const standard = ["id", "ts", "level", "event", "request_id", "book_id", "run_id"];
    items.forEach((item) => {
      const row = node("div", "log-row");
      const head = node("div", "log-head");
      const level = String(item.level || "INFO").toUpperCase();
      head.append(node("span", `log-level log-level-${level.toLowerCase()}`, level));
      head.append(node("strong", "log-event", String(item.event || "—")));
      head.append(node("span", "log-ts", String(item.ts || "—")));
      row.append(head);
      const refs = [];
      if (item.request_id) refs.push(`request_id=${item.request_id}`);
      if (item.book_id) refs.push(`book_id=${item.book_id}`);
      if (item.run_id) refs.push(`run_id=${item.run_id}`);
      if (refs.length) row.append(node("p", "log-refs", refs.join(" · ")));
      const fields = Object.entries(item).filter(([key]) => !standard.includes(key) && !logFieldIsSensitive(key));
      if (fields.length) {
        const text = fields.map(([key, value]) => {
          const rendered = logFieldValue(value).replace(/\s+/g, " ");
          return `${key}=${rendered.length > 180 ? `${rendered.slice(0, 180)}…` : rendered}`;
        }).join(" · ");
        row.append(node("p", "log-fields", text));
      }
      list.append(row);
    });
  }

  async function loadLogs() {
    const status = $("#log-status");
    if (!status) return;
    const level = $("#log-level")?.value || "";
    const event = $("#log-event")?.value.trim() || "";
    const params = new URLSearchParams({ limit: "200" });
    if (level) params.set("level", level);
    if (event) params.set("event", event);
    status.textContent = "读取中…";
    try {
      const data = await api(`/logs?${params.toString()}`);
      logState.items = Array.isArray(data.items) ? data.items : [];
      logState.truncated = Boolean(data.truncated);
      renderLogs();
      status.textContent = `已读取 ${logState.items.length} 条${logState.truncated ? "（匹配更多，仅显示最近 200 条）" : ""} · ${new Date().toLocaleTimeString()}`;
    } catch (error) {
      status.textContent = `日志读取失败：${error.message}`;
    }
  }

  function renderHealth() {
    const health = state.health;
    const dot = $("#online-dot");
    if (!health || !health.ok) {
      dot.className = "dot bad";
      $("#online-label").textContent = "服务不可用";
      $("#phase-pill").textContent = "连接失败";
      return;
    }
    dot.className = "dot ok";
    $("#online-label").textContent = "本地服务在线";
    $("#phase-pill").textContent = `${health.current_phase} · ${health.version}`;
    $("#schema-label").textContent = `业务库 schema v${health.database.schema_version}`;
    const skill = health.skills;
    $("#skill-label").textContent = skill.label;
    const card = $("#skill-card");
    card.replaceChildren();
    card.append(node("strong", "", skill.label));
    card.append(node("p", "", `声明版本 ${skill.declared_version} · 提交 ${skill.commit.slice(0, 7)} · ${skill.file_count} 个受控文件 · 非上游原版`));
    card.append(node("p", "muted", `身份：${skill.snapshot_id}`));
  }

  function renderOverview() {
    const overview = state.overview;
    if (!overview) return;
    const production = overview.books.filter((book) => book.status !== "directory_missing");
    const discarded = overview.books.filter((book) => book.status === "directory_missing");
    $("#book-count").textContent = `生产 ${production.length} 本 · 废弃 ${discarded.length} 本 · 开书建议 ${overview.counts.proposals} 条`;
    const empty = $("#books-empty");
    const grid = $("#books-grid");
    grid.replaceChildren();
    if (!production.length) {
      empty.hidden = false;
      empty.textContent = "暂无生产书籍。";
    } else {
      empty.hidden = true;
    }
    const makeCard = (book) => {
      const card = node("article", `book-card${book.id === state.activeBookId ? " selected" : ""}`);
      card.setAttribute("role", "button");
      card.tabIndex = 0;
      card.append(node("p", "eyebrow", book.platform_target === "fanqie-long" ? "番茄长篇 · 完本模式" : book.platform_target));
      card.append(node("h4", "", book.title));
      card.append(node("p", "", book.directory));
      const footer = node("footer");
      const delivery = book.status === "directory_missing" ? "目录已删除" : book.platform_book_id ? "平台作品已建" : book.publish_enabled ? "可进入发布" : "仅写作 · 不发布";
      const actions = node("span", "book-card-actions");
      const edit = node("button", "ghost-button book-card-edit", "编辑");
      edit.type = "button";
      edit.setAttribute("aria-label", "编辑书名或重命名文件夹");
      edit.addEventListener("click", (event) => {
        event.stopPropagation();
        openBookRenameDialog(book);
      });
      actions.append(node("span", "book-card-open", "打开开书建议 →"), edit);
      footer.append(node("span", "book-card-meta", `${delivery} · ${book.status}`), actions);
      card.append(footer);
      card.addEventListener("click", (event) => {
        if (event.target.closest?.("button")) return;
        openBook(book.id);
      });
      card.addEventListener("keydown", (event) => {
        if (event.target !== card) return;
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          openBook(book.id);
        }
      });
      return card;
    };
    production.forEach((book) => grid.append(makeCard(book)));
    const discardedSection = $("#discarded-section"), discardedGrid = $("#discarded-grid");
    discardedSection.hidden = !discarded.length;
    discardedGrid.replaceChildren();
    discarded.forEach((book) => discardedGrid.append(makeCard(book)));
  }

  function renderPhases() {
    const track = $("#phase-track");
    track.replaceChildren();
    const phases = state.capabilities ? state.capabilities.phases : [];
    phases.forEach((phase) => {
      const item = node("div", `phase ${phase.state}`);
      item.append(node("b", "", phase.id), node("span", "", phase.title));
      track.append(item);
    });
  }

  function setStatus(element, text, kind = "") {
    element.textContent = text;
    element.className = "form-status" + (kind ? " " + kind : "");
  }

  function showProposalError(message) {
    const panel = $("#proposal-error");
    panel.hidden = true; panel.textContent = "";
    if (message) void showAppDialog(message, "开书建议未完成");
  }

  async function refreshOverview() {
    state.overview = await api("/overview");
    renderOverview();
  }

  function folderBasename(directory) {
    const clean = String(directory || "").replace(/[\\/]+$/, "");
    return clean.split(/[\\/]/).pop() || "";
  }

  function openBookRenameDialog(book) {
    const dialog = $("#book-rename-dialog");
    if (!dialog || !book) return;
    renameState.seq += 1;
    renameState.bookId = book.id;
    renameState.folder = folderBasename(book.directory);
    renameState.busy = false;
    const titleInput = $("#book-rename-title-input");
    const folderInput = $("#book-rename-folder-input");
    const warning = $("#book-rename-warning");
    const status = $("#book-rename-status");
    const save = $("#book-rename-save");
    $("#book-rename-current").textContent = `当前目录：${book.directory || "（未记录）"}`;
    titleInput.value = book.title || "";
    folderInput.value = renameState.folder;
    const locked = Boolean(book.platform_book_id) || book.status === "directory_missing";
    folderInput.disabled = locked;
    warning.textContent = book.platform_book_id
      ? "平台作品已创建，只能修改书名，不能重命名文件夹。"
      : book.status === "directory_missing"
        ? "书目录缺失，只能修改书名，不能重命名文件夹。"
        : "文件夹重命名仅在未创建平台作品、无活动任务/书锁/发布器操作时允许；保存时后端会再次校验。";
    warning.className = `book-rename-warning${locked ? " locked" : ""}`;
    status.textContent = "";
    status.className = "form-status";
    save.disabled = false;
    save.removeAttribute("aria-busy");
    dialog.hidden = false;
    titleInput.focus();
    titleInput.select();
  }

  function closeBookRenameDialog() {
    const dialog = $("#book-rename-dialog");
    if (!dialog) return;
    renameState.seq += 1;
    renameState.bookId = "";
    renameState.folder = "";
    renameState.busy = false;
    dialog.hidden = true;
    const save = $("#book-rename-save");
    if (save) {
      save.disabled = false;
      save.removeAttribute("aria-busy");
    }
  }

  async function saveBookRename() {
    if (renameState.busy || !renameState.bookId) return;
    const titleInput = $("#book-rename-title-input");
    const folderInput = $("#book-rename-folder-input");
    const status = $("#book-rename-status");
    const save = $("#book-rename-save");
    const title = titleInput.value.trim();
    if (!title) {
      status.textContent = "书名不能为空。";
      status.className = "form-status error";
      titleInput.focus();
      return;
    }
    const folder = folderInput.value.trim();
    const body = { title };
    if (!folderInput.disabled && folder !== renameState.folder) body.folder_name = folder;
    const bookId = renameState.bookId;
    const seq = renameState.seq;
    renameState.busy = true;
    save.disabled = true;
    save.setAttribute("aria-busy", "true");
    status.textContent = "正在保存…";
    status.className = "form-status";
    try {
      await api(`/books/${bookId}/rename`, { method: "POST", body });
    } catch (error) {
      if (seq !== renameState.seq) return;
      renameState.busy = false;
      save.disabled = false;
      save.removeAttribute("aria-busy");
      status.textContent = `保存失败：${error.message}`;
      status.className = "form-status error";
      return;
    }
    if (seq === renameState.seq) closeBookRenameDialog();
    try {
      await refreshOverview();
      if (state.activeBookId === bookId) await refreshDetail();
    } catch (error) {
      void showAppDialog(`已保存，但刷新书桌失败：${error.message}`, "刷新失败");
    }
  }

  async function openBook(bookId, targetView = "proposal") {
    showProposalError("");
    try {
      const detail = await api(`/books/${bookId}`);
      if (detail.integrity?.status === "missing") {
        handleWorkspaceIntegrity(detail);
        return;
      }
      const previousBookId = state.activeBookId;
      state.bookDetail = detail;
      state.activeBookId = bookId;
      state.publisherInfo = null;
      if (previousBookId !== bookId) {
        resetDocumentState();
        resetSupervisorState();
        resetGlobalReviewState();
        resetPublisherSetupState();
        state.reviewRunId = "";
        state.reviewBundle = null;
      }
      $("#back-to-desk").hidden = false;
      renderOverview();
      renderProposal();
      renderWriting();
      renderRelease();
      showView(targetView);
      if (detail.integrity?.status === "changed") handleWorkspaceIntegrity(detail);
    } catch (error) {
      showProposalError(error.message);
    }
  }

  function handleWorkspaceIntegrity(detail) {
    const info = detail.integrity || {};
    const bookId = detail.book.id;
    const action = async (kind) => {
      try {
        const result = await api(`/books/${bookId}/integrity/${kind}`, { method: "POST", body: {} });
        if (kind === "restore" || result.status !== "missing") await openBook(bookId);
        else await backToDesk();
      } catch (error) { showAppDialog(error.message, "文件操作未完成"); }
    };
    if (info.status === "missing") {
      const canRestore = Boolean(info.can_restore);
      showDecisionDialog(
        `书目录已不存在：\n${info.directory}\n\n已在记录中标记为“目录缺失”。\n${canRestore ? "项目私有快照仍保存着上次文件，可恢复；如果保持现状，会在书桌记录中保留缺失状态。" : "这本书还没有内容快照，无法恢复文件；可标记删除并返回书桌。"}`,
        { title: "本地书稿目录被删除", primaryLabel: canRestore ? "恢复上次文件快照" : "标记已删除并返回书桌",
          onPrimary: () => action(canRestore ? "restore" : "keep"),
          secondaryLabel: canRestore ? "保持现状：标记删除并返回书桌" : "", onSecondary: () => action("keep") },
      );
      return;
    }
    if (info.status === "changed") {
      const details = [
        info.modified?.length ? `修改：${info.modified.join("、")}` : "",
        info.deleted?.length ? `删除：${info.deleted.join("、")}` : "",
        info.added?.length ? `新增：${info.added.join("、")}` : "",
      ].filter(Boolean).join("\n").slice(0, 3000);
      showDecisionDialog(
        `当前目录与上次快照的内容哈希不同（共 ${info.changed_count} 处）。\n${details}\n\n“恢复上次快照”会把目录还原为上次保存的内容，并删除此后的新增文件；“保持现状”会把当前文件作为新的基线快照。`,
        { title: "检测到本地书稿被手动修改", primaryLabel: "保持现状，建立新快照", onPrimary: () => action("keep"),
          secondaryLabel: "恢复上一次状态", onSecondary: () => action("restore") },
      );
    }
  }

  function detailSection(title, ...children) {
    const box = node("section", "draft-section");
    box.append(node("h4", "", title));
    children.forEach((child) => box.append(child));
    return box;
  }

  function renderDraft(draft) {
    const root = $("#proposal-draft");
    root.replaceChildren();
    proposalEditors = [];
    const ideaSection = detailSection("作者想法回看", node("p", "", draft.idea_summary));
    addSettingEdit(ideaSection, "作者想法回看", draft.idea_summary, "idea_summary");
    root.append(ideaSection);

    const directionBox = node("div", "direction-list");
    draft.directions.forEach((direction, index) => {
      const card = node("article", "direction-card");
      card.append(node("span", "muted", `方向 ${index + 1} · ${direction.audience} · ${direction.genre}`));
      card.append(node("h5", "", direction.name));
      card.append(node("p", "", `钩子：${direction.hook}`));
      card.append(node("p", "", `为何贴合：${direction.why_it_fits}`));
      card.append(node("p", "risk", `风险：${direction.risks}`));
      addSettingEdit(card, `方向 ${index + 1} 整体`, `${direction.name}｜${direction.hook}｜${direction.why_it_fits}｜${direction.risks}`, `directions[${index}]`);
      directionBox.append(card);
    });
    root.append(detailSection("可比较的方向", directionBox));
    const titles = node("div", "chip-row");
    draft.title_candidates.forEach((title) => titles.append(node("span", "chip", title)));
    const titleSection = detailSection("工作书名候选（未确认）", titles);
    addSettingEdit(titleSection, "书名候选", draft.title_candidates.join("、"), "title_candidates");
    root.append(titleSection);
    for (const [label, value, key] of [["主角", draft.protagonist, "protagonist"], ["核心冲突", draft.core_conflict, "core_conflict"],
      ["世界规则", draft.world_rules, "world_rules"], ["开篇钩子", draft.opening_hook, "opening_hook"]]) {
      const section = detailSection(label, node("p", "", value));
      addSettingEdit(section, label, value, key);
      root.append(section);
    }
    const styleGrid = node("dl", "definition-grid");
    [["基调", draft.style.tone, "tone"], ["叙事视角", draft.style.pov, "pov"], ["节奏", draft.style.pacing, "pacing"], ["章末钩子", draft.style.chapter_hooks, "chapter_hooks"], ["行文注意", draft.style.prose_notes, "prose_notes"]].forEach(([label, value, key]) => {
      const dd = node("dd", "", value);
      addSettingEdit(dd, label, value, `style.${key}`);
      styleGrid.append(node("dt", "", label), dd);
    });
    root.append(detailSection("风格与写法建议", styleGrid));
    if (draft.content_boundaries.length) {
      const boundaries = node("ul", "plain-list");
      draft.content_boundaries.forEach((item) => boundaries.append(node("li", "", item)));
      const boundarySection = detailSection("内容边界（来自建议，待确认）", boundaries);
      addSettingEdit(boundarySection, "内容边界", draft.content_boundaries.join("；"), "content_boundaries");
      root.append(boundarySection);
    }
    const assumptions = node("ul", "plain-list muted-list");
    draft.assumptions.forEach((item) => assumptions.append(node("li", "", item)));
    const assumptionSection = detailSection("模型的假设与局限", assumptions);
    addSettingEdit(assumptionSection, "模型假设与局限", draft.assumptions.join("；"), "assumptions");
    root.append(assumptionSection);
  }

  function addSettingEdit(container, label, currentValue, field) {
    const wrap = node("div", "inline-setting");
    const input = node("input", "setting-edit-input");
    input.type = "text";
    input.maxLength = 800;
    input.placeholder = `对“${label}”的修改要求（留空保持不变）`;
    input.dataset.setting = field;
    wrap.append(input);
    container.append(wrap);
    proposalEditors.push({ field, label, current_value: currentValue, el: input });
  }

  function renderQuestions(proposal) {
    const draft = proposal.payload.draft;
    const answers = Object.fromEntries(proposal.payload.answers.map((item) => [item.question_id, item.answer]));
    const section = node("section", "draft-section question-section");
    section.append(node("h4", "", "等你决定的问题"));
    section.append(node("p", "hint", "每项可选推荐、其他选项或自由回答；只保存已填写的项。建议不等于你的确认。"));
    const inputs = [];
    draft.questions.forEach((question) => {
      const field = node("fieldset", "question-card");
      const legend = node("legend", "", question.text);
      field.append(legend);
      const options = node("div", "option-row");
      question.options.forEach((option, index) => {
        const label = node("label", "radio-option");
        const radio = node("input");
        radio.type = "radio";
        radio.name = `q-${question.id}`;
        radio.value = option;
        radio.id = `q-${question.id}-${index}`;
        if (answers[question.id] === option) radio.checked = true;
        label.append(radio, node("span", "", option));
        if (option === question.recommended) label.append(node("em", "", "推荐"));
        options.append(label);
      });
      field.append(options);
      const free = node("input", "free-answer");
      free.type = "text";
      free.maxLength = 600;
      free.placeholder = "或自由回答（填写后优先于选项）";
      free.dataset.question = question.id;
      if (answers[question.id] && !question.options.includes(answers[question.id])) free.value = answers[question.id];
      field.append(free);
      inputs.push({ question, field });
      section.append(field);
    });

    function collectAnswers() {
      const values = [];
      inputs.forEach(({ question, field }) => {
        const free = $(".free-answer", field).value.trim();
        const chosen = $("input[type=radio]:checked", field);
        const answer = free || (chosen ? chosen.value : "");
        if (answer) values.push({ question_id: question.id, answer });
      });
      return values;
    }

    const actions = node("div", "action-row");
    const save = node("button", "primary-button", "保存已填回答");
    save.type = "button";
    const confirm = node("button", "secondary-button", "确认当前回答并落档");
    confirm.type = "button";
    const accept = node("button", "ghost-button", "采纳全部推荐并确认落档");
    accept.type = "button";
    const status = node("span", "form-status");
    status.setAttribute("role", "status");
    async function submit(action, button) {
      if (state.busy) return;
      await runExclusive(button, async () => {
      showProposalError("");
      const original = button.textContent;
      button.disabled = true;
      button.textContent = "处理中…";
      try {
        if (action === "answer") {
          const values = collectAnswers();
          if (!values.length) throw new Error("请至少选择或填写一个回答");
          await api(`/proposals/${proposal.id}/answers`, { method: "POST", body: { answers: values } });
          setStatus(status, "回答已保存为新草稿版本", "ok");
          await openBook(state.activeBookId);
        } else {
          const values = collectAnswers();
          const answered = new Set(values.map((item) => item.question_id));
          if (action === "explicit") {
            const missing = draft.questions.filter((q) => !answered.has(q.id));
            if (missing.length) throw new Error(`还有 ${missing.length} 个问题未回答：${missing.map((q) => q.text).join("；")}`);
          } else {
            draft.questions.forEach((q) => {
              if (!answered.has(q.id)) values.push({ question_id: q.id, answer: q.recommended });
            });
          }
          const answeredVersion = await api(`/proposals/${proposal.id}/answers`, { method: "POST", body: { answers: values } });
          await api(`/proposals/${answeredVersion.id}/confirm`, { method: "POST", body: { accept_recommended: false } });
          setStatus(status, "已确认落档", "ok");
          await openBook(state.activeBookId);
        }
      } catch (error) {
        showProposalError(error.message);
      } finally {
        button.disabled = false;
        button.textContent = original;
      }
      });
    }
    save.addEventListener("click", () => submit("answer", save));
    confirm.addEventListener("click", () => submit("explicit", confirm));
    accept.addEventListener("click", () => submit("recommended", accept));
    actions.append(save, confirm, accept, status);
    section.append(actions);
    section.append(node("p", "hint", "“保存已填回答”只生成新的草稿版本，不代表确认；“确认当前回答并落档”要求每个问题都已填写；“采纳全部推荐并确认落档”会把未填项按推荐补齐并落档。确认后仍可在下方用自然语言继续修改任何方向，旧版本保留为历史。"));
    return section;
  }

  function renderConfirmed(proposal) {
    const box = node("div", "confirmed-bana");
    box.append(node("strong", "", "已确认开书简报"));
    const market = proposal.market_intel_ref;
    box.append(node("p", "", `版本 v${proposal.version} · 确认时间 ${proposal.confirmed_at} · ${market ? `现状分析参考：${market.title}（${market.report_period || "报告期未知"}，SHA-256 ${String(market.sha256 || "").slice(0, 16)}…）` : "现状分析参考：未使用（纯作者想法路径）"}`));
    const answers = node("ul", "plain-list");
    proposal.payload.answers.forEach((item) => answers.append(node("li", "", `${item.question_id}：${item.answer}`)));
    box.append(answers);
    box.append(node("p", "hint", "开书简报已确认，但不会锁死：你可以在下方继续用自然语言改主角、核心冲突、规则、风格等，新版本会重新进入草稿，旧版本保留历史。正文不会自动开始。"));
    return box;
  }

  function planningRunsForProposal(proposal) {
    const runs = state.bookDetail?.writing_runs || [];
    return runs.filter((run) => run.mode === "planning" && run.proposal_id === proposal.id);
  }

  function planningActionState(proposal) {
    const runs = planningRunsForProposal(proposal);
    const active = runs.some((run) => ["queued", "running"].includes(run.status));
    return {
      started: runs.length > 0,
      active,
      note: active
        ? "开书规划已启动，请到创作页查看或继续；不要重复启动。"
        : "开书规划已生成，请到创作页查看或继续；不要重复启动。",
    };
  }

  function buildPlanningActions(proposal) {
    const actions = node("div", "action-row");
    if (!planningActionState(proposal).started) {
      addAction(actions, "进入创作并启动开书规划", "primary-button", async () => {
        const run = await api(`/books/${state.activeBookId}/writing-runs`, {
          method: "POST", body: { proposal_id: proposal.id, mode: "planning", target_chapters: [] },
        });
        await refreshDetail();
        showView("writing");
        await executeAndWait(run.id);
      });
    }
    addAction(actions, "先进入创作页", "secondary-button", async () => { showView("writing"); });
    return actions;
  }

  function renderConfirmedNext(proposal) {
    const box = node("section", "draft-section next-step-panel");
    box.append(node("h4", "", "下一步：进入创作"));
    box.append(node("p", "hint", "开书简报已确认。可以直接启动开书规划（真实 Codex，只生成设定/大纲/前 10 章细纲，不写正文），也可以先进入创作页查看当前状态。"));
    const info = planningActionState(proposal);
    if (info.started) box.append(node("p", "hint", info.note));
    box.append(buildPlanningActions(proposal));
    return box;
  }

  function renderProposalSticky(proposal) {
    const bar = $("#proposal-sticky-actions");
    if (!bar) return;
    bar.replaceChildren();
    if (!proposal || proposal.status !== "confirmed") { bar.hidden = true; return; }
    bar.hidden = false;
    const info = planningActionState(proposal);
    const text = node("div", "proposal-sticky-text");
    text.append(node("strong", "", "开书简报已确认"));
    text.append(node("span", "hint", info.started ? info.note : "下一步：进入创作页并启动开书规划。"));
    bar.append(text, buildPlanningActions(proposal));
  }

  async function loadMarketReference() {
    try {
      state.marketInfo = await api("/market/reference");
    } catch (error) {
      state.marketInfo = { available: false, error: error.message };
    }
    renderMarketReference();
  }

  const marketJobStatusNames = { queued: "排队中", running: "执行中", cancelling: "正在取消", done: "已完成", failed: "失败", cancelled: "已取消" };
  const marketBoardStatusNames = { queued: "排队中", running: "采集中", done: "已完成", failed: "失败", cancelled: "已取消" };
  const marketPhaseNames = { queued: "排队", collect: "采集", analyze: "分析", done: "完成", failed: "失败", cancelled: "已取消" };
  const MARKET_BOARDS = [["male-read", "男频阅读榜"], ["male-new", "男频新书榜"], ["female-read", "女频阅读榜"], ["female-new", "女频新书榜"]];

  function isActiveMarketJob(job) {
    return Boolean(job) && ["queued", "running", "cancelling"].includes(job.status);
  }

  function marketReportTime(report) {
    const modified = Date.parse(report.modified_at || "");
    if (!Number.isNaN(modified)) return modified;
    const dated = Date.parse(report.date || "");
    return Number.isNaN(dated) ? 0 : dated;
  }

  function allMarketReports() {
    const reports = [];
    ["market", "platform"].forEach((kind) => {
      (marketState.reports[kind] || []).forEach((report) => {
        reports.push({ ...report, kind: report.kind || kind });
      });
    });
    reports.sort((a, b) => marketReportTime(b) - marketReportTime(a));
    return reports;
  }

  function currentMarketJobs() { return marketState.jobs[marketState.kind] || []; }

  function anyActiveMarketJob() {
    return ["market", "platform"].some((kind) => (marketState.jobs[kind] || []).some(isActiveMarketJob));
  }

  function activeMarketJobAny() {
    for (const kind of ["market", "platform"]) {
      const job = (marketState.jobs[kind] || []).find(isActiveMarketJob);
      if (job) return job;
    }
    return null;
  }

  function ensureMarketSelection() {
    const reports = allMarketReports();
    if (!marketState.selectedReportId || !reports.some((report) => report.id === marketState.selectedReportId)) {
      marketState.selectedReportId = reports.length ? reports[0].id : "";
    }
  }

  function marketSize(bytes) {
    const size = Number(bytes) || 0;
    if (size >= 1024 * 1024) return `${(size / (1024 * 1024)).toFixed(1)} MB`;
    if (size >= 1024) return `${Math.round(size / 1024)} KB`;
    return `${size} B`;
  }

  function marketElapsed(job) {
    const start = Date.parse(job.started_at || job.created_at || "");
    if (Number.isNaN(start)) return "—";
    const finish = Date.parse(job.finished_at || "");
    const seconds = Math.max(0, Math.round(((Number.isNaN(finish) ? Date.now() : finish) - start) / 1000));
    if (seconds < 60) return `${seconds} 秒`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes} 分 ${seconds % 60} 秒`;
    return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
  }

  async function fetchMarketKind(kind) {
    const data = await api(`/market/workbench?kind=${kind}`);
    marketState.reports[kind] = (Array.isArray(data.reports) ? data.reports : []).map((report) => ({ ...report, kind: report.kind || kind }));
    marketState.jobs[kind] = Array.isArray(data.jobs) ? data.jobs : [];
    if (Array.isArray(data.profiles) && data.profiles.length) marketState.profiles = data.profiles;
    return data;
  }

  function scheduleMarketPoll() {
    clearTimeout(marketState.timer);
    marketState.timer = null;
    if (document.querySelector(".view.active")?.dataset.panel !== "market") return;
    if (!anyActiveMarketJob()) return;
    marketState.timer = setTimeout(() => {
      if (marketState.loading) { scheduleMarketPoll(); return; }
      void loadMarketWorkbench({ silent: true });
    }, 2000);
  }

  async function loadMarketWorkbench({ silent = false } = {}) {
    const list = $("#market-report-list");
    if (!list) return;
    if (marketState.loading) { marketState.pendingReload = true; return; }
    marketState.loading = true;
    const kind = marketState.kind;
    if (!silent) {
      list.textContent = "正在读取报告…";
      marketState.reportSignature = "";
    }
    try {
      await fetchMarketKind(kind);
      const other = kind === "market" ? "platform" : "market";
      try { await fetchMarketKind(other); } catch (_) { /* 另一类读取失败时保留已有报告，稍后重试 */ }
      if (marketState.kind !== kind) { marketState.pendingReload = true; return; }
      ensureMarketSelection();
      const status = $("#market-job-status");
      if (status && /^读取失败/.test(status.textContent.trim())) { status.textContent = ""; status.className = "form-status"; }
      renderMarketWorkbench();
      scheduleMarketPoll();
    } catch (error) {
      if (marketState.kind === kind) {
        marketState.error = error.message;
        if (!silent) list.textContent = `市场报告读取失败：${error.message}`;
        const status = $("#market-job-status");
        if (status) { status.textContent = `读取失败：${error.message}`; status.className = "form-status error"; }
        if (anyActiveMarketJob()) scheduleMarketPoll();
      }
    } finally {
      marketState.loading = false;
      if (marketState.pendingReload) {
        marketState.pendingReload = false;
        void loadMarketWorkbench({ silent: true });
      }
    }
  }

  async function loadMarketResources() {
    const workers = Number($("#market-workers")?.value || 2);
    const mode = $("#market-collector-mode")?.value || "http";
    const key = `${workers}:${mode}`;
    marketState.resourceKey = key;
    try {
      const data = await api(`/market/resources?workers=${workers}&mode=${mode}`);
      if (marketState.resourceKey !== key) return;
      marketState.resources = data;
    } catch (error) {
      if (marketState.resourceKey !== key) return;
      marketState.resources = { ready: false, reasons: [`资源检查失败：${error.message}`], snapshot: {} };
    }
    renderMarketResources();
    updateMarketButtons();
  }

  function marketPlatformBlocked() {
    const workers = Number($("#market-workers")?.value || 2);
    return workers === 4 && !(marketState.resources && marketState.resources.ready);
  }

  function onMarketResourceChange() {
    marketState.resources = null;
    renderMarketResources();
    updateMarketButtons();
    void loadMarketResources();
  }

  function updateMarketButtons() {
    const active = anyActiveMarketJob();
    const marketButton = $("#market-generate-market");
    const platformButton = $("#market-generate-platform");
    if (marketButton) marketButton.disabled = active || marketState.starting;
    if (platformButton) platformButton.disabled = active || marketState.starting || marketPlatformBlocked();
  }

  function renderMarketProfiles() {
    const select = $("#market-profile");
    if (!select) return;
    const profiles = marketState.profiles || [];
    if (!profiles.length) return;
    const signature = profiles.map((profile) => profile.key).join(",");
    if (select.dataset.signature === signature) return;
    const current = select.value;
    select.replaceChildren();
    profiles.forEach((profile) => {
      const option = node("option", "", profile.name || profile.key);
      option.value = profile.key;
      select.append(option);
    });
    select.dataset.signature = signature;
    select.value = profiles.some((profile) => profile.key === current) ? current : profiles[0].key;
  }

  function renderMarketResources() {
    const box = $("#market-resource-status");
    if (!box) return;
    if (marketState.kind !== "platform") { box.hidden = true; return; }
    box.hidden = false;
    box.replaceChildren();
    const resources = marketState.resources;
    if (!resources) { box.textContent = "正在检查本机资源…"; return; }
    const ready = Boolean(resources.ready);
    box.append(node("strong", ready ? "资源就绪" : "资源未就绪"));
    const reasons = Array.isArray(resources.reasons) ? resources.reasons : [];
    if (reasons.length) box.append(node("span", "", `：${reasons.join("；")}`));
    const snapshot = resources.snapshot || {};
    const bits = [];
    if (snapshot.available_gb !== undefined) bits.push(`可用内存 ${snapshot.available_gb} GB`);
    if (snapshot.commit_headroom_gb !== undefined) bits.push(`提交余量 ${snapshot.commit_headroom_gb} GB`);
    if (snapshot.cpu_percent !== undefined && snapshot.cpu_percent !== null) bits.push(`CPU ${snapshot.cpu_percent}%`);
    if (snapshot.disk_free_gb !== undefined) bits.push(`工作盘剩余 ${snapshot.disk_free_gb} GB`);
    if (bits.length) box.append(node("span", "", ` · ${bits.join(" · ")}`));
    const workers = Number($("#market-workers")?.value || 2);
    if (workers !== 4) box.append(node("span", "", " · 1/2 路并行不做资源门槛"));
  }

  function renderMarketBoardProgress(job) {
    const box = node("div", "market-board-progress");
    box.append(node("h4", "", "分榜采集进度"));
    const progress = job.board_progress && typeof job.board_progress === "object" ? job.board_progress : {};
    if (!MARKET_BOARDS.some(([key]) => progress[key])) {
      box.append(node("p", "hint", "尚无分榜进度。"));
      return box;
    }
    MARKET_BOARDS.forEach(([key, label]) => {
      const entry = progress[key] || {};
      const row = node("div", "market-board-row");
      row.append(node("strong", "", label));
      const parts = [marketBoardStatusNames[entry.status] || entry.status || "未开始"];
      if (entry.categories_total) parts.push(`分类 ${entry.categories_done ?? 0}/${entry.categories_total}`);
      if (entry.current_category) parts.push(entry.current_category);
      parts.push(`书 ${entry.books ?? 0}`);
      parts.push(`标题 ${entry.titles ?? 0}`);
      if (entry.error) parts.push(`错误：${entry.error}`);
      row.append(node("span", "", parts.join(" · ")));
      box.append(row);
    });
    return box;
  }

  function renderMarketJobPanel() {
    const panel = $("#market-job-panel");
    if (!panel) return;
    const job = activeMarketJobAny() || currentMarketJobs()[0] || null;
    panel.replaceChildren();
    panel.hidden = !job;
    const status = $("#market-job-status");
    if (!job) {
      if (status && /^任务 #/.test(status.textContent.trim())) { status.textContent = ""; status.className = "form-status"; }
      return;
    }
    const active = isActiveMarketJob(job);
    if (status && (!status.textContent.trim() || /^任务 #/.test(status.textContent.trim()))) {
      status.textContent = `任务 #${job.id} · ${marketJobStatusNames[job.status] || job.status}${active ? "（每 2 秒刷新）" : ""}`;
      status.className = "form-status";
    }
    const head = node("div", "market-job-head");
    head.append(node("strong", "", `任务 #${job.id} · ${job.kind === "platform" ? "平台雷达" : "市场风向"} · ${marketJobStatusNames[job.status] || job.status}`));
    head.append(node("span", "muted", `阶段 ${marketPhaseNames[job.phase] || job.phase || "—"} · 已用时 ${marketElapsed(job)}`));
    if (active) {
      const cancel = node("button", "secondary-button", marketState.cancelling ? "正在取消…" : "取消任务");
      cancel.type = "button";
      cancel.disabled = marketState.cancelling;
      cancel.addEventListener("click", () => cancelMarketJob(job.id));
      head.append(cancel);
    }
    panel.append(head);
    panel.append(node("p", "market-job-activity", job.activity || "—"));
    if (job.error) panel.append(node("p", job.status === "failed" ? "risk" : "hint", `${job.status === "failed" ? "失败原因" : "说明"}：${job.error}`));
    if (job.status === "done" && job.report_path) panel.append(node("p", "hint", `报告已写入：${job.report_path}`));
    if (job.kind === "platform") panel.append(renderMarketBoardProgress(job));
    const events = Array.isArray(job.events) ? job.events : [];
    panel.append(node("h4", "market-job-events-title", "最近事件（最新 8 条）"));
    if (!events.length) {
      panel.append(node("p", "hint", "尚无任务事件。"));
    } else {
      const list = node("ul", "market-job-events");
      [...events].slice(-8).reverse().forEach((event) => {
        list.append(node("li", "", `${event.ts || ""} · ${event.text || ""}`));
      });
      panel.append(list);
    }
  }

  function renderMarketReports() {
    const list = $("#market-report-list");
    const body = $("#market-report-body");
    if (!list || !body) return;
    ensureMarketSelection();
    const reports = allMarketReports();
    const signature = `${marketState.selectedReportId}#` + reports.map((report) => `${report.kind}:${report.id}:${report.sha256 || ""}:${report.size || 0}:${report.modified_at || ""}:${(report.log_content || "").length}`).join("|");
    if (signature === marketState.reportSignature && list.childElementCount) return;
    marketState.reportSignature = signature;
    list.replaceChildren();
    if (!reports.length) {
      list.append(node("p", "hint", "暂无已落盘的报告。可在上方选择报告类型并生成一份；生成会调用本机 Codex CLI 与模型。"));
      body.replaceChildren(node("p", "hint", "暂无报告。"));
      return;
    }
    reports.forEach((report) => {
      const button = node("button", `market-report-item ${report.id === marketState.selectedReportId ? "on" : ""}`);
      button.type = "button";
      button.append(node("strong", "market-report-title", report.title || "未命名报告"));
      const meta = node("span", "market-report-meta");
      meta.append(node("span", `market-report-kind ${report.kind === "platform" ? "platform" : "market"}`, report.kind === "platform" ? "平台雷达" : "市场风向"));
      meta.append(node("span", "", `${report.date || "日期未知"} · ${marketSize(report.size)}`));
      button.append(meta);
      button.addEventListener("click", () => {
        marketState.selectedReportId = report.id;
        renderMarketReports();
      });
      list.append(button);
    });
    const report = reports.find((item) => item.id === marketState.selectedReportId);
    body.replaceChildren();
    if (!report) { body.append(node("p", "hint", "请选择左侧报告。")); return; }
    body.append(node("h3", "", report.title || "未命名报告"));
    body.append(node("p", "muted", `${report.kind === "platform" ? "平台雷达" : "市场风向"} · ${report.date || "日期未知"} · ${marketSize(report.size)} · SHA-256 ${String(report.sha256 || "").slice(0, 12)}…`));
    const markdown = node("div", "md-view market-report-content");
    markdown.innerHTML = markdownToHtml(report.content || "");
    body.append(markdown);
    const details = node("details", "market-report-log");
    details.append(node("summary", "", "查看本报告生成记录"));
    details.append(node("pre", "market-log-content", report.log_content || "暂无生成记录。"));
    body.append(details);
  }

  function renderMarketWorkbench() {
    const kind = marketState.kind;
    const dateInput = $("#market-date");
    if (dateInput) {
      const now = new Date();
      dateInput.placeholder = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
    }
    const kindSelect = $("#market-kind");
    if (kindSelect && kindSelect.value !== kind) kindSelect.value = kind;
    const marketControls = $("#market-controls-market");
    const platformControls = $("#market-controls-platform");
    if (marketControls) marketControls.hidden = kind !== "market";
    if (platformControls) platformControls.hidden = kind !== "platform";
    renderMarketProfiles();
    renderMarketResources();
    renderMarketJobPanel();
    renderMarketReports();
    updateMarketButtons();
    updateNavActivity();
  }

  function setMarketKind(kind) {
    if (marketState.kind === kind) return;
    marketState.kind = kind;
    marketState.resources = null;
    clearTimeout(marketState.timer);
    marketState.timer = null;
    const status = $("#market-job-status");
    if (status) { status.textContent = ""; status.className = "form-status"; }
    renderMarketWorkbench();
    void loadMarketWorkbench({ silent: true });
    if (kind === "platform") void loadMarketResources();
  }

  async function generateMarketJob() {
    if (marketState.starting) return;
    const kind = marketState.kind;
    const status = $("#market-job-status");
    if (anyActiveMarketJob()) {
      if (status) { status.textContent = "已有报告任务在运行，请等待完成或先取消，再生成新报告。"; status.className = "form-status error"; }
      return;
    }
    const body = { kind };
    if (kind === "market") {
      const date = $("#market-date").value.trim();
      if (date && !/^\d{4}-(0[1-9]|1[0-2])$/.test(date)) {
        if (status) { status.textContent = "报告月份格式应为 YYYY-MM，例如 2026-02。"; status.className = "form-status error"; }
        return;
      }
      if (date) body.date = date;
    } else {
      body.profile = $("#market-profile").value;
      body.collector_mode = $("#market-collector-mode").value;
      body.rank_workers = Number($("#market-workers").value);
      body.analysis_depth = $("#market-depth").value;
      if (!body.profile) {
        if (status) { status.textContent = "尚未读取到平台配置，请稍后重试。"; status.className = "form-status error"; }
        return;
      }
      if (body.rank_workers === 4 && marketPlatformBlocked()) {
        if (status) { status.textContent = "当前资源不满足 4 路并行采集，请降低并行数或切换采集模式。"; status.className = "form-status error"; }
        return;
      }
    }
    marketState.starting = true;
    updateMarketButtons();
    if (status) { status.textContent = "正在创建报告任务…"; status.className = "form-status"; }
    try {
      const job = await api("/market/jobs", { method: "POST", body });
      marketState.jobs[kind] = [job, ...(marketState.jobs[kind] || []).filter((item) => item.id !== job.id)];
      if (status) status.textContent = `任务 #${job.id} 已创建，进度每 2 秒刷新…`;
      renderMarketWorkbench();
      scheduleMarketPoll();
    } catch (error) {
      if (status) { status.textContent = `创建任务失败：${error.message}`; status.className = "form-status error"; }
    } finally {
      marketState.starting = false;
      updateMarketButtons();
    }
  }

  async function cancelMarketJob(jobId) {
    if (marketState.cancelling) return;
    marketState.cancelling = true;
    const status = $("#market-job-status");
    try {
      const job = await api(`/market/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST", body: {} });
      const kind = job.kind || marketState.kind;
      marketState.jobs[kind] = [job, ...(marketState.jobs[kind] || []).filter((item) => item.id !== job.id)];
      if (status) { status.textContent = `任务 #${job.id} 已请求取消（${marketJobStatusNames[job.status] || job.status}）`; status.className = "form-status"; }
      renderMarketWorkbench();
      scheduleMarketPoll();
    } catch (error) {
      if (status) { status.textContent = `取消失败：${error.message}`; status.className = "form-status error"; }
    } finally {
      marketState.cancelling = false;
    }
  }

  function renderMarketReference() {
    const panel = $("#market-reference-panel");
    const info = state.marketInfo;
    const detail = state.bookDetail;
    if (!detail || detail.latest_proposal) { panel.hidden = true; return; }
    panel.hidden = false;
    if (!info) {
      $("#market-reference-status").textContent = "读取中…";
      return;
    }
    if (!info.available) {
      $("#market-reference-status").textContent = info.error ? `读取失败：${info.error}` : "暂无可用的平台现状报告";
      $("#market-reference-details").hidden = true;
      $("#use-market-reference").disabled = true;
      return;
    }
    const ref = info.reference;
    $("#market-reference-status").textContent = `${ref.report_period || "报告期未知"} · SHA ${ref.sha256.slice(0, 12)}…`;
    $("#market-reference-title").textContent = `${ref.title} · ${ref.source_modified_at}`;
    $("#market-reference-excerpt").textContent = ref.excerpt;
    $("#market-reference-details").hidden = false;
    $("#use-market-reference").disabled = false;
  }

  function renderUsedMarketReference(proposal) {
    const ref = proposal.market_intel_ref;
    if (!ref) return null;
    const box = node("section", "market-reference used");
    box.append(node("h4", "", "本版参考的现状分析结论（可选，非作者指令）"));
    box.append(node("p", "muted", `${ref.title} · 报告期 ${ref.report_period || "未知"} · SHA-256 ${ref.sha256.slice(0, 16)}…`));
    const details = node("details"); details.append(node("summary", "", "查看使用的结论摘录"), node("pre", "market-excerpt", ref.excerpt));
    box.append(details);
    return box;
  }

  function renderRevisionPanel(proposal) {
    const section = node("section", "draft-section revision-panel");
    section.append(node("h4", "", "继续调整：直接用自然语言说"));
    section.append(node("p", "hint", "可挑任意方向修改：主角、核心冲突、世界规则、风格、书名、节奏、内容边界。会生成一个新的完整草稿版本；原确认版本作为历史保留，不会直接覆盖。"));
    const input = node("textarea");
    input.rows = 3; input.maxLength = 4000; input.className = "free-revision-input";
    input.placeholder = "例如：主角改成更主动的 32 岁女律师；删掉替身梗；规则改为每次回到同一个时间锚点，但不能改动重大事实；把节奏再收紧一点。";
    const row = node("div", "action-row");
    const button = node("button", "primary-button", "按我的要求生成新版本");
    button.type = "button";
    const status = node("span", "form-status"); status.setAttribute("role", "status");
    button.addEventListener("click", async () => {
      const instruction = input.value.trim();
      const field_edits = proposalEditors
        .map((item) => ({ field: item.field, label: item.label, current_value: item.current_value, instruction: item.el.value.trim() }))
        .filter((item) => item.instruction);
      if (!instruction && !field_edits.length) { status.textContent = "请先写下想调整的内容，或在上方某个设定旁填写要求"; return; }
      await runExclusive(button, async () => {
        const key = requestKey();
        button.textContent = "正在生成修订版本…";
        status.textContent = "真实模型处理中，下方控制台可见进度。";
        startTaskConsole("proposal", key, "开书建议 · 按作者自然语言修订");
        try {
          await api(`/books/${state.activeBookId}/proposals/revise`, {
            method: "POST", body: { instruction, field_edits }, idempotencyKey: key,
          });
          input.value = "";
          await openBook(state.activeBookId);
          await stopTaskConsole("修订版本已生成，等待你审阅确认");
        } catch (error) {
          status.textContent = `修改未成功：${error.message}`;
          await stopTaskConsole("修订失败", true);
        } finally {
          if (button.isConnected) button.textContent = "按我的要求生成新版本";
        }
      });
    });
    row.append(button, status);
    section.append(input, row);
    return section;
  }

  function renderProposal() {
    const detail = state.bookDetail;
    const empty = $("#proposal-empty");
    const workbench = $("#proposal-workbench");
    if (!detail) {
      empty.hidden = false;
      workbench.hidden = true;
      renderProposalSticky(null);
      return;
    }
    empty.hidden = true;
    workbench.hidden = false;
    $("#proposal-book-title").textContent = detail.book.title;
    $("#proposal-book-label").textContent = `${detail.book.platform_target === "fanqie-long" ? "番茄长篇" : detail.book.platform_target} · 完本模式 · ${detail.book.directory}`;
    const proposal = detail.latest_proposal;
    renderProposalSticky(proposal);
    $("#proposal-version").textContent = proposal ? `v${proposal.version} · ${proposal.status === "confirmed" ? "已确认" : "草稿"}` : "尚无草稿";
    $("#idea-panel").hidden = Boolean(proposal);
    $("#proposal-draft").replaceChildren();
    if (!proposal) {
      if (state.marketInfo === undefined) loadMarketReference();
      renderMarketReference();
      return;
    }
    renderDraft(proposal.payload.draft);
    const usedMarket = renderUsedMarketReference(proposal);
    if (usedMarket) $("#proposal-draft").append(usedMarket);
    if (proposal.status === "confirmed") {
      $("#proposal-draft").append(renderConfirmed(proposal));
      $("#proposal-draft").append(renderConfirmedNext(proposal));
    }
    if (proposal.status === "draft" || proposal.status === "confirmed") {
      $("#proposal-draft").append(renderRevisionPanel(proposal));
    }
    if (proposal.status === "draft") $("#proposal-draft").append(renderQuestions(proposal));
  }

  async function generateProposal() {
    const button = $("#generate-proposal");
    const status = $("#generate-status");
    const idea = $("#idea-input").value.trim();
    showProposalError("");
    const original = button.textContent;
    const key = requestKey();
    await runExclusive(button, async () => {
      button.textContent = "真实 Codex 正在生成…";
      setStatus(status, "调用中；下方任务控制台显示真实进度，不自动重试。", "");
      startTaskConsole("proposal", key, "开书建议 · 真实 Codex 生成");
      try {
        await api(`/books/${state.activeBookId}/proposals`, {
          method: "POST",
          body: { idea, use_market_reference: Boolean($("#use-market-reference")?.checked) },
          idempotencyKey: key,
        });
        setStatus(status, "开书建议草案已生成，等待你审阅与回答。", "ok");
        await openBook(state.activeBookId);
        await stopTaskConsole("开书建议生成完成");
      } catch (error) {
        showProposalError(error.message);
        setStatus(status, "生成未成功，未把未完成结果当作建议。", "error");
        await stopTaskConsole("生成失败", true);
      } finally {
        if (button.isConnected) button.textContent = original;
      }
    });
  }

  async function backToDesk() {
    state.activeBookId = "";
    state.bookDetail = null;
    state.publisherInfo = null;
    resetDocumentState();
    resetSupervisorState();
    resetGlobalReviewState();
    resetPublisherSetupState();
    state.reviewRunId = "";
    state.reviewBundle = null;
    $("#back-to-desk").hidden = true;
    renderProposal();
    renderWriting();
    renderRelease();
    showView("desk");
    await refreshOverview();
  }

  const runNames = {
    queued: "已排队", running: "Codex 运行中", awaiting_gate: "等待 Gate", awaiting_author: "等你回答",
    check_failed: "Gate 阻断", awaiting_review: "待你审阅", approved: "已通过", changes_requested: "待续接",
    blocked: "已阻断", failed: "失败", interrupted: "已中断", cancelled: "已取消",
  };
  function runLabel(run) {
    if (!run) return "";
    if (run.status === "check_failed" && String(run.error || "").includes("结果信封")) return "未完成·模型未收尾";
    if (run.status === "interrupted" && /stream disconnected|stream closed|Reconnecting/i.test(String(run.error || ""))) return "已中断·模型流断开";
    return runNames[run.status] || run.status;
  }
  function runModeLabel(run) {
    if (!run) return "";
    const chapters = (run.target_chapters || []).join("、");
    if (run.mode === "planning") return "开书规划";
    if (run.mode === "revision") return `返修第 ${chapters} 章`;
    return `正文第 ${chapters} 章`;
  }
  function envelopeFailureCount(latest, runs) {
    let count = 0, current = latest, guard = 0;
    while (current && guard < 20) {
      if (String(current.error || "").includes("结果信封")) count += 1;
      current = runs.find((item) => item.id === current.parent_run_id); guard += 1;
    }
    return count;
  }
  function priorAuthorReply(latest, runs) {
    let current = latest, guard = 0;
    while (current && guard < 20) {
      const reply = String(current.input?.reply || "").trim();
      if (reply && !reply.startsWith("请从中断处继续完成")) return reply;
      current = runs.find((item) => item.id === current.parent_run_id); guard += 1;
    }
    return "";
  }

  function showWritingError(message) {
    const panel = $("#writing-error");
    panel.hidden = true; panel.textContent = "";
    if (message) void showAppDialog(message, "创作操作未完成");
  }

  async function refreshDetail() {
    state.bookDetail = await api(`/books/${state.activeBookId}`);
    renderOverview();
    renderProposal();
    renderWriting();
    renderRelease();
  }

  const monitorState = { runId: "", promise: null };

  async function monitorWritingRun(runId) {
    if (monitorState.runId === runId && monitorState.promise) return monitorState.promise;
    monitorState.runId = runId;
    const promise = (async () => {
      let run = null;
      for (let i = 0; i < 1200; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 1200));
        run = await api(`/writing-runs/${runId}`);
        const detail = state.bookDetail;
        if (detail && detail.book.id === run.book_id) {
          const index = (detail.writing_runs || []).findIndex((item) => item.id === runId);
          if (index >= 0) detail.writing_runs[index] = run;
          renderWriting();
        }
        setConsoleStatus(`${runLabel(run)} · ${new Date().toLocaleTimeString()}`);
        if (!["queued", "running", "awaiting_gate"].includes(run.status)) break;
      }
      await refreshDetail();
      await stopTaskConsole(run ? `任务结束：${runLabel(run)}` : "任务已结束", Boolean(run && ["failed", "check_failed"].includes(run.status)));
    })().finally(() => {
      if (monitorState.runId === runId) { monitorState.runId = ""; monitorState.promise = null; }
    });
    monitorState.promise = promise;
    return promise;
  }

  async function executeAndWait(runId) {
    await api(`/writing-runs/${runId}/execute`, { method: "POST", body: {} });
    startTaskConsole("writing", runId, `写作任务 ${runId.slice(-10)}`);
    renderWriting();
    monitorWritingRun(runId).catch((error) => {
      showWritingError(`任务状态读取失败：${error.message}`);
    });
  }

  function addAction(container, label, className, handler) {
    const button = node("button", className, label);
    button.type = "button";
    button.addEventListener("click", async () => {
      if (state.busy) return;
      const panel = container.closest(".view")?.dataset.panel;
      if (panel === "release") releaseShowError("");
      else showWritingError("");
      await runExclusive(button, async () => {
        try {
          await handler();
        } catch (error) {
          if (panel === "release") releaseShowError(error.message);
          else showWritingError(error.message);
        }
      });
    });
    container.append(button);
    return button;
  }

  async function openReviewRun(runId) {
    if (state.reviewRunId !== runId) {
      reviewQuotes = []; reviewUndoStack = []; reviewRedoStack = [];
      $("#review-note").innerHTML = ""; reviewCaretRange = null;
      $("#review-revision-form").hidden = true;
      $("#review-revision-input").value = "";
      $("#review-revision-status").textContent = "";
    }
    state.reviewRunId = runId;
    state.reviewBundle = null;
    showView("review");
    if (reviewFinalState.runId !== runId) void loadReviewFinalMessage(runId);
    try {
      const bundle = await api(`/writing-runs/${runId}/review-bundle${state.reviewShowAll ? "?all=1" : ""}`);
      if (state.reviewRunId !== runId) return;
      state.reviewBundle = bundle;
      renderReview();
    } catch (error) { if (state.reviewRunId === runId) showWritingError(error.message); }
  }

  async function loadReviewFinalMessage(runId) {
    reviewFinalState.runId = runId;
    reviewFinalState.loading = true;
    reviewFinalState.message = "";
    reviewFinalState.error = "";
    renderReviewFinal();
    try {
      const data = await api(`/writing-runs/${runId}/final-message`);
      if (reviewFinalState.runId !== runId) return;
      const message = data && typeof data.message === "string" ? data.message : "";
      reviewFinalState.message = message;
      if (!message.trim()) reviewFinalState.error = "该运行没有可恢复的 AI 最终回复。";
    } catch (_) {
      if (reviewFinalState.runId !== runId) return;
      reviewFinalState.error = "该运行没有可恢复的 AI 最终回复。";
    } finally {
      if (reviewFinalState.runId === runId) {
        reviewFinalState.loading = false;
        renderReviewFinal();
      }
    }
  }

  function renderReviewFinal() {
    const box = $("#review-final-summary");
    if (!box) return;
    if (reviewFinalState.loading) { box.textContent = "正在读取写手最终总结…"; return; }
    box.textContent = reviewFinalState.error || reviewFinalState.message || "该运行没有可恢复的 AI 最终回复。";
  }

  function renderReviewList() {
    const list = $("#review-list");
    if (!list) return;
    list.replaceChildren();
    const runs = (state.bookDetail?.writing_runs || []).filter((run) => run.status === "awaiting_review" ||
      (run.status === "approved" && ["planning", "drafting", "revision"].includes(run.mode)));
    if (!state.bookDetail) list.append(node("p", "hint", "请用右上角书籍下拉选择一本书，再挑选审稿批次。"));
    else if (!runs.length) list.append(node("p", "hint", "当前书还没有待审或已通过的批次。"));
    runs.forEach((run) => {
      const label = runModeLabel(run);
      const button = node("button", `review-list-item${run.id === state.reviewRunId ? " on" : ""}`, `${label} · ${runLabel(run)} · ${run.id}`);
      button.type = "button";
      button.addEventListener("click", () => openReviewRun(run.id));
      list.append(button);
    });
  }

  function renderReview() {
    const placeholder = $("#review-placeholder"), workbench = $("#review-workbench");
    renderReviewList();
    if (!state.reviewRunId) {
      if (placeholder) placeholder.hidden = false;
      if (workbench) workbench.hidden = true;
      return;
    }
    if (placeholder) placeholder.hidden = true;
    if (workbench) workbench.hidden = false;
    const bundle = state.reviewBundle;
    const files = $("#review-artifacts");
    if (!bundle) {
      $("#review-heading").textContent = "正在读取规划审阅内容…";
      $("#review-meta").textContent = "";
      files.replaceChildren();
      $("#review-revision-panel").hidden = true;
      return;
    }
    const planning = bundle.run.mode === "planning";
    const readonly = Boolean(bundle.run.readonly);
    const canRevise = readonly && ["drafting", "revision"].includes(bundle.run.mode);
    $("#review-heading").textContent = `${bundle.book.title} · ${planning ? "开书规划审阅" : `${bundle.run.mode === "revision" ? "返修" : "正文"}第 ${bundle.run.target_chapters.join("、")} 章审阅`}`;
    $("#review-meta").textContent = `任务 ${bundle.run.id} · ${bundle.files.length} 个${planning ? "设定/大纲" : "正文"}文件 · ${bundle.show_all ? "全部" : planning ? "全部设定/大纲" : `仅第 ${bundle.run.target_chapters.join("、")} 章`}${readonly ? (canRevise ? " · 已通过（只读查看；可在下方“二次修改”发起返修）" : " · 已通过（只读查看）") : ""}`;
    $("#review-show-all-wrap").hidden = planning;
    $("#review-show-all").checked = Boolean(bundle.show_all);
    $("#review-note").contentEditable = readonly ? "false" : "true";
    $("#review-note").hidden = readonly;
    $("#review-approve").hidden = readonly; $("#review-revise").hidden = readonly;
    $("#review-revision-panel").hidden = !canRevise;
    if (!canRevise) $("#review-revision-form").hidden = true;
    if (!planning) {
      const last = Math.max(...bundle.run.target_chapters);
      const next = []; for (let n = last + 1; n <= Math.min(1000, last + 3); n += 1) next.push(n);
      $("#review-approve").textContent = next.length ? `通过本批并继续第 ${next.join("、")} 章` : "确认十章完成并停止";
      $("#review-revise").textContent = "提交修改意见并退回改稿";
    } else {
      $("#review-approve").textContent = "确认规划并授权第 1–3 章";
      $("#review-revise").textContent = "提交修改意见并退回";
    }
    files.replaceChildren();
    bundle.files.forEach((file, index) => {
      const details = node("details", "review-file"); if (index < 2) details.open = true;
      details.append(node("summary", "", `${file.path} · ${file.content.length} 字${file.diff ? " · 修改前/后对比" : ""}`));
      if (file.diff) {
        const table = node("table", "review-diff review-content"); table.dataset.reviewPath = file.path;
        const head = node("thead"); const hr = node("tr"); hr.append(node("th", "diff-old", "修改前"), node("th", "diff-new", "修改后")); head.append(hr); table.append(head);
        const body = node("tbody");
        file.diff.forEach((row) => {
          const tr = node("tr", row.kind); const left = node("td", `diff-side-old ${row.left === null ? "empty" : ""}`); const right = node("td", `diff-side-new ${row.right === null ? "empty" : ""}`);
          left.textContent = row.left === null ? "（此行新增）" : row.left; right.textContent = row.right === null ? "（此行删除）" : row.right;
          tr.append(left, right); body.append(tr);
        });
        table.append(body); details.append(table);
      } else {
        const markdown = node("div", "md-view review-content"); markdown.dataset.reviewPath = file.path; markdown.innerHTML = markdownToHtml(file.content);
        details.append(markdown);
      }
      files.append(details);
    });
    if (!bundle.files.length) files.append(node("p", "hint", planning
      ? "书目录里还没有可显示的设定/大纲文件。"
      : "书目录里还没有可显示的审阅文件：本批目标章节的正文尚未落盘。"));
    autoGrowReviewNote();
  }

  let reviewCaretRange = null;
  let editingQuoteToken = null;

  function reviewDraftSnapshot() { return { html: $("#review-note").innerHTML }; }
  function pushReviewUndo() {
    reviewUndoStack.push(reviewDraftSnapshot());
    if (reviewUndoStack.length > 100) reviewUndoStack.shift();
    reviewRedoStack = [];
  }
  function restoreReviewDraft(snapshot) {
    $("#review-note").innerHTML = snapshot.html;
    autoGrowReviewNote();
  }
  function undoReviewDraft() {
    if (!reviewUndoStack.length) return;
    reviewRedoStack.push(reviewDraftSnapshot()); restoreReviewDraft(reviewUndoStack.pop());
  }
  function redoReviewDraft() {
    if (!reviewRedoStack.length) return;
    reviewUndoStack.push(reviewDraftSnapshot()); restoreReviewDraft(reviewRedoStack.pop());
  }
  function autoGrowReviewNote() {
    const note = $("#review-note"); if (!note) return;
    const quoteCount = note.querySelectorAll(".inline-quote").length;
    note.style.minHeight = `${140 + Math.min(360, quoteCount * 24)}px`;
    note.style.height = "auto"; note.style.height = `${Math.max(140, Math.min(900, note.scrollHeight))}px`;
  }
  function inlineQuotePreview(text) {
    const clean = text.replace(/\s+/g, " ").trim();
    return `❝ ${clean.slice(0, 48)}${clean.length > 48 ? "…" : ""} ❞`;
  }
  function inlineQuoteToken(quote) {
    const token = node("span", "inline-quote", inlineQuotePreview(quote.text));
    token.contentEditable = "false"; token.dataset.path = quote.path; token.dataset.start = String(quote.start);
    token.dataset.text = quote.text; token.title = "双击编辑整段引用；可整块选中删除";
    return token;
  }
  function insertInlineQuote(quote) {
    const note = $("#review-note"); pushReviewUndo();
    let range = reviewCaretRange && note.contains(reviewCaretRange.commonAncestorContainer) ? reviewCaretRange : null;
    if (!range) { range = document.createRange(); range.selectNodeContents(note); range.collapse(false); }
    range.deleteContents(); const token = inlineQuoteToken(quote); range.insertNode(token);
    const space = document.createTextNode(" "); token.after(space);
    const after = document.createRange(); after.setStartAfter(space); after.collapse(true);
    note.focus(); const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(after); reviewCaretRange = after.cloneRange();
    autoGrowReviewNote();
  }
  function inlineQuoteReason(token) {
    const start = Number(token.dataset.start); const text = token.dataset.text || "";
    const pos = Number.isFinite(start) && start >= 0 ? `（原文第 ${start + 1}–${start + text.length} 字符）` : "（已整段编辑）";
    return `\n【引用文本｜${token.dataset.path || "正文"}${pos}】\n${text.split(/\r?\n/).map((line) => `> ${line}`).join("\n")}\n`;
  }
  function serializeReviewEditor(rootNode) {
    let out = "";
    const visit = (parent) => {
      for (const child of parent.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) out += child.textContent.replace(/\u00a0/g, " ");
        else if (child.nodeType === Node.ELEMENT_NODE) {
          if (child.classList?.contains("inline-quote")) out += inlineQuoteReason(child);
          else if (child.tagName === "BR") out += "\n";
          else if (["DIV", "P"].includes(child.tagName)) { if (out && !out.endsWith("\n")) out += "\n"; visit(child); if (!out.endsWith("\n")) out += "\n"; }
          else visit(child);
        }
      }
    };
    visit(rootNode); return out.replace(/\n{3,}/g, "\n\n").trim();
  }
  function composeReviewReason() { return serializeReviewEditor($("#review-note")); }
  function closeQuoteEditor() { editingQuoteToken = null; $("#quote-edit-dialog").hidden = true; }
  function openQuoteEditor(token) {
    if (!token || !$("#review-note").isContentEditable) return;
    editingQuoteToken = token; $("#quote-edit-meta").textContent = `来源：${token.dataset.path || "正文"}。将整段保存，不做逐字分散编辑。`;
    $("#quote-edit-text").value = token.dataset.text || ""; $("#quote-edit-dialog").hidden = false; $("#quote-edit-text").focus();
  }

  function resetDocumentState() {
    docState.bookId = ""; docState.list = null; docState.path = ""; docState.doc = null;
    docState.history = []; docState.saved = null; docState.impact = null; docState.diff = null;
  }

  function formatBytes(size) {
    const value = Number(size) || 0;
    if (value < 1024) return `${value} B`;
    if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
    return `${(value / 1048576).toFixed(1)} MB`;
  }

  function docStatus(message, kind = "") {
    const status = $("#doc-status");
    if (!status) return;
    status.textContent = message || "";
    status.className = "form-status" + (kind ? " " + kind : "");
  }

  function showDocumentsError(message) {
    const panel = $("#documents-error");
    if (!panel) return;
    panel.hidden = !message;
    panel.textContent = message || "";
  }

  function showDocConflict(message, showReload = true) {
    const panel = $("#doc-conflict");
    if (!panel) return;
    panel.hidden = !message;
    panel.replaceChildren();
    if (!message) return;
    panel.append(node("p", "", message));
    if (showReload) {
      const button = node("button", "secondary-button", "重新载入最新内容");
      button.type = "button";
      button.addEventListener("click", () => runExclusive(button, async () => {
        if (docState.path) await loadDocument(docState.path);
      }));
      panel.append(button);
    }
  }

  function docDirty() {
    const doc = docState.doc, editor = $("#doc-content");
    return Boolean(doc && editor && editor.value !== doc.content);
  }

  function updateDocDirtyBadge() {
    const badge = $("#doc-dirty");
    if (!badge) return;
    const dirty = docDirty();
    badge.textContent = dirty ? "有未保存修改" : "与已载入版本一致";
    badge.classList.toggle("dirty", dirty);
  }

  function confirmDiscardDoc() {
    return new Promise((resolve) => {
      showDecisionDialog("当前文件有未保存的修改，继续会丢弃这些修改。", {
        title: "放弃未保存的修改？", primaryLabel: "放弃修改并继续", onPrimary: () => resolve(true),
        secondaryLabel: "留在当前文件", onSecondary: () => resolve(false),
      });
    });
  }

  function renderDiffTable(rows) {
    const table = node("table", "review-diff");
    const head = node("thead"), headRow = node("tr");
    headRow.append(node("th", "diff-old", "修改前"), node("th", "diff-new", "修改后"));
    head.append(headRow); table.append(head);
    const body = node("tbody");
    rows.forEach((row) => {
      const tr = node("tr", row.kind || "same");
      const left = node("td", `diff-side-old${row.left === null || row.left === undefined ? " empty" : ""}`);
      const right = node("td", `diff-side-new${row.right === null || row.right === undefined ? " empty" : ""}`);
      left.textContent = row.left === null || row.left === undefined ? "（此行新增）" : row.left;
      right.textContent = row.right === null || row.right === undefined ? "（此行删除）" : row.right;
      tr.append(left, right); body.append(tr);
    });
    table.append(body);
    return table;
  }

  function renderImpactInto(container, impact, title) {
    if (!impact) return;
    const box = node("div", "impact-box");
    box.append(node("h4", "", title));
    if (impact.note) box.append(node("p", "hint", impact.note));
    const affected = impact.affected || [];
    const conflicts = impact.conflicts || [];
    if (!affected.length) {
      box.append(node("p", "hint", "未发现其他设定/大纲/正文仍引用被删除或修改的旧内容。"));
    } else {
      box.append(node("p", "", `可能受影响 ${affected.length} 处：`));
      const list = node("ul", "plain-list");
      affected.forEach((item) => list.append(node("li", "", `${item.path} · ${item.reason}${item.excerpt ? ` · 摘录：${item.excerpt}` : ""}`)));
      box.append(list);
    }
    if (conflicts.length) {
      box.append(node("p", "", `需人工核对 ${conflicts.length} 处冲突：`));
      const list = node("ul", "plain-list");
      conflicts.forEach((item) => {
        const kind = item.kind === "name" ? "旧人物名" : item.kind === "chapter" ? "旧章号" : "旧文本";
        list.append(node("li", "", `${item.path} · ${kind}：${item.value}`));
      });
      box.append(list);
    }
    container.append(box);
  }

  function renderDocumentList() {
    const list = $("#documents-list");
    if (!list) return;
    list.replaceChildren();
    const docs = docState.list || [];
    if (!docs.length) {
      list.append(node("p", "hint", "本书还没有设定或大纲 Markdown 文件。开书规划完成后会在这里出现；也可以刷新重试。"));
      return;
    }
    const groups = new Map();
    docs.forEach((item) => {
      const group = item.path.split("/")[0] || "其他";
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(item);
    });
    for (const [group, items] of groups) {
      const box = node("div", "doc-group");
      box.append(node("p", "eyebrow", `${group} · ${items.length} 个文件`));
      items.forEach((item) => {
        const button = node("button", `doc-file${item.path === docState.path ? " on" : ""}`);
        button.type = "button";
        button.append(node("strong", "", item.path));
        button.append(node("span", "muted", `v${item.version} · ${formatBytes(item.size)}`));
        button.addEventListener("click", () => runExclusive(button, () => selectDocument(item.path)));
        box.append(button);
      });
      list.append(box);
    }
  }

  function renderDocumentEditor() {
    const empty = $("#doc-empty-editor"), editor = $("#doc-editor");
    if (!empty || !editor) return;
    const doc = docState.doc;
    if (!doc) { empty.hidden = false; editor.hidden = true; return; }
    empty.hidden = true; editor.hidden = false;
    $("#doc-path").textContent = doc.path;
    $("#doc-version").textContent = `v${doc.version} · ${doc.source || "—"} · SHA-256 ${String(doc.sha256 || "").slice(0, 12)}…${doc.dirty ? " · 磁盘与版本不一致" : ""}`;
    updateDocDirtyBadge();
  }

  function renderDocumentResult() {
    const panel = $("#doc-result");
    if (!panel) return;
    const saved = docState.saved;
    panel.replaceChildren();
    if (!saved) { panel.hidden = true; return; }
    panel.hidden = false;
    panel.append(node("h4", "", `已保存为 v${saved.result.version}`));
    panel.append(node("p", "muted", `路径 ${saved.result.path} · SHA-256 ${String(saved.result.sha256 || "").slice(0, 16)}… · 新版本已写入，旧版本保留在历史中。`));
    if (saved.diff && saved.diff.length) {
      panel.append(node("p", "hint", "与保存前版本的差异："));
      panel.append(renderDiffTable(saved.diff));
    }
    renderImpactInto(panel, saved.impact, "影响提示（仅提示，不自动改稿）");
  }

  function renderDocumentImpact() {
    const panel = $("#doc-impact-panel");
    if (!panel) return;
    panel.replaceChildren();
    if (!docState.impact) { panel.hidden = true; return; }
    panel.hidden = false;
    renderImpactInto(panel, docState.impact, "影响预览（仅提示，不自动改稿）");
  }

  function renderDocumentDiff() {
    const panel = $("#doc-diff-panel");
    if (!panel) return;
    panel.replaceChildren();
    if (!docState.diff) { panel.hidden = true; return; }
    panel.hidden = false;
    panel.append(node("h4", "", docState.diff.title));
    if (!docState.diff.rows.length) panel.append(node("p", "hint", "两个版本内容相同。"));
    else panel.append(renderDiffTable(docState.diff.rows));
  }

  function renderDocumentHistory() {
    const container = $("#doc-history");
    if (!container) return;
    container.replaceChildren();
    const doc = docState.doc, history = docState.history || [];
    const count = $("#doc-history-count");
    if (count) count.textContent = doc ? `${history.length} 个版本` : "";
    if (!doc) return;
    if (!history.length) { container.append(node("p", "hint", "暂无历史版本。")); return; }
    history.forEach((version) => {
      const row = node("div", "doc-history-row");
      const head = node("div", "doc-history-head");
      head.append(node("strong", "", `v${version.version}`));
      head.append(node("span", "muted", `${version.source || "—"} · ${version.created_by || "—"} · ${version.created_at || ""}`));
      if (version.id === doc.version_id) head.append(node("span", "setup-badge", "当前版本"));
      row.append(head);
      if (version.note) row.append(node("p", "hint", `说明：${version.note}`));
      if (version.restored_from_id) row.append(node("p", "hint", `恢复自版本记录 ${version.restored_from_id}`));
      if (version.source_run_id) row.append(node("p", "hint", `来源运行：${version.source_run_id}`));
      row.append(node("p", "muted", `SHA-256 ${String(version.sha256 || "").slice(0, 16)}…`));
      const actions = node("div", "action-row");
      if (version.version !== doc.version) {
        const compare = node("button", "secondary-button", "与当前比较");
        compare.type = "button";
        compare.addEventListener("click", () => runExclusive(compare, () => compareDocumentVersion(version.version)));
        actions.append(compare);
      }
      if (version.id !== doc.version_id) {
        const restore = node("button", "secondary-button", "恢复此版本");
        restore.type = "button";
        restore.addEventListener("click", () => restoreDocumentVersion(version));
        actions.append(restore);
      }
      if (actions.childNodes.length) row.append(actions);
      container.append(row);
    });
  }

  function renderDocuments() {
    const detail = state.bookDetail;
    const empty = $("#documents-empty"), workbench = $("#documents-workbench");
    if (!empty || !workbench) return;
    if (!detail) { empty.hidden = false; workbench.hidden = true; return; }
    empty.hidden = true; workbench.hidden = false;
    $("#documents-book-label").textContent = `${detail.book.platform_target === "fanqie-long" ? "番茄长篇" : detail.book.platform_target} · 完本模式 · ${detail.book.directory}`;
    $("#documents-book-title").textContent = detail.book.title;
    const docs = docState.list || [];
    $("#documents-count").textContent = `共 ${docs.length} 个文件`;
    renderDocumentList();
    renderDocumentEditor();
    renderDocumentResult();
    renderDocumentImpact();
    renderDocumentDiff();
    renderDocumentHistory();
  }

  async function reloadDocumentMeta() {
    const bookId = state.activeBookId, doc = docState.doc;
    if (!bookId || !doc) return;
    try {
      const [list, history] = await Promise.all([
        api(`/books/${bookId}/documents`),
        api(`/books/${bookId}/documents/history?path=${encodeURIComponent(doc.path)}`),
      ]);
      if (state.activeBookId !== bookId) return;
      docState.list = list; docState.history = history;
    } catch (error) {
      docStatus(`刷新文件列表失败：${error.message}`, "error");
    }
  }

  async function loadDocument(path) {
    const bookId = state.activeBookId;
    if (!bookId) return;
    docStatus("正在读取文档…");
    showDocumentsError("");
    try {
      const doc = await api(`/books/${bookId}/documents/content?path=${encodeURIComponent(path)}`);
      if (state.activeBookId !== bookId) return;
      const history = await api(`/books/${bookId}/documents/history?path=${encodeURIComponent(doc.path)}`);
      if (state.activeBookId !== bookId) return;
      docState.path = doc.path; docState.doc = doc; docState.history = history;
      docState.saved = null; docState.impact = null; docState.diff = null;
      $("#doc-content").value = doc.content;
      $("#doc-note").value = "";
      showDocConflict("");
      renderDocuments();
      docStatus(`已载入 ${doc.path} · v${doc.version}`, "");
      if (doc.dirty) showDocConflict("磁盘文件与最近登记版本不一致（可能被外部修改）。当前显示的是磁盘内容；保存会以这份内容为基准校验，不会覆盖别人的新改动。", true);
    } catch (error) {
      docStatus(`读取失败：${error.message}`, "error");
      showDocumentsError(`读取文档失败：${error.message}`);
    }
  }

  async function selectDocument(path) {
    if (docState.path && docState.path !== path && docDirty()) {
      const proceed = await confirmDiscardDoc();
      if (!proceed) return;
    }
    await loadDocument(path);
  }

  async function ensureDocumentsLoaded() {
    const detail = state.bookDetail;
    if (!detail) { renderDocuments(); return; }
    const bookId = detail.book.id;
    if (docState.bookId !== bookId || !docState.list) {
      docState.bookId = bookId; docState.list = null; docState.path = ""; docState.doc = null;
      docState.history = []; docState.saved = null; docState.impact = null; docState.diff = null;
      showDocumentsError("");
      renderDocuments();
      try {
        const list = await api(`/books/${bookId}/documents`);
        if (state.activeBookId !== bookId) return;
        docState.list = list;
      } catch (error) {
        docState.list = [];
        showDocumentsError(`读取设定/大纲列表失败：${error.message}`);
      }
      renderDocuments();
      return;
    }
    renderDocuments();
  }

  async function refreshDocuments() {
    if (docDirty()) {
      const proceed = await confirmDiscardDoc();
      if (!proceed) return;
    }
    const bookId = state.activeBookId, previous = docState.path;
    if (!bookId) return;
    try {
      const list = await api(`/books/${bookId}/documents`);
      if (state.activeBookId !== bookId) return;
      docState.bookId = bookId; docState.list = list;
      showDocumentsError("");
      if (previous && list.some((item) => item.path === previous)) {
        await loadDocument(previous);
      } else {
        docState.path = ""; docState.doc = null; docState.history = [];
        docState.saved = null; docState.impact = null; docState.diff = null;
        showDocConflict("");
        renderDocuments();
        docStatus(`文件列表已刷新 · ${new Date().toLocaleTimeString()}`, "");
      }
    } catch (error) {
      docStatus(`刷新失败：${error.message}`, "error");
    }
  }

  async function compareDocumentVersion(version) {
    const doc = docState.doc;
    if (!doc) return;
    try {
      const rows = await api(`/books/${state.activeBookId}/documents/diff?path=${encodeURIComponent(doc.path)}&from_version=${version}&to_version=${doc.version}`);
      docState.diff = { title: `版本对比：v${version} → 当前登记版本 v${doc.version}`, rows };
      renderDocumentDiff();
      $("#doc-diff-panel").scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (error) {
      docStatus(`版本比较失败：${error.message}`, "error");
    }
  }

  async function previewDocumentImpact() {
    const doc = docState.doc;
    if (!doc) return;
    const content = $("#doc-content").value;
    docStatus("正在分析影响…");
    try {
      const impact = await api(`/books/${state.activeBookId}/documents/impact`, { method: "POST", body: { path: doc.path, content } });
      docState.impact = impact;
      renderDocumentImpact();
      docStatus("影响分析完成（仅提示，不自动改稿）", "");
    } catch (error) {
      docStatus(`影响分析失败：${error.message}`, "error");
    }
  }

  function cancelDocumentEdit() {
    const doc = docState.doc;
    if (!doc) return;
    $("#doc-content").value = doc.content;
    $("#doc-note").value = "";
    showDocConflict("");
    docStatus("已恢复为已载入版本的内容。", "");
    updateDocDirtyBadge();
  }

  async function saveDocument() {
    const doc = docState.doc;
    if (!doc) return;
    const bookId = state.activeBookId;
    const content = $("#doc-content").value;
    if (content === doc.content) { docStatus("内容没有变化，无需保存。", ""); return; }
    const note = ($("#doc-note")?.value || "").trim();
    docStatus("正在分析影响并保存…");
    showDocConflict("");
    try {
      const impact = await api(`/books/${bookId}/documents/impact`, { method: "POST", body: { path: doc.path, content } });
      const result = await api(`/books/${bookId}/documents/save`, {
        method: "POST", body: { path: doc.path, content, expected_sha256: doc.sha256, note },
      });
      let diff = [];
      try {
        diff = await api(`/books/${bookId}/documents/diff?path=${encodeURIComponent(doc.path)}&from_version=${doc.version}&to_version=${result.version}`);
      } catch (_) { diff = []; }
      docState.doc = { ...doc, ...result, dirty: false };
      docState.saved = { result, impact, diff };
      docState.diff = null;
      docState.impact = null;
      $("#doc-content").value = result.content;
      $("#doc-note").value = "";
      docStatus(`已保存为 v${result.version}；旧版本保留在历史中。`, "ok");
      await reloadDocumentMeta();
      renderDocuments();
    } catch (error) {
      if (error.code === "E_CONFLICT") {
        showDocConflict(`保存被拒绝：${error.message}。没有覆盖任何内容。请重新载入最新文件后再修改。`, true);
        docStatus("保存冲突，未写入", "error");
      } else {
        docStatus(`保存失败：${error.message}`, "error");
        void showAppDialog(`保存文档失败：${error.message}`, "设定与大纲");
      }
    }
  }

  function restoreDocumentVersion(version) {
    const doc = docState.doc;
    if (!doc) return;
    showDecisionDialog(`将把 ${doc.path} 恢复为历史版本 v${version.version}。\n恢复会生成一个新版本，不会删除任何旧版本，也不会覆盖历史。`, {
      title: "恢复历史版本", primaryLabel: "恢复此版本",
      onPrimary: () => runExclusive(null, async () => {
        const bookId = state.activeBookId;
        try {
          const note = ($("#doc-note")?.value || "").trim() || `恢复自版本 v${version.version}`;
          const result = await api(`/books/${bookId}/documents/restore`, {
            method: "POST", body: { path: doc.path, version_id: version.id, note },
          });
          let diff = [];
          try {
            diff = await api(`/books/${bookId}/documents/diff?path=${encodeURIComponent(doc.path)}&from_version=${doc.version}&to_version=${result.version}`);
          } catch (_) { diff = []; }
          docState.doc = { ...doc, ...result, dirty: false };
          docState.saved = { result, impact: null, diff };
          docState.diff = null; docState.impact = null;
          $("#doc-content").value = result.content;
          $("#doc-note").value = "";
          showDocConflict("");
          docStatus(`已恢复为 v${result.version}（新版本，旧版本保留）`, "ok");
          await reloadDocumentMeta();
          renderDocuments();
        } catch (error) {
          docStatus(`恢复失败：${error.message}`, "error");
          void showAppDialog(`恢复文档版本失败：${error.message}`, "设定与大纲");
        }
      }),
      secondaryLabel: "取消",
    });
  }

  function renderWriting() {
    const detail = state.bookDetail;
    const empty = $("#writing-empty");
    const workbench = $("#writing-workbench");
    if (!detail) {
      empty.hidden = false;
      workbench.hidden = true;
      updateNavActivity();
      return;
    }
    empty.hidden = true;
    workbench.hidden = false;
    $("#writing-book-title").textContent = detail.book.title;
    $("#writing-book-label").textContent = `${detail.book.platform_target === "fanqie-long" ? "番茄长篇" : detail.book.platform_target} · 完本模式 · ${detail.book.directory}`;
    const runs = detail.writing_runs || [];
    const latest = runs[0] || null;
    renderProposalSticky(detail.latest_proposal);
    const runMatchesProposal = Boolean(latest && detail.latest_proposal?.status === "confirmed" && detail.latest_proposal.id === latest.proposal_id);
    $("#writing-status-tag").textContent = latest ? runLabel(latest) : "尚未运行";
    const summary = $("#writing-summary");
    const actions = $("#writing-actions");
    actions.replaceChildren();
    $("#writing-reply-panel").hidden = true;
    summary.replaceChildren();
    if (!latest) {
      summary.append(node("p", "hint", detail.latest_proposal && detail.latest_proposal.status === "confirmed"
        ? "开书简报已确认。启动规划会在隔离书目录调用真实 Codex 读取固定 story-long-write 技能；只做设定、大纲与前 10 章细纲，不写正文。"
        : "请先在“开书建议”确认开书简报，之后才能启动规划。"));
      if (detail.latest_proposal && detail.latest_proposal.status === "confirmed") {
        addAction(actions, "启动开书规划（真实 Codex）", "primary-button", async () => {
          const run = await api(`/books/${state.activeBookId}/writing-runs`, {
            method: "POST", body: { proposal_id: detail.latest_proposal.id, mode: "planning", target_chapters: [] },
          });
          await executeAndWait(run.id);
        });
      }
    } else {
      const title = runModeLabel(latest);
      summary.append(node("strong", "", `${title} · v运行 ${latest.id}`));
      if (latest.envelope && latest.envelope.summary) summary.append(node("p", "", latest.envelope.summary));
      const stamp = latest.started_at || latest.created_at;
      if (stamp) summary.append(node("p", "muted", `开启时间：${new Date(stamp).toLocaleString()} · 运行 ${latest.id}`));
      if (latest.error) summary.append(node("p", "risk", latest.status === "failed" ? `模型运行失败：${latest.error}` : latest.error));
      if (latest.status === "check_failed" && !String(latest.error || "").includes("结果信封")) {
        summary.append(node("p", "gate-help", "Gate 是每批后的自动核验：检查目标章是否齐全、正文非空、固定技能追踪已提交且正文哈希一致。它不是模型写的评语，也不是平台审核。Gate 未通过时本批不会进入“待审”，不会自动继续；应查看原因、修正或重新运行。"));
      }
      if (latest.envelope && latest.envelope.questions && latest.envelope.questions.length) {
        const list = node("ul", "plain-list");
        latest.envelope.questions.forEach((q) => list.append(node("li", "", `${q.id}：${q.text}`)));
        summary.append(list);
      }
      if (latest.status === "queued") {
        addAction(actions, "执行本轮（后台）", "primary-button", async () => { await executeAndWait(latest.id); });
        addAction(actions, "取消排队任务", "secondary-button", async () => {
          await api(`/writing-runs/${latest.id}/cancel`, { method: "POST", body: {} });
          await refreshDetail();
        });
      } else if (["running", "awaiting_gate"].includes(latest.status)) {
        actions.append(node("span", "hint", "后台执行或 Gate 核验中；下方任务控制台显示进度，可在运行历史中终止任务。"));
        if (monitorState.runId !== latest.id) {
          startTaskConsole("writing", latest.id, `写作任务 ${latest.id.slice(-10)}`);
          monitorWritingRun(latest.id).catch((error) => showWritingError(`任务状态读取失败：${error.message}`));
        }
      } else if (["awaiting_author", "interrupted", "blocked", "changes_requested", "cancelled", "check_failed"].includes(latest.status)) {
        if (!runMatchesProposal) {
          summary.append(node("p", "notice error", "这份运行依据的开书建议已不是最新确认版本（最新草稿/确认尚未完成）。为避免用旧 Brief 续写，已禁用续接和重启；请先在开书建议回答并确认最新版本。"));
        } else {
        const envelopeFailed = latest.status === "check_failed" && String(latest.error || "").includes("结果信封");
        const streamInterrupted = latest.status === "interrupted" && /stream disconnected|stream closed|Reconnecting/i.test(String(latest.error || ""));
        const failureCount = envelopeFailureCount(latest, runs);
        const previousReply = priorAuthorReply(latest, runs);
        $("#writing-reply-panel").hidden = false;
        if (envelopeFailed) {
          summary.append(node("p", "gate-help", "这次不是对稿件的 Gate 判定：模型提前收尾并返回了 needs_author，却没有附任何具体问题，所以不满足结果信封约定。模型还没有完成规划，也没有写正文。"));
        }
        if (streamInterrupted) {
          summary.append(node("p", "gate-help", "这不是稿件 Gate 未通过：模型网关的流式响应中途断开，Codex 自动重连后只留下不完整进度。此轮不会进入待审；可续接同一会话继续完成，或重新开始新任务。"));
        }
        if (failureCount >= 2) {
          summary.append(node("p", "notice error", `模型已经连续 ${failureCount} 次只汇报进度或无效收尾，没有落盘。继续在同一会话里反复读取可能浪费 token；建议点击“重新开始新任务（清空旧会话）”。`));
        }
        $("#writing-reply").placeholder = latest.status === "changes_requested" ? "填写具体修改要求；会生成续接任务，修改旧稿不会静默覆盖。" :
          latest.status === "check_failed" ? "可填写续接要求，或直接使用默认提示续接原会话。" : "回答机器的问题，或说明继续修改的要求。";
        if (streamInterrupted && !$("#writing-reply").value.trim()) {
          $("#writing-reply").value = "刚才模型网关的流式响应中途断开，本轮只留下不完整进度。请从中断处继续完成规划，不要停在 checkpoint，不要再重复读取已有资料；请实际落盘设定、大纲和前10章细纲，不写正文。";
        } else if (latest.status === "check_failed" && !$("#writing-reply").value.trim()) {
          $("#writing-reply").value = `你的上一条结果不符合契约：needs_author 必须附至少一个具体问题；没有问题时不能停问，要直接完成工作。${previousReply ? `作者此前已经明确回复：“${previousReply}”` : "作者已回答此前所有问题。"} 请不要再重复读取相同资料，也不要把进度汇报当作最终结果；现在请按作者要求落盘设定、大纲与前10章细纲，不写正文。若确实缺少无法自行决定的关键选择，必须给出具体问题和选项。`;
        }
        if (latest.session_id) {
          addAction(actions, "提交回复并续接同一会话", failureCount >= 2 ? "secondary-button" : "primary-button", async () => {
            const reply = $("#writing-reply").value.trim();
            if (!reply) throw new Error("请先填写回复或续接说明");
            const child = await api(`/writing-runs/${latest.id}/followup`, { method: "POST", body: { reply } });
            $("#writing-reply").value = "";
            await executeAndWait(child.id);
          });
        }
        }
      } else if (latest.status === "awaiting_review" && latest.mode === "planning") {
        $("#writing-reply-panel").hidden = false;
        $("#writing-reply").placeholder = "如需退回修改，在这里具体说明要改哪些设定、规则或细纲；不要把修改要求写在聊天里。";
        addAction(actions, "确认规划并授权第 1–3 章", "primary-button", async () => {
          await api(`/writing-runs/${latest.id}/review`, { method: "POST", body: { decision: "approved", authority: "manual", reason: "作者确认规划，授权首批正文" } });
          const child = await api(`/writing-runs/${latest.id}/start-drafting`, { method: "POST", body: { target_chapters: [1, 2, 3] } });
          await executeAndWait(child.id);
        });
        addAction(actions, "退回修改", "secondary-button", async () => {
          const reason = $("#writing-reply").value.trim();
          if (!reason) throw new Error("请先在下方输入框填写需要修改的规划内容");
          await api(`/writing-runs/${latest.id}/review`, { method: "POST", body: { decision: "changes_requested", authority: "manual", reason } });
          const child = await api(`/writing-runs/${latest.id}/followup`, { method: "POST", body: { reply: `按作者退回意见修订：${reason}` } });
          await executeAndWait(child.id);
        });
      } else if (latest.status === "awaiting_review") {
        $("#writing-reply-panel").hidden = false;
        $("#writing-reply").placeholder = "如果要退回改稿，请写具体修改要求（章节、人物、冲突、文字等）。";
        const last = Math.max(...latest.target_chapters);
        const chapterLimit = 1000;
        const next = [];
        for (let n = last + 1; n <= Math.min(chapterLimit, last + 3); n += 1) next.push(n);
        const text = next.length ? `通过本批并继续第 ${next.join("、")} 章` : "确认十章完成并停止";
        addAction(actions, text, "primary-button", async () => {
          let authorizationId = latest.authorization_id || null;
          if (next.length && !authorizationId) {
            const auth = await api(`/books/${detail.book.id}/continue-authorizations`, { method: "POST", body: { max_total_chapters: chapterLimit, max_batch_chapters: 3 } });
            authorizationId = auth.id;
          }
          const reviewed = await api(`/writing-runs/${latest.id}/review`, {
            method: "POST", body: { decision: "approved", authority: "manual", authorization_id: authorizationId, next_chapters: next, reason: "作者审阅通过" },
          });
          if (reviewed.next_run_id) await executeAndWait(reviewed.next_run_id); else await refreshDetail();
        });
        addAction(actions, "退回改稿", "secondary-button", async () => {
          const reason = $("#writing-reply").value.trim();
          if (!reason) throw new Error("请先在下方输入框填写需要修改的章节与要求");
          await api(`/writing-runs/${latest.id}/review`, { method: "POST", body: { decision: "changes_requested", authority: "manual", reason } });
          const child = await api(`/writing-runs/${latest.id}/followup`, { method: "POST", body: { reply: `按作者退回意见改稿：${reason}` } });
          await executeAndWait(child.id);
        });
      } else if (latest.status === "approved" && latest.mode === "planning") {
        addAction(actions, "授权首批第 1–3 章正文", "primary-button", async () => {
          const child = await api(`/writing-runs/${latest.id}/start-drafting`, { method: "POST", body: { target_chapters: [1, 2, 3] } });
          await executeAndWait(child.id);
        });
      } else if (latest.status === "approved") {
        const last = Math.max(...latest.target_chapters);
        const next = [last + 1, last + 2, last + 3];
        addAction(actions, `继续生成第 ${next.join("、")} 章`, "primary-button", async () => {
          const child = await api(`/writing-runs/${latest.id}/continue-next`, { method: "POST", body: {} });
          await executeAndWait(child.id);
        });
        actions.append(node("span", "hint", "继续创作不受十章限制；发布资料只在前10章已通过并达到20,000字后才允许生成。"));
      } else if (latest.status === "changes_requested") {
        actions.append(node("span", "hint", "已退回修改；可在上方填写修改要求后显式续接，不会自动重跑。"));
      } else if (["cancelled", "failed"].includes(latest.status) && runMatchesProposal) {
        addAction(actions, "重新启动一个新任务", "secondary-button", async () => {
          const run = await api(`/books/${detail.book.id}/writing-runs`, {
            method: "POST",
            body: { proposal_id: detail.latest_proposal.id, mode: latest.mode, target_chapters: latest.target_chapters,
              author_guidance: latest.mode === "planning" ? priorAuthorReply(latest, runs) : "" },
          });
          await executeAndWait(run.id);
        });
      }
      const latestApproved = runs.find((run) => run.status === "approved" && ["drafting", "revision"].includes(run.mode));
      const activeRun = runs.some((run) => ["queued", "running", "awaiting_gate"].includes(run.status));
      if (latestApproved && !activeRun && runMatchesProposal
        && ["cancelled", "failed", "interrupted", "blocked", "check_failed"].includes(latest.status)) {
        const approvedChapters = latestApproved.target_chapters || [];
        const approvedLast = approvedChapters.length ? Math.max(...approvedChapters) : 0;
        const next = [approvedLast + 1, approvedLast + 2, approvedLast + 3];
        addAction(actions, `继续生成第 ${next.join("、")} 章`, "primary-button", async () => {
          const child = await api(`/writing-runs/${latestApproved.id}/continue-next`, { method: "POST", body: {} });
          await executeAndWait(child.id);
        });
        const approvedLabel = approvedChapters.length ? `（第 ${approvedChapters.join("、")} 章）` : "";
        actions.append(node("span", "hint", `从最近一次已通过的批次${approvedLabel}继续下一批；不会重启上面这次任务，也不会自动过 Gate。`));
      }
      if (["check_failed", "cancelled"].includes(latest.status) && runMatchesProposal) {
        const cleanRecommended = envelopeFailureCount(latest, runs) >= 2;
        addAction(actions, cleanRecommended ? "重新开始新任务（清空旧会话，推荐）" : "不再续接，重新启动一个新任务",
          cleanRecommended ? "primary-button" : "secondary-button", async () => {
          const run = await api(`/books/${detail.book.id}/writing-runs`, {
            method: "POST",
            body: { proposal_id: detail.latest_proposal.id, mode: latest.mode, target_chapters: latest.target_chapters },
          });
          await executeAndWait(run.id);
        });
      }
    }
    const history = $("#writing-history");
    history.replaceChildren();
    if (runs.length) {
      history.append(node("p", "eyebrow", "运行历史"));
      runs.slice(0, 30).forEach((run) => {
        const row = node("div", "run-history-row");
        const head = node("div", "run-row"); head.style.border = "0"; head.style.padding = "0"; head.style.background = "transparent";
        const rowActions = node("span", "run-row-actions");
        const titleText = `${runModeLabel(run)} · ${runLabel(run)}`;
        head.append(node("strong", "", titleText));
        if (run.status === "awaiting_review") {
          const statusButton = node("button", "ghost-button review-jump", "待审稿");
          statusButton.type = "button";
          statusButton.addEventListener("click", () => openReviewRun(run.id));
          rowActions.append(statusButton);
        } else {
          if (run.status === "approved" && ["drafting", "revision"].includes(run.mode)) {
            const second = node("button", "ghost-button review-jump", "二次修改");
            second.type = "button"; second.title = "对已通过批次发起二次修改（不覆盖旧版本）";
            second.addEventListener("click", () => openReviewRun(run.id));
            rowActions.append(second);
          }
        }
        if (run.last_message_path) {
          const aiButton = node("button", "ghost-button review-jump", "AI 最终回复");
          aiButton.type = "button";
          aiButton.title = "查看该运行保存的 AI 最终回复";
          aiButton.addEventListener("click", async () => {
            try { await showAiFinalMessage(run.id); } catch (error) { showWritingError(error.message); }
          });
          rowActions.append(aiButton);
        }
        if (rowActions.childNodes.length) head.append(rowActions);
        row.append(head);
        const meta = node("div", "meta");
        const opened = run.started_at || run.created_at;
        meta.append(node("span", "", `开启：${opened ? new Date(opened).toLocaleString() : "未知"}`));
        if (run.finished_at) meta.append(node("span", "", `结束：${new Date(run.finished_at).toLocaleString()}`));
        meta.append(node("span", "", `任务 ${run.id}`));
        row.append(meta);
        if (run.error) {
          const details = node("details");
          details.append(node("summary", "", "查看错误/诊断信息"), node("pre", "pre-wrap", run.error));
          row.append(details);
        }
        if (["queued", "running"].includes(run.status)) {
          const cancel = node("button", "ghost-button", "终止任务");
          cancel.type = "button";
          cancel.addEventListener("click", async () => {
            await runExclusive(cancel, async () => {
              try {
                await api(`/writing-runs/${run.id}/cancel`, { method: "POST", body: {} });
                await refreshDetail();
              } catch (error) { showWritingError(error.message); }
            });
          });
          row.append(cancel);
        }
        history.append(row);
      });
    }
    updateNavActivity();
  }

  const supervisorStatusNames = { active: "运行中", paused: "已暂停", cancelled: "已取消", completed: "已完成", failed: "失败" };

  function resetSupervisorState() {
    clearTimeout(supervisorState.timer);
    supervisorState.bookId = ""; supervisorState.sessions = []; supervisorState.loading = false;
    supervisorState.message = ""; supervisorState.messageKind = "";
  }

  function setSupervisorMessage(message, kind = "") {
    supervisorState.message = message || ""; supervisorState.messageKind = kind;
    const status = $("#supervisor-status");
    if (!status) return;
    status.textContent = message || "";
    status.className = "form-status" + (kind ? " " + kind : "");
  }

  function renderSupervisor(session) {
    const box = node("article", "supervisor-item");
    const head = node("div", "supervisor-head");
    head.append(node("strong", "", `监督 ${session.id}`));
    head.append(node("span", `setup-badge ${session.status}`, supervisorStatusNames[session.status] || session.status));
    box.append(head);
    box.append(node("p", "muted", `预算：已排队 ${session.batches_started}/${session.max_batches} 批 · ${session.chapters_started}/${session.max_chapters} 章`));
    box.append(node("p", "muted", `间隔 ${session.interval_seconds}s · 退避 ${session.backoff_seconds}s · 连续失败 ${session.consecutive_failures}`));
    if (session.next_run_at) box.append(node("p", "muted", `下次运行：${session.next_run_at}`));
    if (session.last_run_id) box.append(node("p", "muted", `最近排队运行：${session.last_run_id}`));
    if (session.last_error) box.append(node("p", "risk", `最近错误：${session.last_error}`));
    box.append(node("p", "muted", `创建 ${session.created_at || "—"}${session.paused_at ? ` · 暂停 ${session.paused_at}` : ""}${session.cancelled_at ? ` · 取消 ${session.cancelled_at}` : ""}`));
    const actions = node("div", "action-row");
    if (session.status === "active") {
      addAction(actions, "暂停", "secondary-button", async () => {
        await api(`/supervisors/${session.id}/pause`, { method: "POST", body: {} });
        setSupervisorMessage(`监督 ${session.id} 已暂停。`, "ok");
        await loadSupervisors();
      });
    }
    if (session.status === "paused") {
      addAction(actions, "继续", "secondary-button", async () => {
        await api(`/supervisors/${session.id}/resume`, { method: "POST", body: {} });
        setSupervisorMessage(`监督 ${session.id} 已继续。`, "ok");
        await loadSupervisors();
      });
    }
    if (["active", "paused"].includes(session.status)) {
      addAction(actions, "取消", "secondary-button", async () => {
        await api(`/supervisors/${session.id}/cancel`, { method: "POST", body: {} });
        setSupervisorMessage(`监督 ${session.id} 已取消。`, "ok");
        await loadSupervisors();
      });
    }
    if (actions.childNodes.length) box.append(actions);
    return box;
  }

  function renderSupervisors() {
    const list = $("#supervisor-list");
    if (!list) return;
    const status = $("#supervisor-status");
    if (status) {
      status.textContent = supervisorState.message || "";
      status.className = "form-status" + (supervisorState.messageKind ? " " + supervisorState.messageKind : "");
    }
    const start = $("#supervisor-start");
    if (start) start.disabled = !state.bookDetail;
    list.replaceChildren();
    if (!state.bookDetail) { list.append(node("p", "hint", "请先选择一本书。")); updateNavActivity(); return; }
    const sessions = supervisorState.sessions || [];
    if (!sessions.length) {
      list.append(node("p", "hint", "还没有监督会话。监督器只在最新批次已由作者批准后排队下一批，不会自动批准或发布。"));
      updateNavActivity();
      return;
    }
    sessions.forEach((session) => list.append(renderSupervisor(session)));
    updateNavActivity();
  }

  function scheduleSupervisorPoll() {
    clearTimeout(supervisorState.timer);
    const active = (supervisorState.sessions || []).some((session) => session.status === "active");
    if (!active) return;
    if (document.querySelector(".view.active")?.dataset.panel !== "writing") return;
    supervisorState.timer = setTimeout(() => { loadSupervisors(); }, 3000);
  }

  async function loadSupervisors() {
    const detail = state.bookDetail;
    if (!detail) { supervisorState.bookId = ""; supervisorState.sessions = []; renderSupervisors(); return; }
    const bookId = detail.book.id;
    if (supervisorState.loading) return;
    supervisorState.loading = true;
    if (supervisorState.bookId !== bookId) { supervisorState.bookId = bookId; supervisorState.sessions = []; }
    try {
      const sessions = await api(`/books/${bookId}/supervisors`);
      if (state.activeBookId !== bookId) return;
      supervisorState.sessions = sessions;
    } catch (error) {
      setSupervisorMessage(`监督器列表读取失败：${error.message}`, "error");
    } finally {
      supervisorState.loading = false;
    }
    renderSupervisors();
    scheduleSupervisorPoll();
  }

  async function startSupervisor() {
    const detail = state.bookDetail;
    if (!detail) throw new Error("请先选择一本书");
    const readInt = (selector, name) => {
      const value = Number($(selector).value);
      if (!Number.isInteger(value) || value < 1) throw new Error(`${name} 必须是正整数`);
      return value;
    };
    const readNumber = (selector, name) => {
      const value = Number($(selector).value);
      if (!Number.isFinite(value) || value <= 0) throw new Error(`${name} 必须是正数`);
      return value;
    };
    const body = {
      max_batches: readInt("#supervisor-max-batches", "最多批数"),
      max_chapters: readInt("#supervisor-max-chapters", "最多章数"),
      interval_seconds: readNumber("#supervisor-interval", "间隔秒"),
      backoff_seconds: readNumber("#supervisor-backoff", "退避秒"),
    };
    const session = await api(`/books/${detail.book.id}/supervisors`, { method: "POST", body });
    setSupervisorMessage(`监督 ${session.id} 已启动；只排队下一批，不自动批准或发布。`, "ok");
    await loadSupervisors();
  }

  const globalReviewStatusNames = { queued: "已排队", running: "运行中", succeeded: "已完成", failed: "失败", cancelled: "已取消", interrupted: "已中断" };

  function resetGlobalReviewState() {
    clearTimeout(globalReviewState.timer);
    globalReviewState.bookId = ""; globalReviewState.reviews = []; globalReviewState.loading = false;
    globalReviewState.message = ""; globalReviewState.messageKind = "";
  }

  function setGlobalReviewMessage(message, kind = "") {
    globalReviewState.message = message || ""; globalReviewState.messageKind = kind;
    const status = $("#global-review-status");
    if (!status) return;
    status.textContent = message || "";
    status.className = "form-status" + (kind ? " " + kind : "");
  }

  function renderGlobalReview(review) {
    const box = node("article", "global-review-item");
    const head = node("div", "global-review-head");
    head.append(node("strong", "", `全局审稿 ${review.id}`));
    head.append(node("span", `setup-badge ${review.status}`, globalReviewStatusNames[review.status] || review.status));
    box.append(head);
    box.append(node("p", "muted", `发起 ${review.created_at || "—"}${review.started_at ? ` · 开始 ${review.started_at}` : ""}${review.finished_at ? ` · 结束 ${review.finished_at}` : ""}${review.tokens ? ` · tokens ${review.tokens}` : ""}`));
    if (review.instructions) box.append(node("p", "hint", `补充要求：${review.instructions}`));
    if (review.error) box.append(node("p", "risk", `错误：${review.error}`));
    const actions = node("div", "action-row");
    if (review.status === "queued") {
      addAction(actions, "执行全局审稿（后台）", "primary-button", async () => {
        await api(`/global-reviews/${review.id}/execute`, { method: "POST", body: {} });
        setGlobalReviewMessage(`全局审稿 ${review.id} 已提交执行；只诊断，不改稿。`, "ok");
        await loadGlobalReviews();
      });
    }
    if (["queued", "running"].includes(review.status)) {
      addAction(actions, "取消全局审稿", "secondary-button", async () => {
        await api(`/global-reviews/${review.id}/cancel`, { method: "POST", body: {} });
        setGlobalReviewMessage(`已请求取消全局审稿 ${review.id}。`, "ok");
        await loadGlobalReviews();
      });
    }
    if (actions.childNodes.length) box.append(actions);
    const result = review.result;
    if (result) {
      if (result.summary) box.append(node("p", "", `摘要：${result.summary}`));
      const issues = Array.isArray(result.issues) ? result.issues : [];
      if (!issues.length) box.append(node("p", "hint", "本次审稿没有列出问题。"));
      issues.forEach((issue, index) => {
        const item = node("div", "global-issue");
        const issueHead = node("div", "global-issue-head");
        issueHead.append(node("span", `severity severity-${issue.severity || "soft"}`, issue.severity === "hard" ? "硬伤" : "建议"));
        issueHead.append(node("strong", "", `#${index + 1} ${issue.category || "未分类"}`));
        issueHead.append(node("span", "muted", `章节：${(issue.chapters || []).join("、") || "未定位"}`));
        item.append(issueHead);
        item.append(node("p", "", `证据：${issue.evidence || "—"}`));
        item.append(node("p", "", `建议：${issue.suggestion || "—"}`));
        const issueActions = node("div", "action-row");
        if (review.status === "succeeded") {
          addAction(issueActions, "转为局部返修", "secondary-button", async () => {
            const run = await api(`/global-reviews/${review.id}/to-revision`, { method: "POST", body: { issue_index: index } });
            setGlobalReviewMessage(`问题 #${index + 1} 已转为局部返修任务 ${run.id}（排队，未自动执行；可在创作页执行）。`, "ok");
            await refreshDetail();
            await loadGlobalReviews();
          });
        }
        if (issueActions.childNodes.length) item.append(issueActions);
        box.append(item);
      });
    }
    return box;
  }

  function renderGlobalReviews() {
    const list = $("#global-review-list");
    if (!list) return;
    const status = $("#global-review-status");
    if (status) {
      status.textContent = globalReviewState.message || "";
      status.className = "form-status" + (globalReviewState.messageKind ? " " + globalReviewState.messageKind : "");
    }
    const start = $("#global-review-start");
    if (start) start.disabled = !state.bookDetail;
    list.replaceChildren();
    if (!state.bookDetail) {
      list.append(node("p", "hint", "请先用右上角书籍下拉选择一本书，再发起全局审稿。"));
      updateNavActivity();
      return;
    }
    const reviews = globalReviewState.reviews || [];
    if (!reviews.length) {
      list.append(node("p", "hint", "还没有全局审稿记录。全局审稿只诊断，不会自动改稿、批准或发布。"));
      updateNavActivity();
      return;
    }
    reviews.forEach((review) => list.append(renderGlobalReview(review)));
    updateNavActivity();
  }

  function scheduleGlobalReviewPoll() {
    clearTimeout(globalReviewState.timer);
    const active = (globalReviewState.reviews || []).some((review) => ["queued", "running"].includes(review.status));
    if (!active) return;
    if (document.querySelector(".view.active")?.dataset.panel !== "review") return;
    globalReviewState.timer = setTimeout(() => { loadGlobalReviews(); }, 2000);
  }

  async function loadGlobalReviews() {
    const detail = state.bookDetail;
    if (!detail) { globalReviewState.bookId = ""; globalReviewState.reviews = []; renderGlobalReviews(); return; }
    const bookId = detail.book.id;
    if (globalReviewState.loading) return;
    globalReviewState.loading = true;
    if (globalReviewState.bookId !== bookId) { globalReviewState.bookId = bookId; globalReviewState.reviews = []; }
    try {
      const reviews = await api(`/books/${bookId}/global-reviews`);
      if (state.activeBookId !== bookId) return;
      globalReviewState.reviews = reviews;
    } catch (error) {
      setGlobalReviewMessage(`全局审稿列表读取失败：${error.message}`, "error");
    } finally {
      globalReviewState.loading = false;
    }
    renderGlobalReviews();
    scheduleGlobalReviewPoll();
  }

  async function startGlobalReview() {
    const detail = state.bookDetail;
    if (!detail) throw new Error("请先选择一本书");
    const instructions = $("#global-review-instructions").value.trim();
    setGlobalReviewMessage("正在创建全局审稿任务…");
    const review = await api(`/books/${detail.book.id}/global-reviews`, { method: "POST", body: { instructions } });
    $("#global-review-instructions").value = "";
    setGlobalReviewMessage(`全局审稿 ${review.id} 已排队；点击“执行全局审稿”后才会调用模型。`, "ok");
    await loadGlobalReviews();
  }

  function releaseSplit(value) {
    return value.split(/[、,，]/).map((item) => item.trim()).filter(Boolean);
  }

  function releaseMessage(message, kind = "") {
    const status = $("#release-status");
    status.textContent = message || "";
    status.className = "form-status" + (kind ? " " + kind : "");
  }

  function releaseShowError(message) {
    const panel = $("#release-error");
    panel.hidden = true; panel.textContent = "";
    if (message) void showAppDialog(message, "发布操作未完成");
  }

  function renderRelease() {
    const detail = state.bookDetail;
    if (!detail) {
      $("#release-empty").hidden = false;
      $("#release-workbench").hidden = true;
      const disabledNote = $("#publisher-disabled-note");
      if (disabledNote) disabledNote.hidden = true;
      return;
    }
    $("#release-empty").hidden = true;
    $("#release-workbench").hidden = false;
    const enabled = publisherEnabled();
    const disabledNote = $("#publisher-disabled-note");
    if (disabledNote) disabledNote.hidden = enabled;
    $("#release-book-label").textContent = `${detail.book.title} · ${detail.book.platform_target === "fanqie-long" ? "番茄长篇" : detail.book.platform_target} · 完本模式`;
    renderPublisherBridge();
    renderPublisherSetup();
    const form = $("#release-form-panel");
    const start = $("#release-start-actions");
    start.replaceChildren();
    if (!detail.book.publish_enabled) {
      $("#release-status-tag").textContent = "仅写作 · 发布未启用";
      $("#release-intro-text").textContent = "本书登记时选择了“仅写作，留在本地”。写作、审阅和十章停点照常可用；发布资料生成、开书准备和平台发布接口都会被后端拒绝。你可以在尚未创建平台作品时启用发布模块。";
      form.hidden = true;
      $("#platform-bridge").hidden = true;
      releaseShowError("");
      addAction(start, "启用发布模块（仍不自动发布）", "secondary-button", async () => {
        await api(`/books/${detail.book.id}/delivery`, { method: "POST", body: { publish_enabled: true } });
        releaseMessage("发布模块已启用；需要你另行确认才会执行发布动作。", "ok");
        await refreshDetail();
        await refreshPublisherOverview();
      });
      return;
    }
    const profile = detail.release_profile;
    if (!profile) {
      $("#release-status-tag").textContent = "尚无资料";
      $("#release-intro-text").textContent = "尚无发布资料草稿。只有已批准并门控通过的十章达到固定技能 20,000 字门槛时，后端才允许调用真实 story-publish。";
      form.hidden = true;
      addAction(start, "生成发布资料草稿（真实 Codex）", "primary-button", async () => {
        releaseShowError("");
        const consoleKey = requestKey();
        try {
          startTaskConsole("release", consoleKey, "发布资料 · story-publish 生成");
          await api(`/books/${detail.book.id}/release-profile/generate`, { method: "POST", body: {}, idempotencyKey: consoleKey });
          releaseMessage("草稿已生成，请核对并补全。", "ok");
          await refreshDetail();
          await stopTaskConsole("发布资料草稿生成完成");
        } catch (error) {
          releaseShowError(error.message);
          await stopTaskConsole("发布资料生成失败", true);
        }
      });
      return;
    }
    $("#release-status-tag").textContent = `v${profile.version} · ${profile.status === "confirmed" ? "已确认落档" : "草稿"}`;
    $("#release-intro-text").textContent = profile.status === "confirmed"
      ? `已在 ${profile.confirmed_at} 确认落档；封面策略：平台模板自动封面。平台开书与发布通过下方本机发布器桥接执行，仍需作者本人登录与确认。`
      : "这是真实 story-publish 草稿。非空字段仍是建议，请核对、补全后再确认；保存草稿不会调用模型。";
    form.hidden = false;
    const f = profile.fields.fields;
    const put = (id, value) => { $(id).value = value || ""; };
    put("#rel-title", f.book_title); put("#rel-pen", f.pen_name); put("#rel-audience", f.audience);
    put("#rel-p1", f.protagonist1); put("#rel-p2", f.protagonist2);
    put("#rel-main", f.reading_tags["主分类"]); put("#rel-reading-theme", f.reading_tags["主题"]);
    put("#rel-reading-role", f.reading_tags["角色"]); put("#rel-reading-plot", f.reading_tags["情节"]);
    put("#rel-content-plot", f.content_tags["情节"]); put("#rel-content-emotion", f.content_tags["情感"]);
    put("#rel-content-persona", f.content_tags["人设"]); put("#rel-content-world", f.content_tags["世界观"]);
    put("#rel-synopsis", f.synopsis); put("#rel-cover-prompt", profile.cover_prompt);
    const disabled = profile.status === "confirmed";
    $$("#release-form-panel input, #release-form-panel textarea").forEach((input) => { input.disabled = disabled; });
    $("#save-release-draft").disabled = disabled;
    $("#confirm-release").disabled = disabled;
    const pending = $("#release-pending");
    pending.replaceChildren();
    const lock = node("div");
    lock.append(node("strong", "", "待作者确认 / 待平台核实（模型建议，请人工判断）"));
    lock.append(node("p", "", (f.pending_author || "无") + "\n" + (f.pending_platform || "")));
    pending.append(lock);
    renderPublisherBridge();
  }

  function roundReleaseFields() {
    const profile = state.bookDetail.release_profile;
    const base = profile.fields.fields;
    const fields = {
      ...base,
      book_title: $("#rel-title").value.trim(), pen_name: $("#rel-pen").value.trim(),
      mode: "完本模式", audience: $("#rel-audience").value.trim(),
      protagonist1: $("#rel-p1").value.trim(), protagonist2: $("#rel-p2").value.trim(),
      synopsis: $("#rel-synopsis").value.trim(),
      reading_tags: {
        "主分类": $("#rel-main").value.trim(), "主题": $("#rel-reading-theme").value.trim(),
        "角色": $("#rel-reading-role").value.trim(), "情节": $("#rel-reading-plot").value.trim(),
      },
      content_tags: {
        "情节": $("#rel-content-plot").value.trim(), "情感": $("#rel-content-emotion").value.trim(),
        "人设": $("#rel-content-persona").value.trim(), "世界观": $("#rel-content-world").value.trim(),
      },
    };
    return { fields, cover_prompt: $("#rel-cover-prompt").value.trim() };
  }

  async function saveRelease() {
    releaseShowError("");
    const profile = state.bookDetail.release_profile;
    try {
      await api(`/release-profiles/${profile.id}/draft`, { method: "POST", body: roundReleaseFields() });
      releaseMessage("草稿修改已保存，请再次核对后确认落档。", "ok");
      await refreshDetail();
      await refreshPublisherOverview();
    } catch (error) { releaseShowError(error.message); }
  }

  async function confirmRelease() {
    releaseShowError("");
    const profile = state.bookDetail.release_profile;
    try {
      const payload = roundReleaseFields();
      await api(`/release-profiles/${profile.id}/draft`, { method: "POST", body: payload });
      await api(`/release-profiles/${profile.id}/confirm`, { method: "POST", body: {} });
      releaseMessage("开书信息已确认落档。", "ok");
      await refreshDetail();
      await refreshPublisherOverview();
    } catch (error) { releaseShowError(error.message); }
  }

  async function refreshPublisherOverview() {
    if (!publisherEnabled()) { state.publisherInfo = null; renderPublisherBridge(); updateNavActivity(); return; }
    if (!state.activeBookId) { state.publisherInfo = null; renderPublisherBridge(); updateNavActivity(); return; }
    try {
      state.publisherInfo = await api(`/books/${state.activeBookId}/publisher`);
    } catch (error) {
      state.publisherInfo = { error: error.message };
    }
    renderPublisherBridge();
    updateNavActivity();
  }

  async function refreshPublisherOperation(operationId) {
    const panel = $("#platform-status");
    for (let i = 0; i < 90; i += 1) {
      const operation = await api(`/publisher-operations/${operationId}/refresh`, { method: "POST", body: {} });
      const stateValue = operation.state || "";
      if (!["submitted", "QUEUED", "RUNNING", "WAITING_LOGIN", "WAITING_REVIEW", "STOPPING"].includes(stateValue)) {
        await refreshPublisherOverview();
        return operation;
      }
      panel.textContent = `发布器操作 ${operation.job_id || ""}：${stateValue}`;
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    await refreshPublisherOverview();
    throw new Error("发布器任务仍在运行，请稍后刷新，不要重复提交");
  }

  function renderPublisherBridge() {
    const panel = $("#platform-bridge");
    const detail = state.bookDetail;
    if (!detail || !detail.book.publish_enabled || !publisherEnabled()) { panel.hidden = true; return; }
    panel.hidden = false;
    const container = $("#platform-status");
    const actions = $("#platform-actions");
    const history = $("#platform-history");
    container.replaceChildren();
    actions.replaceChildren();
    history.replaceChildren();
    const info = state.publisherInfo;
    if (!info) {
      container.append(node("p", "muted", "尚未读取本机发布器状态；打开发布资料页时只读刷新。"));
      return;
    }
    if (info.error) {
      container.append(node("p", "risk", `发布器状态读取失败：${info.error}`));
      return;
    }
    const gateway = info.gateway || {};
    const line = node("p");
    line.append(node("strong", "", gateway.available ? (gateway.connected ? "发布器在线并已连接" : "发布器在线但浏览器未连接") : "发布器未运行"));
    line.append(document.createTextNode(gateway.available
      ? ` · 版本 ${gateway.version || "未知"} · 账号 ${gateway.account_name || "未读取"} · 平台模板封面 ${gateway.platform_auto_cover ? "可用" : "未确认"} · 持久幂等 ${gateway.persistent_idempotency ? "已声明" : "未确认"}`
      : ` · ${gateway.message || "请先启动原有发布器工作台"} · 新工作台不会自动拉起或绕过它`));
    container.append(line);
    const platform = info.platform_book || {};
    if (platform.id) {
      container.append(node("p", "", `已关联平台作品《${platform.title || detail.book.title}》 · 作品 ID ${platform.id} · ${platform.mode || "模式未知"}。平台写动作和作者端核验可在下方桥接按钮发起，仍需作者本人登录与确认。`));
    } else {
      container.append(node("p", "muted", "尚未创建平台作品。确认发布资料后，可在这个新工作台发起“准备开书表单”，它不会创建作品。"));
    }
    const link = node("a", "secondary-button", "打开发布器原生工作台（备用入口）");
    link.href = "http://127.0.0.1:8770/";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    actions.append(link);
    const profile = info.profile;
    const operations = info.operations || [];
    const latestPrepare = operations.find((op) => op.operation === "book_setup_prepare");
    const latestPlan = operations.find((op) => op.operation === "plan");
    const latestBatch = operations.find((op) => op.operation === "execute_batch");
    const latestVerify = operations.find((op) => op.operation === "author_verify");
    if (profile && profile.status === "confirmed" && !platform.id && gateway.available && gateway.connected) {
      addAction(actions, "准备开书表单（只填表，不创建）", "primary-button", async () => {
        const operation = await api(`/books/${detail.book.id}/publisher/prepare`, { method: "POST", body: {} });
        await refreshPublisherOperation(operation.id);
      });
    }
    if (profile && profile.status === "confirmed" && !platform.id && latestPrepare && latestPrepare.state === "SUCCEEDED") {
      const prepared = latestPrepare.result?.result || {};
      if (prepared.ready_to_create) {
        const row = node("div", "inline-reason");
        row.append(node("p", "hint", `准备已通过：${prepared.cover_status || "ready"}。请输入确认文字：确认创建《${profile.book_title}》`));
        const input = node("input"); input.type = "text"; input.placeholder = `确认创建《${profile.book_title}》`;
        const create = node("button", "primary-button", "确认创建平台作品（不可删除）"); create.type = "button";
        create.addEventListener("click", async () => {
          await runExclusive(create, async () => {
            try {
              const operation = await api(`/books/${detail.book.id}/publisher/create`, {
                method: "POST", body: { confirmation: input.value.trim() },
              });
              await refreshPublisherOperation(operation.id);
            } catch (error) { releaseShowError(error.message); }
          });
        });
        const actionRow = node("div", "action-row"); actionRow.append(input, create);
        row.append(actionRow); container.append(row);
      }
    }
    if (platform.id && gateway.available && gateway.connected) {
      addAction(actions, "生成完本前 10 章计划（只计划）", "primary-button", async () => {
        const operation = await api(`/books/${detail.book.id}/publisher/plan`, {
          method: "POST", body: { start: 1, end: 10, volume: "第一卷：默认" },
        });
        await refreshPublisherOperation(operation.id);
      });
      if (latestPlan && latestPlan.state === "SUCCEEDED") {
        const plan = latestPlan.result?.result || {};
        const box = node("div", "inline-reason");
        box.append(node("p", "", `计划 ${plan.web_plan_id || "—"} · ${plan.platform_book_mode || "模式未知"} · ${plan.blocked ? "有阻断" : "无阻断"} · ${plan.actions?.length || 0} 个动作 · 范围 ${plan.effective_range?.start || "—"}–${plan.effective_range?.end || "—"}`));
        const chapters = (plan.actions || []).filter((a) => a.kind === "CREATE").map((a) => a.chapter_no).sort((a, b) => a - b);
        if (!plan.blocked && chapters.length) {
          const expected = `串行提交 ${chapters.length} 章：${chapters.join("、")}`;
          const row = node("div", "action-row");
          const input = node("input"); input.type = "text"; input.placeholder = expected;
          const submit = node("button", "primary-button", "按这个计划提交所选章节"); submit.type = "button";
          submit.addEventListener("click", async () => {
            await runExclusive(submit, async () => {
              try {
                const operation = await api(`/books/${detail.book.id}/publisher/batch`, {
                  method: "POST", body: { plan_id: plan.web_plan_id, chapters, confirmation: input.value.trim() },
                });
                await refreshPublisherOperation(operation.id);
              } catch (error) { releaseShowError(error.message); }
            });
          });
          row.append(input, submit); box.append(node("p", "hint", `输入确认文字后提交：${expected}。这只是发布器已完成的计划；不会提交第 11 章。`), row);
        }
        container.append(box);
      }
      if (latestBatch) {
        const batch = latestBatch.result?.result || {};
        const box = node("div", "inline-reason");
        box.append(node("strong", "", `批次回执：${latestBatch.state} · ${batch.chapter_count || batch.total || (batch.items || []).length || "?"} 章`));
        (batch.items || []).slice(0, 10).forEach((item) => box.append(node("p", "hint", `第${item.chapter_no}章 · ${item.title || ""} · ${item.state} · ${item.result?.state || "未返回状态"}`)));
        if (batch.items?.length) box.append(node("p", "hint", "这只是平台回执/状态投影；最终仍须作者端逐章实际读到正文。"));
        container.append(box);
      }
      if (latestVerify) {
        const verify = latestVerify.result || {};
        const box = node("div", "inline-reason");
        box.append(node("strong", "", `作者端正文可读核验：${latestVerify.state === "SUCCEEDED" && verify.ok ? "通过" : "未通过"}`));
        const checks = verify.checks || [];
        checks.slice(0, 10).forEach((item) => box.append(node("p", "hint", `第${item.chapter_no}章 · ${item.ok ? "可读" : "未通过"} · 段落 ${item.matched_in_order ?? 0}/${item.paragraphs ?? 0}`)));
        if (verify.error) box.append(node("p", "risk", verify.error));
        if (verify.screenshot) box.append(node("p", "hint", `截图：${verify.screenshot}`));
        container.append(box);
      }
      if (gateway.available && gateway.connected) {
        addAction(actions, "核验作者端前 10 章正文（只读）", "secondary-button", async () => {
          try {
            await api(`/books/${detail.book.id}/publisher/verify-author`, { method: "POST", body: {} });
          } finally {
            await refreshPublisherOverview();
          }
        });
      }
    }
    if (operations.length) {
      history.append(node("p", "eyebrow", "发布器操作"));
      operations.forEach((op) => {
        const row = node("div", "run-row");
        row.append(node("span", "", `${op.operation} · ${op.state}${op.job_id ? " · job " + op.job_id : ""}`));
        if (op.operation !== "author_verify") {
          const button = node("button", "ghost-button", "刷新状态");
          button.type = "button";
          button.addEventListener("click", async () => {
            try { await refreshPublisherOperation(op.id); } catch (error) { releaseShowError(error.message); }
          });
          row.append(button);
        }
        history.append(row);
      });
    }
  }

  function resetPublisherSetupState() {
    publisherSetupState.bookId = ""; publisherSetupState.installer = null; publisherSetupState.runtime = null;
    publisherSetupState.running = false; publisherSetupState.share = null; publisherSetupState.error = "";
    const message = $("#publisher-setup-message");
    if (message) message.textContent = "";
  }

  function setPublisherSetupMessage(message, kind = "") {
    const element = $("#publisher-setup-message");
    if (!element) return;
    element.textContent = message || "";
    element.className = "form-status" + (kind ? " " + kind : "");
  }

  async function refreshPublisherSetup() {
    if (!publisherEnabled()) {
      resetPublisherSetupState();
      renderPublisherSetup();
      return;
    }
    const detail = state.bookDetail;
    if (!detail || !state.activeBookId) {
      resetPublisherSetupState();
      renderPublisherSetup();
      return;
    }
    const bookId = detail.book.id;
    try {
      const [setup, share] = await Promise.all([
        api(`/books/${bookId}/publisher/setup`),
        api(`/books/${bookId}/publisher/share`),
      ]);
      if (state.activeBookId !== bookId) return;
      publisherSetupState.bookId = bookId;
      publisherSetupState.installer = setup.installer || null;
      publisherSetupState.runtime = setup.runtime || null;
      publisherSetupState.running = Boolean(setup.running);
      publisherSetupState.share = share || null;
      publisherSetupState.error = "";
    } catch (error) {
      publisherSetupState.error = error.message;
    }
    renderPublisherSetup();
  }

  function renderPublisherShare(container, share, detail) {
    if (!share) {
      container.append(node("p", "hint", "尚未读取当前书共享范围。"));
      return;
    }
    container.append(node("p", "muted", `共享契约：${share.contract || "—"} · 仅共享当前书《${share.book?.title || detail.book.title}》`));
    container.append(node("p", "muted", `书目录：${share.book?.directory || detail.book.directory}`));
    const platform = share.platform || {};
    container.append(node("p", "muted", `平台作品：${platform.book_id ? `${platform.title || detail.book.title} · ID ${platform.book_id} · ${platform.mode || "模式未知"}` : "尚未关联"}`));
    const gate = share.gate || {};
    container.append(node("p", "muted", `Gate 已批准章节：${(gate.approved_chapters || []).join("、") || "无"} · 待审章节：${(gate.pending || []).join("、") || "无"}`));
    const profile = share.release_profile;
    if (profile) {
      const details = node("details", "share-fields");
      details.append(node("summary", "", "已确认发布资料字段（只读）"));
      const dl = node("dl", "definition-grid");
      const push = (label, value) => {
        dl.append(node("dt", "", label), node("dd", "", value === null || value === undefined || value === "" ? "—" : String(value)));
      };
      push("书名", profile.book_title); push("笔名", profile.pen_name); push("目标读者", profile.audience);
      push("主角 1", profile.protagonist1); push("主角 2", profile.protagonist2); push("模式", profile.mode);
      push("阅读标签", Object.entries(profile.reading_tags || {}).map(([k, v]) => `${k}：${v}`).join("；"));
      push("内容标签", Object.entries(profile.content_tags || {}).map(([k, v]) => `${k}：${v}`).join("；"));
      push("封面策略", profile.cover_strategy); push("简介", profile.synopsis); push("封面提示词", profile.cover_prompt);
      details.append(dl);
      container.append(details);
    } else {
      container.append(node("p", "hint", "尚无已确认的发布资料；共享范围不含未确认草稿。"));
    }
    const diagnostics = share.diagnostics || {};
    if (diagnostics.summary || (diagnostics.warnings || []).length) {
      container.append(node("p", "muted", `诊断：${diagnostics.summary || "—"}${(diagnostics.warnings || []).length ? ` · 警告：${diagnostics.warnings.join("；")}` : ""}`));
    }
    container.append(node("p", "hint", `不共享：${(share.excluded || []).join("、") || "—"}。只共享当前书允许字段，不含其他书、模型配置、API Key、Cookie 或原始日志。`));
  }

  function renderPublisherSetup() {
    const panel = $("#publisher-setup-panel");
    if (!panel) return;
    if (!publisherEnabled()) { panel.hidden = true; return; }
    const detail = state.bookDetail;
    if (!detail) { panel.hidden = true; return; }
    panel.hidden = false;
    const badge = $("#publisher-setup-badge");
    const statusBox = $("#publisher-setup-status");
    const actions = $("#publisher-setup-actions");
    const shareBox = $("#publisher-share");
    statusBox.replaceChildren(); actions.replaceChildren(); shareBox.replaceChildren();
    if (publisherSetupState.error) {
      badge.textContent = "读取失败";
      statusBox.append(node("p", "risk", `发布器安装状态读取失败：${publisherSetupState.error}`));
      const retry = node("button", "secondary-button", "重新读取");
      retry.type = "button";
      retry.addEventListener("click", () => runExclusive(retry, refreshPublisherSetup));
      actions.append(retry);
      renderPublisherShare(shareBox, publisherSetupState.share, detail);
      return;
    }
    const installer = publisherSetupState.installer;
    if (!installer) {
      badge.textContent = "读取中…";
      statusBox.append(node("p", "muted", "正在读取发布器安装状态…"));
      return;
    }
    const stateNames = { not_installed: "未安装", installed_not_running: "已安装未运行", running: "运行中", incompatible: "不兼容" };
    badge.textContent = stateNames[installer.state] || installer.state || "未知";
    const info = node("div", "publisher-setup-info");
    info.append(node("p", "", `状态：${stateNames[installer.state] || installer.state}${installer.detail ? ` · ${installer.detail}` : ""}`));
    info.append(node("p", "muted", `版本：${installer.version || "未读取"} · 目标目录：${installer.target_dir || "—"}`));
    info.append(node("p", "muted", `GitHub：${installer.github_url || "—"}`));
    info.append(node("p", "muted", `安装命令：${installer.install_command || "—"}`));
    const runtime = publisherSetupState.runtime;
    if (runtime) {
      info.append(node("p", "muted", `运行记录：PID ${runtime.pid ?? "—"} · 日志 ${runtime.log || "—"} · 共享工作区 ${runtime.workspace || "—"} · 当前书 ${runtime.book_id || "—"}`));
    } else {
      info.append(node("p", "muted", "运行记录：尚未启动（无 PID/日志/共享工作区）"));
    }
    info.append(node("p", "muted", `进程检测：${publisherSetupState.running ? "正在运行" : "未运行"}`));
    statusBox.append(info);
    const addSetupButton = (label, className, action, params, disabled) => {
      const button = node("button", className, label);
      button.type = "button"; button.disabled = Boolean(disabled);
      button.addEventListener("click", () => runExclusive(button, async () => {
        setPublisherSetupMessage(`正在启动：${label}…`);
        try {
          const job = await startSetupAction(action, params, () => { refreshPublisherSetup(); refreshSetup({ silent: true }); });
          setPublisherSetupMessage(`已启动环境任务：${job.label || label}（${job.id}）`, "ok");
        } catch (error) {
          setPublisherSetupMessage(setupActionError(error), "error");
        }
      }));
      actions.append(button);
    };
    addSetupButton("下载发布器仓库", "secondary-button", "download_publisher", { target_dir: installer.target_dir }, !installer.can_download);
    addSetupButton("初始化发布器环境", "secondary-button", "install_publisher_env", {}, !installer.installed);
    addSetupButton("启动发布器", "primary-button", "start_publisher_service",
      { book_id: detail.book.id, book_dir: detail.book.directory }, !installer.installed || publisherSetupState.running);
    addSetupButton("停止发布器", "secondary-button", "stop_publisher_service", {}, !publisherSetupState.running && !runtime);
    addSetupButton("启动专用 Chrome", "secondary-button", "start_browser", {}, !installer.installed);
    addSetupButton("检查登录", "secondary-button", "check_login", {}, !installer.installed);
    const refresh = node("button", "ghost-button", "刷新状态");
    refresh.type = "button";
    refresh.addEventListener("click", () => runExclusive(refresh, refreshPublisherSetup));
    actions.append(refresh);
    renderPublisherShare(shareBox, publisherSetupState.share, detail);
  }

  async function createBook(event) {
    event.preventDefault();
    const status = $("#new-book-status");
    const button = $("#new-book-form button[type=submit]");
    setStatus(status, "正在建立工作目录…");
    button.disabled = true;
    try {
      const workspace = await api("/workspaces", {
        method: "POST",
        body: {
          parent_directory: $("#new-book-parent").value.trim(),
          folder_name: $("#new-book-folder").value.trim(),
        },
      });
      setStatus(status, workspace.created ? "工作目录已建立，正在登记…" : "已使用同名空目录，正在登记…");
      const book = await api("/books", {
        method: "POST",
        body: {
          title: $("#new-book-title").value.trim(), directory: workspace.directory,
          publish_enabled: $("#new-book-publish").value === "true",
        },
      });
      setStatus(status, `新书已登记；后续 CLI 将在 ${workspace.directory} 中工作。`, "ok");
      $("#new-book-title").value = "";
      $("#new-book-folder").value = "";
      $("#new-book-publish").value = "false";
      updateWorkspacePreview();
      await refreshOverview();
      await openBook(book.id);
    } catch (error) {
      setStatus(status, error.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  const setupStateNames = { queued: "排队中", running: "执行中", succeeded: "已完成", failed: "失败", cancelled: "已终止" };

  function setupActionLabel(action) {
    return state.setup?.actions?.[action] || action;
  }

  function setupActionError(error) {
    if (error?.code === "E_CONFLICT") return `同一资源的环境任务正在执行，未重复启动：${error.message}`;
    return error?.message || "环境操作失败";
  }

  function trimSetupJobs() {
    while (state.setupJobOrder.length > 10) {
      const oldest = state.setupJobOrder.shift();
      state.setupJobs.delete(oldest);
      state.setupJobCallbacks.delete(oldest);
    }
  }

  function persistSetupJobs() {
    try {
      localStorage.setItem("penzhen.setupJobs", JSON.stringify(state.setupJobOrder.slice(-10)));
      const last = state.setupJobOrder[state.setupJobOrder.length - 1];
      if (last) localStorage.setItem("penzhen.lastSetupJob", last);
    } catch (_) { /* 本地存储不可用时只保留内存状态 */ }
  }

  function renderSetupJobRow(job) {
    const row = node("div", "panel setup-job setup-job-row");
    row.classList.toggle("failed", job.state === "failed");
    row.classList.toggle("done", job.state === "succeeded");
    const head = node("div", "setup-job-head");
    head.append(node("strong", "", job.label || job.action || "环境任务"));
    head.append(node("span", "", setupStateNames[job.state] || job.state));
    const cancel = node("button", "secondary-button", "终止环境任务");
    cancel.type = "button";
    cancel.hidden = !["queued", "running"].includes(job.state);
    cancel.addEventListener("click", () => cancelSetupJob(job.id));
    head.append(cancel);
    row.append(head);
    const progress = node("progress");
    progress.max = 100; progress.value = job.progress || 0;
    progress.setAttribute("aria-label", `${job.label || "环境任务"} 进度`);
    row.append(progress);
    const foot = node("div", "setup-job-foot");
    foot.append(node("span", "", `${job.progress || 0}%`), node("span", "", job.message || ""));
    row.append(foot);
    return row;
  }

  function renderSetupJobs() {
    const jobs = state.setupJobOrder.map((id) => state.setupJobs.get(id)).filter(Boolean);
    const wrap = $("#setup-jobs-wrap");
    if (wrap) wrap.hidden = !jobs.length;
    ["#setup-jobs", "#publisher-setup-jobs"].forEach((selector) => {
      const container = $(selector);
      if (!container) return;
      container.replaceChildren();
      container.hidden = !jobs.length;
      jobs.forEach((job) => container.append(renderSetupJobRow(job)));
    });
    updateNavActivity();
  }

  async function cancelSetupJob(jobId) {
    try {
      const job = await api(`/setup/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST", body: {} });
      state.setupJobs.set(job.id, job);
      renderSetupJobs();
    } catch (error) {
      const status = $("#setup-refresh-status");
      if (status) status.textContent = `终止失败：${error.message}`;
    }
  }

  async function pollSetupJob(jobId) {
    if (state.setupJobPolls.has(jobId)) return;
    state.setupJobPolls.add(jobId);
    try {
      for (let i = 0; i < 1200; i += 1) {
        const job = await api(`/setup/jobs/${encodeURIComponent(jobId)}`);
        state.setupJobs.set(job.id, job);
        renderSetupJobs();
        if (!["queued", "running"].includes(job.state)) {
          const callback = state.setupJobCallbacks.get(jobId);
          state.setupJobCallbacks.delete(jobId);
          if (callback) {
            try { await callback(job); } catch (_) { /* 回调失败不改变任务终态 */ }
          }
          resolveSetupJobWaiters(jobId, job);
          return job;
        }
        await new Promise((resolve) => setTimeout(resolve, 1000));
      }
      throw new Error("环境任务仍在执行，请稍后重新检查，不要重复点击");
    } catch (error) {
      const job = state.setupJobs.get(jobId);
      if (job) {
        state.setupJobs.set(jobId, { ...job, message: `状态读取失败：${error.message}` });
        renderSetupJobs();
      }
      resolveSetupJobWaiters(jobId, job || { id: jobId, state: "failed", message: `状态读取失败：${error.message}` });
    } finally {
      state.setupJobPolls.delete(jobId);
    }
  }

  function resolveSetupJobWaiters(jobId, job) {
    const waiters = state.setupJobWaiters.get(jobId);
    if (!waiters || !waiters.length) return;
    state.setupJobWaiters.delete(jobId);
    waiters.forEach((resolve) => {
      try { resolve(job); } catch (_) { /* 调用方异常不影响其他等待者 */ }
    });
  }

  function waitForSetupJob(job) {
    if (!job || !job.id) return Promise.resolve(job);
    if (!["queued", "running"].includes(job.state)) return Promise.resolve(job);
    return new Promise((resolve) => {
      const waiters = state.setupJobWaiters.get(job.id) || [];
      waiters.push(resolve);
      state.setupJobWaiters.set(job.id, waiters);
      void pollSetupJob(job.id);
    });
  }

  async function runSetupActionAndWait(action, params) {
    const job = await startSetupAction(action, params, () => refreshSetup({ silent: true }));
    return waitForSetupJob(job);
  }

  function trackSetupJob(job, onDone) {
    if (!job || !job.id) return;
    state.setupJobs.set(job.id, job);
    if (!state.setupJobOrder.includes(job.id)) state.setupJobOrder.push(job.id);
    if (onDone) state.setupJobCallbacks.set(job.id, onDone);
    trimSetupJobs();
    persistSetupJobs();
    renderSetupJobs();
    if (["queued", "running"].includes(job.state)) void pollSetupJob(job.id);
  }

  async function startSetupAction(action, params, onDone) {
    const job = await api("/setup/actions", { method: "POST", body: { action, params: params || {} } });
    trackSetupJob(job, onDone);
    return job;
  }

  async function startAllSetup(button) {
    const status = $("#setup-refresh-status");
    state.setupBusy = true;
    state.setupStatusEpoch += 1;
    try {
      const report = await api("/setup/readiness");
      state.setup = report;
      if (typeof report.publisher_enabled === "boolean") {
        state.settings = { ...(state.settings || {}), publisher_enabled: report.publisher_enabled };
      }
      renderSetup();
      const enabled = publisherEnabled();
      const components = Array.isArray(report.components) ? report.components : [];
      const coreActions = [];
      const skipped = [];
      const failures = [];
      const conflicts = [];
      const started = [];
      components.forEach((component) => {
        if (component.group !== "core" || component.ready || !component.action) return;
        if (!coreActions.includes(component.action)) coreActions.push(component.action);
      });
      status.textContent = enabled
        ? (coreActions.length ? `正在启动写作环境（${coreActions.length} 项）并依次装配发布工作台…` : "正在依次装配发布工作台…")
        : (coreActions.length ? `正在启动写作环境（${coreActions.length} 项）…` : "正在检查写作环境…");
      const coreResults = await Promise.allSettled(coreActions.map((action) => startSetupAction(action, {}, () => refreshSetup({ silent: true }))));
      coreResults.forEach((result, index) => {
        const action = coreActions[index];
        if (result.status === "fulfilled") {
          started.push(action);
        } else if (result.reason?.code === "E_CONFLICT") {
          conflicts.push(action);
        } else {
          failures.push(`${setupActionLabel(action)}：${result.reason?.message || "未知错误"}`);
        }
      });
      if (!enabled) {
        skipped.push("未装配发布工作台，已跳过发布器、专用 Chrome 与作者端登录检查；需要时请在本页打开“装配发布工作台”");
      } else {
        const chain = await runPublisherSetupChain();
        started.push(...chain.started);
        skipped.push(...chain.skipped);
        failures.push(...chain.failures);
        conflicts.push(...chain.conflicts);
      }
      const parts = [];
      if (started.length) parts.push(`已启动 ${started.length} 个环境任务；写作缺失项并行执行，发布器链路按顺序等待完成，任务行会显示进度`);
      if (conflicts.length) parts.push(`${conflicts.length} 个因同一资源已有任务未启动：${conflicts.map(setupActionLabel).join("、")}；请等对应任务结束后再点一次`);
      if (failures.length) parts.push(`失败：${failures.join("；")}`);
      if (skipped.length) parts.push(`未启动：${skipped.join("；")}`);
      if (!parts.length) {
        parts.push(enabled && report.platform_ready ? "全部环境已就绪，无需重复安装"
          : report.core_ready ? "核心环境已就绪，无需重复安装" : "当前没有可自动执行的缺失项；请按页面说明手动处理");
      }
      status.textContent = parts.join("。");
      if (conflicts.length) {
        void showAppDialog(`以下环境动作与正在运行的任务使用同一资源，后端已拒绝重复启动：\n${conflicts.map((action) => `· ${setupActionLabel(action)}`).join("\n")}\n\n请等对应任务结束后再点“一键启动缺失环境”。`, "部分环境任务未启动");
      }
    } catch (error) {
      status.textContent = `一键启动失败：${error.message}`;
    } finally {
      state.setupBusy = false;
    }
  }

  async function runPublisherSetupChain() {
    const started = [];
    const skipped = [];
    const failures = [];
    const conflicts = [];
    const attempted = new Set();
    let report = state.setup;
    for (let step = 0; step < 8; step += 1) {
      const components = Array.isArray(report?.components) ? report.components : [];
      const find = (id) => components.find((component) => component.id === id);
      const repo = find("publisher_repo");
      const env = find("publisher_env");
      const service = find("publisher_service");
      const browser = find("browser");
      const login = find("login");
      let action = "";
      let params = {};
      if (repo && !repo.ready) {
        action = "download_publisher";
      } else if (env && !env.ready) {
        action = "install_publisher_env";
      } else if (service && !service.ready) {
        if (!(state.activeBookId && state.bookDetail)) {
          skipped.push("启动发布器（需先在书桌选择当前书，发布器只共享当前书目录）");
          skipped.push("专用 Chrome 与作者端登录检查（需先启动发布器）");
          break;
        }
        action = "start_publisher_service";
        params = { book_id: state.activeBookId, book_dir: state.bookDetail.book.directory };
      } else if (browser && !browser.ready) {
        if (!service || !service.ready) {
          skipped.push("专用 Chrome（需先启动发布器）");
          break;
        }
        action = "start_browser";
      } else if (login && !login.ready) {
        if (!service || !service.ready) {
          skipped.push("作者端登录检查（需先启动发布器）");
          break;
        }
        if (!browser || !browser.ready) {
          skipped.push("作者端登录检查（需先启动专用 Chrome）");
          break;
        }
        action = "check_login";
      } else {
        break;
      }
      if (attempted.has(action)) {
        skipped.push(`${setupActionLabel(action)} 已执行但检查仍未就绪，请刷新后按卡片说明手动处理`);
        break;
      }
      attempted.add(action);
      try {
        const finished = await runSetupActionAndWait(action, params);
        started.push(action);
        if (!finished || finished.state !== "succeeded") {
          failures.push(`${setupActionLabel(action)}：${finished?.message || setupStateNames[finished?.state] || "未完成"}`);
          break;
        }
      } catch (error) {
        if (error?.code === "E_CONFLICT") {
          conflicts.push(action);
          break;
        }
        failures.push(`${setupActionLabel(action)}：${error?.message || "未知错误"}`);
        break;
      }
      report = await api("/setup/readiness");
      state.setup = report;
      renderSetup();
    }
    return { started, skipped, failures, conflicts };
  }

  async function restoreLastSetupJobs() {
    let ids = [];
    try {
      const stored = JSON.parse(localStorage.getItem("penzhen.setupJobs") || "[]");
      if (Array.isArray(stored)) ids = stored.filter((id) => typeof id === "string");
    } catch (_) { ids = []; }
    const legacy = localStorage.getItem("penzhen.lastSetupJob");
    if (legacy && !ids.includes(legacy)) ids.push(legacy);
    let restored = 0;
    for (const id of ids.slice(-10)) {
      try {
        const job = await api(`/setup/jobs/${encodeURIComponent(id)}`);
        trackSetupJob(job, () => refreshSetup({ silent: true }));
        restored += 1;
      } catch (_) { /* 过期或重启后的旧任务直接忽略 */ }
    }
    if (!restored) {
      try { localStorage.removeItem("penzhen.setupJobs"); } catch (_) { /* ignore */ }
    }
    renderSetupJobs();
    persistSetupJobs();
  }

  function renderSetupCard(component, info, { showActions = true } = {}) {
    const card = node("article", `setup-item ${component.ready ? "ready" : "blocked"}`);
    const head = node("div", "setup-item-head");
    head.append(node("h4", "", component.title), node("span", "setup-badge", component.ready ? "就绪" : "未就绪"));
    card.append(head, node("p", "setup-detail", component.detail), node("p", "setup-why", component.why || ""));
    if (showActions && component.action) {
      const button = node("button", "primary-button", info.actions[component.action] || component.action);
      button.type = "button";
      button.addEventListener("click", () => runExclusive(button, async () => {
        $("#setup-refresh-status").textContent = "";
        if (component.action === "start_publisher_service" && !(state.activeBookId && state.bookDetail)) {
          $("#setup-refresh-status").textContent = "启动发布器前请先在书桌选择当前书：发布器只共享当前书目录。";
          return;
        }
        const params = component.action === "start_publisher_service"
          ? { book_id: state.activeBookId, book_dir: state.bookDetail.book.directory } : {};
        try {
          await startSetupAction(component.action, params, () => refreshSetup({ silent: true }));
        } catch (error) {
          $("#setup-refresh-status").textContent = setupActionError(error);
        }
      }));
      card.append(button);
    }
    return card;
  }

  function renderPublisherToggle() {
    const input = $("#publisher-toggle");
    if (!input) return;
    const enabled = publisherEnabled();
    if (!state.settingsBusy) input.checked = enabled;
    const status = $("#publisher-toggle-status");
    if (status && !state.settingsBusy) {
      status.textContent = (enabled
        ? "已装配发布工作台（仅控制侧）；点击“一键启动缺失环境”或“检查作者端环境”后才会检查/启动发布器。"
        : "已关闭发布工作台；一键启动只处理写作环境。") + (state.publisherStopNote || "");
      status.className = "form-status" + (enabled ? " ok" : "");
    }
    const offNote = $("#setup-platform-off-note");
    if (offNote) offNote.hidden = enabled;
    if (state.setup) renderSetupColumns();
    updateNavActivity();
  }

  async function onPublisherToggle(event) {
    const input = event.currentTarget;
    const desired = input.checked;
    const status = $("#publisher-toggle-status");
    if (state.settingsBusy) { input.checked = !desired; return; }
    state.settingsBusy = true;
    input.disabled = true;
    if (status) {
      status.textContent = desired ? "正在保存发布工作台设置…" : "正在关闭发布工作台…";
      status.className = "form-status";
    }
    try {
      const result = await api("/settings/publisher", { method: "POST", body: { enabled: desired } });
      state.settingsEpoch += 1;
      state.settings = { ...(state.settings || {}), publisher_enabled: Boolean(result.publisher_enabled) };
      state.publisherStopNote = result.stop?.stopped ? "发布器已停止。" : "";
      input.checked = Boolean(result.publisher_enabled);
      if (!result.publisher_enabled) {
        state.publisherInfo = null;
        resetPublisherSetupState();
      }
      renderPublisherToggle();
      if (state.setup) renderSetup();
      try { renderRelease(); } catch (_) { /* 发布页刷新失败不影响装配状态 */ }
      if (status) {
        status.textContent = (result.publisher_enabled
          ? "已装配发布工作台（仅控制侧）；点击“一键启动缺失环境”或“检查作者端环境”后才会检查/启动发布器。"
          : "已关闭发布工作台；一键启动只处理写作环境。") + (state.publisherStopNote || "");
        status.className = "form-status" + (result.publisher_enabled ? " ok" : "");
      }
    } catch (error) {
      input.checked = !desired;
      if (status) {
        status.textContent = desired ? `保存失败：${error.message}` : `关闭失败：${error.message}`;
        status.className = "form-status error";
      }
      if (!desired) {
        void showAppDialog(`发布工作台未能关闭：${error.message}\n\n如果发布器有进行中的平台任务，请先等待或处理完任务后再关闭。`, "关闭发布工作台失败");
      }
      if (state.setup) renderSetup();
      try { renderRelease(); } catch (_) { /* 发布页刷新失败不影响错误提示 */ }
    } finally {
      state.settingsBusy = false;
      input.disabled = false;
    }
  }

  async function checkAuthorEnv(button) {
    const status = $("#setup-refresh-status");
    try {
      const report = await api("/setup/readiness");
      state.setup = report;
      if (typeof report.publisher_enabled === "boolean") {
        state.settings = { ...(state.settings || {}), publisher_enabled: report.publisher_enabled };
      }
      renderSetup();
      if (!publisherEnabled()) {
        status.textContent = "未装配发布工作台：请先打开“装配发布工作台”，再启动发布器与专用 Chrome，然后检查作者端环境。";
        return;
      }
      const components = Array.isArray(report.components) ? report.components : [];
      const service = components.find((component) => component.id === "publisher_service");
      const browser = components.find((component) => component.id === "browser");
      if (!service || !service.ready) {
        status.textContent = "发布器服务尚未就绪：请先启动发布器（需在书桌选择当前书），再检查作者端环境。";
        return;
      }
      if (!browser || !browser.ready) {
        status.textContent = "专用 Chrome 尚未连接：请先启动专用 Chrome，再检查作者端环境。";
        return;
      }
      status.textContent = "正在检查作者端登录状态…";
      const finished = await runSetupActionAndWait("check_login", {});
      if (finished && finished.state === "succeeded") {
        status.textContent = `作者端环境检查完成：${finished.message || "登录有效"}`;
      } else {
        status.textContent = `作者端环境检查未通过：${finished?.message || "请查看环境任务"}`;
      }
    } catch (error) {
      status.textContent = setupActionError(error);
    }
  }

  function renderSetupColumns() {
    const info = state.setup;
    if (!info) return;
    const enabled = publisherEnabled();
    const components = (info.components || []).filter((component) => component.group === "core" || enabled);
    const done = components.filter((component) => component.ready);
    const pending = components.filter((component) => !component.ready);
    const doneList = $("#setup-done-list");
    const pendingList = $("#setup-pending-list");
    const doneToggle = $("#setup-done-toggle");
    const doneCount = $("#setup-done-count");
    const pendingCount = $("#setup-pending-count");
    const pendingEmpty = $("#setup-pending-empty");
    if (!doneList || !pendingList) return;
    doneList.replaceChildren();
    pendingList.replaceChildren();
    const collapsible = done.length > 2;
    const expanded = collapsible && state.setupDoneExpanded;
    const visibleDone = collapsible && !expanded ? done.slice(0, 2) : done;
    visibleDone.forEach((component) => doneList.append(renderSetupCard(component, info, { showActions: false })));
    pending.forEach((component) => pendingList.append(renderSetupCard(component, info)));
    if (doneCount) {
      doneCount.textContent = collapsible
        ? `共 ${done.length} 项 · ${expanded ? "已展开全部" : "默认显示 2 项"}`
        : `共 ${done.length} 项`;
    }
    if (doneToggle) {
      doneToggle.hidden = !collapsible;
      doneToggle.textContent = expanded ? "收起其余项" : `展开其余 ${done.length - 2} 项`;
    }
    if (pendingCount) pendingCount.textContent = `共 ${pending.length} 项`;
    if (pendingEmpty) pendingEmpty.hidden = pending.length > 0;
  }

  function renderSetup() {
    const info = state.setup;
    if (!info) return;
    const enabled = publisherEnabled();
    renderPublisherToggle();
    if (enabled) {
      $("#setup-headline").textContent = info.platform_ready ? "全部环境就绪" : info.core_ready ? "写作环境已就绪，平台发布环境待准备" : "核心写作环境尚未就绪";
      $("#setup-message").textContent = info.message;
    } else {
      $("#setup-headline").textContent = info.core_ready ? "写作环境已就绪" : "核心写作环境尚未就绪";
      $("#setup-message").textContent = info.core_ready
        ? "发布工作台未装配：一键启动只处理写作环境；需要开书/发布时，再打开“装配发布工作台”。"
        : "发布工作台未装配：一键启动只处理写作环境；请先补齐核心写作环境。";
    }
    $("#setup-summary").classList.toggle("ready", enabled ? info.platform_ready : info.core_ready);
    const modules = $("#setup-modules");
    modules.replaceChildren();
    renderSetupColumns();
    (info.modules || []).forEach((module) => {
      const card = node("article", `setup-item ${module.ready ? "ready" : "blocked"}`);
      const head = node("div", "setup-item-head");
      head.append(node("h4", "", module.title), node("span", "setup-badge", module.ready ? "可用" : "未启用"));
      card.append(head, node("p", "setup-detail", module.detail), node("p", "setup-why", module.why || ""));
      modules.append(card);
    });
    const cfg = info.model_config || {};
    if ($("#setup-base-url").value === "" && cfg.base_url) $("#setup-base-url").value = cfg.base_url;
    const modelSelect = $("#setup-model");
    if (cfg.model && ![...modelSelect.options].some((option) => option.value === cfg.model)) {
      const option = node("option", "", cfg.model); option.value = cfg.model; modelSelect.append(option);
    }
    if (modelSelect.value === "" && cfg.model) modelSelect.value = cfg.model;
    if (!state.modelsFetchedOnce && cfg.base_url) {
      state.modelsFetchedOnce = true;
      void fetchModelList();
    }
  }

  async function refreshSetup({ silent = false } = {}) {
    if (state.setupRefreshing) return;
    state.setupRefreshing = true;
    const epoch = state.settingsEpoch;
    const statusEpoch = state.setupStatusEpoch;
    const status = $("#setup-refresh-status");
    if (!silent && !state.setupBusy && statusEpoch === state.setupStatusEpoch) status.textContent = "检查中…";
    try {
      const [setup, settings] = await Promise.all([
        api("/setup/readiness"),
        api("/settings").catch(() => null),
      ]);
      state.setup = setup;
      if (epoch === state.settingsEpoch) {
        if (settings) state.settings = settings;
        else if (typeof setup.publisher_enabled === "boolean") state.settings = { ...(state.settings || {}), publisher_enabled: setup.publisher_enabled };
      }
      renderSetup();
      if (!silent && !state.setupBusy && statusEpoch === state.setupStatusEpoch) status.textContent = `已检查 · ${new Date().toLocaleTimeString()}`;
    } catch (error) {
      if (!silent && !state.setupBusy && statusEpoch === state.setupStatusEpoch) status.textContent = `检查失败：${error.message}`;
      $("#setup-headline").textContent = "无法读取环境状态";
      $("#setup-message").textContent = error.message;
    } finally {
      state.setupRefreshing = false;
    }
  }

  async function saveModelGateway() {
    const status = $("#setup-model-status");
    status.textContent = "正在校验并保存…";
    try {
      const result = await api("/setup/model-config", {
        method: "POST",
        body: {
          base_url: $("#setup-base-url").value.trim(), model: $("#setup-model").value.trim(),
          api_key: $("#setup-api-key").value,
        },
      });
      $("#setup-api-key").value = "";
      status.textContent = `已保存：${result.model}${result.api_key_updated ? "（密钥已更新）" : ""}`;
      await refreshSetup({ silent: true });
    } catch (error) {
      status.textContent = `保存失败：${error.message}`;
    }
  }

  async function fetchModelList() {
    const status = $("#setup-model-status");
    status.textContent = "正在请求网关 /models…";
    try {
      const result = await api("/setup/models", {
        method: "POST",
        body: { base_url: $("#setup-base-url").value.trim(), api_key: $("#setup-api-key").value },
      });
      const list = $("#setup-model");
      const previous = list.value;
      list.replaceChildren();
      result.models.forEach((name) => { const option = node("option", "", name); option.value = name; list.append(option); });
      list.value = result.models.includes(previous) ? previous : result.models[0];
      status.textContent = `已获取 ${result.count} 个模型；可从下拉列表选择后保存。`;
    } catch (error) {
      status.textContent = `获取模型列表失败：${error.message}`;
    }
  }

  function updateWorkspacePreview() {
    const parent = $("#new-book-parent").value.trim().replace(/[\\/]+$/, "");
    const folder = $("#new-book-folder").value.trim();
    $("#new-book-path-preview").textContent = parent && folder
      ? `完整工作目录：${parent}\\${folder}（提交时才创建；已存在且非空的目录会被拒绝）`
      : "完整工作目录：请填写父目录和新书文件夹名";
  }

  async function chooseBookParent() {
    const button = $("#choose-book-parent");
    const original = button.textContent;
    button.disabled = true;
    button.textContent = "请在弹出的窗口选择…";
    try {
      const picked = await api("/workspaces/pick-directory", {
        method: "POST", body: { initial_directory: $("#new-book-parent").value.trim() },
      });
      if (!picked.cancelled && picked.directory) {
        $("#new-book-parent").value = picked.directory;
        updateWorkspacePreview();
      }
    } catch (error) {
      setStatus($("#new-book-status"), error.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = original;
    }
  }

  async function load() {
    try {
      const bootstrap = await api("/bootstrap");
      state.session = bootstrap.session;
      const [health, overview, capabilities, catalog] = await Promise.all([api("/health"), api("/overview"), api("/capabilities"), api("/error-catalog")]);
      state.health = health;
      state.overview = overview;
      state.capabilities = capabilities;
      state.errorCatalog = catalog.entries || [];
      try {
        state.settings = await api("/settings");
      } catch (_) {
        state.settings = null;
      }
      if (capabilities.role === "guest") {
        document.body.classList.add("remote-mode");
        $$(".nav-item").forEach((button) => {
          if (["setup", "release"].includes(button.dataset.view)) button.hidden = true;
        });
        $("#choose-book-parent").hidden = true;
        $("#new-book-parent").placeholder = `远程根内的路径，例如 ${capabilities.remote_root}`;
        showView("desk");
      }
    } catch (_) {
      state.health = null;
      state.session = "";
    }
    renderHealth();
    renderOverview();
    renderPhases();
    renderPublisherToggle();
  }

  $$(".nav-item").forEach((button) => button.addEventListener("click", () => {
    const name = button.dataset.view;
    if (name === "review") { state.reviewRunId = ""; state.reviewBundle = null; state.reviewShowAll = false; }
    showView(name);
  }));
  $("#new-book-form").addEventListener("submit", (event) => {
    event.preventDefault();
    runExclusive($("#new-book-form button[type=submit]"), () => createBook(event));
  });
  $("#new-book-parent").addEventListener("input", updateWorkspacePreview);
  $("#choose-book-parent").addEventListener("click", (event) => runExclusive(event.currentTarget, chooseBookParent));
  $("#new-book-folder").addEventListener("input", updateWorkspacePreview);
  $("#refresh-setup").addEventListener("click", refreshSetup);
  $("#start-all-setup").addEventListener("click", (event) => runExclusive(event.currentTarget, () => startAllSetup(event.currentTarget)));
  $("#save-model-config").addEventListener("click", (event) => runExclusive(event.currentTarget, saveModelGateway));
  $("#fetch-model-list").addEventListener("click", (event) => runExclusive(event.currentTarget, fetchModelList));
  $("#refresh-metrics").addEventListener("click", loadMetrics);
  $("#documents-refresh").addEventListener("click", (event) => runExclusive(event.currentTarget, refreshDocuments));
  $("#doc-save").addEventListener("click", (event) => runExclusive(event.currentTarget, saveDocument));
  $("#doc-cancel").addEventListener("click", cancelDocumentEdit);
  $("#doc-impact-preview").addEventListener("click", (event) => runExclusive(event.currentTarget, previewDocumentImpact));
  $("#doc-content").addEventListener("input", updateDocDirtyBadge);
  $("#review-revision-open").addEventListener("click", () => {
    $("#review-revision-form").hidden = false;
    $("#review-revision-input").focus();
  });
  $("#review-revision-cancel").addEventListener("click", () => {
    $("#review-revision-form").hidden = true;
    $("#review-revision-status").textContent = "";
  });
  $("#review-revision-submit").addEventListener("click", (event) => runExclusive(event.currentTarget, async () => {
    const status = $("#review-revision-status");
    try {
      const id = state.reviewRunId;
      if (!id) throw new Error("请先从运行历史打开一份已通过的正文批次");
      const instructions = $("#review-revision-input").value.trim();
      if (!instructions) throw new Error("请填写返修要求");
      const run = await api(`/writing-runs/${id}/revise`, { method: "POST", body: { instructions } });
      setStatus(status, `返修任务 ${run.id} 已排队（${run.status}）`, "ok");
      $("#review-revision-input").value = "";
      $("#review-revision-form").hidden = true;
      await refreshDetail();
      showView("writing");
      await executeAndWait(run.id);
    } catch (error) {
      setStatus(status, `返修未成功：${error.message}`, "error");
    }
  }));
  $("#global-review-start").addEventListener("click", (event) => runExclusive(event.currentTarget, async () => {
    try { await startGlobalReview(); } catch (error) { setGlobalReviewMessage(`发起全局审稿失败：${error.message}`, "error"); }
  }));
  $("#supervisor-start").addEventListener("click", (event) => runExclusive(event.currentTarget, async () => {
    try { await startSupervisor(); } catch (error) { setSupervisorMessage(`启动监督失败：${error.message}`, "error"); }
  }));
  $("#log-refresh").addEventListener("click", loadLogs);
  $("#log-level").addEventListener("change", loadLogs);
  $("#log-event").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); loadLogs(); }
  });
  $("#market-kind").addEventListener("change", (event) => setMarketKind(event.currentTarget.value));
  $("#market-generate-market").addEventListener("click", () => { void generateMarketJob(); });
  $("#market-generate-platform").addEventListener("click", () => { void generateMarketJob(); });
  $("#market-workers").addEventListener("change", onMarketResourceChange);
  $("#market-collector-mode").addEventListener("change", onMarketResourceChange);
  $("#publisher-toggle").addEventListener("change", (event) => { void onPublisherToggle(event); });
  $("#setup-done-toggle").addEventListener("click", () => {
    state.setupDoneExpanded = !state.setupDoneExpanded;
    renderSetupColumns();
  });
  $("#check-author-env").addEventListener("click", (event) => runExclusive(event.currentTarget, () => checkAuthorEnv(event.currentTarget)));
  $("#publisher-disabled-go-setup").addEventListener("click", () => showView("setup"));
  $("#back-to-desk").addEventListener("click", () => runExclusive($("#back-to-desk"), async () => {
    if (document.querySelector(".view.active")?.dataset.panel === "review") {
      state.reviewRunId = ""; state.reviewBundle = null; state.reviewShowAll = false; renderReview();
      if (!$("#back-to-desk").hidden) { history.pushState(null, "", routeForView("review")); }
      return;
    }
    await backToDesk();
  }));
  $("#task-console-toggle").addEventListener("click", () => {
    const panel = $("#task-console");
    panel.classList.toggle("collapsed");
    $("#task-console-toggle").textContent = panel.classList.contains("collapsed") ? "展开" : "收起";
  });
  $("#task-console-close").addEventListener("click", () => {
    consoleState.seq += 1;
    clearTimeout(consoleState.timer);
    $("#task-console").hidden = true;
  });
  $("#task-console-output").addEventListener("scroll", (event) => {
    const el = event.currentTarget;
    consolePinned = el.scrollHeight - el.scrollTop - el.clientHeight < 24;
  });
  $("#task-console-stop").addEventListener("click", () => {
    if (consoleState.kind !== "writing" || !consoleState.id) return;
    const button = $("#task-console-stop");
    if (button.disabled) return;
    const runId = consoleState.id;
    showDecisionDialog("终止任务会结束整棵进程树，并把本次运行标记为已取消；已生成的内容不会自动回滚。", {
      title: "确认终止任务",
      primaryLabel: "确认终止",
      secondaryLabel: "继续等待",
      onPrimary: async () => {
        if (consoleState.kind !== "writing" || consoleState.id !== runId) return;
        button.disabled = true;
        try {
          await api(`/writing-runs/${runId}/cancel`, { method: "POST", body: {} });
          setConsoleStatus("正在终止任务并清理子进程…");
        } catch (error) { showWritingError(error.message); button.disabled = false; }
      },
    });
  });
  $("#app-dialog-ok").addEventListener("click", () => {
    const handler = dialogPrimaryHandler; closeAppDialog(); if (handler) handler();
  });
  $("#app-dialog-secondary").addEventListener("click", () => {
    const handler = dialogSecondaryHandler; closeAppDialog(); if (handler) handler();
  });
  $("#generate-proposal").addEventListener("click", generateProposal);
  $("#save-release-draft").addEventListener("click", (event) => runExclusive(event.currentTarget, saveRelease));
  $("#confirm-release").addEventListener("click", (event) => runExclusive(event.currentTarget, confirmRelease));
  $("#review-approve").addEventListener("click", (event) => runExclusive(event.currentTarget, async () => {
    try {
      const id = state.reviewRunId; if (!id) throw new Error("请先从运行历史打开一份待审规划");
      const bundle = state.reviewBundle;
      if (bundle.run.mode === "planning") {
        await api(`/writing-runs/${id}/review`, { method: "POST", body: { decision: "approved", authority: "manual", reason: "作者在审稿模块确认规划，授权首批正文" } });
        const child = await api(`/writing-runs/${id}/start-drafting`, { method: "POST", body: { target_chapters: [1, 2, 3] } });
        await refreshDetail(); state.reviewRunId = ""; showView("writing"); await executeAndWait(child.id);
      } else {
        const last = Math.max(...bundle.run.target_chapters);
        const limit = 1000;
        const next = []; for (let n = last + 1; n <= Math.min(limit, last + 3); n += 1) next.push(n);
        let authorizationId = bundle.run.authorization_id || null;
        if (next.length && !authorizationId) {
          const auth = await api(`/books/${bundle.book.id}/continue-authorizations`, { method: "POST", body: { max_total_chapters: limit, max_batch_chapters: 3 } });
          authorizationId = auth.id;
        }
        const reviewed = await api(`/writing-runs/${id}/review`, { method: "POST", body: { decision: "approved", authority: "manual", authorization_id: authorizationId, next_chapters: next, reason: "作者在审稿模块确认本批正文" } });
        await refreshDetail(); state.reviewRunId = ""; showView("writing");
        if (reviewed.next_run_id) await executeAndWait(reviewed.next_run_id); else renderWriting();
      }
    } catch (error) { $("#review-error").textContent = `操作失败：${error.message}`; }
  }));
  $("#review-revise").addEventListener("click", (event) => runExclusive(event.currentTarget, async () => {
    try {
      const id = state.reviewRunId; if (!id) throw new Error("请先从运行历史打开一份待审规划");
      const reason = composeReviewReason(); if (!reason.trim()) throw new Error("请先填写具体修改意见，或选中正文加入引用");
      await api(`/writing-runs/${id}/review`, { method: "POST", body: { decision: "changes_requested", authority: "manual", reason } });
      const child = await api(`/writing-runs/${id}/followup`, { method: "POST", body: { reply: `按作者审阅意见修改：${reason}` } });
      await refreshDetail(); $("#review-note").innerHTML = ""; reviewUndoStack = []; reviewRedoStack = [];
      state.reviewRunId = ""; showView("writing"); await executeAndWait(child.id);
    } catch (error) { $("#review-error").textContent = `操作失败：${error.message}`; }
  }));
  $("#review-show-all").addEventListener("change", (event) => {
    state.reviewShowAll = event.currentTarget.checked;
    if (state.reviewRunId) openReviewRun(state.reviewRunId);
  });
  $("#review-note").addEventListener("beforeinput", pushReviewUndo);
  $("#review-note").addEventListener("input", autoGrowReviewNote);
  document.addEventListener("keydown", (event) => {
    if (!document.querySelector('[data-panel="review"].active')) return;
    if (!event.ctrlKey || event.altKey) return;
    const key = event.key.toLowerCase();
    if (key === "z") { event.preventDefault(); if (event.shiftKey) redoReviewDraft(); else undoReviewDraft(); }
    else if (key === "y") { event.preventDefault(); redoReviewDraft(); }
  });
  document.addEventListener("mouseup", (event) => {
    if (event.target.closest?.("#quote-text-button")) return;
    if (!event.target.closest("#review-artifacts") || state.reviewBundle?.run.readonly) { $("#quote-text-button").hidden = true; pendingQuote = null; return; }
    setTimeout(() => {
      const selection = window.getSelection();
      if (!selection || !selection.rangeCount || selection.isCollapsed) return;
      const node = selection.anchorNode; const element = node?.nodeType === 1 ? node : node?.parentElement;
      const block = element?.closest("[data-review-path]"); const text = selection.toString().trim();
      if (!block || !text) return;
      const raw = state.reviewBundle.files.find((file) => file.path === block.dataset.reviewPath);
      const start = raw ? raw.content.indexOf(text) : -1;
      pendingQuote = { text, path: block.dataset.reviewPath || "正文", start };
      const rects = selection.getRangeAt(0).getClientRects(); const rect = rects.length ? rects[rects.length - 1] : selection.getRangeAt(0).getBoundingClientRect();
      const button = $("#quote-text-button");
      button.style.left = `${Math.max(8, Math.min(window.innerWidth - 100, rect.right + 8))}px`;
      button.style.top = `${Math.max(8, Math.min(window.innerHeight - 46, rect.top - 4))}px`; button.hidden = false;
    }, 0);
  });
  $("#quote-text-button").addEventListener("mousedown", (event) => event.preventDefault());
  $("#quote-text-button").addEventListener("click", () => {
    if (!pendingQuote) return;
    const clean = pendingQuote.text.split(/\r?\n/).map((line) => line.trimEnd()).filter((line) => line.trim()).join("\n");
    insertInlineQuote({ path: pendingQuote.path, start: pendingQuote.start, text: clean });
    const note = $("#review-note"); note.scrollTop = note.scrollHeight;
    note.closest(".panel")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    $("#quote-text-button").hidden = true; window.getSelection()?.removeAllRanges(); pendingQuote = null;
  });
  $("#review-note").addEventListener("dblclick", (event) => {
    const token = event.target.closest?.(".inline-quote"); if (token) openQuoteEditor(token);
  });
  $("#quote-edit-save").addEventListener("click", () => {
    const text = $("#quote-edit-text").value.trim(); if (!editingQuoteToken || !text) return;
    pushReviewUndo(); editingQuoteToken.dataset.text = text; editingQuoteToken.dataset.start = "-1";
    editingQuoteToken.textContent = inlineQuotePreview(text); autoGrowReviewNote(); closeQuoteEditor();
  });
  $("#quote-edit-cancel").addEventListener("click", closeQuoteEditor);
  $("#ai-final-close").addEventListener("click", closeAiFinalDialog);
  $("#ai-final-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeAiFinalDialog();
  });
  $("#book-rename-cancel").addEventListener("click", closeBookRenameDialog);
  $("#book-rename-save").addEventListener("click", saveBookRename);
  $("#book-rename-dialog").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeBookRenameDialog();
  });
  ["#book-rename-title-input", "#book-rename-folder-input"].forEach((selector) => {
    $(selector).addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        saveBookRename();
      }
    });
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("#ai-final-dialog").hidden) {
      event.preventDefault();
      closeAiFinalDialog();
    } else if (!$("#book-rename-dialog").hidden) {
      event.preventDefault();
      closeBookRenameDialog();
    }
  });
  document.addEventListener("selectionchange", () => {
    const note = $("#review-note"); if (!note || document.activeElement !== note) return;
    const selection = window.getSelection(); if (selection && selection.rangeCount && note.contains(selection.anchorNode)) reviewCaretRange = selection.getRangeAt(0).cloneRange();
  });
  document.addEventListener("selectionchange", () => {
    const selection = window.getSelection(); if (!selection || !selection.rangeCount || selection.isCollapsed) return;
    const nodeAt = (value) => (value?.nodeType === 1 ? value : value?.parentElement)?.closest?.("td[class*='diff-side-']");
    const start = nodeAt(selection.anchorNode), end = nodeAt(selection.focusNode);
    if (start && end && start !== end && !start.classList.contains(end.classList.contains("diff-side-old") ? "diff-side-old" : "diff-side-new")) selection.removeAllRanges();
  });
  window.addEventListener("scroll", () => { $("#quote-text-button").hidden = true; }, true);
  $("#top-book-picker").addEventListener("change", (event) => {
    const id = event.currentTarget.value;
    const view = document.querySelector(".view.active")?.dataset.panel || "proposal";
    if (id) openBook(id, BOOK_VIEWS.includes(view) ? view : "proposal");
  });
  window.addEventListener("popstate", () => {
    if (state.health) applyRouteFromHash();
  });
  async function applyRouteFromHash() {
    applyingRoute = true;
    try {
      const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);
      if (parts[0] === "books" && parts[1] && BOOK_VIEWS.includes(parts[2])) {
        state.reviewRunId = ""; await openBook(parts[1], parts[2]);
      } else if (titles[parts[0]]) {
        showView(parts[0], { pushHistory: false });
      } else if (!location.hash) {
        showView("setup", { pushHistory: false });
      }
    } finally { applyingRoute = false; }
  }
  load().then(() => { if (state.health) applyRouteFromHash(); });
  refreshSetup({ silent: true });
  restoreLastSetupJobs();
  updateNavActivity();
  setInterval(updateNavActivity, 1500);
})();
