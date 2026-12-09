/* ================================================================== */
/* 记忆库                                                              */
/* ================================================================== */

function renderMemoryFilters() {
  const nodeSelect = $("memory-node");
  nodeSelect.innerHTML = "";
  nodeSelect.appendChild(option("", "全部"));
  nodes().forEach((node) => nodeSelect.appendChild(option(node.id, node.name || node.id)));
}

/* ---------------- 日志页：她的每一次决定与动作 ---------------- */

function fillLogTypes(types) {
  const select = $("log-type");
  const current = select.value;
  const existing = Array.from(select.options).map((item) => item.value);
  // 扩展注册过、但今天还没写过日志的类型也要列出来（不然筛选里看不到）
  const merged = [...new Set([...(types || []), ...EXT_DEBUG_TYPES])];
  const wanted = ["", ...merged];
  if (
    existing.length === wanted.length &&
    existing.every((value, index) => value === wanted[index])
  ) {
    return;
  }
  select.innerHTML = "";
  select.appendChild(option("", "全部"));
  merged.forEach((type) => {
    const meta = LOG_TYPES[type];
    select.appendChild(option(type, meta ? `${meta.icon} ${meta.label}` : type));
  });
  select.value = wanted.includes(current) ? current : "";
}

function formatClock(timestamp) {
  const value = Number(timestamp);
  if (!Number.isFinite(value) || value <= 0) return "";
  const date = new Date(value * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}:${pad(date.getSeconds())}`;
}

/** 时段：和提示词里给她的说法保持一致（凌晨 / 清晨 / 上午 / 中午 / 下午 / 傍晚 / 晚上 / 深夜）。 */
function periodOf(date) {
  const hour = date.getHours();
  if (hour < 5) return "凌晨";
  if (hour < 8) return "清晨";
  if (hour < 11) return "上午";
  if (hour < 13) return "中午";
  if (hour < 17) return "下午";
  if (hour < 19) return "傍晚";
  if (hour < 23) return "晚上";
  return "深夜";
}

/** 记忆的时间标签：月-日 + 时段（她看到的就是这个）。 */
function memoryStamp(timestamp) {
  const value = Number(timestamp);
  if (!Number.isFinite(value) || value <= 0) return "";
  const date = new Date(value * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${periodOf(date)}`;
}

/* ---------------- 列表的批量操作（记忆库 / 日志共用） ---------------- */

/** 列表行前面的勾选框，选中状态记在 ui[selectionKey] 里。 */
function rowCheckbox(row, id, selectionKey) {
  if (!ui[selectionKey]) ui[selectionKey] = new Set();
  const box = document.createElement("input");
  box.type = "checkbox";
  box.className = "row-check";
  box.dataset.id = String(id);
  box.checked = ui[selectionKey].has(Number(id));
  // 勾选不该顺带触发"查看详情"
  box.addEventListener("click", (event) => event.stopPropagation());
  box.addEventListener("change", () => {
    if (box.checked) ui[selectionKey].add(Number(id));
    else ui[selectionKey].delete(Number(id));
    row.classList.toggle("checked", box.checked);
    if (selectionKey === "memorySelection") {
      row.classList.toggle("selected", box.checked);
      if (typeof updateMemorySelectionBar === "function") updateMemorySelectionBar();
    } else if (selectionKey === "logSelection" && typeof updateLogSelectionBar === "function") {
      updateLogSelectionBar();
    }
  });
  return box;
}

function toggleSelectAll(listId, selectionKey) {
  const host = $(listId);
  if (!host) return;
  const boxes = Array.from(host.querySelectorAll("input.row-check"));
  if (!boxes.length) return;
  const allOn = boxes.every((box) => box.checked);
  ui[selectionKey] = new Set();
  boxes.forEach((box) => {
    box.checked = !allOn;
    const row =
      box.closest(".log-item") || box.closest(".list-item") || box.closest(".memory-card");
    if (row) {
      row.classList.toggle("checked", !allOn);
      if (selectionKey === "memorySelection") row.classList.toggle("selected", !allOn);
    }
    if (!allOn) ui[selectionKey].add(Number(box.dataset.id));
  });
  if (selectionKey === "memorySelection" && typeof updateMemorySelectionBar === "function") {
    updateMemorySelectionBar();
  } else if (selectionKey === "logSelection" && typeof updateLogSelectionBar === "function") {
    updateLogSelectionBar();
  }
}

async function deleteSelected(kind) {
  const isMemory = kind === "memory";
  const ids = Array.from(ui[isMemory ? "memorySelection" : "logSelection"] || []);
  if (!ids.length) {
    toast("请先勾选需要删除的记录");
    return;
  }
  const ok = await confirmDialog({
    title: `删除选中的 ${ids.length} 条${isMemory ? "记忆" : "日志"}`,
    message: "删除后将无法恢复。",
    confirmText: "确认删除",
  });
  if (!ok) return;
  const result = await apiPost(
    isMemory ? "memories/delete-batch" : "logs/delete-batch",
    { ids },
  );
  toast(`已删除 ${result.removed ?? ids.length} 条`);
  if (isMemory) loadMemories();
  else loadLogs();
}

async function clearAll(kind) {
  const isMemory = kind === "memory";
  const sessionEl = $(isMemory ? "memory-session" : "log-session");
  const session = sessionEl ? sessionEl.value : "";
  const label = isMemory ? "记忆" : "日志";
  const ok = await confirmDialog({
    title: `清空当前会话的全部${label}`,
    message: session
      ? `仅清空「${session}」的${label}，其它会话不受影响，删除后无法恢复。`
      : `将清空全部${label}，删除后无法恢复。`,
    confirmText: "确认清空",
  });
  if (!ok) return;
  const result = await apiPost(isMemory ? "memories/clear" : "logs/clear", {
    session: session || "",
  });
  toast(`已清空 ${result.removed ?? 0} 条${label}`);
  if (isMemory) loadMemories();
  else loadLogs();
}

const LOG_CATEGORY_GROUPS = {
  chat: new Set([
    "reply",
    "plan",
    "bot_message",
    "user_message",
    "bot_spoke",
    "follow_up",
    "dm_send",
    "wake_up",
    "drowsy",
    "goodnight",
    "goodmorning",
    "mood_reset",
    "day_mood",
    "desire_push",
    "soothed",
    "storm",
    "poke",
  ]),
  action: new Set([
    "action",
    "action_start",
    "action_done",
    "tool",
    "tool_call",
    "tool_result",
    "command",
    "command_call",
    "command_result",
    "move",
    "schedule",
    "schedule_edit",
    "chain",
    "search",
    "search_sources",
    "weather",
    "vision",
    "image_reaction",
    "image_reaction_skip",
    "plugin_forge_draft",
    "plugin_forge_install",
    "pause",
    "resume",
    "interrupt",
    "cancel",
  ]),
  event: new Set([
    "event",
    "event_choice",
    "event_check",
    "event_result",
    "help",
    "event_idle",
    "event_skip",
    "event_blocked",
  ]),
  memory: new Set([
    "consolidate",
    "recall_start",
    "recall_done",
    "remember",
    "memory_superseded",
    "nickname",
  ]),
  warn: new Set(["skip", "trouble", "delivery_skip", "extreme", "engagement"]),
};

const LOG_CATEGORY_LABELS = {
  chat: "对话",
  action: "动作/工具",
  event: "事件",
  memory: "记忆",
  warn: "异常/跳过",
};

function logCategoryOf(eventType) {
  const key = String(eventType || "");
  for (const [cat, set] of Object.entries(LOG_CATEGORY_GROUPS)) {
    if (set.has(key)) return cat;
  }
  return "action";
}

function showLogPane(name) {
  const pane = name === "stream" ? "stream" : "timeline";
  ui.logPane = pane;
  document.querySelectorAll("#log-seg button[data-seg]").forEach((btn) => {
    btn.classList.toggle("on", btn.dataset.seg === pane);
  });
  const tPane = $("log-pane-timeline");
  const sPane = $("log-pane-stream");
  if (tPane) tPane.classList.toggle("hidden", pane !== "timeline");
  if (sPane) sPane.classList.toggle("hidden", pane !== "stream");
}

function updateLogSelectionBar() {
  const count = (ui.logSelection && ui.logSelection.size) || 0;
  const countEl = $("log-sel-count");
  if (countEl) countEl.textContent = count ? `已选中 ${count} 条` : "未选中";
  const delBtn = $("log-delete-selected");
  if (delBtn) delBtn.disabled = count === 0;
}

function renderLogSummaryPills(items) {
  const host = $("log-summary-pills");
  if (!host) return;
  host.innerHTML = "";
  const warnCount = items.filter((e) => logCategoryOf(e.event_type) === "warn").length;
  host.appendChild(el("span", "agent-count-pill", `已加载 ${items.length} 条`));
  if (warnCount) {
    host.appendChild(el("span", "agent-count-pill is-warn", `异常/跳过 ${warnCount} 条`));
  }
  host.appendChild(
    el(
      "span",
      `agent-count-pill${ui.logHasMore ? "" : " is-off"}`,
      ui.logHasMore ? "尚有更早记录" : "已到底部",
    ),
  );
}

function syncStreamLogsFromEvents(events) {
  const streamBox = $("status-logs");
  if (!streamBox) return;
  streamBox.textContent = (events || [])
    .slice(0, 60)
    .map((item) => `[t=${item.world_time}] (${formatClock(item.created_at)}) ${item.text || item.event_type}`)
    .join("\n");
}

function renderLogList() {
  const list = $("log-list");
  const pager = $("log-pager");
  if (!list) return;

  const items = Array.isArray(ui.logItems) ? ui.logItems : [];
  const cat = ui.logCategory || "all";
  const kw = ($("log-keyword") ? $("log-keyword").value : "").trim().toLowerCase();

  const visible = items.filter((event) => {
    if (cat !== "all" && logCategoryOf(event.event_type) !== cat) return false;
    if (!kw) return true;
    const detailStr =
      event.detail && typeof event.detail === "object"
        ? JSON.stringify(event.detail).toLowerCase()
        : "";
    return (
      String(event.text || "").toLowerCase().includes(kw) ||
      String(event.event_type || "").toLowerCase().includes(kw) ||
      detailStr.includes(kw)
    );
  });

  list.innerHTML = "";
  if (!visible.length) {
    list.appendChild(
      el(
        "p",
        "ui-empty-note",
        items.length ? "当前分类或关键词下暂无匹配日志。" : "当前会话暂无运行日志。",
      ),
    );
  } else {
    visible.forEach((event) => {
      const meta = eventMeta(event);
      const eventCat = logCategoryOf(event.event_type);
      const item = el("div", `log-item selectable log-cat-${eventCat}`);
      item.dataset.type = event.event_type;
      if (ui.logSelectedId && Number(event.id) === Number(ui.logSelectedId)) {
        item.classList.add("selected");
      }
      if (ui.logSelection && ui.logSelection.has(Number(event.id))) {
        item.classList.add("checked");
      }

      item.appendChild(rowCheckbox(item, event.id, "logSelection"));

      const time = el("div", "log-time");
      time.appendChild(el("div", "", `t=${event.world_time}`));
      time.appendChild(el("div", "", formatClock(event.created_at)));
      item.appendChild(time);

      item.appendChild(el("div", "log-icon", meta.icon));

      const content = el("div", "log-text-wrap");
      const topRow = el("div", "log-item-top");
      topRow.appendChild(el("span", "log-type-tag", meta.label || event.event_type));
      topRow.appendChild(el("span", "muted log-id-tag", `#${event.id}`));
      content.appendChild(topRow);
      content.appendChild(el("div", "log-text", event.text || meta.label));
      item.appendChild(content);

      item.addEventListener("click", () => showLogDetail(item, event));
      list.appendChild(item);
    });
  }

  if (pager) {
    pager.innerHTML = "";
    if (items.length || ui.logHasMore) {
      pager.appendChild(
        el("span", "muted", `展示 ${visible.length} / 已加载 ${items.length} 条`),
      );
      if (ui.logHasMore && items.length) {
        const lastId = Number(items[items.length - 1].id) || 0;
        const moreBtn = el("button", "ghost small", "加载更早记录");
        moreBtn.type = "button";
        moreBtn.addEventListener("click", () => loadLogs({ append: true, before: lastId }));
        pager.appendChild(moreBtn);
      }
    }
  }
  updateLogSelectionBar();
}

async function loadLogs(opts = {}) {
  const session = $("log-session") ? $("log-session").value : "";
  const list = $("log-list");
  if (!list) return;
  if (!session) {
    ui.logItems = [];
    ui.logHasMore = false;
    list.innerHTML = "";
    list.appendChild(el("p", "ui-empty-note", "暂无已启用的会话。"));
    renderLogSummaryPills([]);
    return;
  }
  const append = Boolean(opts.append && opts.before);
  const silent = Boolean(opts.silent);
  if (!append && !silent) {
    ui.logSelection = new Set();
  }
  try {
    const queryKeyword = ($("log-keyword") ? $("log-keyword").value : "").trim();
    const params = {
      session,
      type: $("log-type") ? $("log-type").value : "",
      q: queryKeyword,
      limit: $("log-limit") ? $("log-limit").value : "200",
    };
    if (append) params.before = opts.before;

    const data = await apiGet("logs", params);
    fillLogTypes(data.types || []);

    const incoming = Array.isArray(data.events) ? data.events : [];
    if (append) {
      const seen = new Set((ui.logItems || []).map((e) => Number(e.id)));
      ui.logItems = [
        ...(ui.logItems || []),
        ...incoming.filter((e) => !seen.has(Number(e.id))),
      ];
    } else {
      ui.logItems = incoming;
      ui.logServerQuery = queryKeyword;
    }
    ui.logHasMore = Boolean(data.has_more);

    renderLogSummaryPills(ui.logItems);
    renderLogList();
    syncStreamLogsFromEvents(ui.logItems);

    // 同步当前右侧选中详情（若有新匹配或保持高亮）
    if (ui.logSelectedId) {
      const matched = ui.logItems.find((e) => Number(e.id) === Number(ui.logSelectedId));
      const matchedDom = list.querySelector(`.log-item input[data-id="${ui.logSelectedId}"]`);
      if (matched && matchedDom && !silent) {
        showLogDetail(matchedDom.closest(".log-item"), matched);
      }
    }
  } catch (error) {
    if (!silent) {
      list.innerHTML = "";
      list.appendChild(el("p", "muted", error.message || "读取日志失败"));
    }
  }
}

