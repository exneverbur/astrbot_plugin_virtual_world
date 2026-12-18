/* ================================================================== */
/* Agent 页（B0/WP8c 的观测段搬到这里，只读）                            */
/* ================================================================== */
/* WP8C-AGENT-BEGIN */
/* 后端这一轮在 /state 快照里新加了 `agent` 段（core/engine.py 的 agent_section()）。
 * 这一段是**只读观测**：老实例、或者回调抛异常时后端只留默认骨架，整段可能缺席、
 * 也可能少几个键，所以下面一律按缺省处理，绝不让这一页因为读不到字段而崩掉。
 * 这一页只陈列事实：没有开关、没有说明、没有跳转（开关都在全局设置里）。
 */

/** 「插件草稿」那块面板本身（装完/删完原地重读用）。 */
let agentDraftsPane = null;
/** provider.source 的机器名 → 人话（她说的话由哪个模型生成）。 */
const AGENT_SOURCE_LABELS = {
  agent: "已配置",
  llm: "跟插件模型",
  session: "跟会话模型",
  none: "没配",
};

/** 名单类字段：最多列 10 条，多的写成"还有 N 条"（跟状态页人多时的处理一致）。 */
function agentListText(value) {
  const list = (Array.isArray(value) ? value : [])
    .map((item) => String(item == null ? "" : item).trim())
    .filter(Boolean);
  if (!list.length) return "";
  const shown = list.slice(0, 10).join("、");
  return list.length > 10 ? `${shown}…（还有 ${list.length - 10} 条）` : shown;
}

/** 状态条上的第一格：开没开 + **能不能真办事**（缺几项前提）。 */
function agentStatusText(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  if (info.enabled !== true) return "Agent 功能：未开启";
  const ready = info.ready && typeof info.ready === "object" ? info.ready : null;
  if (!ready) return "Agent 功能：已开启";
  const blockers = Array.isArray(ready.blockers) ? ready.blockers.length : 0;
  return blockers ? `Agent 功能：已开启（还差 ${blockers} 项）` : "Agent 功能：已开启 · 就绪";
}

/** 「开工条件」卡：一条前提一行，缺的那条直接把"怎么改"写在后面。 */
function agentReadyRows(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const ready = info.ready && typeof info.ready === "object" ? info.ready : null;
  const checks = ready && Array.isArray(ready.checks) ? ready.checks : [];
  return checks
    .map((item) => {
      const row = item && typeof item === "object" ? item : {};
      const code = String(row.code || "").trim();
      const title = String(row.title || code || "").trim();
      if (!title || code === "tools" || title === "放行的工具宿主里有") return null;
      const detail = String(row.detail || "").trim();
      const fix = String(row.fix || "").trim();
      return {
        title,
        ok: row.ok === true,
        detail: row.ok === true ? (detail || "已满足") : (detail || "尚未满足"),
        fix: row.ok === true ? "" : fix,
      };
    })
    .filter(Boolean);
}

/** 状态条上的第二格：她这一轮说话实际用的是哪个模型。 */
function agentModelText(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const provider = info.provider && typeof info.provider === "object" ? info.provider : {};
  const source = String(provider.source || "none");
  const name = String(provider.resolved || provider.configured || "").trim();
  const label = AGENT_SOURCE_LABELS[source] || source;
  const head = name ? `${label} · ${name}` : label;
  // P0-4：配置里写什么是一回事，"最近一次真的用了哪个"是另一回事——有就补在后面。
  // 回退也要明说：不能让用户以为"选了 Agent 模型"就一定生效了。
  const used = provider.used && typeof provider.used === "object" ? provider.used : null;
  const bits = [head];
  if (used && (used.provider || used.model)) {
    const actual = String(used.model || used.provider || "").trim();
    const how = String(used.source || "") === "agent" ? "配的" : "跟主模型";
    bits.push(`最近一次实际用：${actual || "不知道"}（${how}）`);
  }
  const reason = String(provider.fallback_reason || "").trim();
  if (reason) bits.push(reason);
  return bits.join(" · ");
}

/** 一张只读卡片：标题 + [标签, 文本] 行；一行都没有就写一句空态。

``detail`` 是"名单类"的次要信息：默认收起在「查看全部」里，展开后限高滚动，
别让四十个工具名或一长串任务把这一页铺成一片。
*/
function agentCard(title, rows, emptyText, detail, note = "") {
  const card = el("div", "card agent-card");
  card.appendChild(el("h2", "", title));
  const body = el("div", "agent-kv");
  if (!rows.length) {
    body.appendChild(el("p", "muted", emptyText || "没有可显示的项"));
  }
  rows.forEach(([label, text]) => {
    body.appendChild(el("span", "agent-kv-key", label));
    body.appendChild(el("span", "agent-kv-val", text));
  });
  card.appendChild(body);
  let lines = [];
  let label = "";
  let inlineNames = false;
  if (Array.isArray(detail)) {
    lines = detail
      .map((item) => String(item == null ? "" : item).trim())
      .filter(Boolean);
    label = `看全部 ${lines.length} 个名字`;
    inlineNames = true;
  } else if (detail && Array.isArray(detail.lines)) {
    lines = detail.lines
      .map((item) => String(item == null ? "" : item).trim())
      .filter(Boolean);
    label = detail.label || `查看全部 ${lines.length} 项`;
  }
  if (lines.length) {
    const more = el("details", "agent-card-more");
    more.appendChild(el("summary", "", label));
    let text = null;
    if (inlineNames) {
      text = el("div", "agent-card-more-text muted", lines.join("、"));
    } else {
      text = el("div", "agent-card-more-text");
      lines.forEach((line) => text.appendChild(el("div", "agent-card-more-line", line)));
    }
    if (note) text.appendChild(el("p", "agent-card-note", note));
    more.appendChild(text);
    card.appendChild(more);
  }
  return card;
}

/** 工具来源：宿主给的是 ``{工具名: 来源}``，这里翻成「来源 数量」几个字。 */
function agentToolSourceText(raw) {
  const map = raw && typeof raw === "object" ? raw : {};
  const counts = {};
  Object.keys(map).forEach((key) => {
    const source = String(map[key] || "").trim() || "未知";
    counts[source] = (counts[source] || 0) + 1;
  });
  const keys = Object.keys(counts).sort();
  return keys.map((key) => `${key} ${counts[key]}`).join(" · ");
}

/** ②③④⑤⑦ 五块只读事实；字段一律按缺省容错。 */
/** 四个子开关全关时的一句话（说明"宿主里有工具、她一个都不能用"的原因）。 */function agentSwitchOffText(switches) {
  const flags = switches && typeof switches === "object" ? switches : {};
  const names = [
    ["agent_history_lookup_enabled", "查聊天历史与经历"],
    ["agent_artifact_generation_enabled", "生成文件"],
    ["agent_file_send_enabled", "发送文件"],
    ["agent_code_execution_enabled", "执行代码"],
  ];
  const off = names.filter(([key]) => flags[key] !== true).map(([, label]) => label);
  if (!off.length) return "";
  return `开关关着：${off.join("、")}（在「全局设置 → Agent」里开）`;
}

/** 工具名 → 中文显示（供调用记录、概览卡片共用）。 */
function agentToolDisplayName(name) {
  const key = String(name || "").trim();
  if (!key) return "（未命名工具）";
  const catalog = (ui.lastAgentInfo && ui.lastAgentInfo.tools && ui.lastAgentInfo.tools.catalog) || [];
  const found = catalog.find((item) => item && item.name === key);
  if (found && found.label && found.label !== key) return found.label;
  const fallback =
    (typeof FALLBACK_SOLIS_TOOL_CATALOG !== "undefined" &&
      FALLBACK_SOLIS_TOOL_CATALOG.find((item) => item.name === key)) ||
    (typeof HOST_TOOL_CLIENT_META !== "undefined" && HOST_TOOL_CLIENT_META[key]);
  if (fallback && fallback.label && fallback.label !== key) return fallback.label;
  return key;
}

/** 安全复制纯文本到剪贴板（兼容内网 HTTP 环境）。 */
async function copyPlainText(text, okMsg = "已复制") {
  const str = String(text || "");
  if (!str) return;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(str);
      toast(okMsg);
      return;
    }
  } catch (error) {
    /* 降级走临时 textarea */
  }
  try {
    const area = document.createElement("textarea");
    area.value = str;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    document.body.removeChild(area);
    toast(okMsg);
  } catch (error) {
    toast("当前浏览器环境不支持自动复制，请手动选中复制");
  }
}

/**
 * 「运行概览」页签：4 张高价值 KPI 卡 + 简洁就绪检查 + 折叠技术参数。
 */
function agentFactCards(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const obj = (value) => (value && typeof value === "object" ? value : {});
  const budgets = obj(info.budgets);
  const tools = obj(info.tools);
  const isolation = obj(info.isolation);
  const index = obj(info.index);
  const ready = obj(info.ready);
  const world = ui.config.world || {};
  const cards = [];

  // 1) 顶部 4 张 KPI 卡片
  const kpiWrap = el("div", "card agent-card agent-card-wide");
  const kpiGrid = el("div", "agent-kpi-grid");

  // KPI 1：运行状态
  const kpiStatus = el("div", "agent-kpi-card");
  const blockers = Array.isArray(ready.blockers) ? ready.blockers : [];
  const dotCls = !info.enabled ? "" : ready.ok === true ? "ok" : "warn";
  const statusLabel = el("div", "agent-kpi-label");
  statusLabel.appendChild(el("span", `agent-dot ${dotCls}`));
  statusLabel.appendChild(el("span", "", "运行状态"));
  kpiStatus.appendChild(statusLabel);
  kpiStatus.appendChild(
    el(
      "div",
      "agent-kpi-value",
      !info.enabled ? "已关闭" : ready.ok === true ? "就绪可用" : `还差 ${blockers.length} 项条件`,
    ),
  );
  kpiStatus.appendChild(
    el(
      "div",
      "agent-kpi-sub",
      !info.enabled
        ? "打开总开关后才会触发后台任务"
        : ready.ok === true
          ? "模型与能力通道已联通"
          : "请查看下方就绪检查提示",
    ),
  );
  kpiGrid.appendChild(kpiStatus);

  // KPI 2：当前模型
  const kpiModel = el("div", "agent-kpi-card");
  const provider = obj(info.provider);
  const modelName = String(provider.resolved || provider.configured || "").trim() || "未配置";
  const sourceLabel = AGENT_SOURCE_LABELS[String(provider.source || "none")] || String(provider.source || "");
  kpiModel.appendChild(el("div", "agent-kpi-label", "当前模型"));
  const modelVal = el("div", "agent-kpi-value", modelName);
  modelVal.title = modelName;
  kpiModel.appendChild(modelVal);
  kpiModel.appendChild(
    el(
      "div",
      "agent-kpi-sub",
      provider.fallback_reason ? `${sourceLabel}（${provider.fallback_reason}）` : `来源：${sourceLabel}`,
    ),
  );
  kpiGrid.appendChild(kpiModel);

  // KPI 3：已放行工具（点击跳「基础工具」）
  const kpiTools = el("div", "agent-kpi-card is-link");
  const summary = agentEnabledSummary(world, info);
  const solisTotal = agentEffectiveCatalog(info).filter((item) => item.group === "solis").length;
  kpiTools.appendChild(el("div", "agent-kpi-label", "SOLIS 工具"));
  kpiTools.appendChild(el("div", "agent-kpi-value", `${summary.solisEnabled} / ${solisTotal} 项`));
  kpiTools.appendChild(el("div", "agent-kpi-sub", "查看与管理内置工具 →"));
  kpiTools.addEventListener("click", () => showAgentPane("tools"));
  kpiGrid.appendChild(kpiTools);

  // KPI 4：最近任务与产物（点击跳「任务与产物」）
  const kpiWork = el("div", "agent-kpi-card is-link");
  const taskItems = Array.isArray(obj(info.tasks).items) ? obj(info.tasks).items : [];
  const artItems = Array.isArray(obj(info.artifacts).items) ? obj(info.artifacts).items : [];
  kpiWork.appendChild(el("div", "agent-kpi-label", "近期任务与产物"));
  kpiWork.appendChild(el("div", "agent-kpi-value", `${taskItems.length} 任务 · ${artItems.length} 产物`));
  kpiWork.appendChild(
    el(
      "div",
      "agent-kpi-sub",
      info.busy === true ? "当前正在执行任务 →" : "点击查看详细执行记录 →",
    ),
  );
  kpiWork.addEventListener("click", () => showAgentPane("work"));
  kpiGrid.appendChild(kpiWork);

  kpiWrap.appendChild(kpiGrid);
  cards.push(kpiWrap);

  // 2) 就绪检查卡（清爽结构化清单，去掉冗余提示语）
  const readyItems = agentReadyRows(info);
  const allReady = readyItems.length ? readyItems.every((r) => r.ok) : ready.ok === true;
  const readyCard = el("div", "card agent-card agent-card-wide agent-ready-card");
  const readyHead = el("div", "agent-card-head-row");
  readyHead.appendChild(el("h2", "", "运行前提检查"));
  readyHead.appendChild(
    el(
      "span",
      `agent-status-pill ${allReady ? "ok" : "warn"}`,
      allReady ? `全部就绪 (${readyItems.length})` : `待处理 ${readyItems.filter((r) => !r.ok).length} 项`,
    ),
  );
  readyCard.appendChild(readyHead);
  if (allReady) {
    const okBox = el("div", "agent-ready-banner is-ok");
    okBox.appendChild(
      el(
        "div",
        "agent-ready-item",
        `所有运行前提均已就绪（共检查 ${readyItems.length || 1} 项，总开关与模型均可用）`,
      ),
    );
    readyCard.appendChild(okBox);
  } else {
    const listBox = el("div", "agent-ready-list");
    if (readyItems.length) {
      readyItems.forEach((item) => {
        const row = el("div", `agent-ready-row ${item.ok ? "is-ok" : "is-warn"}`);
        const left = el("div", "agent-ready-row-main");
        left.appendChild(el("span", `agent-ready-dot ${item.ok ? "ok" : "warn"}`));
        left.appendChild(el("strong", "agent-ready-row-title", item.title));
        const body = el("div", "agent-ready-row-body");
        body.appendChild(el("span", "agent-ready-row-detail", item.detail));
        if (item.fix) body.appendChild(el("span", "agent-ready-row-fix", item.fix));
        const badge = el("span", `agent-status-pill ${item.ok ? "ok" : "warn"}`, item.ok ? "已满足" : "待处理");
        row.append(left, body, badge);
        listBox.appendChild(row);
      });
    } else {
      listBox.appendChild(el("div", "agent-ready-row is-warn", "当前尚未满足运行条件或总开关未开启"));
    }
    readyCard.appendChild(listBox);
  }
  cards.push(readyCard);

  // 3) 折叠技术细节：超时预算、记忆隔离、语义索引与旧名单对账（平时不干扰视线）
  const techWrap = el("details", "agent-tech-details agent-card-wide");
  const techSummary = document.createElement("summary");
  techSummary.textContent = "底层参数与排错诊断（预算 / 语义索引 / 隔离范围）";
  techWrap.appendChild(techSummary);

  const techGrid = el("div", "agent-tech-grid");
  const addTechBlock = (title, kvRows) => {
    const blk = el("div", "agent-tech-block");
    blk.appendChild(el("h4", "", title));
    const kv = el("div", "agent-kv");
    kvRows.forEach(([k, v]) => {
      kv.appendChild(el("span", "agent-kv-key", k));
      kv.appendChild(el("span", "agent-kv-val", String(v)));
    });
    blk.appendChild(kv);
    techGrid.appendChild(blk);
  };

  const budgetBox = el("div", "agent-tech-block agent-budget");
  budgetBox.appendChild(el("h4", "", "执行预算"));
  const addBudget = (key, label, unit, fallback, min, max) => {
    const isIndex = key === "index_batch_seconds";
    const section = isIndex ? world.topics?.retrieval : world.agent;
    const row = el("label", "agent-budget-row");
    const input = document.createElement("input");
    input.type = "number";
    input.inputMode = "numeric";
    input.min = String(min);
    input.max = String(max);
    input.step = "1";
    input.required = true;
    input.setAttribute("aria-label", `${label}（${unit}）`);
    let saved = section?.[key] ?? budgets[key] ?? fallback;
    input.value = String(saved);
    input.addEventListener("change", () => {
      if (!input.validity.valid) {
        input.value = String(saved);
        toast(`${label}应为 ${min}–${max} 的整数，已恢复原值。`);
        return;
      }
      if (input.valueAsNumber === Number(saved)) return;
      const current = ui.config.world;
      const dest = isIndex ? ((current.topics ??= {}).retrieval ??= {}) : (current.agent ??= {});
      dest[key] = saved = input.valueAsNumber;
      markDirty("world", "advanced");
    });
    input.addEventListener("keydown", e => { if (e.key === "Enter") input.blur(); });
    row.append(el("span", "", label), input, el("span", "muted", unit));
    budgetBox.appendChild(row);
  };
  addBudget("query_total_seconds", "单次任务时限", "秒", 1800, 1, 86400);
  addBudget("request_timeout_seconds", "单次工具超时", "秒", 120, 5, 86400);
  addBudget("max_parallel_tasks", "最大并行任务数", "项", 3, 1, 8);
  addBudget("max_steps", "单次任务步数上限", "步", info.max_steps ?? 64, 1, 1000);
  budgetBox.appendChild(el("p", "muted", "每个会话组共用并行额度，超出后自动排队。任务时限包含模型等待。工具超时和步数仅适用于官方 Agent，Codex 和 DSH 单次最长运行 1 小时。"));
  addBudget("index_batch_seconds", "谈资索引每批时限", "秒", 60, 1, 600);
  budgetBox.appendChild(el("p", "muted", "后台为谈资建立语义索引，每批单独计时，不占用任务时限。"));
  techGrid.appendChild(budgetBox);

  const idxRows = [
    ["向量模型", index.embedding_configured === true ? "已配置" : "未配置"],
    ["已索引 / 待处理", `${num(index.indexed, 0)} / ${num(index.pending, 0)}`],
  ];
  const indexDim = Number(index.dim || 0);
  if (indexDim > 0) idxRows.push(["向量维度", `${indexDim} 维`]);
  if (String(index.space_fingerprint || "").trim()) {
    idxRows.push(["向量空间", String(index.space_fingerprint).trim()]);
  }
  if (String(index.problem || "").trim()) idxRows.push(["未开启原因", String(index.problem).trim()]);
  if (String(index.last_error || "").trim()) idxRows.push(["最近错误", String(index.last_error).trim()]);
  addTechBlock("语义索引", idxRows);

  const isoRows = [
    ["记忆范围模式", String(isolation.memory_scope_mode || "").trim() || "默认"],
    ["空人设范围", String(isolation.empty_persona_scope || "").trim() || "group"],
  ];
  const legacy = obj(tools.legacy);
  if (!legacy.error && num((legacy.counts || {}).total, 0) > 0) {
    const orphans = Array.isArray(legacy.orphans) ? legacy.orphans : [];
    const total = num((legacy.counts || {}).total, 0);
    isoRows.push([
      "旧通用工具对账",
      orphans.length ? `${total} 个（${orphans.length} 个未认领：${orphans.join("、")}）` : `${total} 个均已认领`,
    ]);
  }
  addTechBlock("隔离与兼容诊断", isoRows);

  techWrap.appendChild(techGrid);
  cards.push(techWrap);

  return cards;
}

