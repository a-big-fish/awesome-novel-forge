(() => {
  "use strict";
  const state = { health: null, overview: null, capabilities: null, session: "", activeBookId: "", bookDetail: null, publisherInfo: null, setup: null, busy: false, marketInfo: undefined, marketReports: null, marketReportId: "", marketGenerating: false, errorCatalog: [], modelsFetchedOnce: false, reviewRunId: "", reviewBundle: null, reviewShowAll: false };
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const titles = { setup: "启动准备", desk: "书桌", proposal: "开书建议", market: "市场风向", writing: "创作", review: "审稿", release: "发布资料", system: "系统诊断" };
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
    const controls = $$("main button");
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

  const BOOK_VIEWS = ["proposal", "writing", "review", "release"];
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
    if (name === "setup") refreshSetup();
    if (name === "writing") renderWriting();
    if (name === "release") { renderRelease(); refreshPublisherOverview(); }
    if (name === "system") loadMetrics();
    if (name === "review") renderReview();
    if (name === "market") loadMarketReports();
    renderBookPicker();
    if (state.activeBookId) $("#back-to-desk").textContent = name === "review" ? "← 返回审稿列表" : "← 返回书桌";
    if (pushHistory && !applyingRoute && location.hash !== routeForView(name)) history.pushState(null, "", routeForView(name));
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
      panel.append(node("p", "hint", data.first_output_latency.note));
    } catch (error) {
      panel.textContent = `指标读取失败：${error.message}`;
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
      const card = node("button", `book-card${book.id === state.activeBookId ? " selected" : ""}`);
      card.type = "button";
      card.append(node("p", "eyebrow", book.platform_target === "fanqie-long" ? "番茄长篇 · 完本模式" : book.platform_target));
      card.append(node("h4", "", book.title));
      card.append(node("p", "", book.directory));
      const footer = node("footer");
      const delivery = book.status === "directory_missing" ? "目录已删除" : book.platform_book_id ? "平台作品已建" : book.publish_enabled ? "可进入发布" : "仅写作 · 不发布";
      footer.append(node("span", "", `${delivery} · ${book.status}`), node("span", "", "打开开书建议 →"));
      card.append(footer);
      card.addEventListener("click", () => openBook(book.id));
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

  async function openBook(bookId, targetView = "proposal") {
    showProposalError("");
    try {
      const detail = await api(`/books/${bookId}`);
      if (detail.integrity?.status === "missing") {
        handleWorkspaceIntegrity(detail);
        return;
      }
      state.bookDetail = detail;
      state.activeBookId = bookId;
      state.publisherInfo = null;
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

  function renderConfirmedNext(proposal) {
    const box = node("section", "draft-section next-step-panel");
    box.append(node("h4", "", "下一步：进入创作"));
    box.append(node("p", "hint", "开书简报已确认。可以直接启动开书规划（真实 Codex，只生成设定/大纲/前 10 章细纲，不写正文），也可以先进入创作页查看当前状态。"));
    const actions = node("div", "action-row");
    addAction(actions, "进入创作并启动开书规划", "primary-button", async () => {
      const run = await api(`/books/${state.activeBookId}/writing-runs`, {
        method: "POST", body: { proposal_id: proposal.id, mode: "planning", target_chapters: [] },
      });
      await refreshDetail();
      showView("writing");
      await executeAndWait(run.id);
    });
    addAction(actions, "先进入创作页", "secondary-button", async () => { showView("writing"); });
    box.append(actions);
    return box;
  }

  async function loadMarketReference() {
    try {
      state.marketInfo = await api("/market/reference");
    } catch (error) {
      state.marketInfo = { available: false, error: error.message };
    }
    renderMarketReference();
  }

  async function loadMarketReports() {
    const list = $("#market-report-list");
    if (!list) return;
    try {
      if (!state.marketReports) state.marketReports = (await api("/market/reports")).reports || [];
      if (!state.marketReportId && state.marketReports.length) state.marketReportId = state.marketReports[0].id;
      list.replaceChildren();
      if (!state.marketReports.length) list.append(node("p", "hint", "暂无已落盘的市场报告。"));
      state.marketReports.forEach((report) => {
        const button = node("button", `market-report-item ${report.id === state.marketReportId ? "on" : ""}`,
          `${report.kind} · ${report.period || "报告期未知"} · ${report.title}`);
        button.type = "button";
        button.addEventListener("click", () => { state.marketReportId = report.id; loadMarketReports(); });
        list.append(button);
      });
      const report = state.marketReports.find((item) => item.id === state.marketReportId);
      const body = $("#market-report-body");
      body.replaceChildren();
      if (!report) body.append(node("p", "hint", "请选择一份报告。"));
      else {
        body.append(node("h3", "", report.title));
        body.append(node("p", "muted", `${report.kind} · ${report.period || "报告期未知"} · ${Math.round(report.size / 1024)} KB · SHA-256 ${report.sha256.slice(0, 16)}…`));
        const markdown = node("div", "md-view market-report-content"); markdown.innerHTML = markdownToHtml(report.content); body.append(markdown);
      }
    } catch (error) { list.textContent = `市场报告读取失败：${error.message}`; }
  }

  async function generateMarketReport() {
    if (state.marketGenerating) return;
    const button = $("#market-generate"), status = $("#market-job-status");
    state.marketGenerating = true; button.disabled = true;
    try {
      const result = await api("/market/generate", { method: "POST", body: {} });
      const jobId = result.job_id;
      status.textContent = `旧市场任务 #${jobId} 已开始…`;
      for (let i = 0; i < 900; i += 1) {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        const stateData = await api("/market/legacy-state");
        const job = (stateData.jobs || []).find((item) => String(item.id) === String(jobId));
        if (job) status.textContent = `旧市场任务 #${jobId} · ${job.phase || job.status}${job.activity ? " · " + job.activity : ""}`;
        if (job && ["done", "failed", "cancelled"].includes(job.status)) {
          if (job.status !== "done") throw new Error(job.error || `旧市场任务${job.status}`);
          state.marketReports = null; await loadMarketReports(); status.textContent = "旧市场报告已更新"; return;
        }
      }
      throw new Error("市场任务轮询超时；请回到旧市场工作台查看");
    } catch (error) {
      status.textContent = `生成失败：${error.message}`;
    } finally { state.marketGenerating = false; button.disabled = false; }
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
      return;
    }
    empty.hidden = true;
    workbench.hidden = false;
    $("#proposal-book-title").textContent = detail.book.title;
    $("#proposal-book-label").textContent = `${detail.book.platform_target === "fanqie-long" ? "番茄长篇" : detail.book.platform_target} · 完本模式 · ${detail.book.directory}`;
    const proposal = detail.latest_proposal;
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
    if (!idea) {
      setStatus(status, "请先写下一两句话的想法", "error");
      return;
    }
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
    }
    state.reviewRunId = runId;
    state.reviewBundle = null;
    showView("review");
    try {
      state.reviewBundle = await api(`/writing-runs/${runId}/review-bundle${state.reviewShowAll ? "?all=1" : ""}`);
      renderReview();
    } catch (error) { showWritingError(error.message); }
  }

  function renderReview() {
    const empty = $("#review-empty"), workbench = $("#review-workbench");
    if (!state.reviewRunId) {
      empty.hidden = false; workbench.hidden = true;
      const list = $("#review-list"); list.replaceChildren();
      const runs = (state.bookDetail?.writing_runs || []).filter((run) => run.status === "awaiting_review" ||
        (run.status === "approved" && ["planning", "drafting"].includes(run.mode)));
      if (!state.bookDetail) list.append(node("p", "hint", "请用右上角书籍下拉选择一本书，再挑选审稿批次。"));
      else if (!runs.length) list.append(node("p", "hint", "当前书还没有待审或已通过的批次。"));
      runs.forEach((run) => {
        const label = run.mode === "planning" ? "开书规划" : `正文第 ${run.target_chapters.join("、")} 章`;
        const button = node("button", "review-list-item", `${label} · ${runLabel(run)} · ${run.id}`); button.type = "button";
        button.addEventListener("click", () => openReviewRun(run.id)); list.append(button);
      });
      return;
    }
    empty.hidden = true; workbench.hidden = false;
    const bundle = state.reviewBundle;
    const files = $("#review-artifacts");
    if (!bundle) { $("#review-heading").textContent = "正在读取规划审阅内容…"; files.replaceChildren(); return; }
    const planning = bundle.run.mode === "planning";
    const readonly = Boolean(bundle.run.readonly);
    $("#review-heading").textContent = `${bundle.book.title} · ${planning ? "开书规划审阅" : `正文第 ${bundle.run.target_chapters.join("、")} 章审阅`}`;
    $("#review-meta").textContent = `任务 ${bundle.run.id} · ${bundle.files.length} 个${planning ? "设定/大纲" : "正文"}文件 · ${bundle.show_all ? "全部" : planning ? "全部设定/大纲" : `仅第 ${bundle.run.target_chapters.join("、")} 章`}${readonly ? " · 已通过（仅供二次查看；返修功能暂未开放）" : ""}`;
    $("#review-show-all-wrap").hidden = planning;
    $("#review-show-all").checked = Boolean(bundle.show_all);
    $("#review-note").contentEditable = readonly ? "false" : "true";
    $("#review-note").hidden = readonly;
    $("#review-approve").hidden = readonly; $("#review-revise").hidden = readonly;
    if (!planning) {
      const last = Math.max(...bundle.run.target_chapters);
      const next = []; for (let n = last + 1; n <= Math.min(10, last + 3); n += 1) next.push(n);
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
    if (!bundle.files.length) files.append(node("p", "hint", "书目录里还没有可显示的大纲/设定文件。"));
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

  function renderWriting() {
    const detail = state.bookDetail;
    const empty = $("#writing-empty");
    const workbench = $("#writing-workbench");
    if (!detail) {
      empty.hidden = false;
      workbench.hidden = true;
      return;
    }
    empty.hidden = true;
    workbench.hidden = false;
    $("#writing-book-title").textContent = detail.book.title;
    $("#writing-book-label").textContent = `${detail.book.platform_target === "fanqie-long" ? "番茄长篇" : detail.book.platform_target} · 完本模式 · ${detail.book.directory}`;
    const runs = detail.writing_runs || [];
    const latest = runs[0] || null;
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
      const title = latest.mode === "planning" ? "开书规划" : `正文第 ${latest.target_chapters.join("、")} 章`;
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
        const chapterLimit = detail.book.publish_enabled ? 10 : 1000;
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
        if (!detail.book.publish_enabled) {
          const last = Math.max(...latest.target_chapters);
          const next = [last + 1, last + 2, last + 3];
          addAction(actions, `继续生成第 ${next.join("、")} 章（仅写作书，不设十章上限）`, "primary-button", async () => {
            const child = await api(`/writing-runs/${latest.id}/continue-next`, { method: "POST", body: {} });
            await executeAndWait(child.id);
          });
        } else {
          actions.append(node("span", "hint", "本批已通过。启用发布的书请在前10章完成发布资料；继续下一批由受控授权创建后继运行。"));
        }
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
        const titleText = `${run.mode === "planning" ? "开书规划" : `正文第 ${run.target_chapters.join("、")} 章`} · ${runLabel(run)}`;
        head.append(node("strong", "", titleText));
        if (run.status === "awaiting_review") {
          const statusButton = node("button", "ghost-button review-jump", "待审稿");
          statusButton.type = "button";
          statusButton.addEventListener("click", () => openReviewRun(run.id));
          head.append(statusButton);
        } else {
          if (run.status === "approved" && run.mode === "drafting") {
            const second = node("button", "ghost-button review-jump", "二次修改");
            second.type = "button"; second.title = "当前仅开放查看已通过批次；返修功能后置";
            second.addEventListener("click", () => openReviewRun(run.id));
            head.append(second);
          }
        }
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
      return;
    }
    $("#release-empty").hidden = true;
    $("#release-workbench").hidden = false;
    $("#release-book-label").textContent = `${detail.book.title} · ${detail.book.platform_target === "fanqie-long" ? "番茄长篇" : detail.book.platform_target} · 完本模式`;
    renderPublisherBridge();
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
      ? `已在 ${profile.confirmed_at} 确认落档；封面策略：平台模板自动封面。平台开书与发布使用本机发布器工作台，本页不提交平台动作。`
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
    if (!state.activeBookId) { state.publisherInfo = null; renderPublisherBridge(); return; }
    try {
      state.publisherInfo = await api(`/books/${state.activeBookId}/publisher`);
    } catch (error) {
      state.publisherInfo = { error: error.message };
    }
    renderPublisherBridge();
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
    if (!detail || !detail.book.publish_enabled) { panel.hidden = true; return; }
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
      container.append(node("p", "", `已关联平台作品《${platform.title || detail.book.title}》 · 作品 ID ${platform.id} · ${platform.mode || "模式未知"}。平台写动作和作者端核验仍由原发布器工作台处理。`));
    } else {
      container.append(node("p", "muted", "尚未创建平台作品。确认发布资料后，可在这个新工作台发起“准备开书表单”，它不会创建作品。"));
    }
    const link = node("a", "secondary-button", "打开发布器原生工作台（过渡）");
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

  function renderSetupJob(job) {
    const panel = $("#setup-job");
    state.setupJobId = job.id;
    panel.hidden = false;
    $("#setup-job-label").textContent = job.label || "环境任务";
    const names = { queued: "排队中", running: "执行中", succeeded: "已完成", failed: "失败", cancelled: "已终止" };
    $("#setup-job-state").textContent = names[job.state] || job.state;
    $("#setup-progress").value = job.progress || 0;
    $("#setup-job-percent").textContent = `${job.progress || 0}%`;
    $("#setup-job-message").textContent = job.message || "";
    panel.classList.toggle("failed", job.state === "failed");
    panel.classList.toggle("done", job.state === "succeeded");
    $("#setup-job-cancel").hidden = !["queued", "running"].includes(job.state);
  }

  async function pollSetupJob(jobId) {
    for (let i = 0; i < 1200; i += 1) {
      const job = await api(`/setup/jobs/${encodeURIComponent(jobId)}`);
      renderSetupJob(job);
      if (!["queued", "running"].includes(job.state)) { await refreshSetup(); return job; }
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
    throw new Error("环境任务仍在执行，请稍后重新检查，不要重复点击");
  }

  async function startSetupAction(action, button) {
    $("#setup-refresh-status").textContent = "";
    button.disabled = true;
    try {
      const job = await api("/setup/actions", { method: "POST", body: { action } });
      localStorage.setItem("penzhen.lastSetupJob", job.id);
      renderSetupJob(job);
      await pollSetupJob(job.id);
    } catch (error) {
      $("#setup-refresh-status").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  async function startAllSetup(button) {
    const status = $("#setup-refresh-status");
    button.disabled = true;
    try {
      const steps = [["node", "install_node"], ["codex", "install_codex"],
        ["publisher_env", "install_publisher_env"], ["publisher_service", "start_publisher_service"],
        ["browser", "start_browser"]];
      const started = [];
      for (const [component, action] of steps) {
        const report = await api("/setup/readiness");
        const state = (report.components || []).find((item) => item.id === component);
        if (!state || state.ready) continue;
        status.textContent = `正在按顺序处理：${state.title || component}…`;
        const job = await api("/setup/actions", { method: "POST", body: { action } });
        localStorage.setItem("penzhen.lastSetupJob", job.id);
        renderSetupJob(job); started.push(job.id);
        const done = await pollSetupJob(job.id);
        if (done.state !== "succeeded") { status.textContent = `在“${job.label}”停止：${done.message}`; return; }
        if (action === "install_node") {
          status.textContent = "Node 已安装，需要重启笔阵服务后继续检查其余环境";
          return;
        }
        if (action === "install_publisher_env") {
          status.textContent = "发布器环境已准备；下一项启动发布器时自动继续";
        }
      }
      if (!started.length) {
        const report = await api("/setup/readiness");
        status.textContent = report.core_ready ? "核心环境已就绪，无需重复安装" : "当前没有可自动执行的缺失项；请按页面说明手动处理";
      } else {
        status.textContent = "已按依赖顺序处理完毕；请重新检查环境";
      }
      await refreshSetup();
    } catch (error) {
      status.textContent = `一键启动失败：${error.message}`;
    } finally { button.disabled = false; }
  }

  async function restoreLastSetupJob() {
    const jobId = localStorage.getItem("penzhen.lastSetupJob");
    if (!jobId) return;
    try {
      const job = await api(`/setup/jobs/${encodeURIComponent(jobId)}`);
      renderSetupJob(job);
      if (["queued", "running"].includes(job.state)) await pollSetupJob(job.id);
    } catch (_) { localStorage.removeItem("penzhen.lastSetupJob"); }
  }

  function renderSetupCard(component, info) {
    const card = node("article", `setup-item ${component.ready ? "ready" : "blocked"}`);
    const head = node("div", "setup-item-head");
    head.append(node("h4", "", component.title), node("span", "setup-badge", component.ready ? "就绪" : "未就绪"));
    card.append(head, node("p", "setup-detail", component.detail), node("p", "setup-why", component.why || ""));
    if (component.action) {
      const button = node("button", "primary-button", info.actions[component.action] || component.action);
      button.type = "button";
      button.addEventListener("click", () => runExclusive(button, () => startSetupAction(component.action, button)));
      card.append(button);
    }
    return card;
  }

  function renderSetup() {
    const info = state.setup;
    if (!info) return;
    $("#setup-headline").textContent = info.platform_ready ? "全部环境就绪" : info.core_ready ? "写作环境已就绪，平台发布环境待准备" : "核心写作环境尚未就绪";
    $("#setup-message").textContent = info.message;
    $("#setup-summary").classList.toggle("ready", info.platform_ready);
    const core = $("#setup-core");
    const platform = $("#setup-platform");
    const modules = $("#setup-modules");
    core.replaceChildren();
    platform.replaceChildren();
    modules.replaceChildren();
    info.components.filter((c) => c.group === "core").forEach((c) => core.append(renderSetupCard(c, info)));
    info.components.filter((c) => c.group !== "core").forEach((c) => platform.append(renderSetupCard(c, info)));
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

  async function refreshSetup() {
    if (state.setupRefreshing) return;
    state.setupRefreshing = true;
    const status = $("#setup-refresh-status");
    status.textContent = "检查中…";
    try {
      state.setup = await api("/setup/readiness");
      renderSetup();
      status.textContent = `已检查 · ${new Date().toLocaleTimeString()}`;
    } catch (error) {
      status.textContent = `检查失败：${error.message}`;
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
      await refreshSetup();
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
  $("#setup-job-cancel").addEventListener("click", async () => {
    if (!state.setupJobId) return;
    try {
      renderSetupJob(await api(`/setup/jobs/${state.setupJobId}/cancel`, { method: "POST", body: {} }));
    } catch (error) { $("#setup-refresh-status").textContent = `终止失败：${error.message}`; }
  });
  $("#start-all-setup").addEventListener("click", (event) => runExclusive(event.currentTarget, () => startAllSetup(event.currentTarget)));
  $("#save-model-config").addEventListener("click", (event) => runExclusive(event.currentTarget, saveModelGateway));
  $("#fetch-model-list").addEventListener("click", (event) => runExclusive(event.currentTarget, fetchModelList));
  $("#refresh-metrics").addEventListener("click", loadMetrics);
  $("#market-generate").addEventListener("click", generateMarketReport);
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
  $("#task-console-stop").addEventListener("click", async () => {
    if (consoleState.kind !== "writing" || !consoleState.id) return;
    const button = $("#task-console-stop"); button.disabled = true;
    try {
      await api(`/writing-runs/${consoleState.id}/cancel`, { method: "POST", body: {} });
      setConsoleStatus("正在终止任务并清理子进程…");
    } catch (error) { showWritingError(error.message); button.disabled = false; }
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
        const limit = bundle.book.publish_enabled ? 10 : 1000;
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
  refreshSetup();
  restoreLastSetupJob();
})();