function showLogDetail(item, event) {
  document
    .querySelectorAll("#log-list .log-item")
    .forEach((node) => node.classList.remove("selected"));
  if (item) item.classList.add("selected");
  const box = $("log-detail");
  if (!box || !event) return;
  const meta = eventMeta(event);
  const eventCat = logCategoryOf(event.event_type);
  const raw = {
    id: event.id,
    world_time: event.world_time,
    time: formatClock(event.created_at),
    event_type: event.event_type,
    explanation: event.text,
    detail: event.detail,
  };
  ui.logSelectedId = Number(event.id) || 0;
  ui.logSelectedRaw = JSON.stringify(raw, null, 2);
  const copyBtn = $("log-detail-copy");
  if (copyBtn) copyBtn.disabled = false;

  box.innerHTML = "";

  // 1. 头部徽章与时间戳
  const head = el("div", "detail-head log-detail-head-bar");
  head.appendChild(el("span", `log-badge log-cat-${eventCat}`, `${meta.icon} ${meta.label}`));
  head.appendChild(el("span", "pill", LOG_CATEGORY_LABELS[eventCat] || eventCat));
  head.appendChild(
    el("span", "muted", `t=${event.world_time} · ${formatClock(event.created_at)} · #${event.id}`),
  );
  box.appendChild(head);

  // 2. 摘要正文卡片
  const summaryCard = el("div", "log-detail-summary");
  summaryCard.textContent = event.text || meta.label || "";
  box.appendChild(summaryCard);

  // 3. 结构化字段卡片
  const detail = event.detail && typeof event.detail === "object" ? event.detail : {};
  const pairs = Object.entries(detail).filter(
    ([, value]) => value !== null && value !== undefined && value !== "" && String(value) !== "{}",
  );
  if (pairs.length) {
    const facts = el("div", "log-detail-facts");
    pairs.forEach(([key, value]) => {
      const row = el("div", "log-detail-fact-row");
      row.appendChild(el("div", "log-detail-fact-key", key));
      const isComplex = typeof value === "object";
      const textVal = isComplex ? JSON.stringify(value, null, 2) : String(value);
      const valNode = el(
        isComplex || textVal.length > 80 ? "pre" : "div",
        isComplex || textVal.length > 80 ? "log-detail-code" : "log-detail-fact-val",
        textVal,
      );
      row.appendChild(valNode);
      facts.appendChild(row);
    });
    box.appendChild(facts);
  }

  // 4. 原始 JSON 折叠区
  const rawBox = el("details", "detail-raw");
  rawBox.appendChild(el("summary", "", "查看完整原始 JSON"));
  rawBox.appendChild(el("pre", "pre", ui.logSelectedRaw));
  box.appendChild(rawBox);
}

/* ================================================================== */
/* 通讯录：联系人档案与画像规则                                         */
/* ================================================================== */

function contactBadge(text, className = "pill") {
  return el("span", className, text);
}