/** 任务状态 → 中文标签与语义色调。 */
function agentTaskStatusBadge(task) {
  const raw = String((task && (task.status_label || task.status)) || "未知").trim();
  const code = String((task && task.status) || "").toLowerCase();
  if (code === "done" || code === "completed" || code === "succeeded" || raw.includes("完成")) {
    return [raw || "已完成", "ok"];
  }
  if (code === "running" || code === "pending" || raw.includes("执行") || raw.includes("进行")) {
    return [raw || "执行中", "run"];
  }
  if (code === "failed" || code === "error" || raw.includes("失败") || raw.includes("出错")) {
    return [raw || "失败", "bad"];
  }
  if (raw.includes("等") || raw.includes("审批") || code.includes("wait")) {
    return [raw, "warn"];
  }
  return [raw || "未记录", "muted"];
}

/**
 * 「任务与产物」页签：结构化任务行 + 文件产物卡 + 顶部轻量刷新。
 */
function renderAgentWork(agent) {
  const work = $("agent-work");
  if (!work) return;
  const session = $("status-session")?.value || "";
  if (work.dataset.agentSession !== session) {
    work.replaceChildren();
    work.dataset.agentSession = session;
  }
  if (agentTraceRoute && agentTraceRoute.scope !== session) closeAgentTrace(false);
  agentWorkCards(agent).forEach((card, index) => {
    let current = work.children[index];
    if (!current) {
      current = card.cloneNode(false);
      work.appendChild(current);
    }
    syncAgentWorkChildren(current, card, (child) => child.className);
  });
}

// Keep mounted nodes for unchanged data: replacing them restarts CSS animations,
// and discards browser state (selection, keyboard focus and open details).
const agentWorkMarkup = new WeakMap();
function syncAgentWorkChildren(current, next, keyFor) {
  const previous = new Map(Array.from(current.children, (child) => [keyFor(child), child]));
  let cursor = current.firstElementChild;
  for (const fresh of Array.from(next.children)) {
    const key = keyFor(fresh);
    const old = previous.get(key);
    previous.delete(key);
    const markup = fresh.outerHTML;
    let node = fresh;
    if (old && fresh.classList.contains("agent-item-list")) {
      syncAgentWorkChildren(old, fresh, (row) => row.dataset.agentWorkId);
      node = old;
    } else if (old && (agentWorkMarkup.get(old) === markup || old.isEqualNode(fresh))) {
      node = old;
    }
    agentWorkMarkup.set(node, markup);
    if (node !== cursor) current.insertBefore(node, cursor);
    cursor = node.nextElementSibling;
    if (old && old !== node) {
      if (cursor === old) cursor = old.nextElementSibling;
      old.remove();
    }
  }
  previous.forEach((child) => child.remove());
}

let agentWorkRefreshTimer;
let agentWorkRefreshGeneration = 0;
function scheduleAgentWorkRefresh() {
  clearTimeout(agentWorkRefreshTimer);
  const generation = ++agentWorkRefreshGeneration;
  const sessionId = $("status-session")?.value;
  const isCurrent = () => generation === agentWorkRefreshGeneration
    && ui.agent.pane === "work"
    && $("tab-agent")?.classList.contains("active")
    && $("status-session")?.value === sessionId;
  if (!sessionId || !isCurrent()) return;
  agentWorkRefreshTimer = setTimeout(async () => {
    if (!isCurrent()) return;
    try {
      const data = await apiGet("state", { session: sessionId });
      if (isCurrent()) {
        ui.status = data;
        renderAgentWork(data.agent);
      }
    } catch (error) {
      // 概览读取失败时保留原卡片，仍独立刷新当前对话的进度。
    } finally {
      if (isCurrent()) {
        scheduleAgentWorkRefresh();
        const trace = typeof agentTraceRoute !== "undefined" && agentTraceRoute;
        if (trace?.live && trace.scope === sessionId && !trace.loading) trace.refresh(true);
      }
    }
  }, 4000);
}

function agentQueueDetail(item) {
  const plan = item.plan;
  const parts = [];
  if (plan?.id) {
    parts.push(`第 ${plan.index + 1}/${plan.count} 项`);
    if (plan.predecessors?.length) parts.push(`承接第 ${plan.predecessors.map(n => n + 1).join("、")} 项`);
    if (plan.intermediate) parts.push("仅供后续步骤使用");
  }
  if (item.status === "queued") {
    if (item.not_before * 1000 > Date.now()) parts.push(`${new Date(item.not_before * 1000).toLocaleString()} 后执行`);
    if (item.priority) parts.push("优先");
  }
  return parts.join(" · ");
}

function agentWorkSections(tasks) {
  const sections = [[], [], []];
  // Rows arrive newest first. Reverse before the stable priority sort for FIFO ties.
  for (const task of tasks) {
    const reviewing = ["reviewing", "pending_delivery", "retrying"].includes(task.report?.report_status);
    const lane = task.status === "running" || reviewing ? 0 : task.done ? 2 : 1;
    sections[lane].push(task);
  }
  const finished = new Set(tasks.filter(t => t.status === "succeeded" && t.report?.review_status === "reviewed").map(t => t.chain_root));
  const rank = t => t.status !== "queued" ? 2 : (t.not_before * 1000 > Date.now() || t.plan?.after?.some(id => !finished.has(id))) ? 1 : 0;
  sections[1].reverse().sort((a,b) => rank(a)-rank(b) || (b.priority||0)-(a.priority||0) || a.started_at-b.started_at);
  let position = 0;
  return sections.flatMap((items, lane) => {
    const groups = new Map();
    for (const item of items) {
      const key = item.plan?.id || item.id;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push({item, position:lane === 1 && !rank(item) ? ++position : 0});
    }
    return [...groups.values()].flatMap((group, n) => group.map((entry, i) => ({...entry, lane,
      heading: !n && !i ? `${["进行中", "等待执行", "已完成"][lane]} · ${items.length}` : "",
      planTitle: !i && entry.item.plan?.title,
    })));
  });
}

function agentWorkCards(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const obj = (value) => (value && typeof value === "object" ? value : {});
  const cards = [];

  // 卡片 1：后台任务
  const taskSec = obj(info.tasks);
  const taskRows = Array.isArray(taskSec.items) ? taskSec.items : [];
  const taskItems = typeof agentThreads === "function" ? agentThreads(taskRows) : taskRows;
  const taskCard = el("div", "card agent-card agent-card-wide");
  const taskHead = el("div", "agent-card-head-row");
  taskHead.appendChild(el("h2", "", `后台任务（${taskItems.length}）`));
  const taskActions = el("div", "agent-card-actions");
  const refreshBtn = el("button", "ghost small", "刷新");
  refreshBtn.type = "button";
  refreshBtn.addEventListener("click", () => loadAgentPage());
  taskActions.appendChild(refreshBtn);
  taskHead.appendChild(taskActions);
  taskCard.appendChild(taskHead);
  const limit = info.budgets?.max_parallel_tasks ?? 3;
  const running = taskItems.filter(t => t.status === "running").length;
  const queued = taskItems.filter(t => t.status === "queued").length;
  taskCard.appendChild(el("p", "ui-tool-section-sub", `执行中 ${running} · 排队 ${queued} · 每个会话组最多并行 ${limit} 项`));

  const taskNote = String(taskSec.note || "").trim();
  if (!taskSec || taskSec.supported !== true) {
    taskCard.appendChild(el("div", "ui-empty-note", taskNote || "任务账本未开启"));
  } else if (taskNote) {
    taskCard.appendChild(el("div", "ui-empty-note", `读取失败：${taskNote}`));
  } else if (!taskItems.length) {
    taskCard.appendChild(el("div", "ui-empty-note", "还没有执行过后台任务。"));
  } else {
    const list = el("div", "agent-item-list");
    list.classList.add("agent-work-queue");
    agentWorkSections(taskItems).forEach(({item, lane, heading, planTitle, position}, index) => {
      if (heading) {
        const section = el("h3", `agent-work-section lane-${lane}`, heading);
        section.dataset.agentWorkId = `lane:${lane}`;
        list.appendChild(section);
      }
      if (planTitle) {
        const title = el("div", "agent-work-plan", planTitle);
        title.dataset.agentWorkId = `plan:${lane}:${item.plan.id}`;
        list.appendChild(title);
      }
      const row = el("div", "agent-item-row");
      row.dataset.agentWorkId = item.id ? `task:${item.id}` : `index:${index}`;
      const main = el("div", "agent-item-main");
      const titleRow = el("div", "agent-item-title-row");
      const active = ["queued", "running"].includes(item.status);
      const stopping = active && item.id && item.id === info.active_task_id
        && obj(info.control).cancel === true;
      const [badgeText, badgeTone] = stopping ? ["正在终止", "warn"] : agentTaskStatusBadge(item);
      titleRow.appendChild(el("span", `agent-status-pill ${badgeTone}`, badgeText));
      titleRow.appendChild(
        el("span", "agent-item-title", String(item.goal || "").trim() || String(item.id || "未命名任务")),
      );
      if (item.plan?.id) row.classList.add("agent-plan-child");
      if (position) titleRow.prepend(el("span", "agent-queue-number", `#${position}`));
      main.appendChild(titleRow);
      const detail = agentQueueDetail(item);
      if (detail) main.appendChild(el("div", "agent-item-sub agent-plan-detail", detail));
      const errText = String(item.note || item.error || "").trim();
      if (errText) main.appendChild(el("div", "agent-item-sub", errText));
      if (item.id) {
        const executor = Array.isArray(taskSec.executors) && taskSec.executors.find(entry => entry.id === item.executor_id);
        const unavailable = !item.done && !active && (!executor || !executor.available);
        const suffix = unavailable ? '（当前不可用）' : '';
        main.appendChild(el("div", "agent-item-sub", ` ${agentExecutorNames[item.executor_id] || item.executor_id} · ${item.initiator || (item.autonomous ? "自主发起" : "来源未记录")} · ${agentTraceTime(item.started_at)} · ${item.round || 1} 轮${suffix}`));
      }
      const report = obj(item.report);
      const needsCheck = item.id && !active && !report.silent && !report.manual_result && !report.retry_at && report.updated_at
        && ["unknown", "partial", "failed", "blocked"].includes(report.report_status);
      if (report.report_status) {
        const labels = {
          grouped: "随任务组汇报", reviewing: "验收中", delegated: "已追派", pending_delivery: "等待投递", fallback_pending: "等待发送状态通知",
          accepted: "发送接口已接受", partial: "部分投出", unknown: "投递结果未知", blocked: "已拦截",
          retrying: "正在补发", failed: report.retry_at ? "未投出，等待补发" : "未投出",
        };
        const parts = [report.fallback ? "状态通知" : "文字汇报", labels[report.report_status] || report.report_status];
        const review = { notice: "状态通知，未进入验收", invalid: "成品检查未通过", reviewed: "验收通过", delegated: "已要求返工", reject: "未通过验收", clarify: "等待补充信息", unconfirmed: "验收未确认" };
        const attachment = { withheld: "按要求不发送附件", not_sent: "附件未发送", accepted: "附件已受理", partial: "附件部分已受理", unconfirmed: "附件投递未确认" };
        if (review[report.review_status]) parts.push(review[report.review_status]);
        if (attachment[report.attachment_status]) parts.push(attachment[report.attachment_status]);
        if (report.retries) parts.push(`已补发 ${report.retries} 次`);
        if (report.retry_at) parts.push(`下次尝试：${new Date(report.retry_at * 1000).toLocaleString()}`);
        if (report.reason) parts.push(report.reason);
        if (report.manual_result) {
          parts.push(report.manual_result === "confirmed" ? "人工确认已收到" : "已另行处理");
          if (report.checked_at) parts.push(new Date(report.checked_at * 1000).toLocaleString());
        } else if (needsCheck) parts.push("待人工核查");
        main.appendChild(el("div", "agent-item-sub agent-report-status", parts.join(" · ")));
      }
      row.appendChild(main);
      const meta = el("div", "agent-item-meta");
      const steps = Number(item.steps || 0);
      if (steps > 0) meta.appendChild(el("span", "", `${Number(item.ok_steps || 0)}/${steps} 步`));
      const ms = Number(item.duration_ms || 0);
      if (ms > 0) meta.appendChild(el("span", "", agentDurationText(ms)));
      if (item.id && item.session) {
        const trace = el("button", "agent-trace-link", "查看对话 →");
        trace.type = "button";
        trace.addEventListener("click", () => openAgentTrace(item, trace));
        meta.appendChild(trace);
      }
      if (needsCheck) {
        const controls = el("div", "agent-item-meta");
        for (const [result, label] of [["confirmed", "确认已收到"], ["handled", "已另行处理"]]) {
          const button = el("button", "ghost small", label);
          button.type = "button";
          button.addEventListener("click", async () => {
            if (!await confirmDialog({ title: "记录人工核查结果", confirmText: label, danger: false,
              message: `任务 ${item.id}：${label}？仅记录核查结论，不更改原回执、不补发文字或附件。` })) return;
            const buttons = controls.querySelectorAll("button");
            buttons.forEach(b => { b.disabled = true; });
            try {
              const reply = await apiPost("agent/reports/check", { task_id: item.id, result,
                report_status: report.report_status, updated_at: report.updated_at });
              if (!reply || !reply.ok) throw new Error(reply?.reason || "核查记录保存失败");
              controls.textContent = label;
              const line = main.querySelector(".agent-report-status");
              if (line) line.textContent = line.textContent.replace(/待人工核查$/, label);
            } catch (error) {
              buttons.forEach(b => { b.disabled = false; });
              main.appendChild(el("div", "agent-item-sub", String(error.message || error)));
            }
          });
          controls.appendChild(button);
        }
        meta.appendChild(controls);
      }
      if (item.id && active && item.can_cancel !== false) {
        const stop = el("button", "ghost small", stopping ? "正在终止" : item.status === "queued" ? "取消排队" : "停止");
        stop.type = "button";
        stop.disabled = stopping;
        stop.addEventListener("click", async () => {
          stop.disabled = true;
          try {
            const result = await apiPost("agent/tasks/stop", { task_id: item.id, session: item.session, scope: $("status-session")?.value || "" });
            if (result && result.ok === false) throw new Error(result.reason || "停止请求失败");
            stop.textContent = result?.status === "cancel" ? "已取消" : "已请求停止";
          } catch (error) {
            stop.disabled = false;
            stop.textContent = "重试停止";
            main.appendChild(el("div", "agent-item-sub", String(error.message || error)));
          }
        });
        meta.appendChild(stop);
      }
      row.appendChild(meta);
      list.appendChild(row);
    });
    taskCard.appendChild(list);
  }
  cards.push(taskCard);

  // 卡片 2：产物文件
  const artSec = obj(info.artifacts);
  const artItems = Array.isArray(artSec.items) ? artSec.items : [];
  const artCard = el("div", "card agent-card agent-card-wide");
  const artHead = el("div", "agent-card-head-row");
  artHead.appendChild(el("h2", "", `任务产物（${artItems.length}）`));
  artCard.appendChild(artHead);
  artCard.appendChild(el("p", "ui-tool-section-sub", "已登记到产物台账的报告、文档或文件。"));

  const artNote = String(artSec.note || "").trim();
  if (!artSec || artSec.supported !== true) {
    artCard.appendChild(el("div", "ui-empty-note", artNote || "产物台账未开启"));
  } else if (artNote) {
    artCard.appendChild(el("div", "ui-empty-note", `读取失败：${artNote}`));
  } else if (!artItems.length) {
    artCard.appendChild(el("div", "ui-empty-note", "暂无已登记的任务产物。"));
  } else {
    const list = el("div", "agent-item-list");
    artItems.forEach((raw, index) => {
      const item = obj(raw);
      const row = el("div", "agent-item-row");
      row.dataset.agentWorkId = item.id ? `artifact:${item.id}` : `index:${index}`;
      const main = el("div", "agent-item-main");
      const titleRow = el("div", "agent-item-title-row");
      titleRow.appendChild(uiToolSvgIcon("file_text"));
      titleRow.appendChild(el("span", "agent-item-title", String(item.name || item.id || "未命名文件")));
      main.appendChild(titleRow);

      const subParts = [];
      if (String(item.mime || "").trim()) subParts.push(String(item.mime).trim());
      if (Number(item.size_bytes || 0) > 0) subParts.push(formatBytes(Number(item.size_bytes)));
      if (subParts.length) main.appendChild(el("div", "agent-item-sub", subParts.join(" · ")));
      const path = String(item.path || "").trim();
      main.appendChild(el("div", "agent-item-sub", path ? `文件路径：${path}` : "未记录文件路径"));
      row.appendChild(main);

      const sent = item.sent === true;
      row.appendChild(el("span", `agent-status-pill ${sent ? "ok" : "muted"}`, sent ? "已发出" : "未发出"));
      list.appendChild(row);
    });
    artCard.appendChild(list);
  }
  cards.push(artCard);

  return cards;
}

/**
 * 「学习」页签上半区：紧凑统计条 + 经验卡片。
 */
function agentLearningPanel(learning) {
  const data = learning && typeof learning === "object" ? learning : {};
  const counts = data.counts && typeof data.counts === "object" ? data.counts : {};
  const skills = data.skill_counts && typeof data.skill_counts === "object" ? data.skill_counts : {};
  const tidy = data.last_tidy && typeof data.last_tidy === "object" ? data.last_tidy : {};

  const card = el("div", "card agent-card agent-card-wide");
  const head = el("div", "agent-card-head-row");
  head.appendChild(el("h2", "", "实践与复盘"));
  const tidyBtn = el("button", "ghost small", "立即整理");
  tidyBtn.type = "button";
  tidyBtn.title = "清点候选并核对依赖，不会调用模型、批准方法或发布技能";
  tidyBtn.addEventListener("click", () => tidyKnowledgeNow(tidyBtn));
  head.appendChild(tidyBtn);
  card.appendChild(head);

  const strip = el("div", "agent-stat-strip");
  [
    ["可用经验", `${counts.active || 0} 条`],
    ["候选中", `${counts.candidate || 0} 条`],
    ["过时 / 撤销", `${num(counts.deprecated, 0) + num(counts.revoked, 0)} 条`],
    ["可用技能流程", `${skills.active || 0} 条`],
  ].forEach(([label, val]) => {
    const cell = el("div", "agent-stat-cell");
    cell.appendChild(el("span", "", label));
    cell.appendChild(el("strong", "", val));
    strip.appendChild(cell);
  });
  card.appendChild(strip);

  const metaLine = tidy.at ? `上次整理 ${formatStamp(tidy.at)}` : "";
  if (data.last_analysis?.at) {
    const { trigger, executor, at } = data.last_analysis;
    card.appendChild(el("p", "ui-tool-section-sub", `上次归纳派单 · ${trigger === "sleep" ? "睡眠整理" : "发呆回顾"} · ${executor} · ${formatStamp(at)}`));
  }
  const reflection = data.last_reflection ? `上次能力自省 ${formatStamp(data.last_reflection)}` : "";
  const extraNote = [metaLine, reflection, String(data.note || "").trim()].filter(Boolean).join(" · ");
  if (extraNote) card.appendChild(el("p", "ui-tool-section-sub", extraNote));

  const recent = Array.isArray(data.recent) ? data.recent : [];
  if (!recent.length) {
    card.appendChild(
      el("div", "ui-empty-note", "没有可展示的经验。没有新发现时，可以什么都不留下。"),
    );
  } else {
    const list = el("div", "agent-item-list");
    recent.forEach((raw) => {
      const item = raw && typeof raw === "object" ? raw : {};
      const row = el("div", "agent-item-row growth-entry");
      const main = el("div", "agent-item-main");
      const titleRow = el("div", "agent-item-title-row");
      titleRow.appendChild(el("span", "agent-item-title", String(item.situation || "（未记录情境）")));
      const statusTxt = String(item.status_label || item.status || "").trim();
      if (statusTxt) titleRow.appendChild(el("span", "agent-status-pill", statusTxt));
      const conf = num(item.confidence, 0);
      if (conf > 0) titleRow.appendChild(el("span", "ui-tool-badge", `把握 ${conf}`));
      const ev = num(item.evidence, 0);
      if (ev > 0) titleRow.appendChild(el("span", "ui-tool-badge", `证据 ${ev}`));
      main.appendChild(titleRow);

      const method = String(item.method || "").trim();
      if (method) main.appendChild(el("div", "growth-method", method));
      if (item.limits) main.appendChild(el("div", "agent-item-sub", item.limits));
      const events = item.history || [];
      const sources = item.sources || [];
      const effect = { recalled: "仅召回", unknown: "采用情况未知", unrelated: "不适用", adopted: "已采用", helpful: "有帮助", counterexample: "反例" };
      const verdict = { accept: "复核通过", rework: "要求返工", clarify: "请补充", reject: "未通过" };
      const detail = el("details", "growth-history");
      detail.appendChild(el("summary", "", `来源与实践 · 第 ${item.revision} 版${events.length ? ` · 最近${effect[events[0].effect] || "待核对"}` : ""}`));
      detail.appendChild(el("p", "agent-item-sub", [item.note, item.dependencies?.length ? `依赖：${item.dependencies.join("、")}` : item.dependent ? "依赖当前工具环境" : "不限定执行器", item.expires_at ? `有效期至 ${formatStamp(item.expires_at)}` : ""].filter(Boolean).join(" · ")));
      const assessment = { confirmed: "委托人已认可", disputed: "委托人有异议", unknown: "未确认评价" };
      for (const origin of sources) {
        detail.appendChild(el("div", "growth-event", `${formatStamp(origin.at)} · ${origin.executor} · ${origin.rounds.map(v => verdict[v] || v).join(" → ")} · ${origin.analyst || "Agent"} 归纳 · ${assessment[origin.user_feedback] || "未确认评价"}`));
      }
      if (sources.length < ev) detail.appendChild(el("p", "agent-item-sub", "部分原始证据已过期或不在当前范围。"));
      for (const event of events) {
        const line = el("div", "growth-event");
        line.appendChild(el("strong", "", effect[event.effect] || "待核对"));
        line.appendChild(el("span", "agent-item-sub", ` · ${event.executor} · ${formatStamp(event.at)} · 第 ${event.revision} 版`));
        if (event.observed) line.appendChild(el("p", "", event.observed));
        detail.appendChild(line);
      }
      const tools = el("div", "agent-card-actions");
      if (item.method) {
        const options = [["forget", "遗忘"]];
        if (item.status !== "revoked") options.unshift(["revoke", "撤销"]);
        if (item.status === "active") options.unshift(["deprecate", "停用"]);
        if (item.can_recheck) options.unshift(["recheck", "重新核验"]);
        for (const [action, label] of options) {
          const button = el("button", "ghost small", label);
          button.type = "button";
          button.onclick = async () => {
            const messages = { forget: "清空这条经验的方法和来源引用，仅保留防重复标识。原任务账本不变。", revoke: "停止使用并保留来源，不能自动恢复。", deprecate: "暂停使用，之后可重新核验。", recheck: "回查证据，符合条件时重新交给她判断，不会直接启用。" };
            if (!await confirmDialog({ title: `${label}这条经验？`, message: messages[action], confirmText: label, danger: ["forget", "revoke"].includes(action) })) return;
            button.disabled = true;
            try {
              const result = await apiPost("learning/change", { session: data.session, experience_id: item.experience_id, revision: item.revision, action });
              toast(result.ok ? "已更新" : result.reason);
              await loadAgentLearning();
            } catch (error) { toast(`未能更新：${error.message}`); } finally { button.disabled = false; }
          };
          tools.appendChild(button);
        }
      }
      detail.appendChild(tools);
      main.appendChild(detail);
      row.appendChild(main);

      const stamp = num(item.updated_at, 0);
      if (stamp > 0) row.appendChild(el("div", "agent-item-meta", formatStamp(stamp)));
      list.appendChild(row);
    });
    card.appendChild(list);
  }
  return card;
}

async function tidyKnowledgeNow(button) {
  if (!button || button.disabled) return;
  button.disabled = true;
  try {
    const result = await apiPost("knowledge/tidy", {});
    const note = result && result.note ? String(result.note) : "整理完了";
    toast(note);
    await loadAgentLearning();
  } catch (error) {
    toast(`整理失败：${error && error.message ? error.message : error}`);
  } finally {
    button.disabled = false;
  }
}

/** 弹窗新增一条流程技能（替换原先会撑开页面的 9 个内联输入框）。 */
function openAddSkillDialog() {
  openFormDialog({
    title: "新增技能流程",
    hint: "手动新增的流程立即生效，并尝试同步到 AstrBot 官方 Skills。请勿写入私人资料。",
    wide: true,
    fields: [
      { key: "title", label: "技能标题", placeholder: "例如：查账单之前先确认时间范围" },
      { key: "triggers", label: "适用触发词（逗号分隔）", placeholder: "例如：查账单, 对不上" },
      { key: "summary", label: "一句话简介（可选）", placeholder: "例如：发送结果前先核对时间与金额" },
      { key: "steps", label: "执行步骤（每行一步）", type: "textarea", rows: 5 },
      { key: "capabilities", label: "需用到的工具（可选，逗号分隔）", placeholder: "例如：deepseek_web_search" },
      { key: "when_not", label: "什么时候别用（可选）", placeholder: "例如：纯闲聊不涉及查数时" },
      { key: "verify", label: "完成验证标准（可选）", placeholder: "例如：确保文件生成并可读" },
    ],
    confirmText: "保存技能",
    onSubmit: async (values) => {
      if (!String(values.title || "").trim() || !String(values.steps || "").trim()) {
        throw new Error("请至少填写「技能标题」和一行「执行步骤」");
      }
      await apiPost("skills/create", values);
      toast("已保存：新技能现在可用");
      await loadAgentLearning();
      return true;
    },
  });
}