function formatStamp(seconds) {
  if (!seconds) return "暂无互动记录";
  const date = new Date(Number(seconds) * 1000);
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** 切换通讯录主子页签：联系人档案 / 画像规则。 */
function showContactsPane(name) {
  const pane = name === "rules" ? "rules" : "people";
  ui.contactsPane = pane;
  document.querySelectorAll("#contacts-seg button[data-seg]").forEach((btn) => {
    btn.classList.toggle("on", btn.dataset.seg === pane);
  });
  const peoplePane = $("contacts-pane-people");
  const rulesPane = $("contacts-pane-rules");
  if (peoplePane) peoplePane.classList.toggle("hidden", pane !== "people");
  if (rulesPane) rulesPane.classList.toggle("hidden", pane !== "rules");
  if (pane === "rules") {
    renderContactsRulesPanel();
  }
}

function renderContactsNotePills(data) {
  const host = $("contacts-note");
  if (!host) return;
  host.innerHTML = "";
  const pills = [
    data.enabled ? "画像系统：已启用" : "画像系统：已关闭",
    data.consolidate_enabled ? "睡眠整理：已启用" : "睡眠整理：已关闭",
    `群聊摘要上限：${data.digest_limit || 5} 人`,
  ];
  pills.forEach((label, idx) => {
    const cls =
      idx < 2 && ((idx === 0 && !data.enabled) || (idx === 1 && !data.consolidate_enabled))
        ? "agent-count-pill is-off"
        : "agent-count-pill";
    host.appendChild(el("span", cls, label));
  });
}

async function loadContacts() {
  const list = $("contacts-list");
  if (!list) return;
  const session = $("contacts-session") ? $("contacts-session").value : "";
  list.innerHTML = "<p class='muted'>加载中…</p>";
  try {
    const data = await apiGet("profile/people", { session });
    ui.contacts = data.people || [];
    renderContactsNotePills(data);
    if (ui.contactUser && !ui.contacts.some((item) => item.user_id === ui.contactUser)) {
      ui.contactUser = "";
    }
    if (!ui.contactUser && ui.contacts.length) {
      ui.contactUser = ui.contacts[0].user_id;
    }
    renderContactsList();
    if (ui.contactUser) {
      await loadContactDetail(ui.contactUser);
    } else {
      const detailBox = $("contacts-detail");
      if (detailBox) {
        detailBox.innerHTML = "";
        detailBox.appendChild(
          el(
            "p",
            "ui-empty-note",
            "暂无联系人档案，待角色在已启用会话中产生互动后将自动建立画像。",
          ),
        );
      }
    }
    showContactsPane(ui.contactsPane || "people");
  } catch (error) {
    list.innerHTML = `<p class='muted'>读取失败：${error.message || error}</p>`;
  }
}

/** 联系人头像：先渲染首字占位，拉取到 QQ 头像后平滑覆盖。 */
function contactAvatar(item, extraClass = "") {
  const box = el("span", `contact-avatar-box${extraClass ? ` ${extraClass}` : ""}`);
  const label = String(item.name || item.user_id || "?").trim();
  box.appendChild(el("span", "contact-avatar-initial", label ? Array.from(label)[0] : "?"));
  const img = el("img", "contact-avatar");
  img.alt = "";
  img.dataset.qq = String(item.user_id || "");
  img.addEventListener("load", () => img.classList.add("loaded"));
  box.appendChild(img);
  return box;
}

/** 异步补全头像，避免网络延迟阻塞列表与详情渲染。 */
async function fillAvatars(root = document) {
  const images = Array.from(root.querySelectorAll("img[data-qq]")).filter(
    (img) => !img.dataset.asked && img.dataset.qq,
  );
  if (!images.length) return;
  const qqs = Array.from(new Set(images.map((img) => img.dataset.qq)));
  images.forEach((img) => {
    img.dataset.asked = "1";
  });
  try {
    const data = await apiPost("avatars", { qqs });
    const map = data.avatars || {};
    images.forEach((img) => {
      const url = map[img.dataset.qq];
      if (url) img.src = url;
    });
  } catch (error) {
    /* 头像仅作视觉辅助，获取失败保留首字占位即可 */
  }
}

/** 会话可读名称：优先显示会话备注，其次按群聊/私聊与号码拼接。 */
function sessionPlaceLabel(sessionId) {
  const raw = String(sessionId || "");
  const found = (ui.sessions || []).find(
    (item) => String((item && item.session_id) || "") === raw,
  );
  const note = found ? String(found.note || "").trim() : "";
  if (note) return note;
  const parts = raw.split(":");
  const kind = (parts[1] || "").toLowerCase();
  const isPrivate = kind.includes("friend") || kind.includes("private");
  return `${isPrivate ? "私聊" : "群"} ${parts.slice(2).join(":")}`;
}

/** 提取同一联系人在不同会话中的群名片映射。 */
function contactPlaces(cards) {
  return Object.entries(cards || {})
    .map(([sessionId, card]) => ({ where: sessionPlaceLabel(sessionId), card: String(card || "") }))
    .filter((item) => item.card);
}

function affinityToneClass(value) {
  const n = Number(value) || 0;
  if (n >= 15) return "pos";
  if (n <= -10) return "neg";
  return "neu";
}

function renderContactsList() {
  const box = $("contacts-list");
  if (!box) return;
  const keyword = ($("contacts-search") ? $("contacts-search").value : "").trim().toLowerCase();
  const filterMode = ui.contactsFilter || "all";
  const sortMode = ui.contactsSort || "recent";
  if ($("contacts-sort") && $("contacts-sort").value !== sortMode) {
    $("contacts-sort").value = sortMode;
  }

  const totalCount = (ui.contacts || []).length;
  const rows = (ui.contacts || [])
    .filter((item) => {
      if (filterMode === "bonded" && !(item.bonds || []).length) return false;
      if (filterMode === "claimed" && !(item.claims || []).length) return false;
      if (!keyword) return true;
      return (
        String(item.name || "").toLowerCase().includes(keyword) ||
        String(item.user_id || "").toLowerCase().includes(keyword) ||
        String(item.digest || "").toLowerCase().includes(keyword) ||
        String(item.qq_name || "").toLowerCase().includes(keyword)
      );
    })
    .slice()
    .sort((a, b) => {
      if (sortMode === "affinity") {
        return (Number(b.affinity) || 0) - (Number(a.affinity) || 0);
      }
      if (sortMode === "messages") {
        return (Number(b.message_count) || 0) - (Number(a.message_count) || 0);
      }
      return (Number(b.last_seen_at) || 0) - (Number(a.last_seen_at) || 0);
    });

  const countEl = $("contacts-count");
  if (countEl) {
    countEl.textContent =
      rows.length === totalCount ? `${totalCount} 人` : `筛选 ${rows.length} / ${totalCount} 人`;
  }

  box.innerHTML = "";
  if (!rows.length) {
    box.appendChild(
      el(
        "p",
        "ui-empty-note",
        keyword || filterMode !== "all"
          ? "没有符合当前搜索或筛选条件的联系人。"
          : "当前暂无联系人档案。",
      ),
    );
    return;
  }

  rows.forEach((item) => {
    const row = el("div", "contact-row");
    row.classList.toggle("active", item.user_id === ui.contactUser);
    row.dataset.user = item.user_id;

    const head = el("div", "contact-row-head");
    head.appendChild(contactAvatar(item));

    const nameWrap = el("div", "contact-row-namewrap");
    nameWrap.appendChild(el("strong", "contact-row-name", item.name || item.user_id));
    (item.bonds || []).forEach((bond) => {
      nameWrap.appendChild(contactBadge(bond, "pill pill-bond"));
    });
    (item.claims || []).forEach((bond) => {
      nameWrap.appendChild(contactBadge(`${bond}（待确认）`, "pill pill-claim"));
    });
    head.appendChild(nameWrap);

    const affVal = Math.round(Number(item.affinity) || 0);
    const affText = `好感 ${affVal > 0 ? `+${affVal}` : affVal}`;
    head.appendChild(el("span", `contact-aff-badge ${affinityToneClass(affVal)}`, affText));
    row.appendChild(head);

    row.appendChild(
      el(
        "div",
        "contact-row-meta",
        `${item.level || "陌生人"} · 对话 ${item.message_count || 0} 句 · ${formatStamp(item.last_seen_at)}`,
      ),
    );

    if (item.digest) {
      row.appendChild(el("div", "contact-row-digest", item.digest));
    }
    box.appendChild(row);
  });
  fillAvatars(box);
}

/** 好感度变化来源标签。 */
const AFFINITY_SOURCE_LABELS = {
  chat: "对话评估",
  presence: "日常露面",
  decay: "自然衰减",
  consolidate: "睡眠整理",
  remember: "即时记录",
  manual: "手动调整",
};

const FACT_KIND_OPTIONS = [
  { value: "基本信息", label: "基本信息" },
  { value: "喜好", label: "喜好" },
  { value: "厌恶", label: "厌恶" },
  { value: "习惯", label: "习惯" },
  { value: "关系", label: "关系" },
  { value: "约定", label: "约定" },
  { value: "近况", label: "近况" },
  { value: "other", label: "其他" },
];

function trustStatusLabel(value) {
  if (value >= 0.6) return "高度信任";
  if (value >= 0.3) return "比较信任";
  if (value >= 0.1) return "倾向信任";
  if (value > -0.1) return "尚未形成判断";
  if (value > -0.3) return "有所保留";
  if (value > -0.6) return "不太信任";
  return "缺乏信任";
}

function buildContactHero(data) {
  const person = data.person || {};
  const hero = el("div", "contact-hero");
  const main = el("div", "contact-hero-main");
  main.appendChild(contactAvatar({ ...person, user_id: data.user_id }, "contact-avatar-lg"));

  const info = el("div", "contact-hero-info");
  const titleRow = el("div", "contact-hero-title");
  titleRow.appendChild(el("h2", "", person.name || data.user_id));
  titleRow.appendChild(el("span", "contact-qq-badge", `QQ ${data.user_id}`));
  if (person.qq_name && person.qq_name !== person.name) {
    titleRow.appendChild(el("span", "pill", `昵称：${person.qq_name}`));
  }
  info.appendChild(titleRow);

  const metaBits = [];
  if (person.days_known) metaBits.push(`相识 ${person.days_known} 天`);
  if (person.message_count) metaBits.push(`累计对话 ${person.message_count} 句`);
  const caps = (data.bonds_config || [])
    .filter((item) => (person.affinities || []).includes(item.name))
    .map((item) => Number(item.cap) || 0);
  const capIndex = caps.length ? Math.max(...caps) : null;
  const levels = (data.levels_config || []).map((item) => item.name).filter(Boolean);
  if (capIndex !== null && levels.length) {
    const capName = levels[Math.max(0, Math.min(capIndex, levels.length - 1))] || "";
    metaBits.push(`当前关系上限：${capName}级`);
  }
  contactPlaces(person.cards).forEach((place) => {
    metaBits.push(`${place.where}名片「${place.card}」`);
  });
  info.appendChild(
    el("div", "contact-hero-meta", metaBits.join(" · ") || "初识阶段，尚无更多互动元数据。"),
  );

  if (person.digest) {
    info.appendChild(el("p", "contact-hero-digest", person.digest));
  }

  const bonds = data.bonds || [];
  const bondRow = el("div", "bond-summary");
  bonds
    .filter((item) => item.status === "current")
    .forEach((item) => bondRow.appendChild(el("span", "pill pill-bond", item.type)));
  bonds
    .filter((item) => item.status === "claimed")
    .forEach((item) =>
      bondRow.appendChild(el("span", "pill pill-claim", `${item.type}（待确认）`)),
    );
  const pastCount = bonds.filter((item) => item.status === "past").length;
  if (pastCount) bondRow.appendChild(el("span", "pill pill-past", `历史关系 ${pastCount} 段`));
  if (!bonds.length) bondRow.appendChild(el("span", "muted", "尚未建立正式关系"));
  info.appendChild(bondRow);
  main.appendChild(info);

  const actions = el("div", "contact-hero-actions");
  const bondEdit = el("button", "ghost small", "管理关系");
  bondEdit.type = "button";
  bondEdit.addEventListener("click", openBondDialog);
  actions.appendChild(bondEdit);

  const forgetBtn = el("button", "danger ghost small", "移除档案");
  forgetBtn.type = "button";
  forgetBtn.dataset.act = "person-forget";
  actions.appendChild(forgetBtn);

  hero.appendChild(main);
  hero.appendChild(actions);
  return hero;
}

/** 构造 3 列指标卡中的单个指标面板（支持中轴双向条或单向进度条）。 */
function buildContactKpiCard(opts) {
  const card = el("div", "contact-kpi-card");
  const head = el("div", "contact-kpi-head");
  const titleWrap = el("div", "contact-kpi-title");
  titleWrap.appendChild(el("span", "contact-kpi-label", opts.title));
  if (opts.badge) {
    titleWrap.appendChild(el("span", opts.badgeClass || "pill", opts.badge));
  }
  head.appendChild(titleWrap);
  if (opts.actionNode) head.appendChild(opts.actionNode);
  card.appendChild(head);

  card.appendChild(el("div", "contact-kpi-val", opts.valueText));

  const bar = el("div", `contact-meter-bar${opts.bipolar ? " is-bipolar" : ""}`);
  const fill = el("div", `contact-meter-fill ${opts.fillTone || "is-pos"}`);
  if (opts.bipolar) {
    // 双向指标以 50% 为零点向左右延伸，直观展示正负倾向
    const pct = Math.max(-1, Math.min(1, Number(opts.ratio) || 0)) * 50;
    if (pct >= 0) {
      fill.style.left = "50%";
      fill.style.width = `${pct}%`;
    } else {
      fill.style.left = `${50 + pct}%`;
      fill.style.width = `${Math.abs(pct)}%`;
    }
  } else {
    fill.style.left = "0%";
    fill.style.width = `${Math.max(0, Math.min(100, (Number(opts.ratio) || 0) * 100))}%`;
  }
  bar.appendChild(fill);
  card.appendChild(bar);

  if (opts.desc) card.appendChild(el("p", "contact-kpi-desc", opts.desc));
  if (opts.extraNode) card.appendChild(opts.extraNode);
  return card;
}

function buildContactKpiGrid(data) {
  const person = data.person || {};
  const grid = el("div", "contact-kpi-grid");

  // 1. 好感度 (-100 ~ +100)
  const affinityVal = Math.round(Number(person.affinity) || 0);
  const affBtn = el("button", "ghost tiny", "调整");
  affBtn.type = "button";
  affBtn.addEventListener("click", openAffinityDialog);
  const denyList = (person.level && person.level.deny) || [];
  const affDesc = denyList.length
    ? `当前档位受限动作 ${denyList.length} 项：${denyList.slice(0, 3).join("、")}${denyList.length > 3 ? "等" : ""}`
    : (person.level && person.level.prompt) || "依据日常对话评估、露面积累与闲置自然衰减动态调整。";
  grid.appendChild(
    buildContactKpiCard({
      title: "好感度",
      badge: person.level ? person.level.name : "陌生人",
      actionNode: affBtn,
      valueText: `${affinityVal > 0 ? `+${affinityVal}` : affinityVal} / 100`,
      bipolar: true,
      ratio: affinityVal / 100,
      fillTone: affinityVal >= 0 ? "is-pos" : "is-neg",
      desc: affDesc,
    }),
  );

  // 2. 信赖值 (-1.0 ~ +1.0，只读)
  const trustVal = Math.max(-1, Math.min(1, Number(person.trust) || 0));
  const trustNotes = Array.isArray(person.trust_notes) ? person.trust_notes.slice(0, 3) : [];
  let trustExtra = null;
  if (trustNotes.length) {
    trustExtra = el("details", "contact-mini-details");
    trustExtra.appendChild(el("summary", "", `查看最近 ${trustNotes.length} 次变动记录`));
    const noteList = el("div", "contact-mini-list");
    trustNotes.forEach((item) => {
      const delta = Number(item.delta) || 0;
      noteList.appendChild(
        el(
          "div",
          "contact-mini-item",
          `${formatStamp(item.at)} ${delta >= 0 ? "+" : ""}${delta.toFixed(2)}（${item.reason || "未记录原因"}）`,
        ),
      );
    });
    trustExtra.appendChild(noteList);
  }
  grid.appendChild(
    buildContactKpiCard({
      title: "信赖值",
      badge: trustStatusLabel(trustVal),
      actionNode: el("span", "contact-readonly-tag", "只读"),
      valueText: `${trustVal > 0 ? "+" : ""}${trustVal.toFixed(2)} / ±1.0`,
      bipolar: true,
      ratio: trustVal,
      fillTone: trustVal >= 0 ? "is-pos" : "is-neg",
      desc: "仅通过日常事件、兑现承诺与夜间整理缓慢积累；连续 30 天无互动时负值逐渐回归中性。",
      extraNode: trustExtra,
    }),
  );

  // 3. 想念度 (0.00 ~ threshold)
  const missInfo = data.miss || {};
  const missVal = Number(missInfo.value || 0);
  const missThreshold = Math.max(0.01, Number(data.miss_threshold || 0.7));
  const missReached = !missInfo.waiting && missVal >= missThreshold;
  const missBadge = missInfo.waiting
    ? "冷却中"
    : missReached
      ? "已达联系阈值"
      : "蓄积中";
  const missDesc = missInfo.waiting
    ? `互动后重置，预计 ${Number(missInfo.ready_in_minutes || 0)} 分钟后重新开始累计。`
    : missReached
      ? "当前已达到主动联系阈值，将在合适时机发起主动对话。"
      : "随未互动时长与当前孤独感逐步积累，到达阈值后计入提示词。";
  grid.appendChild(
    buildContactKpiCard({
      title: "想念度",
      badge: missBadge,
      badgeClass: missReached ? "pill pill-bond" : "pill",
      valueText: missInfo.waiting
        ? "0.00（冷却）"
        : `${missVal.toFixed(2)} / ${missThreshold.toFixed(2)}`,
      bipolar: false,
      ratio: missInfo.waiting ? 0 : Math.min(1, missVal / missThreshold),
      fillTone: missReached ? "is-accent" : "is-pos",
      desc: missDesc,
    }),
  );

  return grid;
}

function renderFactItemRow(item, target) {
  const row = el("div", `contact-fact-card${item.pinned ? " is-pinned" : ""}`);
  const main = el("div", "contact-fact-main");
  const top = el("div", "contact-fact-top");
  top.appendChild(el("span", "pill", item.kind === "other" ? "其他" : item.kind || "其他"));
  if (item.pinned) top.appendChild(el("span", "pill pill-bond", "已置顶"));
  if (item.status && item.status !== "active") {
    top.appendChild(el("span", "pill", item.status === "past" ? "已过期" : "待确认"));
  }
  top.appendChild(el("strong", "contact-fact-text", item.text || ""));
  main.appendChild(top);

  const subBits = [];
  if (item.evidence) subBits.push(`原话依据：${item.evidence}`);
  if (item.last_confirmed_at) subBits.push(`确认时间：${formatStamp(item.last_confirmed_at)}`);
  if (subBits.length) main.appendChild(el("div", "contact-fact-sub", subBits.join(" · ")));
  row.appendChild(main);

  const ops = el("div", "contact-fact-ops");
  const pin = el("button", "ghost tiny", item.pinned ? "取消置顶" : "置顶");
  pin.type = "button";
  pin.dataset.act = "fact-pin";
  pin.dataset.id = item.id;
  pin.dataset.pinned = item.pinned ? "0" : "1";
  ops.appendChild(pin);

  const drop = el("button", "ghost danger tiny", "删除");
  drop.type = "button";
  drop.dataset.act = "fact-delete";
  drop.dataset.id = item.id;
  ops.appendChild(drop);

  row.appendChild(ops);
  target.appendChild(row);
}

function buildContactFactsTab(data) {
  const wrap = el("div", "contact-inner-body");
  const allFacts = data.facts || [];
  const activeFilter = ui.contactFactFilter || "all";

  // 类别筛选胶囊
  const kinds = Array.from(
    new Set(allFacts.map((item) => String(item.kind || "other"))),
  );
  if (kinds.length > 1) {
    const filterBar = el("div", "ui-filter-pills contact-fact-filters");
    const allBtn = el("button", `ui-filter-pill${activeFilter === "all" ? " active" : ""}`, `全部 (${allFacts.length})`);
    allBtn.type = "button";
    allBtn.dataset.factFilter = "all";
    filterBar.appendChild(allBtn);
    kinds.forEach((kind) => {
      const count = allFacts.filter((item) => String(item.kind || "other") === kind).length;
      const label = kind === "other" ? "其他" : kind;
      const btn = el(
        "button",
        `ui-filter-pill${activeFilter === kind ? " active" : ""}`,
        `${label} (${count})`,
      );
      btn.type = "button";
      btn.dataset.factFilter = kind;
      filterBar.appendChild(btn);
    });
    wrap.appendChild(filterBar);
  }

  // 行内新增表单
  const factAdd = el("div", "contact-inline-form");
  const kindSelect = el("select", "contact-kind-select");
  FACT_KIND_OPTIONS.forEach((opt) => kindSelect.appendChild(option(opt.value, opt.label)));
  const factInput = el("input", "contact-inline-input");
  factInput.placeholder = "添加关于该联系人的事实记录，例如：喜欢猫 / 生日为 10 月 3 日（回车提交）";
  factInput.dataset.act = "fact-input";
  const factButton = el("button", "primary small", "添加事实");
  factButton.type = "button";
  factButton.dataset.act = "fact-add";
  factAdd.appendChild(kindSelect);
  factAdd.appendChild(factInput);
  factAdd.appendChild(factButton);
  wrap.appendChild(factAdd);

  // 列表展示（置顶优先，超出 10 条默认折叠）
  const filtered =
    activeFilter === "all"
      ? allFacts
      : allFacts.filter((item) => String(item.kind || "other") === activeFilter);
  const pinnedFacts = filtered.filter((item) => item.pinned);
  const restFacts = filtered.filter((item) => !item.pinned);
  const FACT_PREVIEW = 10;
  const visibleFacts = [...pinnedFacts, ...restFacts.slice(0, FACT_PREVIEW)];
  const hiddenFacts = restFacts.slice(FACT_PREVIEW);

  const list = el("div", "contact-fact-list");
  if (!filtered.length) {
    list.appendChild(
      el(
        "p",
        "ui-empty-note",
        allFacts.length ? "当前分类下暂无事实记录。" : "暂无关于该联系人的事实记录。",
      ),
    );
  } else {
    visibleFacts.forEach((item) => renderFactItemRow(item, list));
    if (hiddenFacts.length) {
      const more = el("details", "contact-more");
      more.appendChild(el("summary", "", `展开其余 ${hiddenFacts.length} 条记录`));
      const moreBox = el("div", "contact-fact-list");
      hiddenFacts.forEach((item) => renderFactItemRow(item, moreBox));
      more.appendChild(moreBox);
      list.appendChild(more);
    }
  }
  wrap.appendChild(list);
  return wrap;
}

function buildContactFieldsTab(person) {
  const wrap = el("div", "contact-inner-body contact-fields-form");
  wrap.appendChild(
    el(
      "p",
      "hint-line",
      "称呼与单行画像摘要将按需写入对话提示词；内部备注仅展示于后台管理界面，不会发送给模型。",
    ),
  );
  const grid = el("div", "contact-fields-grid");

  const makeField = (labelText, placeholder, value, act) => {
    const label = el("label", "contact-field-item");
    label.appendChild(el("span", "contact-field-label", labelText));
    const input = el("input");
    input.placeholder = placeholder;
    input.value = value || "";
    input.dataset.act = act;
    label.appendChild(input);
    return label;
  };

  grid.appendChild(
    makeField("对方对角色的称呼要求", "例如：叫我小李 / 称呼我学长", person.call_me, "field-call-me"),
  );
  grid.appendChild(
    makeField("角色对对方的称呼", "角色主动提及或回复该联系人时使用的称呼", person.call_him, "field-call-him"),
  );
  grid.appendChild(
    makeField("内部备注（不进入提示词）", "仅管理员可见的管理备注", person.note, "field-note"),
  );
  grid.appendChild(
    makeField("单行画像摘要", "群聊中提及他人时使用的精简摘要", person.digest, "field-digest"),
  );

  wrap.appendChild(grid);
  const actions = el("div", "contact-fields-actions");
  const saveFields = el("button", "primary small", "保存称呼与备注");
  saveFields.type = "button";
  saveFields.dataset.act = "fields-save";
  actions.appendChild(saveFields);
  wrap.appendChild(actions);
  return wrap;
}

function buildContactGrudgeTab(data) {
  const wrap = el("div", "contact-inner-body");
  wrap.appendChild(
    el(
      "p",
      "hint-line",
      "用于记录未兑现承诺、失约等引发不满的事件。生效期间仅在与该联系人对话时临时下调亲密档位判定，不直接修改好感度与关系数据。",
    ),
  );

  const grudge = data.grudge;
  if (grudge) {
    const days = Number(grudge.days || 0);
    const card = el("div", "contact-grudge-card");
    const info = el("div", "contact-grudge-info");
    info.appendChild(el("span", "pill badge-bad", "生效中"));
    info.appendChild(el("strong", "", grudge.reason || "未填写事由"));
    info.appendChild(
      el(
        "span",
        "muted",
        days < 1
          ? "记录于今日"
          : `记录于 ${formatStamp(grudge.at)}（已持续 ${Math.ceil(days)} 天）`,
      ),
    );
    card.appendChild(info);

    const ops = el("div", "contact-fact-ops");
    const resolveBtn = el("button", "primary small", "标记和解");
    resolveBtn.type = "button";
    resolveBtn.dataset.act = "grudge-resolve";
    const deleteBtn = el("button", "danger ghost small", "删除记录");
    deleteBtn.type = "button";
    deleteBtn.dataset.act = "grudge-delete";
    ops.appendChild(resolveBtn);
    ops.appendChild(deleteBtn);
    card.appendChild(ops);
    wrap.appendChild(card);
  } else {
    wrap.appendChild(el("p", "ui-empty-note", "当前无生效负面记录。"));
  }

  const row = el("div", "contact-inline-form");
  const input = el("input", "contact-inline-input");
  input.placeholder = "添加负面记录事由，例如：约定按时发送资料但未兑现";
  input.dataset.act = "grudge-text";
  const addBtn = el("button", "ghost small", "添加记录");
  addBtn.type = "button";
  addBtn.dataset.act = "grudge-add";
  row.appendChild(input);
  row.appendChild(addBtn);
  wrap.appendChild(row);
  return wrap;
}

async function loadContactDetail(userId) {
  const session = $("contacts-session") ? $("contacts-session").value : "";
  const box = $("contacts-detail");
  if (!box) return;
  box.innerHTML = "<p class='muted'>正在加载联系人详情…</p>";
  try {
    const data = await apiGet("profile/person", { session, user_id: userId });
    ui.contactDetail = data;
    ui.contactFactFilter = "all";
    renderContactDetail(data);
  } catch (error) {
    box.innerHTML = `<p class='muted'>读取失败：${error.message || error}</p>`;
  }
}

function renderContactDetail(data) {
  const box = $("contacts-detail");
  if (!box || !data) return;
  const person = data.person || {};
  ui.contactUser = data.user_id;
  box.innerHTML = "";
  renderContactsList();

  box.appendChild(buildContactHero(data));
  box.appendChild(buildContactKpiGrid(data));

  // 详情 3 内页签：事实档案 / 称呼与备注 / 负面记录
  const activeTab = ["facts", "fields", "grudge"].includes(ui.contactDetailTab)
    ? ui.contactDetailTab
    : "facts";
  ui.contactDetailTab = activeTab;

  const factCount = (data.facts || []).length;
  const hasGrudge = !!data.grudge;
  const seg = el("div", "seg contact-inner-seg");
  [
    { key: "facts", label: `事实档案 (${factCount})` },
    { key: "fields", label: "称呼与备注" },
    { key: "grudge", label: hasGrudge ? "负面记录 (1)" : "负面记录" },
  ].forEach((tab) => {
    const btn = el("button", `seg-item${activeTab === tab.key ? " on" : ""}`, tab.label);
    btn.type = "button";
    btn.dataset.detailTab = tab.key;
    seg.appendChild(btn);
  });
  box.appendChild(seg);

  if (activeTab === "fields") {
    box.appendChild(buildContactFieldsTab(person));
  } else if (activeTab === "grudge") {
    box.appendChild(buildContactGrudgeTab(data));
  } else {
    box.appendChild(buildContactFactsTab(data));
  }

  fillAvatars(box);
}

/**
 * 关系管理弹窗：已确认关系 / 对方自称 / 历史关系 + 新增关系。
 * 注意：提交给后端的 asserted_by 值必须保持 "她的判断" / "他自称"。
 */
function openBondDialog() {
  openCustomDialog({
    title: "关系管理",
    hint: "「已确认关系」为角色自主认定的关系；「对方自称」尚未获得确认。同一唯一槽位下仅保留一条有效关系。",
    confirmText: "关闭",
    hideCancel: true,
    onSubmit: () => true,
    build: (body) => {
      const paint = () => {
        body.innerHTML = "";
        const detail = ui.contactDetail || {};
        const bonds = detail.bonds || [];
        const groups = [
          { key: "current", title: "已确认关系", hint: "" },
          { key: "claimed", title: "对方自称（待确认）", hint: "是否确认由角色决定" },
          { key: "past", title: "历史关系", hint: "保留历史记录，支持移除" },
        ];
        groups.forEach((group) => {
          const rows = bonds.filter((item) => item.status === group.key);
          if (!rows.length) return;
          const block = el("div", "bond-group");
          const head = el("div", "bond-group-title");
          head.appendChild(el("span", "", group.title));
          head.appendChild(
            el("span", "muted", `${rows.length}${group.hint ? ` · ${group.hint}` : ""}`),
          );
          block.appendChild(head);
          rows.forEach((item) => {
            const row = el("div", "bond-row");
            const pillClass =
              group.key === "current"
                ? "pill pill-bond"
                : group.key === "claimed"
                  ? "pill pill-claim"
                  : "pill pill-past";
            const text =
              group.key === "past"
                ? `${item.type}（${item.since_text || "未知"} → ${item.until_text || "未知"}）`
                : group.key === "claimed"
                  ? `${item.type}（对方自称${item.since_text ? `，${item.since_text}` : ""}）`
                  : item.since_text
                    ? `${item.type}（自 ${item.since_text} 起）`
                    : item.type;
            row.appendChild(el("span", pillClass, text));
            const box = el("div", "row-item");
            if (group.key === "current") {
              const close = el("button", "small ghost", "解除");
              close.type = "button";
              close.dataset.act = "bond-close";
              close.dataset.id = item.id;
              box.appendChild(close);
            } else if (group.key === "claimed") {
              const accept = el("button", "small primary", "确认关系");
              accept.type = "button";
              accept.dataset.act = "bond-accept";
              accept.dataset.id = item.id;
              box.appendChild(accept);
              const drop = el("button", "small danger", "删除");
              drop.type = "button";
              drop.dataset.act = "bond-delete";
              drop.dataset.id = item.id;
              box.appendChild(drop);
            } else {
              const drop = el("button", "small danger", "删除");
              drop.type = "button";
              drop.dataset.act = "bond-delete";
              drop.dataset.id = item.id;
              box.appendChild(drop);
            }
            box.querySelectorAll("[data-act]").forEach((button) => {
              button.addEventListener("click", async () => {
                await contactAction(button);
                paint();
              });
            });
            row.appendChild(box);
            block.appendChild(row);
          });
          body.appendChild(block);
        });
        if (!bonds.length) body.appendChild(el("p", "muted", "尚未建立正式关系。"));

        const add = el("div", "bond-add");
        const bondSelect = el("select");
        (detail.bonds_config || []).forEach((item) =>
          bondSelect.appendChild(
            option(item.name, item.unique ? `${item.name}（唯一）` : item.name),
          ),
        );
        const assertSelect = el("select");
        assertSelect.appendChild(option("她的判断", "角色确认"));
        assertSelect.appendChild(option("他自称", "对方自称"));
        const addButton = el("button", "primary small", "添加关系");
        addButton.type = "button";
        addButton.dataset.act = "bond-add";
        add.appendChild(bondSelect);
        add.appendChild(assertSelect);
        add.appendChild(addButton);
        addButton.addEventListener("click", async () => {
          await contactAction(addButton);
          paint();
        });
        body.appendChild(add);
      };
      paint();
    },
  });
}

/** 好感度调整弹窗：滑杆调整、当前亲密档位限制与最近 8 次变动日志。 */
function openAffinityDialog() {
  openCustomDialog({
    title: "好感度调整",
    hint: "0 为中性陌生基准，数值越高越亲近；日常互动由对话评估与露面机制动态调整，长期无互动会缓慢衰减。",
    confirmText: "关闭",
    hideCancel: true,
    onSubmit: () => true,
    build: (body) => {
      const paint = () => {
        body.innerHTML = "";
        const detail = ui.contactDetail || {};
        const person = detail.person || {};
        const row = el("div", "contact-inline");
        const slider = el("input");
        slider.type = "range";
        slider.min = "-100";
        slider.max = "100";
        slider.value = String(Math.round(Number(person.affinity) || 0));
        slider.dataset.act = "affinity-slider";
        const valueLabel = el("span", "muted", `${slider.value} / 100`);
        slider.addEventListener("input", () => {
          valueLabel.textContent = `${slider.value} / 100`;
        });
        const save = el("button", "primary small", "保存好感度");
        save.type = "button";
        save.dataset.act = "affinity-save";
        row.appendChild(slider);
        row.appendChild(valueLabel);
        row.appendChild(save);
        save.addEventListener("click", async () => {
          await contactAction(save);
          paint();
        });
        body.appendChild(row);

        body.appendChild(
          el(
            "p",
            "hint-line",
            `当前亲密档位：${person.level ? person.level.name : "陌生人"}` +
              (person.level && person.level.prompt ? ` —— ${person.level.prompt}` : ""),
          ),
        );
        if (person.level && (person.level.deny || []).length) {
          body.appendChild(
            el("p", "hint-line", `当前受限动作：${(person.level.deny || []).join("、")}`),
          );
        }

        const logs = detail.affinity_logs || [];
        if (logs.length) {
          const list = el("div", "list");
          list.appendChild(el("p", "hint-line", "最近 8 次变动记录："));
          logs.slice(0, 8).forEach((item) => {
            const sourceText = AFFINITY_SOURCE_LABELS[String(item.source || "")] || "";
            list.appendChild(
              el(
                "div",
                "contact-line muted",
                `${formatStamp(item.at)} ${Number(item.delta) >= 0 ? "+" : ""}${Math.round(Number(item.delta) * 10) / 10}` +
                  `（${item.reason || "未记录原因"}${sourceText ? ` ｜ ${sourceText}` : ""}）`,
              ),
            );
          });
          body.appendChild(list);
        }
      };
      paint();
    },
  });
}

function appendRuleNumberFields(grid, obj, specs, onChanged) {
  specs.forEach(([label, key, fallback, hint, step, min, max]) => {
    const fieldOpts = { hint, type: "number", step: step || "1", min: min ?? 0 };
    if (max !== undefined && max !== null) fieldOpts.max = max;
    grid.appendChild(
      inputField(
        label,
        num(obj[key], fallback),
        (value) => {
          const parsed = num(value, fallback);
          let nextVal =
            step === "1" || !String(step || "").includes(".")
              ? Math.max(min ?? 0, Math.round(parsed))
              : Math.max(min ?? 0, parsed);
          if (max !== undefined && max !== null) {
            nextVal = Math.min(Number(max), nextVal);
          }
          obj[key] = nextVal;
          if (onChanged) onChanged();
        },
        fieldOpts,
      ),
    );
  });
}

/** 构造同构的画像规则模块卡片：统一卡头（图标 + 标题 + 说明 + 模块开关）与规整卡体。 */
function buildContactRuleCard(opts = {}) {
  const card = el("section", `contact-rule-card${opts.fullWidth ? " is-full" : ""}`);
  const head = el("div", "contact-rule-card-head");
  const headInfo = el("div", "contact-rule-card-headinfo");
  const titleRow = el("div", "contact-rule-card-title");
  if (typeof uiToolSvgIcon === "function") {
    titleRow.appendChild(uiToolSvgIcon(opts.icon || "sliders"));
  }
  titleRow.appendChild(el("h3", "", opts.title || ""));
  headInfo.appendChild(titleRow);
  if (opts.desc) headInfo.appendChild(el("p", "contact-rule-card-desc", opts.desc));
  head.appendChild(headInfo);

  const body = el(
    "div",
    `contact-rule-card-body${opts.enabled === false ? " is-disabled" : ""}`,
  );

  if (typeof opts.onToggle === "function") {
    const switchWrap = el("div", "contact-rule-card-switch");
    if (opts.switchLabel) switchWrap.appendChild(el("span", "muted", opts.switchLabel));
    switchWrap.appendChild(
      uiSwitchControl(opts.enabled !== false, (val) => {
        if (!opts.keepBodyActive) body.classList.toggle("is-disabled", !val);
        opts.onToggle(!!val);
      }),
    );
    head.appendChild(switchWrap);
  }

  card.appendChild(head);
  card.appendChild(body);
  card._body = body;
  return card;
}

/** 渲染通讯录「画像规则」子页签：统一同构模块卡片 + 关系类型与亲密度分级独立卡片。 */
function renderContactsRulesPanel() {
  const host = $("contacts-rules-panel");
  if (!host || !ui.config || !ui.config.world) return;
  const world = ui.config.world;
  world.profile = world.profile || {};
  world.state_dynamics = world.state_dynamics || {};
  host.innerHTML = "";

  const syncAll = () => {
    markDirty();
    if (typeof renderSettings === "function") renderSettings();
  };

  const countText = () => {
    const bondCount = Array.isArray(world.profile.bonds) ? world.profile.bonds.length : 0;
    const levelCount = Array.isArray(world.profile.levels) ? world.profile.levels.length : 0;
    const sleepLabel = world.profile.consolidate_enabled === false ? "关闭" : "启用";
    return `睡眠整理：${sleepLabel} · 关系类型 ${bondCount} 种 · 亲密分级 ${levelCount} 档`;
  };

  // 1. 顶栏总控卡
  const master = el("div", "card contact-rules-master");
  const bar = el("div", "agent-cfg-bar");
  const barLeft = el("div", "agent-tool-topbar-left");
  barLeft.appendChild(el("span", "ui-tool-label", "启用用户画像系统"));
  const summaryPill = el("span", "agent-count-pill", countText());
  const bento = el(
    "div",
    `contact-rules-bento${world.profile.enabled === false ? " is-disabled" : ""}`,
  );
  barLeft.appendChild(
    uiSwitchControl(world.profile.enabled !== false, (value) => {
      world.profile.enabled = !!value;
      bento.classList.toggle("is-disabled", world.profile.enabled === false);
      summaryPill.textContent = countText();
      syncAll();
    }),
  );
  barLeft.appendChild(summaryPill);
  bar.appendChild(barLeft);
  bar.appendChild(el("span", "muted", "修改规则后请点击页面右上角「保存」生效"));
  master.appendChild(bar);
  host.appendChild(master);

  // 2. 核心规则 5 张同构模块卡片（2 列 Bento，想念整行 4 列）
  // 2.1 睡眠记忆整理
  const sleepCard = buildContactRuleCard({
    icon: "history",
    title: "睡眠记忆整理",
    desc: "角色进入睡眠阶段后，自动将近期对话整理为长期记忆、事实与画像更新。",
    enabled: world.profile.consolidate_enabled !== false,
    onToggle: (value) => {
      world.profile.consolidate_enabled = value;
      summaryPill.textContent = countText();
      syncAll();
    },
  });
  const sleepParams = el("div", "contact-rule-params");
  appendRuleNumberFields(
    sleepParams,
    world.profile,
    [
      ["首次整理延迟（分钟）", "sleep_consolidate_minutes", 20, "进入睡眠状态后等待该时长执行第一次整理。", "1", 1],
      ["二次补整理（分钟，0=仅一次）", "sleep_consolidate_late_minutes", 300, "深度睡眠后半程补充整理；一段睡眠最多执行两次。", "1", 0],
      ["群聊摘要人数上限", "digest_limit", 5, "当前发言人附带完整画像，其余群成员按最近互动附带单行摘要。", "1", 1],
    ],
    syncAll,
  );
  sleepCard._body.appendChild(sleepParams);
  const napRow = el("div", "contact-rule-subtoggle");
  const napInfo = el("div", "contact-rule-subtoggle-info");
  napInfo.appendChild(el("strong", "", "小睡轻量整理"));
  napInfo.appendChild(
    el("span", "muted", "短时小睡期间仅提取要点并刷新人物摘要，不修改正式关系与事实条目。"),
  );
  napRow.appendChild(napInfo);
  napRow.appendChild(
    uiSwitchControl(world.profile.nap_consolidate !== false, (value) => {
      world.profile.nap_consolidate = !!value;
      syncAll();
    }),
  );
  sleepCard._body.appendChild(napRow);
  bento.appendChild(sleepCard);

  // 2.2 角色个人待办约定
  const todoCard = buildContactRuleCard({
    icon: "file_text",
    title: "角色个人待办约定",
    desc: "记录角色自己承诺或计划完成的小事（如稍后发送照片），并在后续互动中寻找机会兑现。",
    enabled: world.state_dynamics.own_topic_enabled !== false,
    onToggle: (value) => {
      world.state_dynamics.own_topic_enabled = value;
      syncAll();
    },
  });
  const todoParams = el("div", "contact-rule-params");
  appendRuleNumberFields(
    todoParams,
    world.state_dynamics,
    [
      ["待办约定同时持有上限", "own_topic_max", 2, "限制角色同时挂起的个人待办数量，保持自然交流。", "1", 0],
      ["单条待办保留天数", "own_topic_days", 3, "超过保留天数后自动过期清理。", "1", 0],
    ],
    syncAll,
  );
  todoCard._body.appendChild(todoParams);
  todoCard._body.appendChild(
    el(
      "p",
      "hint-line",
      "待办内容会在对话与事件期间自动触发提醒，兑现或超时后自动清理，无需手工维护列表。",
    ),
  );
  bento.appendChild(todoCard);

  // 2.3 想念积累与主动联系（跨整行 4 列参数）
  const missCard = buildContactRuleCard({
    icon: "send",
    title: "想念积累与主动联系",
    desc: "到达想念阈值后由角色自主决定是否私聊或群聊联系对方；关闭右侧开关则仅写入提示词不主动外发。",
    enabled: world.profile.miss_push_enabled !== false,
    switchLabel: "主动联系",
    keepBodyActive: true,
    fullWidth: true,
    onToggle: (value) => {
      world.profile.miss_push_enabled = value;
      syncAll();
    },
  });
  const missParams = el("div", "contact-rule-params cols-4");
  appendRuleNumberFields(
    missParams,
    world.profile,
    [
      ["每分钟基础增长率", "miss_growth_per_min", 0.0006, "未互动时每分钟增长幅度，越大越容易产生想念。", "0.0001", 0],
      ["孤独感加成系数", "miss_loneliness_weight", 0.8, "实际倍率 = 1 + 系数 × 当前孤独感（默认 0.8）。", "0.1", 0],
      ["触发提示想念阈值", "miss_threshold", 0.6, "想念值达到该阈值时写入提示词提醒角色。", "0.05", 0],
      ["提示词最多列举人数", "miss_limit", 3, "按想念值从高到低取前若干名写入上下文。", "1", 0],
      ["最低触发档位下标", "miss_min_level", 3, "亲密分级列表下标（从 0 起算），低于该档位不积累想念。", "1", 0],
      ["互动后冷却下限（分钟）", "miss_cooldown_min_minutes", 45, "互动结束后随机冷却区间的最短等待时长。", "5", 0],
      ["互动后冷却上限（分钟）", "miss_cooldown_max_minutes", 240, "随机冷却区间的最长等待时长（不低于下限）。", "5", 0],
    ],
    syncAll,
  );
  missCard._body.appendChild(missParams);
  bento.appendChild(missCard);

  // 2.4 主动了解画像字段
  const askCard = buildContactRuleCard({
    icon: "search",
    title: "主动了解画像字段",
    desc: "当亲密档位达标且好奇心较高时，在自然对话中适时询问尚未记录的画像信息。",
    enabled: world.profile.ask_about_enabled !== false,
    onToggle: (value) => {
      world.profile.ask_about_enabled = value;
      syncAll();
    },
  });
  const askParams = el("div", "contact-rule-params");
  appendRuleNumberFields(
    askParams,
    world.profile,
    [
      ["最低亲密档位下标", "ask_about_min_level", 3, "分级列表下标（从 0 起算），避免对初识联系人唐突打探。", "1", 0],
      ["每日全会话询问上限", "ask_about_daily_max", 3, "整个会话组每天累计最多主动了解的字段数。", "1", 0],
      ["同人询问间隔（小时）", "ask_about_person_gap_hours", 24, "对同一位联系人两次主动询问之间至少间隔该时长。", "1", 0],
      ["同字段冷却（天）", "ask_about_cooldown_days", 7, "已尝试询问过的字段在冷却期内不再重复提及。", "1", 0],
    ],
    syncAll,
  );
  askCard._body.appendChild(askParams);
  askCard._body.appendChild(
    textareaField(
      "待主动了解的画像字段（每行一项）",
      (
        world.profile.ask_about_fields || ["性别", "生日", "年龄", "爱吃的东西", "所在地"]
      ).join("\n"),
      (value) => {
        world.profile.ask_about_fields = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
        syncAll();
      },
      {
        rows: 3,
        hint: "留空表示停用字段询问；已在联系人事实档案中记录的项目不会重复询问。",
      },
    ),
  );
  bento.appendChild(askCard);

  // 2.5 负面事件记录与称呼限制
  const grudgeCard = buildContactRuleCard({
    icon: "sliders",
    title: "负面事件记录与称呼限制",
    desc: "当联系人失约或未兑现重要承诺时记录短期负面事件，在到期或和解前临时下调亲密档位。",
    enabled: world.profile.grudge_enabled !== false,
    onToggle: (value) => {
      world.profile.grudge_enabled = value;
      syncAll();
    },
  });
  const grudgeParams = el("div", "contact-rule-params");
  appendRuleNumberFields(
    grudgeParams,
    world.profile,
    [
      ["单条记录保留天数", "grudge_days", 7, "到期后自动淡化消除，并转为长期记忆存档。", "1", 0],
      ["同时生效记录上限", "grudge_max", 2, "全会话组同时保留上限；同一联系人最多生效一条。", "1", 0],
      ["每日新增上限", "grudge_daily_max", 1, "限制单日内触发记录的最大次数。", "1", 0],
      ["生效期亲密档位下调", "grudge_level_drop", 1, "仅在与该联系人对话时临时降低生效档位，不改好感与关系。", "1", 0],
    ],
    syncAll,
  );
  grudgeCard._body.appendChild(grudgeParams);
  grudgeCard._body.appendChild(
    textareaField(
      "称呼黑名单（每行一项）",
      (world.profile.call_name_blacklist || []).join("\n"),
      (value) => {
        world.profile.call_name_blacklist = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
        syncAll();
      },
      {
        rows: 3,
        hint: "命中黑名单的称呼将被直接拦截，角色不会使用该称呼。",
      },
    ),
  );
  bento.appendChild(grudgeCard);
  host.appendChild(bento);

  // 3. 关系类型与亲密度分级独立卡片（双子页签切换，告别嵌套折叠）
  const schemaCard = el("div", "card contact-rules-schema");
  const schemaHead = el("div", "contact-schema-head");
  const schemaTitleWrap = el("div", "contact-schema-titlewrap");
  schemaTitleWrap.appendChild(el("h2", "", "关系类型与亲密度分级表"));
  schemaTitleWrap.appendChild(
    el(
      "p",
      "hint-line",
      "配置正式关系槽位、新联系人默认关系以及各好感度档位的称呼与受限动作。",
    ),
  );
  schemaHead.appendChild(schemaTitleWrap);

  const schemaSeg = el("div", "seg");
  const bondsTabBtn = el("button", "seg-item", "");
  bondsTabBtn.type = "button";
  bondsTabBtn.dataset.schemaTab = "bonds";
  const levelsTabBtn = el("button", "seg-item", "");
  levelsTabBtn.type = "button";
  levelsTabBtn.dataset.schemaTab = "levels";
  schemaSeg.appendChild(bondsTabBtn);
  schemaSeg.appendChild(levelsTabBtn);
  schemaHead.appendChild(schemaSeg);
  schemaCard.appendChild(schemaHead);

  const schemaBody = el("div", "contact-schema-body");
  schemaCard.appendChild(schemaBody);

  const updateSchemaMeta = () => {
    const bondLen = Array.isArray(world.profile.bonds) ? world.profile.bonds.length : 0;
    const levelLen = Array.isArray(world.profile.levels) ? world.profile.levels.length : 0;
    bondsTabBtn.textContent = `关系类型 (${bondLen})`;
    levelsTabBtn.textContent = `亲密度分级 (${levelLen})`;
    summaryPill.textContent = countText();
  };

  const paintSchemaTab = () => {
    const tab = ui.contactsSchemaTab === "levels" ? "levels" : "bonds";
    ui.contactsSchemaTab = tab;
    bondsTabBtn.classList.toggle("on", tab === "bonds");
    levelsTabBtn.classList.toggle("on", tab === "levels");
    updateSchemaMeta();
    schemaBody.innerHTML = "";
    const onChanged = () => {
      updateSchemaMeta();
      syncAll();
    };
    schemaBody.appendChild(
      tab === "levels"
        ? levelsEditor(world, { onChange: onChanged })
        : bondsEditor(world, { onChange: onChanged }),
    );
  };

  schemaSeg.addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-schema-tab]");
    if (!btn) return;
    ui.contactsSchemaTab = btn.dataset.schemaTab || "bonds";
    paintSchemaTab();
  });

  paintSchemaTab();
  host.appendChild(schemaCard);
}

async function contactAction(node) {
  const act = node.dataset.act;
  const session = $("contacts-session") ? $("contacts-session").value : "";
  const userId = ui.contactUser;
  if (!session || !userId) return;
  try {
    if (act === "bond-add") {
      const selects = node.parentElement.querySelectorAll("select");
      const type = selects[0] ? selects[0].value : "";
      const asserted = selects[1] ? selects[1].value : "她的判断";
      await apiPost("profile/bond", {
        session,
        user_id: userId,
        action: "note",
        type,
        asserted_by: asserted,
      });
    } else if (act === "bond-close") {
      await apiPost("profile/bond", { session, user_id: userId, action: "close", id: node.dataset.id });
    } else if (act === "bond-accept") {
      await apiPost("profile/bond", {
        session,
        user_id: userId,
        action: "accept",
        id: node.dataset.id,
        policy: "replace",
      });
    } else if (act === "bond-delete") {
      await apiPost("profile/bond", { session, user_id: userId, action: "delete", id: node.dataset.id });
    } else if (act === "fact-add") {
      const box = node.closest(".contact-inline-form") || node.parentElement;
      const kind = box.querySelector("select").value;
      const input = box.querySelector("input");
      if (!input.value.trim()) throw new Error("请先填写事实内容");
      await apiPost("profile/fact", {
        session,
        user_id: userId,
        action: "add",
        kind,
        text: input.value.trim(),
      });
    } else if (act === "fact-pin") {
      await apiPost("profile/fact", {
        session,
        user_id: userId,
        action: "update",
        id: node.dataset.id,
        pinned: node.dataset.pinned === "1",
      });
    } else if (act === "fact-delete") {
      await apiPost("profile/fact", { session, user_id: userId, action: "delete", id: node.dataset.id });
    } else if (act === "affinity-save") {
      const box = node.closest(".contact-inline") || node.parentElement;
      const slider = box.querySelector("input[type=range]");
      await apiPost("profile/affinity", {
        session,
        user_id: userId,
        value: Number(slider.value),
        reason: "管理员手动调整",
      });
    } else if (act === "grudge-add") {
      const box = node.closest(".contact-inline-form") || node.parentElement;
      const input = box.querySelector("[data-act=grudge-text]");
      const reason = (input && input.value.trim()) || "";
      if (!reason) {
        toast("请先填写负面事件事由");
        return;
      }
      await apiPost("profile/grudge", { session, user_id: userId, action: "add", reason });
    } else if (act === "grudge-resolve") {
      await apiPost("profile/grudge", { session, user_id: userId, action: "resolve" });
    } else if (act === "grudge-delete") {
      await apiPost("profile/grudge", { session, user_id: userId, action: "delete" });
    } else if (act === "fields-save") {
      const box = node.closest(".contact-fields-form") || node.parentElement;
      await apiPost("profile/person", {
        session,
        user_id: userId,
        call_me: box.querySelector("[data-act=field-call-me]").value,
        call_him: box.querySelector("[data-act=field-call-him]").value,
        note: box.querySelector("[data-act=field-note]").value,
        digest: box.querySelector("[data-act=field-digest]").value,
      });
    } else if (act === "person-forget") {
      // 沙箱 iframe 内屏蔽原生弹窗，统一使用异步 confirmDialog
      const sure = await confirmDialog({
        title: "移除联系人档案",
        message: "将永久删除该联系人的画像、事实记录、关系与好感日志，且不可撤销。",
        confirmText: "确认移除",
      });
      if (!sure) return;
      await apiPost("profile/forget", { session, user_id: userId });
      ui.contactUser = "";
    } else {
      return;
    }
    toast("已保存更新");
    await loadContacts();
  } catch (error) {
    toast(error.message || "操作失败");
  }
}