/** 「技能库」卡片：来源筛选胶囊 + 2 列卡片网格 + 弹窗查看/新增。 */
function agentSkillsPanel(rows) {
  const list = Array.isArray(rows) ? rows : [];
  const filterKey = ui.agentSkillFilter || "all";

  const card = el("div", "card agent-card agent-card-wide");
  const head = el("div", "agent-card-head-row");
  head.appendChild(el("h2", "", `技能库（${list.length}）`));
  const actions = el("div", "agent-card-actions");

  const folderBtn = el("button", "ghost small", "打开文件夹");
  folderBtn.type = "button";
  folderBtn.addEventListener("click", async () => {
    try {
      const result = await apiPost("skills/folder", {});
      if (result && result.ok) toast(`打开：${result.path || ""}`);
      else toast(`打不开：${(result && result.reason) || "未知原因"}`);
    } catch (error) {
      toast(`打不开：${error && error.message ? error.message : error}`);
    }
  });
  actions.appendChild(folderBtn);

  const addBtn = el("button", "primary small", "+ 新增技能");
  addBtn.type = "button";
  addBtn.addEventListener("click", () => openAddSkillDialog());
  actions.appendChild(addBtn);
  head.appendChild(actions);
  card.appendChild(head);

  card.appendChild(
    el(
      "p",
      "ui-tool-section-sub",
      "内置和手动添加的流程可独立管理。经验演化的流程需要人工确认，只随本组原方法使用，不会同步到官方目录。",
    ),
  );

  // 来源筛选胶囊
  const officialCount = list.filter((s) => String((s && s.source) || "") === "official").length;
  const customCount = list.length - officialCount;
  const pillsWrap = el("div", "ui-filter-pills");
  const gridHost = el("div");

  const renderSkillsGrid = () => {
    const activeFilter = ui.agentSkillFilter || "all";
    Array.from(pillsWrap.querySelectorAll("button")).forEach((b) => {
      b.classList.toggle("on", b.dataset.filter === activeFilter);
    });
    gridHost.innerHTML = "";
    const filtered = list.filter((raw) => {
      const official = String((raw && raw.source) || "") === "official";
      if (activeFilter === "official") return official;
      if (activeFilter === "custom") return !official;
      return true;
    });
    if (!filtered.length) {
      gridHost.appendChild(
        el("div", "ui-empty-note", "暂无符合条件的技能；她完成 Agent 任务积累经验后会自动固化到这里。"),
      );
      return;
    }
    const grid = el("div", "agent-skill-grid");
    filtered.forEach((raw) => {
      const item = raw && typeof raw === "object" ? raw : {};
      const official = String(item.source || "") === "official";
      const missing = Array.isArray(item.missing) ? item.missing.filter(Boolean) : [];
      const steps = Array.isArray(item.steps) ? item.steps.filter(Boolean) : [];
      const triggers = Array.isArray(item.when_to_use)
        ? item.when_to_use.filter(Boolean)
        : Array.isArray(item.triggers)
          ? item.triggers.filter(Boolean)
          : [];
      const caps = Array.isArray(item.capabilities) ? item.capabilities.filter(Boolean) : [];

      const skillCard = el("div", "agent-skill-card");
      const top = el("div");
      const titleRow = el("div", "agent-item-title-row");
      titleRow.appendChild(el("span", "agent-item-title", String(item.title || item.skill_id || "未命名流程")));
      const statusTone =
        item.status === "active" ? "ok" : item.status === "candidate" ? "run" : item.status === "revoked" ? "bad" : "muted";
      titleRow.appendChild(el("span", `agent-status-pill ${statusTone}`, agentSkillStatusText(item.status)));
      titleRow.appendChild(el("span", "ui-tool-badge", official ? "内置" : String(item.source_label || "自建")));
      if (missing.length) {
        titleRow.appendChild(el("span", "agent-status-pill warn", `缺 ${missing.join("、")}`));
      }
      top.appendChild(titleRow);

      const descText =
        String(item.summary || "").trim() ||
        (triggers.length ? `适用：${triggers.join("、")}` : String(item.note || "").trim());
      if (descText) top.appendChild(el("p", "agent-skill-desc", descText));
      const metaParts = [];
      if (!official && Number(item.created_at) > 0) {
        metaParts.push(`创建于 ${formatStamp(item.created_at)}`);
      }
      if (caps.length) {
        metaParts.push(`依赖工具：${caps.join("、")}`);
      }
      if (metaParts.length) {
        top.appendChild(el("div", "agent-item-sub agent-skill-meta", metaParts.join(" · ")));
      }
      skillCard.appendChild(top);

      const foot = el("div", "agent-skill-foot");
      const detailBtn = el("button", "ghost small", steps.length ? `查看步骤 (${steps.length})` : "查看详情");
      detailBtn.type = "button";
      detailBtn.addEventListener("click", () => openSkillDetail(item));
      foot.appendChild(detailBtn);

      if (official && String(item.file || "").trim()) {
        const editBtn = el("button", "ghost small", "编辑 md");
        editBtn.type = "button";
        editBtn.addEventListener("click", () => editSkillFile(String(item.file), editBtn));
        foot.appendChild(editBtn);
      }
      if (!official) {
        if (String(item.status || "") === "candidate") {
          const onBtn = el("button", "small", item.scope?.startsWith("learning:") ? "本组启用" : "发布");
          onBtn.type = "button";
          onBtn.addEventListener("click", () => setSkillStatus(item, "promote", onBtn));
          foot.appendChild(onBtn);
        }
        if (String(item.status || "") !== "revoked") {
          const offBtn = el("button", "ghost small", "撤销");
          offBtn.type = "button";
          offBtn.addEventListener("click", () => setSkillStatus(item, "revoke", offBtn));
          foot.appendChild(offBtn);
        }
        const delBtn = el("button", "danger small", "删除");
        delBtn.type = "button";
        delBtn.addEventListener("click", () => deleteSkill(item, delBtn));
        if (!item.scope?.startsWith("learning:")) foot.appendChild(delBtn);
      }
      skillCard.appendChild(foot);
      grid.appendChild(skillCard);
    });
    gridHost.appendChild(grid);
  };

  [
    ["all", `全部 (${list.length})`],
    ["official", `内置 (${officialCount})`],
    ["custom", `自建与自学 (${customCount})`],
  ].forEach(([key, label]) => {
    const btn = el("button", `ui-filter-pill${filterKey === key ? " on" : ""}`, label);
    btn.type = "button";
    btn.dataset.filter = key;
    btn.addEventListener("click", () => {
      ui.agentSkillFilter = key;
      renderSkillsGrid();
    });
    pillsWrap.appendChild(btn);
  });

  card.appendChild(pillsWrap);
  renderSkillsGrid();
  card.appendChild(gridHost);
  return card;
}

/** 结构化技能详情弹窗。 */
function openSkillDetail(item) {
  const skill = item && typeof item === "object" ? item : {};
  const triggers = Array.isArray(skill.when_to_use)
    ? skill.when_to_use.filter(Boolean)
    : Array.isArray(skill.triggers)
      ? skill.triggers.filter(Boolean)
      : [];
  const steps = Array.isArray(skill.steps) ? skill.steps.filter(Boolean) : [];
  const caps = Array.isArray(skill.capabilities) ? skill.capabilities.filter(Boolean) : [];
  const missing = Array.isArray(skill.missing) ? skill.missing.filter(Boolean) : [];

  openCustomDialog({
    title: String(skill.title || skill.skill_id || "技能详情"),
    hint: String(skill.summary || "").trim(),
    confirmText: "关闭",
    hideCancel: true,
    onSubmit: () => true,
    build: (body) => {
      const wrap = el("div", "agent-detail-modal");
      const addSec = (title, text) => {
        const val = String(text || "").trim();
        if (!val) return;
        const sec = el("div", "agent-detail-sec");
        sec.appendChild(el("h4", "", title));
        sec.appendChild(el("p", "", val));
        wrap.appendChild(sec);
      };
      if (Number(skill.created_at) > 0) addSec("创建时间", formatStamp(skill.created_at));
      if (triggers.length) addSec("适用场景", triggers.join("、"));
      addSec("不要使用", skill.when_not);
      if (steps.length) {
        const sec = el("div", "agent-detail-sec");
        sec.appendChild(el("h4", "", "执行步骤"));
        const ol = document.createElement("ol");
        steps.forEach((step) => {
          const text = String((step && step.text) || step || "").trim();
          const action = String((step && step.action) || "").trim();
          if (text) {
            const li = document.createElement("li");
            li.textContent = `${text}${action ? `（${action}）` : ""}`;
            ol.appendChild(li);
          }
        });
        sec.appendChild(ol);
        wrap.appendChild(sec);
      }
      addSec("完成检查", skill.verify);
      if (caps.length) {
        addSec(
          "依赖工具",
          missing.length ? `${caps.join("、")}（当前缺失：${missing.join("、")}）` : caps.join("、"),
        );
      }
      addSec("备注", skill.note);
      if (!wrap.children.length) {
        wrap.appendChild(el("p", "muted", "暂无更多详情"));
      }
      body.appendChild(wrap);
    },
  });
}

async function editSkillFile(file, button) {
  if (button) button.disabled = true;
  try {
    const data = await apiGet("skills/files", {});
    const found = (Array.isArray(data && data.files) ? data.files : []).find(
      (row) => String(row.file || "") === file
    );
    if (!found) {
      toast("没找到这一份文件，刷新一下再试");
      return;
    }
    openFormDialog({
      title: `改「${found.title || file}」`,
      hint: "改完保存，下一轮就按新的走。「## 步骤」这一节不能删。",
      wide: true,
      fields: [{ key: "text", label: `内容（${file}）`, type: "textarea", rows: 22 }],
      values: { text: String(found.text || "") },
      confirmText: "保存",
      onSubmit: async (values) => {
        const result = await apiPost("skills/files/save", {
          file,
          text: String(values.text || ""),
        });
        if (result && result.ok) {
          toast(`改好了：${result.skill || file}`);
          loadAgentLearning();
          return true;
        }
        toast(`没保存：${(result && result.reason) || "不知道原因"}`);
        return false;
      },
    });
  } catch (error) {
    toast(`读不出来：${error && error.message ? error.message : error}`);
  } finally {
    if (button) button.disabled = false;
  }
}

async function deleteSkill(skill, button) {
  if (!button || button.disabled) return;
  const item = skill && typeof skill === "object" ? skill : {};
  const ok = await confirmDialog({
    title: "删掉这条流程？",
    message: `「${String(item.title || item.skill_id || "")}」删掉之后她就用不上了。`,
    confirmText: "删掉",
    danger: true,
  });
  if (!ok) return;
  button.disabled = true;
  try {
    await apiPost("skills/delete", { skill_id: item.skill_id, session: $("status-session")?.value });
    toast("已删掉");
    await loadAgentLearning();
  } catch (error) {
    toast(`没删成：${error && error.message ? error.message : error}`);
  } finally {
    button.disabled = false;
  }
}

function agentSkillStatusText(status) {
  const key = String(status || "");
  if (key === "active") return "可用";
  if (key === "candidate") return "候选";
  if (key === "revoked") return "已撤销";
  return key || "未记录";
}

async function setSkillStatus(skill, action, button) {
  if (!button || button.disabled) return;
  const item = skill && typeof skill === "object" ? skill : {};
  button.disabled = true;
  try {
    await apiPost("skills/status", { skill_id: item.skill_id, action, session: $("status-session")?.value });
    toast(action === "revoke" ? "已撤销这条流程" : "已发布这条流程");
    await loadAgentLearning();
  } catch (error) {
    toast(`没改成：${error && error.message ? error.message : error}`);
  } finally {
    button.disabled = false;
  }
}

/**
 * 页签里那一块的内容：只有真的切过去（或刷新）才去拉。
 *
 * 首次渲染不该顺手打三个请求——`renderAgentPage` 每刷新一次状态都会跑，
 * 而「看着的页签」永远是其中一页（用户 m45903 要的是翻页/切换，不是三份并发）。
 */
function agentPaneLoader(name) {
  if (name === "learning") return loadAgentLearning();
  if (name === "drafts") {
    const host = $("agent-drafts");
    if (host && !host.children.length) host.appendChild(agentDraftsPanel().card);
    return loadAgentDrafts();
  }
  if (name === "runs") return loadAgentRuns();
  if (name === "executors") return loadAgentExecutors();
  return null;
}

/** 工作中心、执行设置与管理页的导航。 */
function showAgentPane(name, reload = false) {
  const keys = ["tools", "overview", "work", "executors", "learning", "drafts", "runs"];
  const key = keys.includes(name) ? name : "work";
  ui.agent.pane = key;
  if (key !== "work" && agentTraceRoute) closeAgentTrace(false);
  scheduleAgentWorkRefresh();
  const seg = $("agent-seg");
  // 冒烟测试里的 DOM 桩只有最小实现，没有 querySelectorAll；页面本身有，别让少一个节点就崩。
  if (seg && typeof seg.querySelectorAll === "function") {
    Array.from(seg.querySelectorAll("button[data-seg]")).forEach((button) => {
      const advanced = !["executors", "work", "learning"].includes(key);
      $("agent-management")?.classList.toggle("hidden", !advanced);
      button.classList.toggle("on", button.dataset.seg === key ||
        (advanced && button.parentNode === seg && button.dataset.seg === "overview"));
    });
  }
  keys.forEach((item) => {
    const pane = $(`agent-pane-${item}`);
    if (pane) pane.classList.toggle("hidden", item !== key);
  });
  if (reload) {
    const job = agentPaneLoader(key);
    if (job && typeof job.catch === "function") job.catch(() => {});
  }
  return key;
}

let growthRequest = 0;
async function loadAgentLearning() {
  const body = $("agent-learning");
  if (!body) return;
  const generation = ++growthRequest;
  const session = $("status-session")?.value || "";
  const current = () => generation === growthRequest && session === ($("status-session")?.value || "");
  body.replaceChildren(el("p", "muted", "读取中…"));
  try {
    const [data, cards] = await Promise.all([
      apiGet("learning", { session }),
      session ? apiGet("knowledge/cards", { session, limit: 5 }).catch(() => null) : null,
    ]);
    if (!current()) return;
    const bar = el("div", "ui-filter-pills growth-nav");
    const host = el("div", "growth-content");
    const panels = {
      methods: ["经验轨迹", () => agentLearningPanel(data)],
      skills: ["技能库", () => agentSkillsPanel(data.skills)],
      knowledge: ["知识卡", () => {
        const card = el("div", "card agent-card agent-card-wide");
        card.appendChild(el("h2", "", "知识卡"));
        card.appendChild(el("p", "ui-tool-section-sub", "事实与来源单独保存。这里展示当前会话最近五条有效记录，完整列表和管理在记忆页。"));
        if (!cards?.items?.length) card.appendChild(el("div", "ui-empty-note", !session ? "请先选择会话" : cards?.ok ? "暂无有效知识卡" : "暂时无法读取"));
        for (const item of cards?.items || []) {
          const row = el("div", "growth-event");
          row.appendChild(el("strong", "", String(item.subject || "未命名主题")));
          row.appendChild(el("p", "", String(item.summary || "")));
          if (item.created_at) row.appendChild(el("span", "agent-item-sub", formatStamp(item.created_at)));
          card.appendChild(row);
        }
        return card;
      }],
    };
    const select = key => {
      ui.agent.growth = key;
      for (const btn of bar.children) btn.classList.toggle("on", btn.dataset.key === key);
      host.replaceChildren(panels[key][1]());
    };
    for (const [key, [label]] of Object.entries(panels)) {
      const btn = el("button", "ui-filter-pill", label);
      btn.type = "button"; btn.dataset.key = key; btn.onclick = () => select(key); bar.appendChild(btn);
    }
    body.replaceChildren(bar, host);
    select(ui.agent.growth in panels ? ui.agent.growth : "methods");
  } catch (error) {
    if (current()) body.replaceChildren(el("p", "muted", `读不到成长记录：${error.message}`));
  }
}

/**
 * 构建单个工具分组的 2 列卡片网格（供「基础工具」与「外部工具 / MCP」共用）。
 */
function buildAgentToolGrid(agent, items, opts = {}) {
  const grid = el("div", "ui-tool-grid");
  items.forEach((item) => {
    const isHigh = item.risk === "high";
    const badge = opts.showSource
      ? item.source || (isHigh ? "高风险" : "")
      : isHigh
        ? "高风险"
        : "";
    const badgeTone = isHigh && !opts.showSource ? "warn" : opts.showSource ? "accent" : "";
    grid.appendChild(
      uiToolCard({
        icon: item.icon || "plug",
        label: item.label || item.name,
        code: opts.hideCode ? "" : item.name,
        desc: item.desc || "",
        fullDesc: item.full_desc || item.desc || "",
        badge,
        badgeTone,
        checked: agentComputeToolEnabled(agent, item, {
          ignoreConnectorGate: opts.ignoreConnectorGate === true,
        }),
        confirm: isHigh ? AGENT_FILE_POWER_WARNING : "",
        confirmTitle: `确定要开启「${item.label || item.name}」吗？`,
        onChange: (value) => {
          agentSetSingleToolEnabled(agent, item, value);
          if (typeof opts.onToggle === "function") opts.onToggle(value, item);
        },
      }),
    );
  });
  return grid;
}

/** SOLIS 内置工具的独立设置页。 */
function agentSwitchesCard(agentInfo) {
  const world = ui.config.world || {};
  const agent = world.agent || (world.agent = {});
  const catalog = agentEffectiveCatalog(agentInfo);
  const items = catalog.filter((item) => item.group === "solis");
  const card = el("div", "card agent-card agent-card-wide");
  const head = el("div", "agent-card-head-row");
  head.appendChild(el("h2", "", "SOLIS 工具"));
  const count = el("span", "agent-count-pill");
  const updateCount = () => {
    const enabled = items.filter((item) => agentComputeToolEnabled(agent, item)).length;
    count.textContent = `已启用 ${enabled} / ${items.length} 项`;
  };
  updateCount();
  head.appendChild(count);
  card.appendChild(head);
  card.appendChild(el("p", "ui-tool-section-sub", "管理她在后台任务中可以调用的内置工具。"));
  card.appendChild(buildAgentToolGrid(agent, items, {
    hideCode: true,
    onToggle: () => {
      updateCount();
      if (typeof renderSettings === "function") renderSettings();
    },
  }));
  return card;
}