/* ================================================================== */
/* 记忆库 v2：记忆档案、会话摘要、知识卡与记忆规则                         */
/* ================================================================== */

const MEMORY_TYPE_META = {
  scene: { label: "场景", cls: "mem-type-scene" },
  interaction: { label: "互动", cls: "mem-type-interaction" },
  relation: { label: "关系", cls: "mem-type-relation" },
  inner: { label: "内心", cls: "mem-type-inner" },
  event: { label: "事件", cls: "mem-type-event" },
};

const MEMORY_SCOPE_LABELS = {
  node: "限定地点",
  group: "当前会话",
  persona: "同人格共享",
  group_persona: "会话+人格",
  global: "全局共享",
};

const MEMORY_TYPE_CHOICES = [
  { value: "scene", label: "场景（某地点的经历）" },
  { value: "interaction", label: "互动（对话与交往记录）" },
  { value: "relation", label: "关系（对联系人的印象）" },
  { value: "inner", label: "内心（角色自身想法）" },
  { value: "event", label: "事件（具体发生的事）" },
];

const MEMORY_SCOPE_CHOICES = [
  { value: "", label: "遵循全局默认作用域" },
  { value: "node", label: "仅限当前地点召回" },
  { value: "group", label: "当前会话内召回" },
  { value: "persona", label: "同人格跨会话共享" },
  { value: "group_persona", label: "当前会话 + 该人格" },
  { value: "global", label: "全部会话共享" },
];

/** 按当前激活的记忆子页签刷新对应数据源。 */
function refreshMemoriesPage() {
  const pane = ui.memoryPane || "list";
  if (pane === "summaries") loadMemorySummaries();
  else if (pane === "knowledge") renderMemoryKnowledgePanel(true);
  else if (pane === "rules") renderMemoryRulesPanel();
  else if (pane === "trace") loadMemoryRecallTraces();
  else loadMemories();
}

/** 切换记忆库子页签：记忆档案 / 会话摘要 / 知识卡 / 记忆规则 / 召回追踪。 */
function showMemoryPane(name, forceRefresh = false) {
  const allowed = ["list", "summaries", "knowledge", "rules", "trace"];
  const pane = allowed.includes(name) ? name : "list";
  ui.memoryPane = pane;
  document.querySelectorAll("#memory-seg button[data-seg]").forEach((btn) => {
    btn.classList.toggle("on", btn.dataset.seg === pane);
  });
  allowed.forEach((key) => {
    const elPane = $(`memory-pane-${key}`);
    if (elPane) elPane.classList.toggle("hidden", key !== pane);
  });
  if (pane === "summaries") loadMemorySummaries();
  else if (pane === "knowledge") renderMemoryKnowledgePanel(forceRefresh);
  else if (pane === "rules") renderMemoryRulesPanel();
  else if (pane === "trace") {
    if (forceRefresh || !Array.isArray(ui.memoryTraceItems) || !ui.memoryTraceItems.length) {
      loadMemoryRecallTraces();
    } else {
      renderMemoryRecallTraces({
        traces: ui.memoryTraceItems,
        semantic_ready: ui.memoryTraceSemanticReady,
      });
    }
  }
  else if (forceRefresh || !ui.memoryStats) loadMemories();
}

function updateMemorySelectionBar() {
  const selectedCount = (ui.memorySelection && ui.memorySelection.size) || 0;
  const countEl = $("memory-sel-count");
  if (countEl) {
    countEl.textContent = selectedCount ? `已选中 ${selectedCount} 条` : "未选中";
  }
  const delBtn = $("memory-delete-selected");
  if (delBtn) delBtn.disabled = selectedCount === 0;
}

function renderMemoryStatsCards(stats, items) {
  const box = $("memory-stats");
  if (!box) return;
  box.innerHTML = "";
  const total = num(stats && stats.total, items.length);
  const worldLimit = positiveNum(
    ui.config && ui.config.world && ui.config.world.memory && ui.config.world.memory.memory_limit,
    1000,
  );
  const gistCount = items.filter((m) => m.tier === "gist").length;
  const gistPct = items.length ? Math.round((gistCount / items.length) * 100) : 0;

  // 卡 1：总量与容量
  const capCard = el("div", "memory-kpi-card");
  capCard.appendChild(el("span", "memory-kpi-label", "记忆总量"));
  capCard.appendChild(el("div", "memory-kpi-val", `${total} 条`));
  const capBar = el("div", "memory-kpi-bar");
  const capFill = el("div", "memory-kpi-fill");
  capFill.style.width = `${Math.min(100, Math.round((total / worldLimit) * 100))}%`;
  capBar.appendChild(capFill);
  capCard.appendChild(capBar);
  capCard.appendChild(el("span", "memory-kpi-sub", `容量配额 ${total} / ${worldLimit} 条`));
  box.appendChild(capCard);

  // 卡 2：今日动态
  const todayCard = el("div", "memory-kpi-card");
  todayCard.appendChild(el("span", "memory-kpi-label", "今日活跃"));
  todayCard.appendChild(
    el("div", "memory-kpi-val", `+${num(stats && stats.today_added, 0)} / 召回 ${num(stats && stats.today_recalled, 0)}`),
  );
  todayCard.appendChild(el("span", "memory-kpi-sub", "当日新增条数与上下文命中召回次数"));
  box.appendChild(todayCard);

  // 卡 3：平均权重与整理比例
  const weightCard = el("div", "memory-kpi-card");
  weightCard.appendChild(el("span", "memory-kpi-label", "平均权重与整理"));
  weightCard.appendChild(el("div", "memory-kpi-val", String(stats && stats.avg_weight !== undefined ? stats.avg_weight : "0.00")));
  weightCard.appendChild(el("span", "memory-kpi-sub", `已整理为要点 ${gistCount} 条（占比 ${gistPct}%）`));
  box.appendChild(weightCard);

  // 卡 4：分类分布
  const distCard = el("div", "memory-kpi-card");
  distCard.appendChild(el("span", "memory-kpi-label", "类型分布"));
  const distPills = el("div", "memory-dist-pills");
  const byType = (stats && stats.by_type) || {};
  Object.entries(MEMORY_TYPE_META).forEach(([key, meta]) => {
    distPills.appendChild(el("span", `pill ${meta.cls}`, `${meta.label} ${num(byType[key], 0)}`));
  });
  distCard.appendChild(distPills);
  box.appendChild(distCard);
}

function renderMemoryList() {
  const list = $("memory-list");
  const pager = $("memory-pager");
  if (!list) return;

  const items = Array.isArray(ui.memoryItems) ? ui.memoryItems : [];
  const tierFilter = ui.memoryTierFilter || "all";
  const sortMode = ui.memorySort || "recent";
  const keyword = ($("memory-keyword") ? $("memory-keyword").value : "").trim().toLowerCase();

  const filtered = items
    .filter((m) => {
      if (tierFilter === "gist" && m.tier !== "gist") return false;
      if (tierFilter === "raw" && m.tier === "gist") return false;
      if (!keyword) return true;
      return (
        String(m.content || "").toLowerCase().includes(keyword) ||
        String(m.context || "").toLowerCase().includes(keyword) ||
        String(m.emotion || "").toLowerCase().includes(keyword) ||
        String(m.node_id || "").toLowerCase().includes(keyword)
      );
    })
    .slice()
    .sort((a, b) => {
      if (sortMode === "weight") return (Number(b.weight) || 0) - (Number(a.weight) || 0);
      if (sortMode === "recall") return (Number(b.recall_count) || 0) - (Number(a.recall_count) || 0);
      return (Number(b.created_at) || 0) - (Number(a.created_at) || 0);
    });

  const shownLimit = Math.max(30, Number(ui.memoryShown) || 30);
  const visible = filtered.slice(0, shownLimit);

  list.innerHTML = "";
  if (!visible.length) {
    list.appendChild(
      el(
        "p",
        "ui-empty-note",
        items.length ? "没有符合当前筛选条件的记忆条目。" : "当前会话暂无记忆档案。",
      ),
    );
  } else {
    visible.forEach((memory) => {
      const card = el("div", "memory-card selectable");
      const checked = ui.memorySelection && ui.memorySelection.has(Number(memory.id));
      if (checked) card.classList.add("checked", "selected");

      card.appendChild(rowCheckbox(card, memory.id, "memorySelection"));

      const body = el("div", "memory-card-body");
      const badges = el("div", "memory-card-badges");
      const tMeta = MEMORY_TYPE_META[memory.type] || { label: memory.type || "其他", cls: "" };
      badges.appendChild(el("span", `pill ${tMeta.cls}`, tMeta.label));
      badges.appendChild(
        el(
          "span",
          `pill${memory.tier === "gist" ? " pill-bond" : ""}`,
          memory.tier === "gist" ? "已整理要点" : "原始记录",
        ),
      );
      if (memory.pinned) badges.appendChild(el("span", "pill pill-claim", "置顶"));
      badges.appendChild(
        el("span", "pill", MEMORY_SCOPE_LABELS[memory.scope] || memory.scope || "默认作用域"),
      );
      if (memory.node_id) badges.appendChild(el("span", "pill", memory.node_id));
      if (memory.emotion) badges.appendChild(el("span", "pill", memory.emotion));
      badges.appendChild(el("span", "memory-card-stamp", `${memoryStamp(memory.created_at)} · #${memory.id}`));
      body.appendChild(badges);

      body.appendChild(el("div", "memory-card-content", memory.content || ""));

      if (String(memory.context || "").trim()) {
        body.appendChild(
          el("div", "memory-card-context", `整理前原文：${String(memory.context).slice(0, 120)}`),
        );
      }

      const foot = el("div", "memory-card-foot");
      const wVal = Math.max(0, Math.min(1, Number(memory.weight) || 0));
      const wWrap = el("div", "memory-weight-wrap");
      wWrap.appendChild(el("span", "muted", `权重 ${wVal.toFixed(2)}`));
      const wBar = el("div", "memory-weight-bar");
      const wFill = el("div", "memory-weight-fill");
      wFill.style.width = `${Math.round(wVal * 100)}%`;
      wBar.appendChild(wFill);
      wWrap.appendChild(wBar);
      foot.appendChild(wWrap);
      foot.appendChild(el("span", "muted", `召回 ${Number(memory.recall_count) || 0} 次`));
      body.appendChild(foot);
      card.appendChild(body);

      const ops = el("div", "memory-card-ops");
      const moreBtn = el("button", "ghost tiny", "详情");
      moreBtn.type = "button";
      moreBtn.addEventListener("click", () => openMemoryDetail(memory));
      const editBtn = el("button", "ghost tiny", "编辑");
      editBtn.type = "button";
      editBtn.addEventListener("click", () => openMemoryDialog(memory));
      const delBtn = el("button", "ghost danger tiny", "删除");
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: "删除记忆档案",
          message: `确定永久删除这条记忆吗？删除后将无法召回：\n${memory.content}`,
          confirmText: "确认删除",
        });
        if (!ok) return;
        await apiPost("memories/delete", { id: memory.id });
        loadMemories();
      });
      ops.appendChild(moreBtn);
      ops.appendChild(editBtn);
      ops.appendChild(delBtn);
      card.appendChild(ops);

      list.appendChild(card);
    });
  }

  if (pager) {
    pager.innerHTML = "";
    if (filtered.length) {
      pager.appendChild(el("span", "muted", `当前显示 ${visible.length} / 匹配 ${filtered.length} 条`));
      if (visible.length < filtered.length) {
        const more = el(
          "button",
          "ghost small",
          `加载更多（剩余 ${filtered.length - visible.length} 条）`,
        );
        more.type = "button";
        more.addEventListener("click", () => {
          ui.memoryShown = shownLimit + 30;
          renderMemoryList();
        });
        pager.appendChild(more);
      }
    }
  }
  updateMemorySelectionBar();
}

async function loadMemories() {
  const list = $("memory-list");
  if (!list) return;
  list.innerHTML = "<p class='muted'>加载中…</p>";
  ui.memorySelection = new Set();
  updateMemorySelectionBar();
  try {
    const session = $("memory-session") ? $("memory-session").value : "";
    const params = {
      session,
      node_id: $("memory-node") ? $("memory-node").value : "",
      type: $("memory-type") ? $("memory-type").value : "",
      scope: $("memory-scope") ? $("memory-scope").value : "",
      q: $("memory-keyword") ? $("memory-keyword").value : "",
    };
    const [data, stats] = await Promise.all([
      apiGet("memories", params),
      apiGet("memories/stats", { session }),
    ]);

    ui.memoryItems = data.memories || [];
    ui.memoryStats = stats || {};
    ui.memoryShown = 30;
    ui.memoryServerQuery = String(params.q || "").trim();

    // 同步顶部上次整理状态胶囊
    const noteHost = $("memory-consolidate-note");
    if (noteHost) {
      noteHost.innerHTML = "";
      try {
        const logs = await apiGet("logs", { session, type: "consolidate", limit: 1 });
        const rows = logs.events || [];
        const text = rows.length
          ? `上次整理：${rows[0].text || "已完成"}`
          : "上次整理：尚未执行（睡后约 20 分钟自动触发）";
        noteHost.appendChild(el("span", "agent-count-pill", text));
      } catch (error) {
        noteHost.appendChild(el("span", "agent-count-pill is-off", "上次整理状态未知"));
      }
    }

    renderMemoryStatsCards(ui.memoryStats, ui.memoryItems);
    renderMemoryList();
  } catch (error) {
    list.innerHTML = "";
    list.appendChild(el("p", "muted", error.message || "加载记忆失败"));
  }
}

async function addMemory() {
  const session = $("memory-session") ? $("memory-session").value : "";
  if (!session) {
    toast("请先选择会话");
    return;
  }
  openMemoryDialog(null, {
    session_id: session,
    node_id: ($("memory-node") && $("memory-node").value) || "",
    type: ($("memory-type") && $("memory-type").value) || "scene",
    scope: ($("memory-scope") && $("memory-scope").value) || "",
    weight: 0.6,
  });
}

/** 记忆新增/编辑宽敞弹窗（memory 为空表示新增）。 */
function openMemoryDialog(memory, preset = {}) {
  const base = memory || preset;
  const editing = Boolean(memory);
  openCustomDialog({
    title: editing ? `编辑记忆 #${memory.id}` : "新增记忆档案",
    hint: "记忆按「会话 + 人格 + 地点」参与召回；描述清晰的对象、事实与角色感受效果最佳。",
    confirmText: editing ? "保存修改" : "添加记忆",
    onSubmit: async (state) => {
      const content = String(state.content.value || "").trim();
      if (!content) throw new Error("请填写记忆正文内容");
      const payload = {
        content,
        type: state.type.value || "scene",
        scope: state.scope.value || "",
        node_id: state.node_id.value || "",
        weight: Math.max(0, Math.min(1, num(state.weight.value, 0.6))),
        emotion: String(state.emotion.value || "").trim(),
      };
      if (editing) {
        payload.id = memory.id;
        // 保持后端作用域防护：编辑时留空表示沿用原作用域，避免被清为空串导致无法召回
        if (!payload.scope) payload.scope = memory.scope || "";
        await apiPost("memories/update", payload);
      } else {
        if (!base.session_id) throw new Error("请先选择会话");
        await apiPost("memories/create", { session_id: base.session_id, ...payload });
      }
      toast(editing ? "记忆已更新" : "记忆已添加");
      loadMemories();
      return true;
    },
    build: (body, state) => {
      const contentArea = document.createElement("textarea");
      contentArea.rows = 4;
      contentArea.placeholder = "例如：小李最近加班较晚，提到很想休息，我叮嘱他注意身体";
      contentArea.value = base.content || "";
      state.content = contentArea;
      body.appendChild(
        schemaDialogField("记忆正文", contentArea, "将以该表述写入长期记忆，建议单句精炼完整。", true),
      );

      const grid = el("div", "schema-modal-grid");
      const typeSel = document.createElement("select");
      MEMORY_TYPE_CHOICES.forEach((opt) => typeSel.appendChild(option(opt.value, opt.label)));
      typeSel.value = base.type || "scene";
      state.type = typeSel;
      grid.appendChild(schemaDialogField("记忆类型", typeSel));

      const scopeSel = document.createElement("select");
      MEMORY_SCOPE_CHOICES.forEach((opt) => scopeSel.appendChild(option(opt.value, opt.label)));
      scopeSel.value = base.scope || "";
      state.scope = scopeSel;
      grid.appendChild(schemaDialogField("召回作用域", scopeSel));

      const nodeSel = document.createElement("select");
      nodeSel.appendChild(option("", "不限地点（任意地点均可召回）"));
      nodes().forEach((n) => nodeSel.appendChild(option(n.id, n.name || n.id)));
      nodeSel.value = base.node_id || "";
      state.node_id = nodeSel;
      grid.appendChild(schemaDialogField("关联地点", nodeSel));

      const weightInput = el("input");
      weightInput.type = "number";
      weightInput.step = "0.05";
      weightInput.min = "0";
      weightInput.max = "1";
      weightInput.value = String(base.weight ?? 0.6);
      state.weight = weightInput;
      grid.appendChild(schemaDialogField("权重 (0 ~ 1)", weightInput, "权重越高越容易优先进入上下文。"));

      const emotionInput = el("input");
      emotionInput.placeholder = "例如：开心 / 关切 / 遗憾（选填）";
      emotionInput.value = base.emotion || "";
      state.emotion = emotionInput;
      grid.appendChild(schemaDialogField("情绪标签", emotionInput, "用于提示角色回忆此事时的语气基调。", true));

      body.appendChild(grid);
    },
  });
}

/** 渲染记忆库「会话摘要」子页签：按会话直接浏览、编辑或清空早期对话摘要。 */
async function loadMemorySummaries() {
  const host = $("memory-summaries-panel");
  if (!host) return;
  const session = ($("memory-session") && $("memory-session").value) || ui.session || "";
  if (!session) {
    host.innerHTML = "";
    host.appendChild(el("p", "ui-empty-note", "请先在顶部选择一个会话后再查看会话摘要。"));
    return;
  }
  host.innerHTML = "<p class='muted'>正在加载会话摘要…</p>";
  try {
    const data = await apiGet("state", { session });
    const rows = Array.isArray(data.chat_summaries) ? data.chat_summaries : [];
    host.innerHTML = "";
    if (!rows.length) {
      host.appendChild(
        el("p", "ui-empty-note", "当前会话暂无历史对话摘要；当对话记录达到压缩上限后会自动生成。"),
      );
      return;
    }
    rows.forEach((row, index) => {
      const targetKey = String(row.session || index);
      const card = el("div", "card memory-summary-card");
      const head = el("div", "memory-summary-head");
      const titleWrap = el("div", "memory-summary-title");
      titleWrap.appendChild(el("h3", "", row.label || row.session || `摘要 #${index + 1}`));
      if (row.session) titleWrap.appendChild(el("span", "contact-qq-badge", row.session));
      head.appendChild(titleWrap);

      const textArea = document.createElement("textarea");
      textArea.rows = 5;
      textArea.value = row.text || "";
      const countBadge = el("span", "agent-count-pill", `${textArea.value.length} 字`);
      textArea.addEventListener("input", () => {
        countBadge.textContent = `${textArea.value.length} 字`;
      });
      head.appendChild(countBadge);
      card.appendChild(head);

      card.appendChild(textArea);

      const ops = el("div", "memory-summary-ops");
      const saveBtn = el("button", "primary small", "保存摘要");
      saveBtn.type = "button";
      saveBtn.addEventListener("click", async () => {
        saveBtn.disabled = true;
        try {
          await apiPost("summaries/save", { session, target: targetKey, text: textArea.value.trim() });
          toast("会话摘要已更新", "ok");
        } catch (error) {
          toast(`保存失败：${error.message || error}`, "danger");
        } finally {
          saveBtn.disabled = false;
        }
      });
      const clearBtn = el("button", "ghost danger small", "清空摘要");
      clearBtn.type = "button";
      clearBtn.addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: "清空该会话摘要",
          message: `确定清空「${row.label || targetKey}」的历史摘要吗？清空后下一轮将不再注入该段摘要。`,
          confirmText: "确认清空",
        });
        if (!ok) return;
        await apiPost("summaries/save", { session, target: targetKey, text: "" });
        toast("已清空该段摘要", "ok");
        loadMemorySummaries();
      });
      ops.appendChild(clearBtn);
      ops.appendChild(saveBtn);
      card.appendChild(ops);

      host.appendChild(card);
    });
  } catch (error) {
    host.innerHTML = `<p class='muted'>读取会话摘要失败：${error.message || error}</p>`;
  }
}

const MEMORY_KNOWLEDGE_PAGE_SIZE = 50;