function renderAgentPage(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  ui.lastAgentInfo = info;
  const head = $("agent-head");
  if (head) {
    head.innerHTML = "";
    head.appendChild(el("span", "chip", agentStatusText(info)));
    head.appendChild(el("span", "chip", `模型：${agentModelText(info)}`));
  }
  const toolsHost = $("agent-tools-panel");
  if (toolsHost) {
    toolsHost.innerHTML = "";
    toolsHost.appendChild(agentSwitchesCard(info));
  }
  const box = $("agent-cards");
  if (box) {
    const expanded = box.querySelector?.(".agent-tech-details")?.open;
    box.innerHTML = "";
    agentFactCards(info).forEach((card) => box.appendChild(card));
    if (expanded) box.querySelector(".agent-tech-details").open = true;
  }
  renderAgentWork(info);
  showAgentPane(ui.agent.pane || "work");
}

/** 插件草稿面板容器（原地重读用）。 */
function agentDraftsPanel() {
  const card = el("div", "card agent-card agent-card-wide");
  const head = el("div", "agent-card-head-row");
  head.appendChild(el("h2", "", "插件草稿"));
  const body = el("div", "agent-draft-body");
  body.appendChild(el("div", "ui-empty-note", "加载中…"));
  card.appendChild(head);
  card.appendChild(body);
  agentDraftsPane = body;
  return { card, body };
}

async function loadAgentDrafts(pane = null) {
  const body = pane || agentDraftsPane;
  if (!body) return;
  let data = null;
  try {
    data = await apiGet("plugin-drafts");
  } catch (exc) {
    body.innerHTML = "";
    body.appendChild(el("div", "ui-empty-note", `读不到草稿清单：${exc && exc.message ? exc.message : exc}`));
    return;
  }
  body.innerHTML = "";
  const forge = (data && data.forge) || {};
  const drafts = (data && Array.isArray(data.drafts) && data.drafts) || [];

  // 顶部紧凑工坊权限栏
  const bar = el("div", "agent-cfg-bar");
  const barLeft = el("div", "agent-tool-topbar-left");
  const badgeText = !forge.enabled
    ? "插件工坊未启用"
    : forge.auto_install
      ? "自动安装已启用"
      : "草稿审核后安装";
  const badgeTone = !forge.enabled ? "muted" : forge.auto_install ? "warn" : "ok";
  barLeft.appendChild(el("span", "ui-tool-label", "工坊状态"));
  barLeft.appendChild(el("span", `agent-status-pill ${badgeTone}`, badgeText));
  bar.appendChild(barLeft);
  if (!forge.enabled) {
    const goTools = el("button", "ghost small", "前往 SOLIS 工具设置 →");
    goTools.type = "button";
    goTools.addEventListener("click", () => showAgentPane("tools"));
    bar.appendChild(goTools);
  }
  body.appendChild(bar);

  if (!drafts.length) {
    body.appendChild(
      el("div", "ui-empty-note", "暂无插件草稿。待审核的扩展草案将在此列出，通过审核后方可安装。"),
    );
    return;
  }

  const list = el("div", "agent-item-list");
  drafts.forEach((item) => {
    const files = Array.isArray(item.files) ? item.files : [];
    const card = el("div", "agent-draft-card");
    const meta = el("div", "agent-draft-meta");
    const titleRow = el("div", "agent-item-title-row");
    titleRow.appendChild(el("span", "agent-item-title", String(item.name || item.slug || "未命名草稿")));
    titleRow.appendChild(
      el(
        "span",
        `agent-status-pill ${item.installed ? "ok" : "warn"}`,
        item.installed ? "已装入宿主" : "待审阅",
      ),
    );
    meta.appendChild(titleRow);
    meta.appendChild(el("div", "agent-item-sub", `目录：${item.dir || item.slug} · ${files.length} 个文件`));
    card.appendChild(meta);

    const actions = el("div", "agent-card-actions");
    const viewBtn = el("button", "ghost small", "查看源码");
    viewBtn.type = "button";
    viewBtn.addEventListener("click", () => showDraftDetail(item.slug));
    actions.appendChild(viewBtn);

    if (!item.installed) {
      const installBtn = el("button", "primary small", "安装到 AstrBot");
      installBtn.type = "button";
      installBtn.addEventListener("click", () => installDraft(item.slug, item.name, installBtn));
      actions.appendChild(installBtn);
    }
    const delBtn = el("button", "danger small", "删除");
    delBtn.type = "button";
    delBtn.addEventListener("click", () => deleteDraft(item.slug, item.name, delBtn));
    actions.appendChild(delBtn);

    card.appendChild(actions);
    list.appendChild(card);
  });
  body.appendChild(list);
}

/** 打开宽弹窗审阅插件草稿全部文件源码与静态校验结果。 */
async function showDraftDetail(slug) {
  try {
    const data = await apiGet(`plugin-drafts/detail?slug=${encodeURIComponent(slug)}`);
    const files = (data && data.files) || {};
    const names = Object.keys(files);
    if (!names.length) {
      toast("这份草稿里没有可读的文件");
      return;
    }
    const check = (data && data.check) || {};
    const errors = Array.isArray(check.errors) ? check.errors : [];
    const warnings = Array.isArray(check.warnings) ? check.warnings : [];

    openCustomDialog({
      title: `草稿源码：${data.name || slug}`,
      hint: `共 ${names.length} 个文件；安装前请先确认源码安全。`,
      confirmText: "关闭",
      hideCancel: true,
      onSubmit: () => true,
      build: (body) => {
        const viewer = el("div", "agent-code-viewer");
        if (errors.length) {
          const box = el("div", "agent-ready-banner is-warn");
          box.appendChild(el("div", "agent-ready-item", `❌ 校验未通过：${errors.join("；")}`));
          viewer.appendChild(box);
        } else if (warnings.length) {
          const box = el("div", "agent-ready-banner is-warn");
          box.appendChild(el("div", "agent-ready-item", `⚠ 提示：${warnings.join("；")}`));
          viewer.appendChild(box);
        } else {
          const box = el("div", "agent-ready-banner is-ok");
          box.appendChild(el("div", "agent-ready-item", "✅ 静态语法与插件清单校验通过"));
          viewer.appendChild(box);
        }

        let currentFile = names.includes("main.py") ? "main.py" : names[0];
        const bar = el("div", "agent-code-bar");
        const tabs = el("div", "ui-filter-pills");
        const pre = document.createElement("pre");
        pre.className = "agent-code-pre";

        const renderFile = () => {
          Array.from(tabs.querySelectorAll("button")).forEach((b) => {
            b.classList.toggle("on", b.dataset.file === currentFile);
          });
          pre.textContent = String(files[currentFile] || "");
        };

        names.forEach((fname) => {
          const btn = el("button", "ui-filter-pill", fname);
          btn.type = "button";
          btn.dataset.file = fname;
          btn.addEventListener("click", () => {
            currentFile = fname;
            renderFile();
          });
          tabs.appendChild(btn);
        });
        bar.appendChild(tabs);

        const copyBtn = el("button", "ghost small", "复制当前文件");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", () =>
          copyPlainText(String(files[currentFile] || ""), `已复制 ${currentFile}`),
        );
        bar.appendChild(copyBtn);

        viewer.appendChild(bar);
        renderFile();
        viewer.appendChild(pre);
        body.appendChild(viewer);
      },
    });
  } catch (exc) {
    toast(`读不到这份草稿：${exc && exc.message ? exc.message : exc}`);
  }
}

async function installDraft(slug, name, button) {
  const ok = await confirmDialog({
    title: `安装插件草稿「${name || slug}」？`,
    message: "会把草稿写入 AstrBot data/plugins/ 并加载生效；请先确认已审阅其源码。",
    confirmText: "确认安装",
    danger: true,
  });
  if (!ok) return;
  if (button) button.disabled = true;
  try {
    const result = await apiPost("plugin-drafts/install", { slug });
    toast((result && result.reason) || "已装进 AstrBot");
    await loadAgentDrafts();
  } catch (exc) {
    toast(`装不上：${exc && exc.message ? exc.message : exc}`);
  } finally {
    if (button) button.disabled = false;
  }
}

async function deleteDraft(slug, name, button) {
  const ok = await confirmDialog({
    title: `删除草稿「${name || slug}」？`,
    message: "删除后草稿文件将不可恢复。",
    confirmText: "删除",
    danger: true,
  });
  if (!ok) return;
  if (button) button.disabled = true;
  try {
    const result = await apiPost("plugin-drafts/delete", { slug });
    toast((result && result.reason) || "已删掉这份草稿");
    await loadAgentDrafts();
  } catch (exc) {
    toast(`删不掉：${exc && exc.message ? exc.message : exc}`);
  } finally {
    if (button) button.disabled = false;
  }
}
/* WP8C-AGENT-END */

/** 进 Agent 页就现读一次 /state：跟控制台同一份快照，读不到就照旧渲染上次那份。 */
async function loadAgentPage() {
  const select = $("status-session");
  const sessionId = select ? select.value : "";
  if (!sessionId) {
    renderAgentPage(null);
    return;
  }
  try {
    const data = await apiGet("state", { session: sessionId });
    if (select.value !== sessionId) return;
    ui.status = data;
    renderAgentPage(data.agent);
  } catch (error) {
    renderAgentPage((ui.status || {}).agent);
    const head = $("agent-head");
    // 一句 muted 就够：这一页是事实陈列，读不到不该弹错误框打断
    if (head) {
      const reason = error && error.message ? String(error.message) : String(error);
      head.appendChild(el("span", "chip", `读取失败：${reason}`));
    }
  }
}

/* ---------------- 工具调用：她调用过哪些工具（只读，倒序分页） ---------------- */

/** 一页拉多少条。后端硬上限 100，这里 50，翻页只认 next_cursor。 */
const AGENT_RUNS_PAGE = 50;

function agentRunStamp(seconds) {
  const value = num(seconds, 0);
  return value > 0 ? formatStamp(value) : "—";
}