/** 渲染记忆库「知识卡」子页签：承接知识卡搜索、分页与批量清理能力。 */
function renderMemoryKnowledgePanel(forceReload = false) {
  const host = $("memory-knowledge-panel");
  if (!host) return;
  if (!forceReload && host.dataset.mounted === "1") return;
  host.dataset.mounted = "1";
  host.innerHTML = "";

  const state = { q: "", offset: 0, total: 0, items: [], selected: new Set(), loading: false };
  const card = el("div", "card memory-knowledge-shell");

  const head = el("div", "memory-knowledge-bar");
  const search = document.createElement("input");
  search.type = "search";
  search.id = "knowledge-card-search";
  search.className = "ui-filter-search";
  search.placeholder = "搜索知识卡主题、摘要或关键词（回车查询）";

  const countText = el("span", "agent-count-pill", "读取中…");
  const removeBtn = el("button", "danger ghost small", "删除选中");
  removeBtn.type = "button";
  removeBtn.id = "knowledge-card-delete";
  removeBtn.disabled = true;

  head.appendChild(search);
  head.appendChild(countText);
  head.appendChild(removeBtn);
  card.appendChild(head);

  const list = el("div", "memory-knowledge-list");
  list.id = "knowledge-card-list";
  card.appendChild(list);

  const pager = el("div", "memory-pager");
  const prevBtn = el("button", "ghost small", "上一页");
  prevBtn.type = "button";
  prevBtn.disabled = true;
  const nextBtn = el("button", "ghost small", "下一页");
  nextBtn.type = "button";
  nextBtn.disabled = true;
  pager.appendChild(prevBtn);
  pager.appendChild(nextBtn);
  card.appendChild(pager);

  host.appendChild(card);

  const renderRows = () => {
    list.innerHTML = "";
    prevBtn.disabled = state.offset <= 0;
    nextBtn.disabled = state.offset + MEMORY_KNOWLEDGE_PAGE_SIZE >= state.total;
    removeBtn.disabled = state.selected.size === 0;
    countText.textContent = state.total
      ? `共 ${state.total} 张 · 第 ${state.offset + 1}–${Math.min(state.total, state.offset + state.items.length)} 张`
      : "暂无知识卡";

    if (!state.items.length) {
      list.appendChild(
        el("p", "ui-empty-note", "暂无知识卡；角色通过工具检索并整理记录的知识点将沉淀在此处。"),
      );
      return;
    }

    state.items.forEach((item) => {
      const row = el("div", "memory-knowledge-card");
      const pick = document.createElement("input");
      pick.type = "checkbox";
      pick.className = "row-check";
      pick.checked = state.selected.has(item.id);
      pick.addEventListener("change", () => {
        if (pick.checked) state.selected.add(item.id);
        else state.selected.delete(item.id);
        row.classList.toggle("selected", pick.checked);
        removeBtn.disabled = state.selected.size === 0;
      });
      row.appendChild(pick);

      const main = el("div", "memory-knowledge-main");
      const titleRow = el("div", "memory-knowledge-head");
      titleRow.appendChild(el("strong", "", String(item.subject || "未命名主题")));
      titleRow.appendChild(
        el("span", "pill pill-bond", `置信度 ${Math.round(num(item.confidence) * 100)}%`),
      );
      const status = String(item.status || "active");
      if (status !== "active") {
        titleRow.appendChild(el("span", "pill badge-bad", status === "expired" ? "已过期" : status));
      }
      main.appendChild(titleRow);

      const summary = String(item.summary || "").trim();
      if (summary) main.appendChild(el("p", "memory-knowledge-summary", summary));

      const meta = [];
      const keywords = Array.isArray(item.keywords) ? item.keywords.filter(Boolean) : [];
      if (keywords.length) meta.push(`关键词：${keywords.join(" / ")}`);
      const created = num(item.created_at);
      if (created > 0) meta.push(`记录于 ${formatStamp(created)}`);
      meta.push(`累计使用 ${num(item.use_count)} 次`);
      main.appendChild(el("div", "memory-knowledge-meta", meta.join(" · ")));

      row.appendChild(main);
      list.appendChild(row);
    });
  };

  const load = async () => {
    if (state.loading) return;
    state.loading = true;
    countText.textContent = "加载中…";
    try {
      const params = { limit: MEMORY_KNOWLEDGE_PAGE_SIZE, offset: state.offset };
      if (state.q) params.q = state.q;
      const data = await apiGet("knowledge/cards", params);
      if (!data || data.ok === false) {
        throw new Error((data && data.error) || "读取失败");
      }
      state.items = Array.isArray(data.items) ? data.items : [];
      state.total = num(data.total);
      if (!state.items.length && state.offset > 0) {
        state.offset = 0;
        state.loading = false;
        return load();
      }
      state.selected.clear();
      renderRows();
    } catch (error) {
      list.innerHTML = "";
      list.appendChild(el("p", "muted", `读取知识卡失败：${error.message || error}`));
      countText.textContent = "读取异常";
    } finally {
      state.loading = false;
    }
  };

  search.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    state.q = String(search.value || "").trim();
    state.offset = 0;
    load();
  });
  search.addEventListener("input", () => {
    if (!String(search.value || "").trim() && state.q) {
      state.q = "";
      state.offset = 0;
      load();
    }
  });
  prevBtn.addEventListener("click", () => {
    if (state.offset <= 0) return;
    state.offset = Math.max(0, state.offset - MEMORY_KNOWLEDGE_PAGE_SIZE);
    load();
  });
  nextBtn.addEventListener("click", () => {
    if (state.offset + MEMORY_KNOWLEDGE_PAGE_SIZE >= state.total) return;
    state.offset += MEMORY_KNOWLEDGE_PAGE_SIZE;
    load();
  });
  removeBtn.addEventListener("click", async () => {
    const ids = Array.from(state.selected);
    if (!ids.length) return;
    const sure = await confirmDialog({
      title: "删除选中知识卡",
      message: `确定永久删除已选中的 ${ids.length} 张知识卡吗？删除后角色将不再保留这部分检索摘要，且不可撤销。`,
      confirmText: "确认删除",
    });
    if (!sure) return;
    removeBtn.disabled = true;
    try {
      const result = await apiPost("knowledge/cards/delete", { ids });
      if (!result || result.ok === false) throw new Error((result && result.error) || "删除失败");
      toast(`已删除 ${num(result.deleted)} 张知识卡`);
      state.selected.clear();
      await load();
    } catch (error) {
      toast(`删除失败：${error.message || error}`, "danger");
    } finally {
      removeBtn.disabled = state.selected.size === 0;
    }
  });

  load();
}

/** 渲染记忆库「记忆规则」子页签：沿用同构 Bento 卡片承载作用域、对话总结、容量淘汰与睡眠梦境配置。 */
function renderMemoryRulesPanel() {
  const host = $("memory-rules-panel");
  if (!host || !ui.config || !ui.config.world) return;
  const world = ui.config.world;
  world.memory = world.memory || {};
  world.dream = world.dream || {};
  host.innerHTML = "";

  const syncAll = () => {
    markDirty();
    if (ui.memoryStats) renderMemoryStatsCards(ui.memoryStats, ui.memoryItems || []);
    if (typeof renderSettings === "function") renderSettings();
  };

  const scopeLabel = () => {
    const mode = world.memory_scope_mode || "group_persona";
    const found =
      typeof SCOPE_MODES_MEMORY !== "undefined"
        ? SCOPE_MODES_MEMORY.find((s) => s.key === mode)
        : null;
    return found ? found.label : mode;
  };

  const summaryText = () =>
    `作用域：${scopeLabel()} · 容量上限 ${positiveNum(world.memory.memory_limit, 1000)} 条 · 梦境：${
      world.dream.enabled !== false ? "开启" : "关闭"
    }`;

  // 1. 顶部摘要栏
  const master = el("div", "card contact-rules-master");
  const bar = el("div", "agent-cfg-bar");
  const barLeft = el("div", "agent-tool-topbar-left");
  barLeft.appendChild(el("span", "ui-tool-label", "对话自动总结"));
  const summaryPill = el("span", "agent-count-pill", summaryText());
  barLeft.appendChild(
    uiSwitchControl(world.memory.dialogue_summary !== false, (value) => {
      world.memory.dialogue_summary = !!value;
      summaryPill.textContent = summaryText();
      renderMemoryRulesPanel();
      syncAll();
    }),
  );
  barLeft.appendChild(summaryPill);
  bar.appendChild(barLeft);
  bar.appendChild(el("span", "muted", "修改规则后请点击页面右上角「保存」生效"));
  master.appendChild(bar);
  host.appendChild(master);

  // 2. 同构规则卡片组
  const bento = el("div", "contact-rules-bento");

  // 2.1 作用域、冲突策略与容量上限
  const scopeCard = buildContactRuleCard({
    icon: "map",
    title: "作用域与容量淘汰",
    desc: "控制记忆召回边界、同地点冲突裁决以及每会话最大保留条数。",
    enabled: true,
  });
  const scopeParams = el("div", "contact-rule-params");
  const scopeChoices =
    typeof SCOPE_MODES_MEMORY !== "undefined"
      ? SCOPE_MODES_MEMORY
      : [{ key: "group_persona", label: "群 + 人格" }];
  scopeParams.appendChild(
    selectField(
      "默认记忆作用域",
      world.memory_scope_mode || "group_persona",
      scopeChoices,
      (value) => {
        world.memory_scope_mode = value;
        summaryPill.textContent = summaryText();
        syncAll();
      },
      { hint: "决定新生成记忆的默认共享范围。" },
    ),
  );
  scopeParams.appendChild(
    selectField(
      "冲突记忆处理策略",
      world.memory_conflict_policy || "newest",
      [
        { key: "newest", label: "以最新记忆为准" },
        { key: "highest_weight", label: "保留权重更高项" },
        { key: "skip_conflict", label: "保留既有旧记忆" },
      ],
      (value) => {
        world.memory_conflict_policy = value;
        syncAll();
      },
      { hint: "同地点出现相互矛盾记忆时的覆盖规则。" },
    ),
  );
  scopeParams.appendChild(
    inputField(
      "单会话记忆容量上限（条）",
      positiveNum(world.memory.memory_limit, 1000),
      (value) => {
        world.memory.memory_limit = positiveNum(value, 1000);
        summaryPill.textContent = summaryText();
        syncAll();
      },
      {
        hint: "超限后按「重复 → 噪声 → 久未召回」淘汰，置顶项保留。",
        type: "number",
        min: 1,
        step: 1,
      },
    ),
  );
  scopeCard._body.appendChild(scopeParams);
  bento.appendChild(scopeCard);

  // 2.2 对话自动总结参数
  const summaryCard = buildContactRuleCard({
    icon: "file_text",
    title: "对话自动总结",
    desc: "将积累的群聊或私聊片段交给模型归纳为角色视角记忆，关闭则聊天内容不自动入库。",
    enabled: world.memory.dialogue_summary !== false,
    onToggle: (value) => {
      world.memory.dialogue_summary = !!value;
      summaryPill.textContent = summaryText();
      renderMemoryRulesPanel();
      syncAll();
    },
  });
  const summaryParams = el("div", "contact-rule-params");
  appendRuleNumberFields(
    summaryParams,
    world.memory,
    [
      ["累计消息触发条数", "summary_trigger_messages", 10, "同一段对话累计达该条数时触发一次总结。", "1", 1],
      ["对话静默分段（分钟，0=不按时间）", "summary_idle_minutes", 30, "停止发言超过该时长即视为本段结束并归纳记忆。", "1", 0],
      ["单条总结字数上限", "summary_max_chars", 60, "约束总结精简度，避免挤占上下文预算。", "1", 10],
    ],
    syncAll,
  );
  summaryCard._body.appendChild(summaryParams);

  const moveRow = el("div", "contact-rule-subtoggle");
  const moveInfo = el("div", "contact-rule-subtoggle-info");
  moveInfo.appendChild(el("strong", "", "切换地点时自动总结"));
  moveInfo.appendChild(
    el("span", "muted", "离开当前地点前，将该处尚未归纳的对话内容总结存档，再次返回时可想起。"),
  );
  moveRow.appendChild(moveInfo);
  moveRow.appendChild(
    uiSwitchControl(world.memory.summary_on_move !== false, (value) => {
      world.memory.summary_on_move = !!value;
      syncAll();
    }),
  );
  summaryCard._body.appendChild(moveRow);
  bento.appendChild(summaryCard);

  // 2.3 睡眠梦境生成（跨整行）
  const dreamCard = buildContactRuleCard({
    icon: "sparkles",
    title: "睡眠梦境生成",
    desc: "睡眠整理期间可附带生成一条低权重（0.25）梦境记忆；梦境不作为现实事实或关系依据。",
    enabled: world.dream.enabled !== false,
    fullWidth: true,
    onToggle: (value) => {
      world.dream.enabled = !!value;
      summaryPill.textContent = summaryText();
      syncAll();
    },
  });
  const dreamParams = el("div", "contact-rule-params");
  appendRuleNumberFields(
    dreamParams,
    world.dream,
    [
      ["睡眠生成梦境概率 (0 ~ 1)", "chance", 0.3, "每次睡眠整理后按该概率决定是否伴随生成一条梦境；0 表示仅整理不做梦。", "0.05", 0, 1],
    ],
    syncAll,
  );
  dreamCard._body.appendChild(dreamParams);
  bento.appendChild(dreamCard);

  host.appendChild(bento);
}

/* ---------------- 记忆召回追踪（双路 + 2跳联想 + 聚类 + 最终 Prompt） ---------------- */

const MEMORY_TRACE_SOURCE_META = {
  reply: { label: "被动回复", cls: "is-reply" },
  followup: { label: "续说追问", cls: "is-followup" },
  proactive: { label: "主动开口", cls: "is-proactive" },
  plan: { label: "自主计划", cls: "is-plan" },
  reminisce: { label: "主动回忆", cls: "is-reminisce" },
};

const MEMORY_TRACE_ORIGIN_META = {
  hop1: { label: "1跳锚点", cls: "is-hop1" },
  hop2: { label: "2跳联想", cls: "is-hop2" },
  path_a: { label: "路A补位", cls: "is-path-a" },
};

const MEMORY_TRACE_MODE_META = {
  assoc_2hop: { label: "双路 + 2跳联想", cls: "is-ok" },
  sql_only: { label: "仅 SQL 路径 A", cls: "is-muted" },
  empty_scope: { label: "作用域为空", cls: "is-muted" },
  fallback: { label: "异常降级路径 A", cls: "is-warn" },
};

function traceSourceMeta(src) {
  const key = String(src || "").trim().toLowerCase();
  return MEMORY_TRACE_SOURCE_META[key] || { label: key || "其他调用", cls: "is-other" };
}

function traceNodeDisplay(nodeId) {
  const nid = String(nodeId || "").trim();
  if (!nid) return "未知地点";
  const found = (typeof nodes === "function" ? nodes() : []).find((n) => n && n.id === nid);
  return (found && (found.name || found.id)) || nid;
}

async function loadMemoryRecallTraces() {
  const host = $("memory-trace-panel");
  if (!host) return;
  host.innerHTML = "<p class='muted'>正在加载记忆召回追踪…</p>";
  try {
    const session = ($("memory-session") && $("memory-session").value) || "";
    const data = await apiGet("memories/recall-traces", { session, limit: 40 });
    ui.memoryTraceItems = Array.isArray(data && data.traces) ? data.traces : [];
    ui.memoryTraceSemanticReady = Boolean(data && data.semantic_ready);
    renderMemoryRecallTraces(data);
  } catch (error) {
    host.innerHTML = "";
    host.appendChild(el("p", "muted", error.message || "加载召回追踪失败"));
  }
}

function renderMemoryRecallTraces(data) {
  const host = $("memory-trace-panel");
  if (!host) return;
  const traces = Array.isArray(data && data.traces)
    ? data.traces
    : Array.isArray(ui.memoryTraceItems)
      ? ui.memoryTraceItems
      : [];
  const semanticReady = Boolean(
    data && "semantic_ready" in data ? data.semantic_ready : ui.memoryTraceSemanticReady,
  );
  const srcFilter = ui.memoryTraceSourceFilter || "all";
  const filtered =
    srcFilter === "all"
      ? traces
      : traces.filter((row) => String((row && row.source) || "").trim().toLowerCase() === srcFilter);

  host.innerHTML = "";

  // 顶部状态条 + 来源筛选 + 操作
  const bar = el("div", "card mem-trace-toolbar");
  const topRow = el("div", "mem-trace-toolbar-top");
  const statusGroup = el("div", "mem-trace-status-group");
  statusGroup.appendChild(
    el(
      "span",
      `agent-count-pill ${semanticReady ? "is-ok" : "is-off"}`,
      semanticReady ? "双路 + 2跳联想就绪" : "当前仅 SQL 路径 A（未启用向量）",
    ),
  );
  statusGroup.appendChild(
    el("span", "agent-count-pill", `已记录 ${traces.length} 轮（仅当前进程内存）`),
  );
  topRow.appendChild(statusGroup);

  const actions = el("div", "toolbar");
  const refreshBtn = el("button", "ghost tiny", "刷新追踪");
  refreshBtn.type = "button";
  refreshBtn.addEventListener("click", () => loadMemoryRecallTraces());
  const clearBtn = el("button", "ghost danger tiny", "清空追踪");
  clearBtn.type = "button";
  clearBtn.disabled = traces.length === 0;
  clearBtn.addEventListener("click", async () => {
    const session = ($("memory-session") && $("memory-session").value) || "";
    const ok = await confirmDialog({
      title: "清空记忆召回追踪",
      message: session
        ? `仅清空会话「${session}」的内存追踪记录（不影响已存记忆）。`
        : "将清空所有会话的内存追踪记录（不影响已存记忆）。",
      confirmText: "确认清空",
    });
    if (!ok) return;
    await apiPost("memories/recall-traces/clear", { session });
    ui.memoryTraceItems = [];
    ui.memoryTraceSelectedId = 0;
    toast("已清空召回追踪");
    loadMemoryRecallTraces();
  });
  actions.append(refreshBtn, clearBtn);
  topRow.appendChild(actions);
  bar.appendChild(topRow);

  const filterPills = el("div", "ui-filter-pills mem-trace-filters");
  [
    { id: "all", label: `全部 (${traces.length})` },
    { id: "reply", label: "被动回复" },
    { id: "followup", label: "续说追问" },
    { id: "proactive", label: "主动开口" },
    { id: "plan", label: "自主计划" },
    { id: "reminisce", label: "主动回忆" },
  ].forEach((opt) => {
    const btn = el("button", `ui-filter-pill${srcFilter === opt.id ? " active" : ""}`, opt.label);
    btn.type = "button";
    btn.addEventListener("click", () => {
      ui.memoryTraceSourceFilter = opt.id;
      renderMemoryRecallTraces({ traces, semantic_ready: semanticReady });
    });
    filterPills.appendChild(btn);
  });
  bar.appendChild(filterPills);
  host.appendChild(bar);

  if (!filtered.length) {
    const empty = el("div", "card mem-trace-empty");
    empty.appendChild(el("h3", "", traces.length ? "当前筛选下暂无召回记录" : "还没有捕获到记忆召回记录"));
    empty.appendChild(
      el(
        "p",
        "muted",
        "当角色进行回复、续说、主动开口或执行自主计划时，每轮的路径 A（SQL）、第 1 跳语义锚点、第 2 跳橡皮筋扩散以及最终送入大模型的记忆文本都会实时记录在这里。",
      ),
    );
    host.appendChild(empty);
    return;
  }

  let selected = filtered.find((row) => Number(row.id) === Number(ui.memoryTraceSelectedId));
  if (!selected) {
    selected = filtered[0];
    ui.memoryTraceSelectedId = Number(selected.id || 0);
  }

  const grid = el("div", "mem-trace-grid");
  const listCol = el("div", "card mem-trace-list");
  filtered.forEach((row) => {
    const itemBtn = el(
      "button",
      `mem-trace-list-item${Number(row.id) === Number(selected.id) ? " on" : ""}`,
    );
    itemBtn.type = "button";
    itemBtn.addEventListener("click", () => {
      ui.memoryTraceSelectedId = Number(row.id || 0);
      renderMemoryRecallTraces({ traces, semantic_ready: semanticReady });
    });
    const head = el("div", "mem-trace-item-head");
    const smeta = traceSourceMeta(row.source);
    head.appendChild(el("span", `mem-trace-badge ${smeta.cls}`, smeta.label));
    head.appendChild(el("span", "muted", formatClock(row.ts) || `#${row.id}`));
    itemBtn.appendChild(head);

    const qText = String(row.query || "").trim() || "（无检索词 · 仅规则路召回）";
    itemBtn.appendChild(el("div", "mem-trace-item-query", qText));

    const pathALen = (row.path_a || []).length;
    const hop1Pass = (row.hop1 || []).filter((x) => x && x.passed_threshold).length;
    const hop2Len = (row.hop2 || []).length;
    const finalLen = (row.final_items || []).length;
    itemBtn.appendChild(
      el(
        "div",
        "mem-trace-item-funnel",
        `路A ${pathALen} · 1跳过阈 ${hop1Pass} · 2跳拉回 ${hop2Len} · 最终 ${finalLen}`,
      ),
    );
    listCol.appendChild(itemBtn);
  });

  const detailCol = el("div", "mem-trace-detail");
  detailCol.appendChild(buildMemoryTraceDetail(selected));
  grid.append(listCol, detailCol);
  host.appendChild(grid);
}

function buildMemoryTraceDetail(trace) {
  const wrap = el("div", "mem-trace-detail-stack");
  const smeta = traceSourceMeta(trace.source);
  const mmeta = MEMORY_TRACE_MODE_META[trace.mode] || { label: trace.mode || "未知", cls: "is-muted" };

  // 1. 上下文概览
  const ctxCard = el("div", "card mem-trace-card");
  const ctxHead = el("div", "mem-trace-card-head");
  const titleWrap = el("div", "mem-trace-card-title");
  titleWrap.appendChild(el("span", `mem-trace-badge ${smeta.cls}`, smeta.label));
  titleWrap.appendChild(el("span", `mem-trace-mode-pill ${mmeta.cls}`, mmeta.label));
  if (trace.fallback_reason) {
    titleWrap.appendChild(el("span", "muted", `(${trace.fallback_reason})`));
  }
  ctxHead.appendChild(titleWrap);
  ctxHead.appendChild(el("span", "muted", `${formatClock(trace.ts)} · 轮次 #${trace.id}`));
  ctxCard.appendChild(ctxHead);

  const metaGrid = el("div", "mem-trace-meta-grid");
  [
    ["会话", trace.session_id || "—"],
    ["所在地点", traceNodeDisplay(trace.node_id)],
    ["关注对象", trace.focus_user || "（无指定）"],
    ["召回配额", `limit=${trace.limit || 5} · 候选池 ${trace.pool_size || 0} 条`],
  ].forEach(([label, val]) => {
    const box = el("div", "mem-trace-meta-cell");
    box.appendChild(el("span", "muted", label));
    box.appendChild(el("strong", "", String(val)));
    metaGrid.appendChild(box);
  });
  ctxCard.appendChild(metaGrid);

  const queryBox = el("div", "mem-trace-query-box");
  queryBox.appendChild(el("span", "muted", "检索 Query："));
  queryBox.appendChild(el("code", "", trace.query || "（空）"));
  ctxCard.appendChild(queryBox);
  wrap.appendChild(ctxCard);

  // 2. 最终给大模型的记忆原文
  const promptCard = el("div", "card mem-trace-card mem-trace-prompt-card");
  const promptHead = el("div", "mem-trace-card-head");
  promptHead.appendChild(el("h3", "", `最终送入大模型的记忆（${(trace.final_items || []).length} 条）`));
  const copyBtn = el("button", "ghost tiny", "复制原文");
  copyBtn.type = "button";
  copyBtn.addEventListener("click", () => copyText(trace.prompt_text || ""));
  promptHead.appendChild(copyBtn);
  promptCard.appendChild(promptHead);

  const finalTags = el("div", "mem-trace-final-tags");
  (trace.final_items || []).forEach((item) => {
    const ometa = MEMORY_TRACE_ORIGIN_META[item.origin] || MEMORY_TRACE_ORIGIN_META.path_a;
    const chip = el("div", "mem-trace-final-chip");
    chip.appendChild(el("span", `mem-trace-origin ${ometa.cls}`, ometa.label));
    if (item.latest_in_chain) {
      chip.appendChild(el("span", "mem-trace-latest-pill", "最新进展"));
    }
    const stamp = memoryStamp(item.created_at);
    chip.appendChild(
      el(
        "span",
        "mem-trace-chip-text",
        `#${item.id}${stamp ? ` [${stamp}]` : ""} ${item.content}`,
      ),
    );
    finalTags.appendChild(chip);
  });
  if ((trace.final_items || []).length) {
    promptCard.appendChild(finalTags);
  }
  const pre = el("pre", "mem-trace-pre", trace.prompt_text || "");
  promptCard.appendChild(pre);
  wrap.appendChild(promptCard);

  // 3. 路径 A（SQL 规则路）
  const pathACard = el("div", "card mem-trace-card");
  const pathARows = Array.isArray(trace.path_a) ? trace.path_a : [];
  const pathAHead = el("div", "mem-trace-card-head");
  pathAHead.appendChild(el("h3", "", `路径 A · SQL 规则/权重路（${pathARows.length} 条）`));
  pathAHead.appendChild(el("span", "muted", "按地点 + 人物 + 权重 + 衰减打分"));
  pathACard.appendChild(pathAHead);
  if (!pathARows.length) {
    pathACard.appendChild(el("p", "muted", "路径 A 本轮未命中候选记忆。"));
  } else {
    const list = el("div", "mem-trace-rows");
    pathARows.forEach((item) => {
      const row = el("div", "mem-trace-row");
      const meta = el("div", "mem-trace-row-meta");
      meta.appendChild(el("span", "mem-trace-id", `#${item.id}`));
      meta.appendChild(el("span", "pill tiny", `分 ${Number(item.score || 0).toFixed(3)}`));
      meta.appendChild(el("span", "pill tiny", `重 ${Number(item.weight || 0).toFixed(2)}`));
      if (item.node_id) meta.appendChild(el("span", "muted", traceNodeDisplay(item.node_id)));
      const st = memoryStamp(item.created_at);
      if (st) meta.appendChild(el("span", "muted", st));
      row.appendChild(meta);
      row.appendChild(el("div", "mem-trace-row-text", item.content || ""));
      list.appendChild(row);
    });
    pathACard.appendChild(list);
  }
  wrap.appendChild(pathACard);

  // 4. 第 1 跳（语义锚点）
  const hop1Card = el("div", "card mem-trace-card");
  const hop1Rows = Array.isArray(trace.hop1) ? trace.hop1 : [];
  const hop1Head = el("div", "mem-trace-card-head");
  hop1Head.appendChild(el("h3", "", `第 1 跳 · 语义锚点打分（展示 ${hop1Rows.length} 条）`));
  hop1Head.appendChild(el("span", "muted", "sim_q ≥ 0.38 过阈，前 3 条作 Seed 种子"));
  hop1Card.appendChild(hop1Head);
  if (!hop1Rows.length) {
    hop1Card.appendChild(el("p", "muted", "本轮未执行向量第 1 跳（无检索词或向量未就绪）。"));
  } else {
    const list = el("div", "mem-trace-rows");
    hop1Rows.forEach((item) => {
      const row = el("div", `mem-trace-row${item.is_seed ? " is-seed" : ""}`);
      const meta = el("div", "mem-trace-row-meta");
      meta.appendChild(el("span", "mem-trace-id", `#${item.id}`));
      if (item.is_seed) meta.appendChild(el("span", "mem-trace-badge is-seed", "Seed 锚点"));
      else if (item.passed_threshold) meta.appendChild(el("span", "mem-trace-badge is-pass", "过阈"));
      else meta.appendChild(el("span", "mem-trace-badge is-muted", "未过阈"));
      meta.appendChild(el("span", "pill tiny", `sim_q=${Number(item.sim_q || 0).toFixed(3)}`));
      meta.appendChild(el("span", "pill tiny", `综合=${Number(item.hop1_score || 0).toFixed(3)}`));
      meta.appendChild(
        el(
          "span",
          "muted",
          `新鲜度 ${Number(item.recency || 0).toFixed(2)} · 上下文 ${Number(item.ctx_bonus || 0).toFixed(2)}${item.in_path_a ? " · 含于路A" : " · 跨房捞回"}`,
        ),
      );
      row.appendChild(meta);
      row.appendChild(el("div", "mem-trace-row-text", item.content || ""));
      list.appendChild(row);
    });
    hop1Card.appendChild(list);
  }
  wrap.appendChild(hop1Card);

  // 5. 第 2 跳（橡皮筋联想扩散） + 时间线聚类
  const hop2Card = el("div", "card mem-trace-card");
  const hop2Rows = Array.isArray(trace.hop2) ? trace.hop2 : [];
  const nearRows = Array.isArray(trace.hop2_near_miss) ? trace.hop2_near_miss : [];
  const clusters = Array.isArray(trace.clusters) ? trace.clusters : [];
  const hop2Head = el("div", "mem-trace-card-head");
  hop2Head.appendChild(el("h3", "", `第 2 跳 · 橡皮筋联想扩散（命中 ${hop2Rows.length} 条）`));
  hop2Head.appendChild(el("span", "muted", "与 Seed s_sim ≥ 0.55 且被原 query q_sim ≥ 0.35 拉住"));
  hop2Card.appendChild(hop2Head);
  if (!hop2Rows.length) {
    hop2Card.appendChild(el("p", "muted", "第 2 跳未拉回新的关联记忆。"));
  } else {
    const list = el("div", "mem-trace-rows");
    hop2Rows.forEach((edge) => {
      const row = el("div", "mem-trace-row is-hop2");
      const meta = el("div", "mem-trace-row-meta");
      meta.appendChild(el("span", "mem-trace-origin is-hop2", `Seed #${edge.seed_id} → #${edge.target_id}`));
      meta.appendChild(el("span", "pill tiny", `s_sim=${Number(edge.s_sim || 0).toFixed(3)}`));
      meta.appendChild(el("span", "pill tiny", `q_sim=${Number(edge.q_sim || 0).toFixed(3)}`));
      meta.appendChild(el("span", "pill tiny", `关联分=${Number(edge.assoc_score || 0).toFixed(3)}`));
      row.appendChild(meta);
      row.appendChild(el("div", "mem-trace-row-sub muted", `种子：${edge.seed_content || ""}`));
      row.appendChild(el("div", "mem-trace-row-text", `拉回：${edge.target_content || ""}`));
      list.appendChild(row);
    });
    hop2Card.appendChild(list);
  }

  if (nearRows.length) {
    const det = document.createElement("details");
    det.className = "mem-trace-near-miss";
    det.appendChild(el("summary", "", `差一点被 2 跳阈值挡住的近邻（${nearRows.length} 条，供调参参考）`));
    const nearList = el("div", "mem-trace-rows");
    nearRows.forEach((edge) => {
      const row = el("div", "mem-trace-row");
      const meta = el("div", "mem-trace-row-meta");
      meta.appendChild(el("span", "mem-trace-badge is-muted", `未入选：${edge.reason || ""}`));
      meta.appendChild(el("span", "pill tiny", `Seed #${edge.seed_id} → #${edge.target_id}`));
      meta.appendChild(el("span", "pill tiny", `s_sim=${Number(edge.s_sim || 0).toFixed(3)}`));
      meta.appendChild(el("span", "pill tiny", `q_sim=${Number(edge.q_sim || 0).toFixed(3)}`));
      row.appendChild(meta);
      row.appendChild(el("div", "mem-trace-row-text", edge.target_content || ""));
      nearList.appendChild(row);
    });
    det.appendChild(nearList);
    hop2Card.appendChild(det);
  }

  if (clusters.length) {
    const clusWrap = el("div", "mem-trace-clusters");
    clusWrap.appendChild(el("h4", "", `时间线聚类分组（共 ${clusters.length} 组 · 聚类阈值 0.55）`));
    clusters.forEach((grp, idx) => {
      const box = el("div", "mem-trace-cluster-group");
      box.appendChild(el("div", "mem-trace-cluster-title muted", `时间线簇 ${idx + 1}（${grp.length} 条）`));
      grp.forEach((item) => {
        const line = el("div", "mem-trace-cluster-line");
        const ometa = MEMORY_TRACE_ORIGIN_META[item.origin] || MEMORY_TRACE_ORIGIN_META.path_a;
        line.appendChild(el("span", `mem-trace-origin ${ometa.cls}`, ometa.label));
        const st = memoryStamp(item.created_at);
        line.appendChild(
          el("span", "", `#${item.id}${st ? ` [${st}]` : ""} ${item.content || ""}`),
        );
        if (item.latest_in_chain) {
          line.appendChild(el("span", "mem-trace-latest-pill", "最新进展"));
        }
        box.appendChild(line);
      });
      clusWrap.appendChild(box);
    });
    hop2Card.appendChild(clusWrap);
  }

  wrap.appendChild(hop2Card);
  return wrap;
}