/** 耗时：毫秒 → 人话（跨 tick 的动作能跑几十分钟，写 3628227 ms 没人看得懂）。 */
function agentDurationText(value) {
  const ms = num(value, 0);
  if (ms <= 0) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  // 先取整到秒再进位，否则 899989ms 会写成「14 分 60 秒」
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${Math.round(ms / 100) / 10} 秒`;
  const minutes = Math.floor(seconds / 60);
  const restSeconds = seconds % 60;
  if (minutes < 60) {
    return restSeconds ? `${minutes} 分 ${restSeconds} 秒` : `${minutes} 分`;
  }
  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  return restMinutes ? `${hours} 小时 ${restMinutes} 分` : `${hours} 小时`;
}

/** 一条调用明细：元信息胶囊 + 等宽可复制回执原文。 */
function agentRunDetail(item) {
  const box = el("div", "agent-run-detail-box");
  const chips = el("div", "agent-run-meta-chips");
  const addChip = (label, value) => {
    const text = String(value === null || value === undefined ? "" : value).trim();
    if (!text) return;
    chips.appendChild(el("span", "ui-tool-badge", `${label}：${text}`));
  };
  addChip("状态", item.status_label || (item.ok ? "成功" : "失败"));
  addChip("会话", item.session);
  addChip("目标", item.target);
  addChip("任务", item.task_id);
  addChip("产物", item.artifact_id);
  if (Array.isArray(item.side_effects) && item.side_effects.length) {
    addChip("副作用", item.side_effects.join("、"));
  }
  if (chips.children.length) box.appendChild(chips);

  const content = String(item.content || "");
  if (content) {
    const rHead = el("div", "agent-run-receipt-head");
    const chars = num(item.content_chars, content.length);
    rHead.appendChild(
      el("span", "", `回执原文（${chars} 字${item.truncated ? "，已截断" : ""}）`),
    );
    const copyBtn = el("button", "ghost small", "复制回执");
    copyBtn.type = "button";
    copyBtn.addEventListener("click", () => copyPlainText(content, "已复制工具回执"));
    rHead.appendChild(copyBtn);
    box.appendChild(rHead);

    const pre = document.createElement("pre");
    pre.className = "agent-run-receipt";
    pre.textContent = content;
    box.appendChild(pre);
  }
  return box;
}

/** 一条工具调用卡片：状态圆点 + 中文工具名 + 摘要 + 耗时 + 时间。 */
function agentRunRow(item) {
  const wrap = el("details", "agent-run-card");
  const head = el("summary", "agent-run-summary");
  head.appendChild(el("span", `agent-dot ${item.ok ? "ok" : "bad"}`));

  const toolSpan = el("span", "agent-run-tool");
  const rawName = String(item.name || "").trim();
  const display = agentToolDisplayName(rawName);
  const parenIdx = display.lastIndexOf(" (");
  if (parenIdx > 0 && display.endsWith(")")) {
    toolSpan.appendChild(document.createTextNode(display.slice(0, parenIdx)));
    toolSpan.appendChild(el("span", "agent-run-code", display.slice(parenIdx + 1)));
  } else {
    toolSpan.textContent = display;
  }
  toolSpan.title = rawName;
  head.appendChild(toolSpan);

  head.appendChild(el("span", "agent-run-cell note agent-run-note", item.summary || item.target || "—"));
  head.appendChild(el("span", "agent-run-cell cost", agentDurationText(item.duration_ms)));
  head.appendChild(el("span", "agent-run-cell time", agentRunStamp(item.at)));
  wrap.appendChild(head);
  wrap.appendChild(agentRunDetail(item));
  return wrap;
}

function renderAgentRuns() {
  const box = $("agent-runs");
  if (!box) return;
  const state = ui.agent;
  const rows = state.items || [];
  const kw = String(state.searchQuery || "").trim().toLowerCase();
  const shown = kw
    ? rows.filter((item) => {
        const hay = `${agentToolDisplayName(item.name)} ${item.name || ""} ${item.summary || ""} ${item.target || ""}`.toLowerCase();
        return hay.includes(kw);
      })
    : rows;

  box.innerHTML = "";
  if (state.loading && !rows.length) {
    box.appendChild(el("div", "ui-empty-note", "读取中…"));
  } else if (shown.length) {
    const table = el("div", "agent-run-table");
    shown.forEach((row) => table.appendChild(agentRunRow(row)));
    box.appendChild(table);
    if (state.note) box.appendChild(el("p", "muted", state.note));
  } else if (!state.loading) {
    box.appendChild(
      el(
        "div",
        "ui-empty-note",
        kw ? "当前页没有匹配该关键词的调用记录。" : state.note || "她还没有调用过工具。",
      ),
    );
  }
  const count = $("agent-runs-count");
  if (count) {
    count.textContent = rows.length
      ? kw
        ? `第 ${state.page || 1} 页 · 匹配 ${shown.length} / ${rows.length} 条`
        : `第 ${state.page || 1} 页 · ${rows.length} 条`
      : "";
  }
  const prev = $("agent-runs-prev");
  if (prev) prev.classList.toggle("hidden", !((state.page || 1) > 1 && !state.loading));
  const more = $("agent-runs-more");
  if (more) more.classList.toggle("hidden", !(state.hasMore && !state.loading));
}

/** 拉第 N 页（用户 m45903：要能前后翻）。游标是"比它更早"，所以往回翻靠手上记的游标栈。 */
async function loadAgentRunsPage(page = 1) {
  const state = ui.agent;
  if (state.loading) return;
  const wanted = Math.max(1, Math.floor(num(page, 1)) || 1);
  const before = num((state.cursors || [])[wanted - 1], 0);
  const select = $("status-session");
  const sessionId = select ? select.value : "";
  const params = { limit: AGENT_RUNS_PAGE };
  // 不传 session = 全部会话（用户 m20719：默认看全部会话最近 50 条）
  if (sessionId) params.session = sessionId;
  if (before) params.before = before;
  if (state.onlyFailed) params.only_failed = 1;
  state.loading = true;
  renderAgentRuns();
  try {
    const data = await apiGet("agent/runs", params);
    if (!data || data.ok === false) {
      state.note = String((data && data.reason) || "读不到工具调用记录");
      return;
    }
    const rows = Array.isArray(data.items) ? data.items : [];
    state.items = rows;
    state.cursor = num(data.next_cursor, 0);
    state.hasMore = data.has_more === true;
    state.note = rows.length ? "" : "暂无工具调用记录。";
    state.page = wanted;
    state.cursors[wanted - 1] = before;
    if (state.hasMore) state.cursors[wanted] = state.cursor;
    state.cursors.length = state.hasMore ? wanted + 1 : wanted;
  } catch (error) {
    state.note = `读取工具调用记录失败：${error && error.message ? error.message : error}`;
  } finally {
    state.loading = false;
    renderAgentRuns();
  }
}

/** 回到第一页（换会话、换筛选、点刷新都走这里）。 */
function loadAgentRuns() {
  ui.agent.cursors = [0];
  return loadAgentRunsPage(1);
}

/** Agent 页的刷新：五块事实现取，页签里那一块在看着才跟着重取（用户 m45903）。 */
function refreshAgentPage() {
  loadAgentPage();
  showAgentPane(ui.agent.pane || "work", true);
}

/* ================================================================== */
/* 谈资：她经历的事里能拿去讲给别人听的信息                              */
/* ================================================================== */

/** 列表一页拉多少条。后端硬上限 100，这里默认 20，翻页只认 next_cursor。 */
const TOPIC_PAGE_SIZE = 20;

const TOPIC_SOURCE_LABELS = {
  chat: "聊天",
  event: "事件",
  activity: "经历",
  tool: "工具",
  media: "媒体",
  manual: "手写",
  dream: "梦境",
};

function topicPolicyText(topic) {
  const policy = ((topic.details || {}).visibility || {});
  const state = topic.policy_state || topic.policy_status || topic.authority || policy.authority || "legacy_unknown";
  if (topic.invalid_reason || state === "invalid" || policy.deny_all) return "来源失效 / 不可使用";
  if (state === "legacy_unknown" || !(topic.source_event_ids || []).length) return "旧版 / 来源不明（受限）";
  if (policy.hard_private) return "用户保密硬锁";
  return state === "explicit" ? "明确授权" : "来源规则许可";
}

const TOPIC_STATUS_LABELS = {
  archived: "已归档",
  available: "可用",
  disabled: "已禁用",
  expired: "已过期",
  deleted: "已删除",
};

const TOPIC_ACT_LABELS = {
  introduce: "主动介绍",
  progress: "进展",
  outcome: "结果",
  answer: "回答",
  reference: "引用",
};

function topicLabel(table, raw, fallback) {
  const key = raw === null || raw === undefined ? "" : String(raw);
  if (!key) return fallback;
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : key;
}

/** 状态给 CSS 用：只放行纯小写字母，别把后端字段直接拼进 class。 */
function topicStatusKey(topic) {
  const key = String((topic || {}).status || "available");
  return /^[a-z]+$/.test(key) ? key : "unknown";
}

function topicStamp(seconds) {
  const value = num(seconds, 0);
  return value > 0 ? formatStamp(value) : "";
}

/** 谈资一律挂在全局会话选择器上：换会话就得把上一条会话的数据丢掉。 */
function topicSession() {
  const node = $("status-session");
  return node ? String(node.value || "") : "";
}

function topicVersion(topic) {
  return num((topic || {}).version, 0);
}

function topicForget() {
  ui.topics.session = "";
  ui.topics.items = [];
  ui.topics.total = 0;
  ui.topics.nextCursor = "";
  ui.topics.enabled = null;
  ui.topics.selected = "";
  ui.topics.detail = null;
  ui.topics.shares = [];
  // 召回轨迹也是按会话存的：换了会话就得连它一起丢掉
  ui.topics.recall = { session: "", records: [], note: "", loading: false };
}

/**
 * 版本冲突。bridge 把 HTTP 409 包成什么样没人保证过，
 * 所以状态码、响应体、文案三路都认一遍。
 */
function topicConflict(error) {
  if (!error) return false;
  const response = error.response || {};
  const status =
    num(error.status, 0) || num(error.statusCode, 0) || num(response.status, 0);
  if (status === 409) return true;
  const data = error.data || error.body || response.data || {};
  if (num(data.status, 0) === 409 || data.conflict === true) return true;
  return /409|conflict|冲突/i.test(`${error.message || error} ${error.statusText || ""}`);
}

function topicFailText(error) {
  return error && error.message ? String(error.message) : String(error);
}

function topicConflictText() {
  return "这条谈资在别处被改过，刷新后再试";
}

function topicConflictError() {
  const conflict = new Error(topicConflictText());
  conflict.status = 409;
  return conflict;
}

/**
 * 写操作统一走这里：把 409 归一成一种带 status 的错误，
 * 调用方只需要判断一次。``run`` 里那一行要写字面量的接口名（注释里别写样例，
 * 否则会被 tests/test_web_routes.py 的正则当成真调用的接口去核对后端注册表）。
 */
async function topicSend(run) {
  try {
    const data = await run();
    if (data && data.ok === false && num(data.status, 0) === 409) {
      throw topicConflictError();
    }
    return data || {};
  } catch (error) {
    if (topicConflict(error)) throw topicConflictError();
    throw error;
  }
}

/** 已向哪些会话分享过：后端给什么形状就认什么形状，去重后按顺序返回。 */
function topicSharedSessions(topic) {
  const seen = [];
  const push = (value) => {
    const text = value === null || value === undefined ? "" : String(value);
    if (text && seen.indexOf(text) < 0) seen.push(text);
  };
  const row = topic || {};
  if (Array.isArray(row.share_session_ids)) {
    row.share_session_ids.forEach((item) => push(item));
  }
  if (Array.isArray(row.shared_sessions)) {
    row.shared_sessions.forEach((item) => push(item));
  }
  if (Array.isArray(row.shares)) {
    row.shares.forEach((item) => {
      if (item && typeof item === "object") push(item.session_id);
      else push(item);
    });
  }
  return seen;
}

function topicSharedText(topic) {
  const ids = topicSharedSessions(topic);
  if (ids.length) {
    const head = ids.slice(0, 3).join("、");
    return ids.length > 3 ? `已分享给 ${head} 等 ${ids.length} 个会话` : `已分享给 ${head}`;
  }
  const count = num((topic || {}).share_count, 0);
  return count > 0 ? `已分享给 ${count} 个会话` : "";
}

/** 来源事实：details.facts 可能是字符串、也可能是对象列表。 */
function topicFacts(topic) {
  const details = (topic || {}).details || {};
  const raw = details.facts || details.fact || [];
  const list = Array.isArray(raw) ? raw : [raw];
  return list
    .filter((item) => item !== null && item !== undefined && String(item).trim() !== "")
    .map((item) => (typeof item === "string" ? item : JSON.stringify(item)));
}

function topicFeedback(topic) {
  const row = topic || {};
  const details = row.details || {};
  const raw = row.feedback || details.feedback || details.feedbacks || [];
  const list = Array.isArray(raw) ? raw : [raw];
  return list
    .filter((item) => item !== null && item !== undefined && String(item).trim() !== "")
    .map((item) => (typeof item === "string" ? item : JSON.stringify(item)));
}

function topicStoreRow(row) {
  if (!row || !row.topic_id) return;
  ui.topics.items = (ui.topics.items || []).map((item) =>
    item.topic_id === row.topic_id ? row : item,
  );
  if (ui.topics.selected === row.topic_id) ui.topics.detail = row;
}

/** 功能开关 + 底部那一行小字 + 「加载更多」的显隐。 */
function topicSyncFlag() {
  const enabled = ui.topics.enabled !== false;
  const button = $("material-seg-topics");
  if (button) {
    button.classList.toggle("off", !enabled);
    button.setAttribute("aria-disabled", enabled ? "false" : "true");
    button.setAttribute(
      "title",
      enabled
        ? "可用于对话的谈资素材"
        : "谈资功能已关闭，可在「素材 → 谈资规则」中开启",
    );
  }
  const pane = $("topic-pane");
  if (pane) pane.classList.toggle("off", !enabled);
  const note = $("topic-note");
  if (note) {
    if (ui.topics.enabled === null) note.textContent = "";
    else if (!enabled)
      note.textContent = "谈资功能已关闭：可在「素材 → 谈资规则」中开启";
    else if (!(ui.topics.items || []).length) note.textContent = "暂无谈资记录";
    else note.textContent = `共 ${ui.topics.total || ui.topics.items.length} 条`;
  }
  if (ui.materialPane === "topics" && $("materials-head-summary")) {
    $("materials-head-summary").textContent = enabled
      ? `谈资共 ${ui.topics.total || (ui.topics.items || []).length} 条`
      : "谈资功能已关闭";
  }
  const more = $("topic-more");
  if (more) more.classList.toggle("hidden", !ui.topics.nextCursor);
}

/* ---------------------------------------------------------------- */
/* 最近召回：她最近几次回话时系统翻过哪些谈资、哪几条进了上下文           */
/* 只读。没通过授权检查的谈资后端不给摘要，这里也只显示位置与原因。        */
/* ---------------------------------------------------------------- */
/* RECALL-VIEW-BEGIN */

const TOPIC_RECALL_USAGE_LABELS = {
  reference: "被动回复",
  introduce: "主动提起",
};

const TOPIC_RECALL_RANKING_LABELS = {
  semantic_vector: "语义重排",
  lexical_substring: "字面命中",
  neutral: "按时间",
};

/** 未注入本轮上下文的原因（短句展示，完整说明保留在 tooltip）。 */
const TOPIC_RECALL_REASON_LABELS = {
  blocked_by_policy: "未通过授权检查",
  authorized_but_over_limit: "已达单轮上限",
  disabled: "谈资功能已关闭",
};

/** 一次召回明细里最多铺几行候选（再多就写「还有 N 条」）。 */
const TOPIC_RECALL_ROWS = 3;

function topicRecallUsageText(raw) {
  const key = raw === null || raw === undefined ? "" : String(raw);
  if (!key) return "（未知路径）";
  return Object.prototype.hasOwnProperty.call(TOPIC_RECALL_USAGE_LABELS, key)
    ? TOPIC_RECALL_USAGE_LABELS[key]
    : key;
}

function topicRecallModeText(raw) {
  const key = raw === null || raw === undefined ? "" : String(raw);
  if (!key) return "（未知模式）";
  return Object.prototype.hasOwnProperty.call(TOPIC_RECALL_RANKING_LABELS, key)
    ? TOPIC_RECALL_RANKING_LABELS[key]
    : key;
}

function topicRecallStamp(seconds) {
  return topicStamp(seconds) || "（时间不详）";
}

function topicRecallReasonText(row) {
  if (row && row.injected) return "已注入本轮上下文";
  const reason = String((row && row.reason) || "");
  if (!reason || reason === "injected") return "未注入本轮上下文";
  if (Object.prototype.hasOwnProperty.call(TOPIC_RECALL_REASON_LABELS, reason)) {
    return `未注入本轮上下文：${TOPIC_RECALL_REASON_LABELS[reason]}`;
  }
  return `未注入本轮上下文（${reason}）`;
}

/** 行内那一格：短到一眼看完（未通过授权检查时不显示正文）。 */
function topicRecallShortReason(row) {
  if (row && row.injected) return "已进入上下文";
  const reason = String((row && row.reason) || "");
  if (!reason || reason === "injected") return "未注入";
  if (Object.prototype.hasOwnProperty.call(TOPIC_RECALL_REASON_LABELS, reason)) {
    return TOPIC_RECALL_REASON_LABELS[reason];
  }
  return "未注入";
}

/** 内部编号拆成能读懂的部分：谈资 id 与「一次经历」的位置格式不同。 */
function topicRecallIdInfo(raw) {
  const value = String(raw || "");
  const info = { kind: "topic", label: "一条谈资", action: "", session: "" };
  if (!value.startsWith("episode:")) return info;
  const parts = value.slice("episode:".length).split(":");
  if (parts.length > 1 && /^plan\d+\.\d+$/.test(parts[parts.length - 1])) parts.pop();
  info.kind = "episode";
  info.label = "一段经历记录";
  if (parts.length > 1 && /^\d+$/.test(parts[parts.length - 1])) {
    parts.pop();
    info.action = parts.pop() || "";
  }
  info.session = parts.join(":");
  return info;
}

/** 主信息：有摘要就显示摘要；没有摘要只说清这是什么，不自己编内容。 */
function topicRecallHeadline(row) {
  const summary = String((row && row.summary) || "").trim();
  if (summary) return summary;
  return topicRecallIdInfo(row && row.topic_id).kind === "episode"
    ? "一段经历记录（没有摘要）"
    : "一条谈资（没有摘要）";
}

/** 没有摘要时补一句它是哪儿来的：本会话还是别处（不再印会话 id）。 */
function topicRecallScopeText(row) {
  const info = topicRecallIdInfo(row && row.topic_id);
  if (!info.session) return "当前会话";
  return info.session === topicSession() ? "当前会话" : "其它会话";
}

/** 字面命中还是意思相近：一眼看出这条是凭什么被翻出来的。 */
function topicRecallHowText(row) {
  const bits = [];
  if (row && row.lexical) bits.push("字面命中");
  const score = row ? row.semantic : null;
  if (typeof score === "number" && Number.isFinite(score)) {
    bits.push(`意思相近 ${Math.round(score * 100)}%`);
  }
  return bits.length ? bits.join(" · ") : "没记下翻出来的方式";
}

/**
 * 面板只搭一次（谈资页签反复进出，不能每次进来都多长一层）。
 *
 * 版面口径（用户 m20「你自己看下谈资页面 是给人看的吗 重做」）：**这一页的主角是谈资本身**，
 * 所以「最近召回」只剩一行小结 + 一个默认收起的「看每次召回的明细」——以前它铺满整屏，
 * 真正的列表被压到看不见。
 */
function topicRecallBox() {
  const host = $("topic-recall");
  if (!host) return null;
  if (!host.dataset.built) {
    host.dataset.built = "1";
    const section = settingsSection("最近召回", "", "", "topic-recall");
    const bar = el("div", "toolbar");
    const refresh = el("button", "ghost small", "刷新");
    refresh.type = "button";
    refresh.addEventListener("click", () => loadTopicRecall());
    bar.appendChild(refresh);
    const summary = el("span", "muted topic-recall-summary");
    bar.appendChild(summary);
    const body = el("div", "topic-recall");
    const more = el("details", "topic-recall-more");
    more.appendChild(el("summary", "", "查看各轮召回明细"));
    more.appendChild(body);
    // 卡片里那一格 .fields 是网格：整块占满一行，别让按钮和记录并排成两列
    const wrap = el("div", "full");
    wrap.appendChild(bar);
    wrap.appendChild(more);
    section._fields.appendChild(wrap);
    host.appendChild(section);
    host._recallSummary = summary;
    host._recallBody = body;
  }
  return host;
}

/** 一行候选：这是什么 / 进没进 / 凭什么翻出来的（长解释与内部编号都收起来）。 */
function topicRecallCandidateLine(row) {
  const line = el("div", "topic-recall-candidate");
  const injected = !!(row && row.injected);
  const authorized = !!(row && row.authorized);
  line.appendChild(el("span", "topic-recall-mark", injected ? "✓" : authorized ? "·" : "⨯"));
  const main = el("div", "topic-recall-main");
  main.appendChild(el("span", "topic-recall-title", topicRecallHeadline(row)));
  const verdict = el("span", "topic-recall-verdict", topicRecallShortReason(row));
  verdict.classList.add(injected ? "on" : "off");
  verdict.setAttribute("title", topicRecallReasonText(row));
  main.appendChild(verdict);
  if (!String((row && row.summary) || "").trim()) {
    main.appendChild(el("span", "muted topic-recall-how", topicRecallScopeText(row)));
  }
  main.appendChild(el("span", "muted topic-recall-how", topicRecallHowText(row)));
  // 内部编号降到次要位置：默认收起，排查时才展开
  const detail = el("details", "topic-recall-id");
  detail.appendChild(el("summary", "", "编号"));
  detail.appendChild(
    el("span", "topic-recall-id-value", String((row && row.topic_id) || "（没有编号）")),
  );
  main.appendChild(detail);
  line.appendChild(main);
  return line;
}

function topicRecallRecordBlock(record) {
  const block = el("div", "topic-recall-record");
  const head = el("div", "topic-recall-head");
  head.appendChild(el("span", "topic-recall-when", topicRecallStamp(record.at)));
  head.appendChild(el("span", "pill", topicRecallUsageText(record.usage)));
  head.appendChild(el("span", "muted", topicRecallModeText(record.ranking)));
  const all = Array.isArray(record.candidates) ? record.candidates : [];
  const picked = all.filter((row) => row && row.injected).length;
  head.appendChild(el("span", "muted", `检索命中 ${all.length} 条，注入 ${picked} 条`));
  block.appendChild(head);
  const text = String(record.query_text || "");
  if (text) block.appendChild(el("p", "muted topic-recall-query", `触发语句：${text}`));
  if (!all.length) {
    block.appendChild(el("p", "muted", "这一轮没有候选。"));
    return block;
  }
  const shown = all.slice(0, TOPIC_RECALL_ROWS);
  shown.forEach((row) => block.appendChild(topicRecallCandidateLine(row)));
  if (all.length > shown.length) {
    block.appendChild(
      el("p", "muted topic-recall-rest", `还有 ${all.length - shown.length} 条没显示`),
    );
  }
  return block;
}

function renderTopicRecall() {
  const host = topicRecallBox();
  if (!host) return;
  const body = host._recallBody;
  const summary = host._recallSummary;
  const state = ui.topics.recall;
  const records = state.records || [];
  body.innerHTML = "";
  if (summary) summary.textContent = "";
  if (state.loading) {
    body.appendChild(el("p", "muted", "读取中…"));
    return;
  }
  if (state.note) body.appendChild(el("p", "muted", state.note));
  if (!records.length) {
    if (!state.note) body.appendChild(el("p", "muted", "暂无召回记录。"));
    return;
  }
  let total = 0;
  let picked = 0;
  records.forEach((record) => {
    const rows = Array.isArray(record.candidates) ? record.candidates : [];
    total += rows.length;
    picked += rows.filter((row) => row && row.injected).length;
  });
  if (summary) {
    summary.textContent = `最近 ${records.length} 轮：命中 ${total} 条，注入上下文 ${picked} 条`;
  }
  records.forEach((record) => body.appendChild(topicRecallRecordBlock(record)));
}

async function loadTopicRecall() {
  const state = ui.topics.recall;
  const session = topicSession();
  // 同一个会话正在读就别重复发；换了会话必须重来
  if (state.loading && state.session === session) return;
  state.session = session;
  state.records = [];
  state.note = "";
  if (!session) {
    state.note = "尚未选择会话。";
    renderTopicRecall();
    return;
  }
  state.loading = true;
  renderTopicRecall();
  try {
    const data = await apiGet("topics/recall", { session });
    if (state.session !== session) return; // 读的过程中换了会话
    if (!data || data.ok === false) {
      state.note = String((data && data.reason) || "暂无召回记录");
      return;
    }
    state.records = (Array.isArray(data.records) ? data.records : []).slice(0, 5);
    state.note = state.records.length ? "" : "暂无召回记录。";
  } catch (error) {
    if (state.session !== session) return;
    state.note = `读取最近召回失败：${topicFailText(error)}`;
  } finally {
    if (state.session === session) {
      state.loading = false;
      renderTopicRecall();
    }
  }
}

async function loadTopics({ append = false } = {}) {
  const box = $("topic-list");
  if (!box) return;
  const session = topicSession();
  if (!session) {
    topicForget();
    box.innerHTML = "";
    box.appendChild(el("p", "muted", "尚未选择会话。"));
    topicSyncFlag();
    return;
  }
  // 换了会话：先丢掉上一个会话的谈资，再拉新的
  if (ui.topics.session && ui.topics.session !== session) topicForget();
  ui.topics.session = session;
  if (append && !ui.topics.nextCursor) return;
  if (ui.topics.loading) return;
  ui.topics.loading = true;
  if (!append) {
    box.innerHTML = "";
    box.appendChild(el("p", "muted", "读取中…"));
  }
  const params = { session, limit: TOPIC_PAGE_SIZE };
  if (ui.topics.status) params.status = ui.topics.status;
  if (ui.topics.source) params.source = ui.topics.source;
  if (append) params.cursor = ui.topics.nextCursor;
  try {
    const data = await apiGet("topics", params);
    if (ui.topics.session !== session) return; // 拉的过程中换了会话
    if (data.error || data.degraded) throw new Error(data.error || "谈资查询降级，请稍后重试");
    ui.topics.enabled = data.enabled !== false;
    ui.topics.total = num(data.total, 0);
    const rows = Array.isArray(data.items) ? data.items : [];
    ui.topics.items = append ? ui.topics.items.concat(rows) : rows;
    ui.topics.nextCursor = String(data.next_cursor || "");
    const stillHere = ui.topics.items.some(
      (item) => item.topic_id === ui.topics.selected,
    );
    if (ui.topics.selected && !stillHere) {
      ui.topics.selected = "";
      ui.topics.detail = null;
      ui.topics.shares = [];
    }
    renderTopicsList();
    renderTopicDetail();
  } catch (error) {
    if (ui.topics.session !== session) return;
    if (append) {
      toast(`加载更多失败：${topicFailText(error)}`);
    } else {
      box.innerHTML = "";
      box.appendChild(el("p", "muted", `读取谈资失败：${topicFailText(error)}`));
    }
  } finally {
    ui.topics.loading = false;
    topicSyncFlag();
  }
}

function renderTopicsList() {
  const box = $("topic-list");
  if (!box) return;
  box.innerHTML = "";
  if (ui.topics.enabled === false) {
    box.appendChild(
      el(
        "div",
        "ui-empty-note",
        "谈资功能已关闭：可在「素材 → 谈资规则」中开启后查看内容。",
      ),
    );
    return;
  }
  const allItems = ui.topics.items || [];
  if (!allItems.length) {
    box.appendChild(
      el(
        "div",
        "ui-empty-note",
        "暂无谈资记录。经历事件与对话新信息会自动沉淀为素材，也可点击「新建谈资」手动添加。",
      ),
    );
    return;
  }
  const keyword = String(ui.topics.keyword || "").trim().toLowerCase();
  const items = keyword
    ? allItems.filter((item) => {
        const hay = [
          item.summary,
          topicLabel(TOPIC_SOURCE_LABELS, item.source_kind, ""),
          item.topic_id,
        ]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        return hay.includes(keyword);
      })
    : allItems;
  if (!items.length) {
    box.appendChild(el("div", "ui-empty-note", "当前筛选条件下无匹配谈资。"));
    return;
  }
  items.forEach((topic) => box.appendChild(topicListRow(topic)));
}

/**
 * 列表行：**一眼看懂这一条是什么**。
 *
 * 版面口径（m20）：一行摘要 + 一行出处与时间；状态只在"不是正常可用"时出现，
 * 授权口径的长句子从列表里去掉（放详情），会话 id 不印（这一页本来就按会话筛过）。
 */
function topicListRow(topic) {
  const row = el("div", "list-item topic-row");
  if (topic.topic_id === ui.topics.selected) row.classList.add("selected");
  const main = el("div", "list-main");
  const head = el("div", "topic-row-head");
  head.appendChild(el("strong", "", topic.summary || "（暂无表达内容）"));
  if (topic.pinned) head.appendChild(el("span", "pill topic-pin", "已固定"));
  const state = topic.status || "available";
  if (state !== "available") {
    head.appendChild(
      el(
        "span",
        `pill topic-status topic-status-${topicStatusKey(topic)}`,
        topicLabel(TOPIC_STATUS_LABELS, state, state),
      ),
    );
  }
  // 不可用/受限的谈资必须一眼认出来（能改的那几种，详情里有完整说明）
  const policy = topicPolicyShort(topic);
  if (policy) head.appendChild(el("span", "pill topic-status topic-status-disabled", policy));
  main.appendChild(head);
  const bits = [
    topicLabel(TOPIC_SOURCE_LABELS, topic.source_kind, "未知来源"),
    topicStamp(topic.updated_at) ? topicStamp(topic.updated_at) : "",
    topicSharedText(topic),
  ].filter((item) => Boolean(item));
  main.appendChild(el("div", "meta", bits.join(" · ")));
  row.appendChild(main);
  row.addEventListener("click", () => loadTopicDetail(topic.topic_id));
  return row;
}

/** 授权口径的一句话版本：正常可用就不占地方，受限/失效才标出来。 */
function topicPolicyShort(topic) {
  const state = String((topic && (topic.policy_state || topic.policy_status || topic.authority)) || "");
  if (topic && topic.invalid_reason) return "已失效";
  if (state === "invalid") return "已失效";
  if (topic && (topic.details || {}).visibility && (topic.details || {}).visibility.deny_all) {
    return "不可使用";
  }
  if (state === "legacy_unknown") return "来源不明";
  if (!Array.isArray(topic && topic.source_event_ids) || !(topic.source_event_ids || []).length) {
    return "来源不明";
  }
  const hard = ((topic && topic.details) || {}).visibility || {};
  return hard.hard_private ? "用户保密" : "";
}

async function loadTopicDetail(topicId) {
  const id = String(topicId || "");
  const box = $("topic-detail");
  const session = ui.topics.session || topicSession();
  if (!id || !session) return;
  ui.topics.selected = id;
  renderTopicsList();
  if (box) {
    box.innerHTML = "";
    box.appendChild(el("p", "muted", "读取中…"));
  }
  try {
    const data = await apiGet("topics/item", { session, topic: id });
    if (ui.topics.selected !== id) return;
    ui.topics.detail = data.topic || null;
    ui.topics.shares = Array.isArray(data.shares) ? data.shares : [];
    renderTopicDetail();
  } catch (error) {
    if (ui.topics.selected !== id) return;
    if (box) {
      box.innerHTML = "";
      box.appendChild(el("p", "muted", `读取详情失败：${topicFailText(error)}`));
    }
  }
}

/** 只重拉曝光记录：分享是异步发生的，可能刚讲出去。 */
async function topicReloadShares(topicId) {
  const session = ui.topics.session || topicSession();
  if (!session || !topicId) return;
  try {
    const data = await apiGet("topics/shares", { session, topic: topicId });
    if (ui.topics.selected !== topicId) return;
    ui.topics.shares = Array.isArray(data.shares) ? data.shares : [];
    renderTopicDetail();
  } catch (error) {
    toast(`读不到分享记录：${topicFailText(error)}`);
  }
}

function topicSection(parent, heading, action) {
  const head = el("div", "section-head topic-section");
  head.appendChild(el("h3", "", heading));
  if (action) head.appendChild(action);
  parent.appendChild(head);
  return head;
}

function topicLine(parent, label, value) {
  const text = value === null || value === undefined || value === "" ? "—" : String(value);
  const row = el("div", "topic-line");
  row.appendChild(el("span", "topic-line-label", label));
  row.appendChild(el("span", "topic-line-value", text));
  parent.appendChild(row);
  return row;
}

function topicSharesNode(shares) {
  const list = el("div", "list topic-shares");
  if (!shares.length) {
    list.appendChild(el("p", "muted", "暂无曝光记录。"));
    return list;
  }
  shares.forEach((share) => {
    const row = el("div", "list-item");
    const main = el("div", "list-main");
    const head = el("div", "topic-row-head");
    head.appendChild(
      el(
        "strong",
        "",
        `${share.session_id || "未知会话"} · ${topicLabel(TOPIC_ACT_LABELS, share.communicative_act, "分享")}`,
      ),
    );
    head.appendChild(el("span", "pill", String(share.status || "未知状态")));
    main.appendChild(head);
    if (share.text) main.appendChild(el("div", "topic-share-text", share.text));
    const bits = [
      topicStamp(share.created_at) ? `创建 ${topicStamp(share.created_at)}` : "",
      topicStamp(share.sent_at) ? `发送 ${topicStamp(share.sent_at)}` : "尚未发送",
      `信息版本 ${num(share.information_revision, 0)}`,
      Array.isArray(share.media_ids) && share.media_ids.length
        ? `媒体 ${share.media_ids.join("、")}`
        : "",
      Array.isArray(share.platform_message_ids) && share.platform_message_ids.length
        ? `消息 ${share.platform_message_ids.join("、")}`
        : "",
    ].filter((item) => Boolean(item));
    main.appendChild(el("div", "meta", bits.join(" · ")));
    row.appendChild(main);
    list.appendChild(row);
  });
  return list;
}

function renderTopicDetail() {
  const box = $("topic-detail");
  if (!box) return;
  const title = $("topic-title");
  if (title) title.textContent = "谈资详情";
  box.innerHTML = "";
  const topic = ui.topics.detail;
  if (!topic) {
    box.appendChild(
      el("div", "ui-empty-note", "从左侧选择一条谈资，查看来源事实、曝光记录与操作选项。"),
    );
    return;
  }
  if (ui.topics.enabled === false) {
    box.appendChild(
      el("div", "ui-empty-note", "谈资功能已关闭：可在「素材 → 谈资规则」中开启并编辑。"),
    );
    return;
  }

  const head = el("div", "topic-head");
  head.appendChild(
    el(
      "span",
      `pill topic-status topic-status-${topicStatusKey(topic)}`,
      topicLabel(TOPIC_STATUS_LABELS, topic.status, "可用"),
    ),
  );
  head.appendChild(
    el("span", "pill", topicLabel(TOPIC_SOURCE_LABELS, topic.source_kind, "未知来源")),
  );
  if (topic.pinned) head.appendChild(el("span", "pill topic-pin", "已固定"));
  if (topic.user_edited) head.appendChild(el("span", "pill", "人工修改"));
  head.appendChild(el("span", "pill", `版本 v${topicVersion(topic)}`));
  box.appendChild(head);

  topicLine(box, "可用状态", topicPolicyText(topic));
  if (topic.invalid_reason) topicLine(box, "失效原因", topic.invalid_reason);
  if (topic.archived_at) topicLine(box, "归档时间", topicStamp(topic.archived_at));
  topicLine(box, "信息版本", String(num(topic.information_revision, 0)));
  topicLine(box, "重要度", `${Math.round(num(topic.importance, 0) * 100)}%`);
  topicLine(
    box,
    "时间记录",
    [topicStamp(topic.created_at) ? `创建 ${topicStamp(topic.created_at)}` : "",
     topicStamp(topic.updated_at) ? `更新 ${topicStamp(topic.updated_at)}` : ""]
      .filter(Boolean)
      .join(" · "),
  );
  topicLine(box, "过期时间", topic.expires_at ? topicStamp(topic.expires_at) : "永不过期");

  const edit = el("button", "ghost small", "编辑表达");
  edit.addEventListener("click", () => openTopicEditDialog(topic));
  topicSection(box, "表达内容", edit);
  box.appendChild(el("p", "topic-summary", topic.summary || "（暂无表达内容）"));
  box.appendChild(
    el("p", "muted topic-note-line", "此处仅调整对外表达方式；如需修正原始事实请前往关联来源事件。"),
  );

  const sharesRefresh = el("button", "ghost small", "刷新分享记录");
  sharesRefresh.addEventListener("click", () => topicReloadShares(topic.topic_id));
  topicSection(box, "来源事实", sharesRefresh);
  const ids = Array.isArray(topic.source_event_ids) ? topic.source_event_ids : [];
  if (!ids.length) {
    box.appendChild(el("p", "muted", "这条谈资没有关联的源事件（是手工写的一条）。"));
  }
  ids.forEach((id) => {
    const link = el("button", "ghost small topic-source", String(id));
    link.addEventListener("click", () => openTopicSourceDialog(id));
    box.appendChild(link);
  });
  const facts = topicFacts(topic);
  if (facts.length) {
    const list = el("ul", "topic-facts");
    facts.forEach((item) => list.appendChild(el("li", "", item)));
    box.appendChild(list);
  }

  topicSection(box, "曝光记录", null);
  box.appendChild(topicSharesNode(ui.topics.shares || []));

  const feedback = topicFeedback(topic);
  if (feedback.length) {
    topicSection(box, "相关反馈", null);
    const list = el("ul", "topic-facts");
    feedback.forEach((item) => list.appendChild(el("li", "", item)));
    box.appendChild(list);
  }

  topicSection(box, "操作", null);
  box.appendChild(topicActions(topic));
}

function topicActions(topic) {
  const wrap = el("div", "toolbar topic-actions");
  const pin = el("button", "ghost small", topic.pinned ? "取消固定" : "固定");
  pin.addEventListener("click", () =>
    topicPatch(
      topic,
      { pinned: !topic.pinned },
      topic.pinned ? "已经取消固定" : "已经固定",
    ),
  );
  wrap.appendChild(pin);

  const live = topic.status !== "disabled";
  const toggle = el("button", "ghost small", live ? "禁用" : "启用");
  toggle.addEventListener("click", () =>
    topicPatch(
      topic,
      { status: live ? "disabled" : "available" },
      live ? "已经禁用" : "已经启用",
    ),
  );
  wrap.appendChild(toggle);

  if (topic.status === "deleted") {
    const restore = el("button", "ghost small", "恢复");
    restore.addEventListener("click", () =>
      topicPatch(topic, { status: "available" }, "已经恢复"),
    );
    wrap.appendChild(restore);
  }

  const remove = el("button", "danger small", "删除");
  remove.addEventListener("click", () => topicDelete(topic));
  wrap.appendChild(remove);
  return wrap;
}

/** 版本冲突时提示 + 重新拉这条谈资（列表也一起对齐）。 */
async function topicAfterConflict(topicId) {
  toast(topicConflictText());
  await loadTopicDetail(topicId);
  await loadTopics();
}

async function topicPatch(topic, patch, okText) {
  if (!topic || !topic.topic_id) return false;
  const body = {
    session: ui.topics.session || topicSession(),
    topic: topic.topic_id,
    version: topicVersion(topic),
  };
  Object.keys(patch).forEach((key) => {
    body[key] = patch[key];
  });
  try {
    const data = await topicSend(() => apiPost("topics/update", body));
    if (data.topic) topicStoreRow(data.topic);
    toast(okText || "已经保存");
    renderTopicsList();
    renderTopicDetail();
    return true;
  } catch (error) {
    if (topicConflict(error)) {
      await topicAfterConflict(topic.topic_id);
      return false;
    }
    toast(`保存失败：${topicFailText(error)}`);
    return false;
  }
}

async function topicDelete(topic) {
  if (!topic || !topic.topic_id) return;
  const yes = await confirmDialog({
    title: "删除这条谈资",
    message:
      "删除只是把这条谈资标成已删除，她以后不会再讲它。" +
      "不会删掉来源聊天、来源事件，也不会撤回已经发出去的消息。",
    confirmText: "删除",
  });
  if (!yes) return;
  const body = {
    session: ui.topics.session || topicSession(),
    topic: topic.topic_id,
    version: topicVersion(topic),
  };
  try {
    await topicSend(() => apiPost("topics/delete", body));
    toast("已经删除（源聊天、源事件和已发出的消息都没动）");
    ui.topics.selected = "";
    ui.topics.detail = null;
    ui.topics.shares = [];
    await loadTopics();
  } catch (error) {
    if (topicConflict(error)) {
      await topicAfterConflict(topic.topic_id);
      return;
    }
    toast(`删除失败：${topicFailText(error)}`);
  }
}

/** 把来源事实（源事件 + 它当时讲出去的样子）单独开一个弹窗看。 */
function openTopicSourceDialog(eventId) {
  const id = String(eventId || "");
  const session = ui.topics.session || topicSession();
  if (!id || !session) return;
  const state = { id, session, body: null };
  openCustomDialog({
    title: "来源事实",
    hint:
      "此处仅用于核对事实来源。如需修正事实内容请在关联事件中编辑，系统将保留变更审计记录；" +
      "谈资页面仅用于调整对外表达方式。",
    confirmText: "关闭",
    hideCancel: true,
    build: (body, inner) => {
      inner.body = body;
      body.appendChild(el("p", "muted", `读取事件 ${id}…`));
      topicRenderSource(inner);
    },
    onSubmit: () => true,
  });
}

function topicSourceAlive(state) {
  return Boolean(
    state &&
      state.body &&
      state.body.isConnected &&
      dialogState &&
      dialogState.values === state,
  );
}

async function topicRenderSource(state) {
  let data = null;
  try {
    data = await apiGet("experience", { session: state.session, id: state.id });
  } catch (error) {
    if (!topicSourceAlive(state)) return;
    state.body.innerHTML = "";
    state.body.appendChild(el("p", "muted", `读不到这个事件：${topicFailText(error)}`));
    return;
  }
  if (!topicSourceAlive(state)) return;
  const body = state.body;
  body.innerHTML = "";
  const experience = data.experience || {};
  topicLine(body, "事件", experience.id || state.id);
  Object.keys(experience)
    .filter((key) => {
      const value = experience[key];
      return value === null || value === undefined ? false : typeof value !== "object";
    })
    .slice(0, 12)
    .forEach((key) => topicLine(body, key, experience[key]));
  const dump = el("pre", "topic-json", JSON.stringify(experience, null, 2));
  const fold = document.createElement("details");
  fold.appendChild(el("summary", "", "这个事件的全部字段"));
  fold.appendChild(dump);
  body.appendChild(fold);

  topicSection(body, "这条事实当时讲出去的样子", null);
  body.appendChild(
    topicSharesNode(Array.isArray(data.shares) ? data.shares : []),
  );
}

function openTopicCreateDialog() {
  const session = ui.topics.session || topicSession();
  if (!session) {
    toast("先在右上角选一个会话");
    return;
  }
  openFormDialog({
    title: "新建谈资",
    hint: "手动新建的谈资不绑定来源事件；事实仍以事件与对话为准，此处仅定义对外表达方式。",
    confirmText: "创建",
    fields: [
      {
        key: "summary",
        label: "表达内容",
        type: "textarea",
        rows: 3,
        placeholder: "例如：最近学会了使用烤箱烘焙点心",
      },
      {
        key: "facts",
        label: "来源事实（一行一条，可选）",
        type: "textarea",
        rows: 3,
        placeholder: "一行写一条",
      },
      {
        key: "importance",
        label: "重要度（0~1）",
        type: "number",
        min: 0,
        max: 1,
        step: 0.1,
        value: "0.5",
      },
      { key: "pinned", label: "固定（优先讲）", type: "checkbox" },
    ],
    onSubmit: async (values) => {
      const summary = String(values.summary || "").trim();
      if (!summary) {
        toast("请填写表达内容");
        return false;
      }
      const facts = String(values.facts || "")
        .split("\n")
        .map((item) => item.trim())
        .filter((item) => Boolean(item));
      const body = {
        session,
        summary,
        details: facts.length ? { facts } : {},
        importance: num(values.importance, 0),
        pinned: Boolean(values.pinned),
      };
      let created = null;
      try {
        const data = await topicSend(() => apiPost("topics/create", body));
        created = data.topic || null;
      } catch (error) {
        toast(`创建失败：${topicFailText(error)}`);
        return false;
      }
      toast("已新建谈资");
      await loadTopics();
      if (created) await loadTopicDetail(created.topic_id);
      return true;
    },
  });
}

function openTopicEditDialog(topic) {
  if (!topic) return;
  openFormDialog({
    title: "编辑表达",
    hint:
      "此处仅调整对外表达语句，原始事实保持不变。如需更正事实请前往关联来源事件编辑。",
    confirmText: "保存",
    fields: [
      {
        key: "summary",
        label: "表达内容",
        type: "textarea",
        rows: 4,
        value: topic.summary || "",
      },
      {
        key: "importance",
        label: "重要度（0~1）",
        type: "number",
        min: 0,
        max: 1,
        step: 0.1,
        value: String(num(topic.importance, 0)),
      },
      { key: "pinned", label: "固定（优先讲）", type: "checkbox", value: Boolean(topic.pinned) },
      { key: "status", label: "启用", type: "checkbox", value: topic.status !== "disabled" },
    ],
    onSubmit: async (values) => {
      const summary = String(values.summary || "").trim();
      if (!summary) {
        toast("表达不能是空的");
        return false;
      }
      const patch = {
        summary,
        importance: num(values.importance, 0),
        pinned: Boolean(values.pinned),
        status: values.status ? "available" : "disabled",
      };
      return topicPatch(topic, patch, "已经保存");
    },
  });
}

function renderTopicRulesPane() {
  const host = $("topic-rules-bento");
  if (!host) return;
  host.innerHTML = "";
  const world = (ui.config && ui.config.world) || {};
  if (!world.topics) world.topics = {};
  const topics = world.topics;
  const enabled = topics.enabled !== false;

  // 第一行通栏：谈资总开关与占位租期
  const baseCard = buildContactRuleCard({
    icon: "sliders",
    title: "基础开关与占位租期",
    desc: "启用后，经历事件与对话新信息会自动沉淀为可用谈资；同会话不会重复提及相同内容。",
    fullWidth: true,
    enabled: true,
    switchLabel: "启用谈资",
    onToggle: (val) => {
      topics.enabled = !!val;
      markDirty();
      topicSyncFlag();
      renderTopicRulesPane();
    },
  });
  // 开关反映的是总开关自身，手动纠正 uiSwitchControl 初态后绑定
  const switchInput = baseCard.querySelector(".ui-switch input");
  if (switchInput) switchInput.checked = enabled;

  const baseRow = el("div", `topic-base-row${enabled ? "" : " is-disabled"}`);
  const ttlField = el("div", "field topic-base-ttl");
  ttlField.appendChild(
    fieldHead(
      "单条谈资占位时长（秒）",
      "发起分享动作时先锁定该谈资，防止并发重复提及；若发送中断将在此时长后自动释放。",
    ),
  );
  const ttlInput = document.createElement("input");
  ttlInput.type = "number";
  ttlInput.min = "1";
  ttlInput.value = String(num(topics.claim_ttl_seconds, 120));
  ttlInput.addEventListener("change", () => {
    topics.claim_ttl_seconds = Math.max(1, num(ttlInput.value, 120));
    markDirty();
  });
  ttlField.appendChild(ttlInput);
  baseRow.appendChild(ttlField);
  baseRow.appendChild(
    el(
      "div",
      "topic-base-note muted",
      "关闭总开关后，将停止从经历与对话中新增谈资记录，对话期间也不会检索或主动提及已有谈资。",
    ),
  );
  baseCard._body.appendChild(baseRow);
  host.appendChild(baseCard);

  // 第二行双列均分（每卡 3 项）：左卡 召回与提及门槛，右卡 表达倾向与篇幅
  const recallCard = buildContactRuleCard({
    icon: "search",
    title: "召回与提及门槛",
    desc: "控制每轮对话召回及主动发起谈资的数量与重要度门槛。",
    enabled,
  });
  recallCard._body.appendChild(topicSettingControl(world, "recall_limit", "单轮最大召回数量"));
  recallCard._body.appendChild(topicSettingControl(world, "proactive_limit", "单轮最大主动提及数"));
  recallCard._body.appendChild(topicSettingControl(world, "proactive_min_importance", "主动提及最低重要度"));
  host.appendChild(recallCard);

  const styleCard = buildContactRuleCard({
    icon: "sparkles",
    title: "表达倾向与篇幅",
    desc: "调节分享经历的倾向权重、自然带入意愿与预期展开篇幅。",
    enabled,
  });
  styleCard._body.appendChild(topicSettingControl(world, "share_purpose_weight", "分享目的软权重"));
  styleCard._body.appendChild(
    topicSettingControl(world, "experience_willingness", "自然带入经历意愿（不影响追问）"),
  );
  styleCard._body.appendChild(topicSettingControl(world, "expression_length", "谈资展开字符参考"));
  host.appendChild(styleCard);

  if (ui.materialPane === "topic-rules" && $("materials-head-summary")) {
    $("materials-head-summary").textContent = enabled ? "谈资规则 · 已启用" : "谈资规则 · 已关闭";
  }
}

function showMaterialPane(name) {
  const allowed = ["topics", "meme", "topic-rules", "meme-rules"];
  const paneKey = allowed.includes(name) ? name : "topics";
  ui.materialPane = paneKey;
  const seg = $("material-seg");
  if (seg) {
    seg.querySelectorAll("button[data-seg]").forEach((item) => {
      item.classList.toggle("on", item.dataset.seg === paneKey);
    });
  }
  const topics = $("topic-pane");
  const meme = $("meme-pane");
  const topicRules = $("topic-rules-pane");
  const memeRules = $("meme-rules-pane");
  if (topics) topics.classList.toggle("hidden", paneKey !== "topics");
  if (meme) meme.classList.toggle("hidden", paneKey !== "meme");
  if (topicRules) topicRules.classList.toggle("hidden", paneKey !== "topic-rules");
  if (memeRules) memeRules.classList.toggle("hidden", paneKey !== "meme-rules");

  if (paneKey !== "meme" && typeof closeMemeDrawer === "function") {
    closeMemeDrawer();
  }
  if (paneKey === "topics") {
    loadTopics();
    loadTopicRecall();
  } else if (paneKey === "meme") {
    loadMemes();
  } else if (paneKey === "topic-rules") {
    renderTopicRulesPane();
  } else if (paneKey === "meme-rules") {
    if (typeof renderMemeRulesPane === "function") renderMemeRulesPane();
    else {
      if (typeof memeMasterField === "function") memeMasterField();
      if (typeof memeMasterBox === "function") memeMasterBox();
      if (typeof memeQuotaFields === "function") memeQuotaFields();
      if (typeof memeScaleFields === "function") memeScaleFields();
      if (typeof memeCollectFields === "function") memeCollectFields();
      if (typeof memeSummaryBox === "function") memeSummaryBox();
    }
    if ($("materials-head-summary")) {
      const world = (ui.config && ui.config.world) || {};
      const memeOn = ((world.meme || {}).enabled) !== false;
      $("materials-head-summary").textContent = memeOn ? "表情包规则 · 已启用" : "表情包规则 · 已禁用";
    }
  }
}

function refreshMaterialsPage() {
  showMaterialPane(ui.materialPane || "topics");
}

function bindTopics() {
  const seg = $("material-seg");
  if (seg) {
    seg.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-seg]");
      if (button) showMaterialPane(button.dataset.seg);
    });
  }
  if ($("topic-keyword")) {
    $("topic-keyword").addEventListener("input", () => {
      ui.topics.keyword = $("topic-keyword").value;
      renderTopicsList();
    });
  }
  if ($("topic-refresh")) {
    $("topic-refresh").addEventListener("click", () => {
      loadTopics();
      loadTopicRecall();
    });
  }
  if ($("topic-add")) {
    $("topic-add").addEventListener("click", openTopicCreateDialog);
  }
  if ($("topic-more")) {
    $("topic-more").addEventListener("click", () => loadTopics({ append: true }));
  }
  if ($("topic-status")) {
    $("topic-status").addEventListener("change", () => {
      ui.topics.status = $("topic-status").value;
      loadTopics();
    });
  }
  if ($("topic-source")) {
    $("topic-source").addEventListener("change", () => {
      ui.topics.source = $("topic-source").value;
      loadTopics();
    });
  }
  topicSyncFlag();
  renderTopicsList();
  renderTopicDetail();
  topicRecallBox();
  renderTopicRecall();
}

