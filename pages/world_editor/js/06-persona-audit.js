/* ==================== 改动历史 ==================== */
/* ==================== 人设体检 ==================== */

/* ==================== 测评 ==================== */

function openEvalModal(rounds) {
  const modal = $("eval-modal");
  if (!modal) return;
  ui.evalRounds = rounds || [];
  if ($("eval-modal-hint")) {
    $("eval-modal-hint").textContent =
      `下面 ${ui.evalRounds.length} 轮就是要问的问题。确认没问题再点「开始跑」——`
      + "它带着完整提示词（人设 + 声音样例 + 状态 + 画像）走真实调用，但**不写任何状态**，"
      + "跑多少遍都不会改动她的世界数据。";
  }
  if ($("eval-status")) $("eval-status").textContent = "";
  renderEvalQuestions();
  modal.classList.remove("hidden");
}

function closeEvalModal() {
  const modal = $("eval-modal");
  if (modal) modal.classList.add("hidden");
}

function renderEvalQuestions() {
  const box = $("eval-body");
  if (!box) return;
  box.innerHTML = "";
  ui.evalRounds.forEach((item, index) => {
    const card = el("div", "eval-card");
    const head = el("div", "eval-card-head");
    head.appendChild(el("span", "review-tag", item.scene || `第 ${index + 1} 轮`));
    head.appendChild(el("span", "muted", `第 ${index + 1} 轮`));
    card.appendChild(head);
    card.appendChild(el("div", "eval-user", `用户：${item.user_text}`));
    if (item.watch) card.appendChild(el("div", "muted eval-note", `看什么：${item.watch}`));
    if (item.taboo) card.appendChild(el("div", "muted eval-note", `禁忌：${item.taboo}`));
    box.appendChild(card);
  });
}

function renderEvalResults(data) {
  const box = $("eval-body");
  if (!box) return;
  box.innerHTML = "";
  (data.results || []).forEach((item) => {
    const card = el("div", "eval-card");
    const head = el("div", "eval-card-head");
    head.appendChild(el("span", "review-tag", item.scene || `第 ${item.index} 轮`));
    head.appendChild(el("span", "muted", `第 ${item.index} 轮`));
    if ((item.actions || []).length) {
      head.appendChild(el("span", "muted", `动作：${item.actions.join("、")}`));
    }
    card.appendChild(head);
    card.appendChild(el("div", "eval-user", `用户：${item.user_text}`));
    if (item.error) {
      card.appendChild(el("div", "eval-error", `这一轮挂了：${item.error}`));
    } else if ((item.reply || []).length) {
      (item.reply || []).forEach((text) => {
        card.appendChild(el("div", "eval-reply", text));
      });
    } else {
      card.appendChild(el("div", "muted", "她这一轮没说活（只做了动作，或者保持安静）"));
    }
    if (item.reasoning && Object.keys(item.reasoning).length) {
      const details = el("details", "eval-reason");
      details.appendChild(el("summary", "", "她的判断"));
      details.appendChild(
        el(
          "div",
          "muted",
          Object.entries(item.reasoning)
            .map(([key, value]) => `${key}：${value}`)
            .join("\n"),
        ),
      );
      card.appendChild(details);
    }
    if (item.watch) card.appendChild(el("div", "muted eval-note", `看什么：${item.watch}`));
    if (item.taboo) card.appendChild(el("div", "muted eval-note", `禁忌：${item.taboo}`));
    box.appendChild(card);
  });
}

async function runEvalNow() {
  if (!(ui.evalRounds || []).length) return;
  const sessionId = $("status-session") ? $("status-session").value : "";
  const concurrency = Number($("eval-concurrency").value || 3);
  const providerId = $("eval-provider") ? $("eval-provider").value.trim() : "";
  const button = $("eval-run");
  button.disabled = true;
  if ($("eval-status")) {
    $("eval-status").textContent =
      `跑着呢：${ui.evalRounds.length} 轮，并发 ${concurrency}…（真实调用，会花点时间）`;
  }
  try {
    const data = await apiPost("eval-run", {
      session: sessionId,
      rounds: ui.evalRounds,
      concurrency,
      provider_id: providerId,
    });
    renderEvalResults(data);
    const failed = (data.results || []).filter((item) => item.error).length;
    if ($("eval-status")) {
      $("eval-status").textContent = failed
        ? `跑完 ${data.count} 轮，其中 ${failed} 轮出错`
        : `跑完 ${data.count} 轮`;
    }
  } catch (error) {
    if ($("eval-status")) $("eval-status").textContent = error.message || "跑失败";
  } finally {
    button.disabled = false;
  }
}

function bindEval() {
  if ($("eval-modal-close")) $("eval-modal-close").addEventListener("click", closeEvalModal);
  if ($("eval-modal-done")) $("eval-modal-done").addEventListener("click", closeEvalModal);
  if ($("eval-run")) $("eval-run").addEventListener("click", runEvalNow);
  if ($("eval-modal")) {
    $("eval-modal").addEventListener("click", (event) => {
      if (event.target === $("eval-modal")) closeEvalModal();
    });
  }
}

function openReviewModal(report, issueLines) {
  const modal = $("review-modal");
  if (!modal) return;
  ui.reviewReport = report;
  ui.reviewPicked = new Set();
  const hint = $("review-modal-hint");
  if (hint) {
    hint.textContent =
      `原文 ${report.persona_chars} 字｜${report.length_hint || ""}。`
      + "下面每条勾了才会写进角色卡，没勾的原样保留。";
  }
  const issueBox = $("review-issues");
  const changeBox = $("review-changes");
  issueBox.innerHTML = "";
  changeBox.innerHTML = "";

  const okPoints = report.ok_points || [];
  const issues = report.issues || [];
  if (okPoints.length || issues.length || (report.questions || []).length) {
    const card = el("div", "review-card");
    card.appendChild(el("div", "review-card-title", "体检结果"));
    okPoints.forEach((text) => {
      const row = el("div", "review-line ok");
      row.appendChild(el("span", "review-tag ok", "好"));
      row.appendChild(el("span", "", text));
      card.appendChild(row);
    });
    issues.forEach((item) => {
      const row = el("div", "review-line");
      row.appendChild(
        el("span", `review-tag ${item.level.includes("冲突") ? "warn" : ""}`, item.level),
      );
      const body = el("div", "review-line-body");
      body.appendChild(el("div", "", `${item.kind}：${item.detail}`));
      if (item.quote) body.appendChild(el("div", "review-quote", item.quote));
      row.appendChild(body);
      card.appendChild(row);
    });
    (report.questions || []).forEach((text) => {
      const row = el("div", "review-line");
      row.appendChild(el("span", "review-tag", "待确认"));
      row.appendChild(el("span", "", text));
      card.appendChild(row);
    });
    issueBox.appendChild(card);
  }

  function updateCount() {
    if ($("review-count")) {
      $("review-count").textContent = `已选 ${ui.reviewPicked.size} / ${
        (report.rewrite || []).length + (report.add || []).length
      } 条`;
    }
  }

  function addChangeCard(kind, item, index) {
    const value = `${kind}${index}`;
    const card = el("label", "review-card change");
    const head = el("div", "review-card-head");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.addEventListener("change", () => {
      if (box.checked) ui.reviewPicked.add(value);
      else ui.reviewPicked.delete(value);
      updateCount();
    });
    head.appendChild(box);
    head.appendChild(
      el("span", "review-tag", kind === "rewrite" ? "改写" : `新增·${item.field || "补充"}`),
    );
    if (item.why) head.appendChild(el("span", "muted", item.why));
    card.appendChild(head);
    if (kind === "rewrite") {
      card.appendChild(el("div", "review-before", item.before));
      card.appendChild(el("div", "review-arrow", "↓"));
      card.appendChild(el("div", "review-after", item.after));
    } else {
      card.appendChild(el("div", "review-after", item.text));
    }
    changeBox.appendChild(card);
  }

  (report.rewrite || []).forEach((item, index) => addChangeCard("rewrite", item, index));
  (report.add || []).forEach((item, index) => addChangeCard("add", item, index));
  if (!changeBox.children.length) {
    changeBox.appendChild(
      el("p", "muted", "模型没给出可应用的改动——上面那些是它看到的问题，可以照着改。"),
    );
  }
  updateCount();
  modal.classList.remove("hidden");
}

function closeReviewModal() {
  const modal = $("review-modal");
  if (modal) modal.classList.add("hidden");
}

async function applyReviewPicked() {
  const report = ui.reviewReport || {};
  const picked = ui.reviewPicked || new Set();
  if (!picked.size) {
    toast("一条都没勾：那就什么都不改");
    return;
  }
  const rewrite = [];
  const add = [];
  (report.rewrite || []).forEach((item, index) => {
    if (picked.has(`rewrite${index}`)) rewrite.push(item);
  });
  (report.add || []).forEach((item, index) => {
    if (picked.has(`add${index}`)) add.push(item);
  });
  try {
    const result = await apiPost("persona/apply", { rewrite, add });
    const bits = [`改了 ${(result.applied || []).length} 处`];
    if ((result.skipped || []).length) bits.push(`跳过：${result.skipped.join("；")}`);
    bits.push(`现在 ${result.chars} 字`);
    toast(bits.join("｜"));
    closeReviewModal();
    ui.config = await apiGet("config");
    renderSettings();
  } catch (error) {
    toast(error.message || "应用失败");
  }
}

function bindReview() {
  if ($("review-modal-close")) {
    $("review-modal-close").addEventListener("click", closeReviewModal);
  }
  if ($("review-modal-cancel")) {
    $("review-modal-cancel").addEventListener("click", closeReviewModal);
  }
  if ($("review-modal-apply")) {
    $("review-modal-apply").addEventListener("click", applyReviewPicked);
  }
  if ($("review-modal")) {
    $("review-modal").addEventListener("click", (event) => {
      if (event.target === $("review-modal")) closeReviewModal();
    });
  }
}

const HISTORY_BLOCK_LABELS = {
  map: "地图",
  actions: "动作",
  settings: "世界设置",
  persona: "人设",
  schedules: "日程",
  sessions: "会话",
};

function historyBlockList() {
  return Object.keys(HISTORY_BLOCK_LABELS);
}

function relativeTime(text) {
  const stamp = Date.parse(String(text || "").replace(" ", "T"));
  if (!stamp) return "";
  const minutes = Math.round((Date.now() - stamp) / 60000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  return `${Math.round(hours / 24)} 天前`;
}

async function openHistoryModal() {
  const modal = $("history-modal");
  if (!modal) return;
  ui.historySelected = ui.historySelected || "";
  ui.historyBlocks = ui.historyBlocks || new Set(historyBlockList());
  modal.classList.remove("hidden");
  await refreshHistory();
}

function closeHistoryModal() {
  const modal = $("history-modal");
  if (modal) modal.classList.add("hidden");
}

async function refreshHistory() {
  const list = $("history-list");
  if (!list) return;
  let data = {};
  try {
    data = await apiGet("history");
  } catch (error) {
    toast(error.message || "读历史失败");
    return;
  }
  const items = data.items || [];
  ui.historyItems = items;
  if ($("history-count")) {
    $("history-count").textContent = items.length
      ? `共 ${items.length} 条（上限 ${data.keep || 50}）`
      : "还没有历史";
  }
  list.innerHTML = "";
  if (!items.length) {
    list.appendChild(el("p", "muted", "还没有记录：改一次配置（保存 / 应用预设 / 生成）之后这里就会有一条。"));
    if ($("history-detail")) $("history-detail").innerHTML = "";
    return;
  }
  if (!items.some((item) => item.id === ui.historySelected)) {
    ui.historySelected = items[0].id;
  }
  items.forEach((item) => {
    const row = el("button", "history-row");
    row.type = "button";
    if (item.id === ui.historySelected) row.classList.add("active");
    const head = el("div", "history-row-head");
    head.appendChild(el("strong", "", item.created_at || item.name || item.id));
    const ago = relativeTime(item.created_at);
    if (ago) head.appendChild(el("span", "muted", ago));
    if (item.legacy) head.appendChild(el("span", "tag", "旧版备份"));
    row.appendChild(head);
    row.appendChild(
      el("span", "muted", `${item.reason || "改动"}｜${item.summary || ""}`),
    );
    row.addEventListener("click", () => {
      ui.historySelected = item.id;
      renderHistoryRows();
      loadHistoryDetail(item.id);
    });
    list.appendChild(row);
  });
  await loadHistoryDetail(ui.historySelected);
}

function renderHistoryRows() {
  const list = $("history-list");
  if (!list) return;
  Array.from(list.children).forEach((row, index) => {
    const item = (ui.historyItems || [])[index];
    if (!item) return;
    row.classList.toggle("active", item.id === ui.historySelected);
  });
}

function historyText(value) {
  return JSON.stringify(value ?? {}, null, 2);
}

function historyValueText(value) {
  if (typeof value === "string") return value;
  if (value === undefined) return "（没有）";
  return JSON.stringify(value, null, 2);
}

/**
 * 两份配置之间**改了哪几处**。
 *
 * 以前是把两边 JSON 逐行比一遍，然后把"删掉的行"和"新增的行"各列一坨——
 * 整块 settings 好几千行，根本看不出动的是哪一处。现在按**路径**递归比：
 * `persona.text`、`settings.profile.bonds[2].cap` 这样一条条列出来。
 */
function historyDiffPairs(before, after, limit = 60) {
  const rows = [];
  const push = (item) => {
    if (rows.length < limit) rows.push(item);
  };
  const walk = (left, right, path) => {
    if (rows.length >= limit) return;
    const bothArrays = Array.isArray(left) && Array.isArray(right);
    if (bothArrays) {
      const max = Math.max(left.length, right.length);
      for (let index = 0; index < max && rows.length < limit; index += 1) {
        const at = path ? `${path}[${index}]` : `[${index}]`;
        if (index >= left.length) push({ path: at, kind: "add", after: right[index] });
        else if (index >= right.length) push({ path: at, kind: "del", before: left[index] });
        else walk(left[index], right[index], at);
      }
      return;
    }
    const bothObjects =
      left && right && typeof left === "object" && typeof right === "object";
    if (bothObjects) {
      const keys = [...Object.keys(left)];
      Object.keys(right).forEach((key) => {
        if (!keys.includes(key)) keys.push(key);
      });
      keys.forEach((key) => {
        const at = path ? `${path}.${key}` : key;
        if (!(key in left)) push({ path: at, kind: "add", after: right[key] });
        else if (!(key in right)) push({ path: at, kind: "del", before: left[key] });
        else walk(left[key], right[key], at);
      });
      return;
    }
    if (JSON.stringify(left) !== JSON.stringify(right)) {
      push({ path: path || "（整块）", kind: "change", before: left, after: right });
    }
  };
  walk(before ?? {}, after ?? {}, "");
  return rows;
}

function historyBlockPayload(body, block) {
  const source = body || {};
  if (block === "schedules") return source.schedules || {};
  if (block === "sessions") return source.sessions || {};
  const world = source.world || {};
  if (block === "map") {
    return {
      zones: world.zones,
      zone_edges: world.zone_edges,
      nodes: world.nodes,
      edges: world.edges,
    };
  }
  if (block === "actions") return world.actions || {};
  if (block === "persona") return world.persona || {};
  const skip = new Set(["zones", "zone_edges", "nodes", "edges", "actions", "persona"]);
  const settings = {};
  Object.keys(world).forEach((key) => {
    if (!skip.has(key)) settings[key] = world[key];
  });
  return settings;
}

async function loadHistoryDetail(snapshotId) {
  const box = $("history-detail");
  if (!box) return;
  box.innerHTML = "";
  if (!snapshotId) return;
  let detail = {};
  try {
    detail = await apiGet("history/item", { id: snapshotId });
  } catch (error) {
    box.appendChild(el("p", "muted", error.message || "读不到这条历史"));
    return;
  }
  const head = el("div", "history-detail-head");
  head.appendChild(el("strong", "", detail.created_at || detail.id));
  head.appendChild(el("span", "muted", `｜${detail.reason || "改动"}｜${detail.summary || ""}`));
  box.appendChild(head);

  const picked = ui.historyBlocks || new Set(historyBlockList());
  const pick = el("div", "history-blocks");
  historyBlockList().forEach((key) => {
    const changed = (detail.changed || []).includes(key);
    const label = el("label", "history-block");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.checked = picked.has(key);
    input.addEventListener("change", () => {
      if (input.checked) picked.add(key);
      else picked.delete(key);
      ui.historyBlocks = picked;
    });
    label.appendChild(input);
    label.appendChild(
      el("span", changed ? "history-changed" : "", HISTORY_BLOCK_LABELS[key] || key),
    );
    if (changed) label.appendChild(el("span", "tag", "和现在不同"));
    pick.appendChild(label);
  });
  box.appendChild(pick);

  const diffs = el("div", "history-diff");
  let changedCount = 0;
  historyBlockList().forEach((key) => {
    if (!(detail.changed || []).includes(key)) return;
    changedCount += 1;
    const pairs = historyDiffPairs(
      historyBlockPayload(detail.snapshot, key),
      historyBlockPayload(detail.current, key),
    );
    const item = el("div", "history-diff-block");
    item.appendChild(
      el(
        "div",
        "history-diff-title",
        `${HISTORY_BLOCK_LABELS[key]}：${pairs.length} 处改动`,
      ),
    );
    if (!pairs.length) {
      item.appendChild(el("p", "muted", "（这一块内容相同）"));
    }
    pairs.forEach((pair) => {
      const card = el("div", "history-pair");
      const head = el("div", "history-pair-head");
      head.appendChild(el("code", "history-path", pair.path || "（整块）"));
      head.appendChild(
        el(
          "span",
          "review-tag",
          pair.kind === "add" ? "新增" : pair.kind === "del" ? "删除" : "改动",
        ),
      );
      card.appendChild(head);
      if (pair.kind !== "add") {
        card.appendChild(el("div", "review-before", historyValueText(pair.before).slice(0, 400)));
      }
      if (pair.kind !== "del") {
        card.appendChild(el("div", "review-after", historyValueText(pair.after).slice(0, 400)));
      }
      item.appendChild(card);
    });
    diffs.appendChild(item);
  });
  if (!changedCount) {
    diffs.appendChild(el("p", "muted", "这一版和现在的配置完全一样。"));
  }
  box.appendChild(diffs);

  const actions = el("div", "history-actions");
  const restore = el("button", "small primary", "恢复选中的部分");
  restore.type = "button";
  restore.addEventListener("click", () => restoreHistory(detail));
  actions.appendChild(restore);
  const remove = el("button", "small ghost danger", "删除这条");
  remove.type = "button";
  remove.disabled = Boolean(detail.legacy);
  if (detail.legacy) remove.title = "旧版备份不在这里删，请到 presets/backups 目录处理";
  remove.addEventListener("click", () => deleteHistoryItem(detail));
  actions.appendChild(remove);
  box.appendChild(actions);
}

async function restoreHistory(detail) {
  const blocks = Array.from(ui.historyBlocks || new Set(historyBlockList()));
  if (!blocks.length) {
    toast("至少选一块要恢复的内容");
    return;
  }
  const labels = blocks.map((key) => HISTORY_BLOCK_LABELS[key] || key).join("、");
  const ok = await confirmDialog({
    title: "恢复这一版？",
    message: `会把当前配置里的「${labels}」换成 ${detail.created_at} 那一版。恢复前的这一版会自动存进历史，随时能再恢复回来。`,
    confirmText: "恢复",
  });
  if (!ok) return;
  try {
    const result = await apiPost("history/restore", { id: detail.id, blocks });
    const bits = [`已恢复 ${(result.blocks || []).length} 块`];
    if ((result.warnings || []).length) bits.push(`提醒：${result.warnings.join("；")}`);
    toast(bits.join("；"));
    await loadAll();
    await refreshHistory();
  } catch (error) {
    toast(error.message || "恢复失败");
  }
}

async function deleteHistoryItem(detail) {
  const ok = await confirmDialog({
    title: "删除这条历史？",
    message: `删除后就翻不回 ${detail.created_at} 这一版了（当前配置不受影响）。`,
    confirmText: "删除",
  });
  if (!ok) return;
  try {
    await apiPost("history/delete", { id: detail.id });
    ui.historySelected = "";
    toast("已删除");
    await refreshHistory();
  } catch (error) {
    toast(error.message || "删除失败");
  }
}

async function clearHistory() {
  const ok = await confirmDialog({
    title: "清空改动历史？",
    message: "会删掉所有历史快照（早期那批 before-apply 备份不受影响）。当前配置不受影响。",
    confirmText: "清空",
  });
  if (!ok) return;
  try {
    const result = await apiPost("history/clear", {});
    ui.historySelected = "";
    toast(`已清空 ${result.removed || 0} 条`);
    await refreshHistory();
  } catch (error) {
    toast(error.message || "清空失败");
  }
}

function bindHistory() {
  if ($("history-open")) $("history-open").addEventListener("click", () => openHistoryModal());
  if ($("history-modal-close")) {
    $("history-modal-close").addEventListener("click", closeHistoryModal);
  }
  if ($("history-modal-done")) {
    $("history-modal-done").addEventListener("click", closeHistoryModal);
  }
  if ($("history-clear")) $("history-clear").addEventListener("click", clearHistory);
  if ($("history-modal")) {
    $("history-modal").addEventListener("click", (event) => {
      if (event.target === $("history-modal")) closeHistoryModal();
    });
  }
}

function openEventModal(focusId = "") {
  openEventArchiveItem(focusId);
}

function closeEventModal() {
  const modal = $("event-modal");
  if (modal) modal.classList.add("hidden");
  ui.eventModalOpen = false;
}

function renderEventModal() {
  renderEventArchive(ui.events || {});
}

/** 切事件页的四个页签：当前动态 / 事件档案 / 能力底子 / 题材与规则。 */
function showEventPane(name) {
  const keys = ["live", "archive", "abilities", "rules"];
  const key = keys.includes(name) ? name : "live";
  ui.eventPane = key;
  const seg = $("event-seg");
  if (seg && typeof seg.querySelectorAll === "function") {
    Array.from(seg.querySelectorAll("button[data-seg]")).forEach((button) => {
      button.classList.toggle("on", button.dataset.seg === key);
    });
  }
  keys.forEach((item) => {
    const pane = $(`event-pane-${item}`);
    if (pane) pane.classList.toggle("hidden", item !== key);
  });
  if (key === "abilities") {
    const data = ui.events || {};
    const abilityBox = $("status-abilities");
    const barsBox = $("event-ability-bars");
    if (abilityBox) {
      let barCtrl = null;
      const radarCtrl = renderAbilityRadar(abilityBox, data.abilities || {}, {
        animateFromZero: true,
        onHover: (k) => {
          if (barCtrl && typeof barCtrl.highlight === "function") barCtrl.highlight(k);
        },
      });
      if (barsBox) barCtrl = renderAbilityBars(barsBox, data, radarCtrl);
    }
  } else if (key === "rules") {
    renderEventRulesPanel();
  }
  return key;
}

/** 点击近期线索或跳转事件档案，自动切到「事件档案」并展开对应条目。 */
function openEventArchiveItem(threadId = "") {
  const opened = (ui.eventArchiveOpenRows = ui.eventArchiveOpenRows || new Set());
  if (threadId) opened.add(threadId);
  showEventPane("archive");
  renderEventArchive(ui.events || {});
  if (threadId) {
    const target = document.querySelector(`.event-archive-card[data-thread-id="${threadId}"]`);
    if (target && target.scrollIntoView) {
      target.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }
}

/** 事件页顶部状态条（系统开关 / 进行中状态 / 现实后遗症计数）。 */
function renderEventHead(data) {
  const head = $("event-head");
  if (!head) return;
  const info = data && typeof data === "object" ? data : {};
  const threads = Array.isArray(info.threads) ? info.threads : [];
  const active = threads.find((item) => item.is_active && item.status === "open") || null;
  const aftermaths = Array.isArray(info.aftermaths) ? info.aftermaths : [];
  const worldEvents = (ui.config && ui.config.world && ui.config.world.events) || {};
  const enabled = info.enabled !== undefined ? info.enabled !== false : worldEvents.enabled !== false;

  head.innerHTML = "";
  head.appendChild(el("span", "chip", enabled ? "事件系统：已开启" : "事件系统：已关闭"));
  head.appendChild(
    el("span", "chip", active ? `正在发生：${active.title || "一件事"}` : "当前状态：风平浪静"),
  );
  if (aftermaths.length) {
    head.appendChild(el("span", "chip", `现实后遗症：${aftermaths.length} 条生效中`));
  }
}

/** 渲染现实后遗症卡片（没有生效条目时整张隐藏）。 */
function renderEventAftermaths(data) {
  const card = $("event-aftermaths-card");
  const box = $("event-aftermaths");
  if (!card || !box) return;
  const info = data && typeof data === "object" ? data : {};
  const now = num(info.now, Date.now() / 1000);
  const items = Array.isArray(info.aftermaths) ? info.aftermaths : [];
  card.classList.toggle("hidden", !items.length);
  box.innerHTML = "";
  items.forEach((item) => {
    const chip = el("div", "event-aftermath-chip");
    chip.appendChild(el("span", "", String(item.label || "")));
    if (num(item.expires_at, 0) > now) {
      chip.appendChild(
        el("span", "event-aftermath-ttl", `余 ${eventWaitText(item.expires_at, now)}`),
      );
    }
    box.appendChild(chip);
  });
}

/** 渲染右侧能力明细进度条（支持与左侧雷达图双向悬浮联动）。 */
function renderAbilityBars(box, data, radarCtrl) {
  if (!box) return { highlight: () => {} };
  const abilities = (data && data.abilities) || {};
  const spent = (data && data.ability_spent_today) || {};
  const dayNote = $("event-ability-day-note");
  if (dayNote) {
    const dayStr = String((data && data.ability_day) || "").trim();
    dayNote.textContent = dayStr ? `统计日：${dayStr}` : "";
  }
  box.innerHTML = "";
  const rowMap = {};
  RADAR_KEYS.forEach((key) => {
    const item = abilities[key] || {};
    const val = Math.max(0, Math.min(1, num(item.value, 0)));
    const row = el("div", "event-ability-bar-row");
    row.dataset.abilityKey = key;

    const head = el("div", "event-ability-bar-head");
    head.appendChild(el("span", "event-ability-bar-title", item.label || key));
    head.appendChild(el("span", "event-ability-bar-num", val.toFixed(2)));
    row.appendChild(head);

    const track = el("div", "event-ability-track");
    const fill = el("div", "event-ability-fill");
    fill.style.width = `${Math.round(val * 100)}%`;
    track.appendChild(fill);
    row.appendChild(track);

    const subBits = [];
    if (item.hint) subBits.push(item.hint);
    const usedToday = num(spent[key], 0);
    if (usedToday > 0) subBits.push(`今日事件消耗 ${usedToday}`);
    if (subBits.length) {
      row.appendChild(el("div", "event-ability-hint", subBits.join(" · ")));
    }

    row.addEventListener("mouseenter", () => {
      if (radarCtrl && typeof radarCtrl.highlight === "function") radarCtrl.highlight(key);
    });
    row.addEventListener("mouseleave", () => {
      if (radarCtrl && typeof radarCtrl.highlight === "function") radarCtrl.highlight(null);
    });

    box.appendChild(row);
    rowMap[key] = row;
  });
  return {
    highlight: (activeKey) => {
      Object.entries(rowMap).forEach(([k, node]) => {
        node.classList.toggle("is-active", k === activeKey);
      });
    },
  };
}

/** 渲染「事件档案」页签：搜索框（保持焦点） + 状态筛选胶囊 + 可展开时间线卡片。 */
function renderEventArchive(data) {
  const host = $("event-archive-panel");
  if (!host) return;
  const info = data && typeof data === "object" ? data : {};
  const threads = Array.isArray(info.threads) ? info.threads : [];
  const now = num(info.now, Date.now() / 1000);
  const filter = (ui.eventArchiveFilter = ui.eventArchiveFilter || { query: "", filter: "all" });
  const opened = (ui.eventArchiveOpenRows = ui.eventArchiveOpenRows || new Set());

  // 首次构建搜索栏 + 容器（不销毁 input，防止输入中文时失焦）
  let listHost = host.querySelector(".event-archive-list");
  let pillsWrap = host.querySelector(".ui-filter-pills");
  if (!listHost) {
    host.innerHTML = "";
    const filterBar = el("div", "ui-filter-bar");
    const searchInput = document.createElement("input");
    searchInput.type = "search";
    searchInput.className = "ui-filter-search";
    searchInput.placeholder = "搜索事件标题、起因、地点或题材…";
    searchInput.value = filter.query || "";
    searchInput.addEventListener("input", () => {
      filter.query = searchInput.value;
      paintArchiveList();
    });
    filterBar.appendChild(searchInput);

    pillsWrap = el("div", "ui-filter-pills");
    [
      ["all", "全部"],
      ["open", "进行中"],
      ["closed", "已完结"],
      ["big", "大事件"],
    ].forEach(([key, label]) => {
      const btn = el("button", "ui-filter-pill", label);
      btn.type = "button";
      btn.dataset.filter = key;
      btn.addEventListener("click", () => {
        filter.filter = key;
        paintArchiveList();
      });
      pillsWrap.appendChild(btn);
    });
    filterBar.appendChild(pillsWrap);
    host.appendChild(filterBar);

    listHost = el("div", "event-archive-list");
    host.appendChild(listHost);
  }

  function paintArchiveList() {
    const counts = {
      all: threads.length,
      open: threads.filter((t) => t.status === "open").length,
      closed: threads.filter((t) => t.status === "closed").length,
      big: threads.filter((t) => t.tier === "big" || t.critical).length,
    };
    const labels = { all: "全部", open: "进行中", closed: "已完结", big: "大事件" };
    if (pillsWrap) {
      Array.from(pillsWrap.querySelectorAll("button")).forEach((btn) => {
        const k = btn.dataset.filter;
        btn.classList.toggle("on", filter.filter === k);
        btn.textContent = `${labels[k] || k} (${counts[k] ?? 0})`;
      });
    }

    const kw = String(filter.query || "").trim().toLowerCase();
    const matched = threads.filter((thread) => {
      if (filter.filter === "open" && thread.status !== "open") return false;
      if (filter.filter === "closed" && thread.status !== "closed") return false;
      if (filter.filter === "big" && thread.tier !== "big" && !thread.critical) return false;
      if (!kw) return true;
      const stepTxt = (thread.steps || []).map((s) => `${s.desc || ""} ${s.result || ""}`).join(" ");
      const hay = `${thread.title || ""} ${thread.hook || ""} ${thread.place_name || ""} ${thread.genre || ""} ${stepTxt}`.toLowerCase();
      return hay.includes(kw);
    });

    listHost.innerHTML = "";
    if (!threads.length) {
      listHost.appendChild(
        el("div", "ui-empty-note", "还没有经历过什么事；在「当前动态」顶部可直接投递一件。"),
      );
      return;
    }
    if (!matched.length) {
      listHost.appendChild(el("div", "ui-empty-note", "没有符合筛选条件的事件。"));
      return;
    }

    matched.forEach((thread) => {
      const meta = eventStatusMeta(thread);
      const card = document.createElement("details");
      card.className = "event-archive-card";
      card.dataset.threadId = String(thread.id || "");
      card.open = opened.has(thread.id);
      card.addEventListener("toggle", () => {
        if (card.open) opened.add(thread.id);
        else opened.delete(thread.id);
      });

      const head = document.createElement("summary");
      head.className = "event-archive-head";
      const left = el("div", "agent-item-title-row");
      left.appendChild(el("span", `agent-dot ${meta.cls === "ok" ? "ok" : meta.cls === "warn" ? "warn" : meta.cls === "run" ? "run" : ""}`));
      left.appendChild(el("span", "agent-item-title", thread.title || "一件事"));
      left.appendChild(eventBadge(meta.label, `status ${meta.cls}`));
      if (thread.tier_label) left.appendChild(eventBadge(thread.tier_label, "tier"));
      if (thread.critical) left.appendChild(eventBadge("危险", "danger"));
      head.appendChild(left);

      head.appendChild(
        el(
          "span",
          "agent-item-meta",
          [thread.place_name, `${thread.step_count || 0} 幕`, eventClockText(thread.opened_at)]
            .filter(Boolean)
            .join(" · "),
        ),
      );
      card.appendChild(head);

      const body = el("div", "event-archive-body");
      if (thread.hook) body.appendChild(el("p", "event-hook event-hook-quote", thread.hook));
      body.appendChild(eventTimeline(thread.steps));
      if (thread.line) body.appendChild(el("p", "event-history-line", `事件小结：${thread.line}`));
      if (thread.pending_followup) {
        body.appendChild(
          el(
            "p",
            "event-history-note muted",
            `待续线索：「${thread.pending_followup}」· 下一幕 ${eventWaitText(thread.next_step_at, now)}后`,
          ),
        );
      }
      if (thread.status === "closed") {
        body.appendChild(
          el("p", "event-history-note muted", `完结于 ${eventClockText(thread.closed_at || thread.updated_at)}`),
        );
      }
      const actions = el("div", "event-history-actions");
      if (thread.can_advance) {
        const advance = el("button", "ghost small", "立即推进一幕");
        advance.type = "button";
        advance.addEventListener("click", () => eventAction("advance_event", thread.id));
        actions.appendChild(advance);
      }
      if (thread.can_close) {
        const close = el("button", "danger small", "立刻完结");
        close.type = "button";
        close.addEventListener("click", () => closeEventThread(thread));
        actions.appendChild(close);
      }
      if (actions.childNodes.length) body.appendChild(actions);
      card.appendChild(body);
      listHost.appendChild(card);
    });
  }

  paintArchiveList();
}

/** 将「每小时次数」实时折算为易懂的时间间隔文本。 */
function formatEventFreqInterval(perHour) {
  const v = Number(perHour);
  if (!Number.isFinite(v) || v <= 0) return "已关闭随机触发";
  if (v === 1) return "约每 1 小时 1 次";
  if (v > 1) return `约每 ${Math.max(1, Math.round(60 / v))} 分钟 1 次`;
  const hours = 1 / v;
  if (hours < 24) return `约每 ${hours.toFixed(1).replace(/\.0$/, "")} 小时 1 次`;
  return `约每 ${(hours / 24).toFixed(1).replace(/\.0$/, "")} 天 1 次`;
}

/** 渲染「题材与规则」页签：把原本塞在全局设置里的事件开关/频率/题材权重整洁迁入。 */
function renderEventRulesPanel() {
  const host = $("event-rules-panel");
  if (!host || !ui.config || !ui.config.world) return;
  const world = ui.config.world;
  world.events = world.events || {};
  host.innerHTML = "";

  const card = el("div", "card agent-card agent-card-wide");
  card.appendChild(el("h2", "", "题材与触发规则"));

  const syncAll = () => {
    markDirty();
    renderEventHead(ui.events || {});
    if (typeof renderSettings === "function") renderSettings();
  };

  // 顶部总开关 + 当前风格徽章
  const bar = el("div", "agent-cfg-bar");
  const barLeft = el("div", "agent-tool-topbar-left");
  barLeft.appendChild(el("span", "ui-tool-label", "启用事件系统"));
  barLeft.appendChild(
    uiSwitchControl(world.events.enabled !== false, (value) => {
      world.events.enabled = !!value;
      groups.classList.toggle("is-disabled", world.events.enabled === false);
      syncAll();
    }),
  );
  const matchedPreset = EVENT_GENRE_STYLE_PRESETS.find((p) =>
    genreStyleMatches(world.events.genres, p),
  );
  barLeft.appendChild(
    el(
      "span",
      "agent-count-pill",
      matchedPreset ? `风格：${matchedPreset.label}` : "风格：自定义权重",
    ),
  );
  bar.appendChild(barLeft);

  const presetWrap = el("div", "agent-preset-bar");
  presetWrap.appendChild(el("span", "muted", "一键风格："));
  EVENT_GENRE_STYLE_PRESETS.forEach((preset) => {
    const btn = el("button", "agent-preset-btn", preset.label);
    btn.type = "button";
    btn.title = preset.desc;
    btn.addEventListener("click", () => {
      applyGenreStyle(world, preset);
      syncAll();
      renderEventRulesPanel();
      toast(`已切换为「${preset.label}」事件权重（自定义题材已保留）`);
    });
    presetWrap.appendChild(btn);
  });
  bar.appendChild(presetWrap);
  card.appendChild(bar);

  const groups = el(
    "div",
    world.events.enabled === false ? "agent-cfg-groups is-disabled" : "agent-cfg-groups",
  );

  // ① 核心规则卡片网格
  const ruleSec = el("div", "ui-tool-section");
  ruleSec.appendChild(el("h3", "ui-tool-section-title", "触发与互动规则"));
  const ruleGrid = el("div", "ui-tool-grid");
  [
    ["while_busy", "持续动作期间允许触发", "book", "进行看书、做饭、发呆等持续动作时也可触发事件；关闭后仅在空闲时触发。", true],
    ["in_sleep", "睡眠期间允许触发", "history", "默认关闭，避免睡眠状态下触发事件造成违和。", false],
    ["event_into_chat_log", "事件记录写入上下文", "file_text", "将已发生的事件摘要写入上下文，便于后续对话自然提及。", true],
    ["result_emotion", "判定结果影响情绪", "sparkles", "成功与大成功小幅提升情绪，失败则轻微下调情绪。", true],
    ["schedule_gate", "日程冲突时优先权衡事件", "map", "处理事件期间遇到睡眠或移动类日程时，由角色权衡照常执行或推迟。", true],
    ["intervene_enabled", "允许向群聊发起求助", "send", "遇到需决策的重大事件时向群聊征求意见，超时后自行决策。", true],
    ["suggest_tools", "群友建议影响事件判定", "wrench", "群友提供的建议与思路会影响事件走向及判定成功率。", true],
  ].forEach(([key, label, icon, desc, defVal]) => {
    const checked = defVal ? world.events[key] !== false : world.events[key] === true;
    ruleGrid.appendChild(
      uiToolCard({
        icon,
        label,
        desc,
        checked,
        onChange: (val) => {
          world.events[key] = !!val;
          syncAll();
        },
      }),
    );
  });
  ruleSec.appendChild(ruleGrid);
  groups.appendChild(ruleSec);

  // ② 触发频率与播报策略（三档清晰卡片 + 实时频率折算）
  const freqSec = el("div", "ui-tool-section");
  freqSec.appendChild(el("h3", "ui-tool-section-title", "触发频率与播报策略"));
  freqSec.appendChild(
    el(
      "p",
      "ui-tool-section-sub",
      "按「微事件 / 小事件 / 大事件」三档分别控制平均每小时触发期望与群聊播报时机，填 0 表示关闭该档随机触发。",
    ),
  );
  const lifeRichLevel = (() => {
    const knob = typeof KNOBS !== "undefined" ? KNOBS.find((item) => item.id === "life_rich") : null;
    return (knob && knob.levels && knob.levels[2]) || {};
  })();
  const SHARE_CHOICES = [
    ["silent", "静默记录（不发言）"],
    ["nodes", "仅开场与结案发言"],
    ["always", "每幕均发言"],
  ];

  const tierGrid = el("div", "event-rules-grid-3");
  [
    {
      title: "微事件",
      desc: "仅更新内部状态与记忆，轻量记录日常细节。",
      freqKey: "micro_per_hour",
      shareKey: "share_micro",
      shareFallback: "silent",
    },
    {
      title: "小事件",
      desc: "触发单次决策与能力判定，影响情绪与记忆。",
      freqKey: "small_per_hour",
      shareKey: "share_small",
      shareFallback: "nodes",
    },
    {
      title: "大事件",
      desc: "多幕持续推进，可主动播报或向群聊求助。",
      freqKey: "big_per_hour",
      shareKey: "share_big",
      shareFallback: "always",
    },
  ].forEach((tier) => {
    const tierCard = el("div", "event-tier-card");
    const initFreq = world.events[tier.freqKey] ?? lifeRichLevel[`events.${tier.freqKey}`] ?? 0;

    const tierHead = el("div", "event-tier-head");
    tierHead.appendChild(el("strong", "", tier.title));
    const freqPill = el("span", "event-freq-pill", formatEventFreqInterval(initFreq));
    tierHead.appendChild(freqPill);
    tierCard.appendChild(tierHead);
    tierCard.appendChild(el("p", "ui-tool-section-sub", tier.desc));

    const freqFieldWrap = inputField(
      "触发频率（次/小时）",
      initFreq,
      (value) => {
        const next = Math.max(0, Math.min(12, Number(value) || 0));
        world.events[tier.freqKey] = next;
        freqPill.textContent = formatEventFreqInterval(next);
        syncAll();
      },
      { type: "number", min: "0", max: "12", step: "0.01" },
    );
    const freqInput = freqFieldWrap.querySelector("input");
    if (freqInput) {
      freqInput.addEventListener("input", () => {
        freqPill.textContent = formatEventFreqInterval(freqInput.value);
      });
    }
    tierCard.appendChild(freqFieldWrap);

    const curShare = String(world.events[tier.shareKey] || tier.shareFallback);
    const knownShare = SHARE_CHOICES.some(([v]) => v === curShare);
    tierCard.appendChild(
      selectField(
        "群聊播报策略",
        knownShare ? curShare : tier.shareFallback,
        SHARE_CHOICES,
        (value) => {
          world.events[tier.shareKey] = value;
          syncAll();
        },
        {},
      ),
    );
    tierGrid.appendChild(tierCard);
  });
  freqSec.appendChild(tierGrid);
  groups.appendChild(freqSec);

  // ③ 题材权重与尺度红线
  const genreSec = el("div", "ui-tool-section");
  genreSec.appendChild(el("h3", "ui-tool-section-title", "题材权重与边界"));
  const genreWrap = el("div", "agent-cfg-group");
  genreWrap.appendChild(genreEditor(world));
  const boundsRow = el("div", "agent-cfg-row");
  boundsRow.style.marginTop = "10px";
  boundsRow.appendChild(
    textareaField(
      "题材尺度边界（可选）",
      world.events.genre_scale || "",
      (value) => {
        world.events.genre_scale = value;
        syncAll();
      },
      { hint: "例如「不要写受伤」，会写入生成提示词。", rows: 2 },
    ),
  );
  boundsRow.appendChild(
    textareaField(
      "禁止生成的事件红线（每行一条）",
      (world.events.red_lines || []).join("\n"),
      (value) => {
        world.events.red_lines = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
        syncAll();
      },
      { hint: "例如「不写自伤」「不写违法的事」。", rows: 2 },
    ),
  );
  genreWrap.appendChild(boundsRow);
  genreSec.appendChild(genreWrap);
  groups.appendChild(genreSec);

  // ④ 配图与投递权限（折叠高级参数）
  const adv = document.createElement("details");
  adv.className = "agent-tech-details";
  const advSum = document.createElement("summary");
  advSum.textContent = "配图概率与投递权限（高级参数）";
  adv.appendChild(advSum);
  const advGrid = el("div", "agent-cfg-row");
  advGrid.style.marginTop = "10px";
  advGrid.appendChild(
    selectField(
      "指令投递事件权限（/vw event）",
      world.events.event_actor === "all" ? "all" : "admin",
      [
        ["admin", "仅管理员（默认）"],
        ["all", "所有群成员"],
      ],
      (value) => {
        world.events.event_actor = value === "all" ? "all" : "admin";
        syncAll();
      },
      {},
    ),
  );
  advGrid.appendChild(
    inputField(
      "单幕配图概率（0 ~ 1）",
      num(world.events.photo_tendency ?? world.events.photo_chance, 0.3),
      (value) => {
        world.events.photo_tendency = num(value, 0.3);
        syncAll();
      },
      { type: "number", min: "0", max: "1", step: "0.05" },
    ),
  );
  advGrid.appendChild(
    inputField(
      "单事件配图上限（张）",
      num(world.events.photo_max_per_event, 3),
      (value) => {
        world.events.photo_max_per_event = num(value, 3);
        syncAll();
      },
      { type: "number", min: "0", max: "20", step: "1" },
    ),
  );
  adv.appendChild(advGrid);
  groups.appendChild(adv);

  card.appendChild(groups);
  card.appendChild(
    el("p", "ui-tool-section-sub", "改动会在点击右上角「保存」后写入配置并热重载。"),
  );
  host.appendChild(card);
}

async function closeEventThread(thread) {
  const ok = await confirmDialog({
    title: "完结这件事？",
    message:
      `「${thread.title || "一件事"}」不再往下演了：她会写一句收尾，然后就翻过去。` +
      "已经演过的那几幕和记忆都留着。",
    confirmText: "完结",
  });
  if (!ok) return;
  eventAction("close_event", thread.id);
}

/** 手动推进 / 立刻完结：回来之后把最新的概览画一遍。 */
async function eventAction(action, threadId = "") {
  const sessionId = $("status-session") ? $("status-session").value : "";
  if (!sessionId) {
    toast("先选一个会话");
    return;
  }
  if (ui.eventPending) {
    toast("上一次还在处理，这次点击已忽略");
    return;
  }
  ui.eventPending = true;
  try {
    const data = await apiPost("state/action", {
      session: sessionId,
      action,
      thread: threadId,
    });
    if (data && data.ok === false && data.note) {
      toast(data.note);
      return;
    }
    toast((data && data.note) || "已执行");
    if (data && data.events) {
      ui.events = data.events;
      renderEventsPanel();
    }
    refreshStatus();
  } catch (error) {
    toast(error.message || "执行失败");
  } finally {
    ui.eventPending = false;
  }
}

/** 拉一次事件概览（能力值 / 未了的事 / 最近的线索）。 */
async function loadEvents() {
  const box = $("status-events");
  if (!box) return;
  const sessionId = $("status-session") ? $("status-session").value : "";
  if (!sessionId) {
    box.textContent = "还没有会话。";
    ui.events = null;
    renderEventsPanel();
    return;
  }
  try {
    ui.events = await apiGet("events", { session: sessionId });
    renderEventsPanel();
  } catch (error) {
    box.textContent = `读取事件失败：${error.message || error}`;
  }
}

function renderEventsPanel() {
  const data = ui.events || {};
  const abilityBox = $("status-abilities");
  const barsBox = $("event-ability-bars");
  const listBox = $("status-events");
  const hintBox = $("event-hint");
  if (!listBox) return;
  const sessionId = $("status-session") ? $("status-session").value : "";
  const threads = data.threads || [];
  const threadSig = threads
    .map((item) => `${item.id}:${item.status}:${item.step_count}:${item.updated_at}`)
    .join(",");

  renderEventHead(data);
  renderEventAftermaths(data);

  const radarSig = `${sessionId}|${RADAR_KEYS.map((key) => num((data.abilities || {})[key]?.value, 0)).join(",")}`;
  if (abilityBox && renderOnce("radar", radarSig)) {
    let barCtrl = null;
    const radarCtrl = renderAbilityRadar(abilityBox, data.abilities || {}, {
      onHover: (k) => {
        if (barCtrl && typeof barCtrl.highlight === "function") barCtrl.highlight(k);
      },
    });
    if (barsBox) barCtrl = renderAbilityBars(barsBox, data, radarCtrl);
  } else if (barsBox && !barsBox.childElementCount) {
    renderAbilityBars(barsBox, data, null);
  }

  const active = threads.find((item) => item.is_active && item.status === "open") || null;
  const currentSig = active
    ? [
        sessionId,
        active.id,
        active.status,
        active.step_count,
        active.pending_followup,
        active.can_advance,
        active.can_close,
        active.waiting_help,
        active.suspended,
        (data.pending_help || {}).state,
      ].join("|")
    : `${sessionId}|none`;
  if (renderOnce("current", currentSig)) {
    renderCurrentEvent($("event-current"), $("event-current-badge"), data);
  } else if (active && ui.eventNoteNode) {
    ui.eventNoteNode.textContent = currentEventNote(
      active,
      data.pending_help || {},
      num(data.now, Date.now() / 1000),
    );
  }
  renderRecentThreads(listBox, data);
  renderEventArchive(data);
  renderEventRulesPanel();

  const countBox = $("event-history-count");
  if (countBox) countBox.textContent = String(threads.length);
  const archiveBtn = $("event-goto-archive");
  if (archiveBtn) archiveBtn.disabled = !threads.length;

  if (hintBox) {
    hintBox.textContent = data.enabled === false
      ? "事件系统当前已关闭，可在「题材与规则」页签开启。"
      : "投递的事件会立即发生并写入记忆；详细分幕、搜索筛选在「事件档案」，能力雷达与明细在「能力底子」。";
  }
  showEventPane(ui.eventPane || "live");
}

function formatCountdown(until) {
  const left = Number(until || 0) - Date.now() / 1000;
  if (!Number.isFinite(left) || left <= 0) return "一会儿";
  if (left < 90) return `${Math.round(left)} 秒`;
  return `${Math.round(left / 60)} 分钟`;
}

/** 事件题材一键风格预设：不碰自定义题材和示例文案，只调对应内置题材权重。 */
const EVENT_GENRE_STYLE_PRESETS = [
  {
    id: "relaxed",
    label: "轻松日常",
    desc: "偏温馨日常与小发现，几乎无危险冲突",
    weights: {
      "日常小事": { micro: 50, small: 28, big: 0 },
      "情绪与身体": { micro: 25, small: 12, big: 0 },
      "好奇与发现": { micro: 10, small: 20, big: 15 },
      "游戏与想象": { micro: 10, small: 12, big: 5 },
      "人际": { micro: 5, small: 16, big: 25 },
      "意外与麻烦": { micro: 0, small: 8, big: 20 },
      "外面的事": { micro: 0, small: 4, big: 15 },
      "危险与冲突": { micro: 0, small: 0, big: 5 },
      "机会与得失": { micro: 0, small: 0, big: 10 },
      "旧账与人情": { micro: 0, small: 0, big: 5 },
    },
  },
  {
    id: "standard",
    label: "标准波折",
    desc: "默认推荐：日常与麻烦冲突均衡，更有参与感",
    weights: {
      "日常小事": { micro: 45, small: 8, big: 0 },
      "情绪与身体": { micro: 25, small: 5, big: 0 },
      "好奇与发现": { micro: 5, small: 10, big: 5 },
      "游戏与想象": { micro: 5, small: 3, big: 0 },
      "人际": { micro: 10, small: 22, big: 15 },
      "意外与麻烦": { micro: 10, small: 22, big: 25 },
      "外面的事": { micro: 0, small: 8, big: 5 },
      "危险与冲突": { micro: 0, small: 10, big: 22 },
      "机会与得失": { micro: 0, small: 7, big: 16 },
      "旧账与人情": { micro: 0, small: 5, big: 12 },
    },
  },
  {
    id: "turbulent",
    label: "命运多舛",
    desc: "高频意外、冲突与博弈，戏剧拉满",
    weights: {
      "日常小事": { micro: 25, small: 2, big: 0 },
      "情绪与身体": { micro: 20, small: 5, big: 0 },
      "好奇与发现": { micro: 5, small: 5, big: 2 },
      "游戏与想象": { micro: 5, small: 0, big: 0 },
      "人际": { micro: 15, small: 20, big: 15 },
      "意外与麻烦": { micro: 20, small: 28, big: 28 },
      "外面的事": { micro: 5, small: 6, big: 5 },
      "危险与冲突": { micro: 5, small: 18, big: 28 },
      "机会与得失": { micro: 0, small: 8, big: 12 },
      "旧账与人情": { micro: 0, small: 8, big: 10 },
    },
  },
];

function genreStyleMatches(genres, preset) {
  const list = Array.isArray(genres) ? genres : [];
  const matched = list.filter((item) => item && preset.weights[item.name]);
  if (!matched.length) return false;
  return matched.every((item) => {
    const want = preset.weights[item.name];
    const hasTiers = item.weights && typeof item.weights === "object";
    const small = hasTiers ? num(item.weights.small, 0) : num(item.weight, 0);
    if (small !== want.small) return false;
    if (!hasTiers) return true;
    return num(item.weights.micro, 0) === want.micro && num(item.weights.big, 0) === want.big;
  });
}

function applyGenreStyle(world, preset) {
  world.events = world.events || {};
  if (!Array.isArray(world.events.genres)) world.events.genres = [];
  if (!world.events.genres.length) {
    Object.keys(preset.weights).forEach((name) => {
      const w = preset.weights[name];
      world.events.genres.push({
        name,
        weight: w.small,
        weights: { micro: w.micro, small: w.small, big: w.big },
        examples: "",
      });
    });
    return;
  }
  world.events.genres.forEach((item) => {
    if (!item || !preset.weights[item.name]) return;
    const w = preset.weights[item.name];
    item.weight = w.small;
    item.weights = { micro: w.micro, small: w.small, big: w.big };
  });
}

/** 事件题材与权重：代码按权重抽，不让模型自己分配比例。 */
function genreEditor(world) {
  world.events = world.events || {};
  if (!Array.isArray(world.events.genres)) world.events.genres = [];
  const box = el("div", "full");
  box.appendChild(
    fieldHead(
      "事件题材与权重",
      "代码按权重抽一个题材，再让模型「就在这个题材里」编——不这样写，模型永远只生成温馨小事，" +
        "「被人跟着」这种偏暗的题材一次都不会出现。权重 0 = 不生成这一类。" +
        "带三个框的题材按档位分权（小事件 / 微事件 / 大事件各算各的）：大事件的权重放在" +
        "「日常小事」上就会被吃饭喝水占掉，所以大事默认只从人际、意外、危险、机会、旧账里抽。",
    ),
  );
  const presetBar = el("div", "pill-row genre-presets");
  const list = el("div", "genre-list");
  let paint = () => {};
  const paintPresets = () => {
    presetBar.innerHTML = "";
    presetBar.appendChild(el("span", "muted", "一键风格："));
    EVENT_GENRE_STYLE_PRESETS.forEach((preset) => {
      const on = genreStyleMatches(world.events.genres, preset);
      const btn = el("button", `pill${on ? " on" : ""}`, preset.label);
      btn.type = "button";
      btn.title = preset.desc;
      btn.addEventListener("click", () => {
        applyGenreStyle(world, preset);
        markDirty();
        paint();
        toast(`已切换为「${preset.label}」事件权重（自定义题材已保留）`);
      });
      presetBar.appendChild(btn);
    });
  };
  paint = () => {
    paintPresets();
    list.innerHTML = "";
    const genres = world.events.genres || [];
    const anyTier = genres.some((item) => item && item.weights && typeof item.weights === "object");
    if (genres.length) {
      const head = el("div", anyTier ? "genre-row genre-head has-tiers" : "genre-row genre-head");
      const cols = anyTier
        ? ["题材名", "小事件", "微事件", "大事件", "例子（用 | 分隔）", ""]
        : ["题材名", "权重", "例子（用 | 分隔）", ""];
      cols.forEach((label) => head.appendChild(el("span", "", label)));
      list.appendChild(head);
    }
    genres.forEach((item, index) => {
      const tierWeights =
        item.weights && typeof item.weights === "object" ? item.weights : null;
      const row = el("div", tierWeights ? "genre-row has-tiers" : "genre-row");
      const name = document.createElement("input");
      name.type = "text";
      name.value = item.name || "";
      name.placeholder = "题材名";
      name.addEventListener("change", () => {
        item.name = name.value.trim();
        markDirty();
        paintPresets();
      });
      const weight = document.createElement("input");
      weight.type = "number";
      weight.min = "0";
      weight.step = "1";
      weight.title = tierWeights
        ? "小事件权重（微事件 / 大事件在右边两个框里单独调）"
        : "权重：相对比例，0 就是不生成这一类";
      weight.value = tierWeights ? tierWeights.small ?? 0 : item.weight ?? 0;
      weight.addEventListener("change", () => {
        if (tierWeights) {
          tierWeights.small = num(weight.value, 0);
        } else {
          item.weight = num(weight.value, 0);
        }
        markDirty();
        paintPresets();
      });
      const examples = document.createElement("input");
      examples.type = "text";
      examples.value = item.examples || "";
      examples.placeholder = "例子：用 | 分开写形态，例如 她的{某样东西}被{别人}拿走";
      examples.addEventListener("change", () => {
        item.examples = examples.value.trim();
        markDirty();
      });
      const remove = el("button", "icon-btn", "✕");
      remove.type = "button";
      remove.title = "删掉这一类";
      remove.addEventListener("click", () => {
        world.events.genres.splice(index, 1);
        markDirty();
        paint();
      });
      row.appendChild(name);
      row.appendChild(weight);
      if (tierWeights) {
        [["micro", "微事件权重"], ["big", "大事件权重"]].forEach(([key, label]) => {
          const input = document.createElement("input");
          input.type = "number";
          input.min = "0";
          input.step = "1";
          input.title = label;
          input.value = tierWeights[key] ?? 0;
          input.addEventListener("change", () => {
            tierWeights[key] = num(input.value, 0);
            markDirty();
            paintPresets();
          });
          row.appendChild(input);
        });
      }
      row.appendChild(examples);
      row.appendChild(remove);
      list.appendChild(row);
    });
    const add = el("button", "small ghost", "＋ 加一类题材");
    add.type = "button";
    add.addEventListener("click", () => {
      world.events.genres.push({
        name: "新题材",
        weight: 5,
        weights: { micro: 5, small: 5, big: 0 },
        examples: "",
      });
      markDirty();
      paint();
    });
    list.appendChild(add);
  };
  paint();
  box.appendChild(presetBar);
  box.appendChild(list);
  return box;
}

async function refreshStatus() {
  loadEvents();
  const sessionId = $("status-session").value;
  if (!sessionId) {
    setStatusEmpty("还没有添加任何会话白名单。");
    return;
  }
  try {
    const data = await apiGet("state", { session: sessionId });
    ui.status = data;
    // 扩展想显示的状态优先（例如亲密扩展在戏里时说"兴奋中"）：
    // 这是编辑器里的一行字，群名片不受影响
    const stateLabel = stateLabelOf(data.state, data);
    renderHero(data, stateLabel);
    renderStatusSections(data, stateLabel);
    renderToolWarnings();
    renderHistory();
    // 地图上标出她此刻所在的地点
    if ($("tab-map")) renderMap();

    const values = data.values || {};
    renderValueRows(values, data);

    // 群名片：直接改、锁定/解锁、恢复原名
    const nicknameBox = $("status-nickname");
    if (nicknameBox) {
      nicknameBox.value = data.nickname || "";
      nicknameBox.title = `她现在：${data.state || ""}${data.node_name ? ` · ${data.node_name}` : ""}`;
    }
    const nickToggle = $("status-nickname-toggle");
    if (nickToggle) {
      const locked = Boolean(data.nickname_locked);
      nickToggle.textContent = locked ? "解锁" : "锁定";
      nickToggle.title = locked
        ? `已锁定，插件不会自动改名（原名：${data.nickname_base || "还没记下来"}）。点击解锁。`
        : "解锁状态下她会随状态自动改名。点击锁定。";
      nickToggle.classList.toggle("primary", locked);
    }
    const currentAction = data.current_action || {};
    const sleeping = data.state === "sleeping" || data.state === "napping";
    $("state-interrupt").disabled = !currentAction.type;
    $("state-wake").disabled = !sleeping;

    $("status-plan").textContent = formatPlan(data.current_plan);
    // 「内心活动」= 最近一次推理草稿（她动手前对处境/心情/对象的确认）。
    // 以前这里显示的是 think 动作，但模型很少每次都写，面板长期是空的。
    const reasoning = data.last_reasoning || {};
    const reasoningLines = REASONING_LABELS.filter(([key]) => reasoning[key]).map(
      ([key, label]) => `${label}：${reasoning[key]}`,
    );
    if (reasoning._source) {
      reasoningLines.push(`（来自 ${reasoning._source === "plan" ? "自主决策" : "回复"}）`);
    }
    const innerLines = reasoningLines.length
      ? reasoningLines
      : ["（她还没动过大模型，或者这次没写草稿）"];
    const thoughts = (data.thoughts || []).map((item) => item.content).filter(Boolean);
    if (thoughts.length) innerLines.push(`她主动留下的心里话：${thoughts.join("；")}`);
    $("status-thoughts").textContent = innerLines.join("\n");

    // 更早的群聊摘要（只有在「上下文 → 留档超出上限时的处理 = 压成摘要」时才有）
    const summaryBlock = $("status-context");
    // 摘要按会话分开存：这里把每个会话那一份都列出来（当前会话标成「这里」）
    const summaryRows = Array.isArray(data.chat_summaries)
      ? data.chat_summaries.filter((item) => String((item && item.text) || "").trim())
      : [];
    const head = `留档 ${Number(data.chat_history_count || 0)} 条（本会话）`;
    summaryBlock.textContent = summaryRows.length
      ? `${head}；更早的群聊摘要：\n` +
        summaryRows
          .map((item) => `〔${item.label || item.session}〕${String(item.text).trim()}`)
          .join("\n")
      : `${head}，暂无摘要。`;

    const logs = await apiGet("logs", { session: sessionId, limit: 60 });
    const events = logs.events || [];
    $("status-logs").textContent = (logs.events || [])
      .map((item) => `[t=${item.world_time}] ${item.text || item.event_type}`)
      .join("\n");

    // 她"什么都没做"的时候，最常见的原因是某一步被跳过了（缺工具 / 地点不对）。
    // 把最近一条跳过直接摆在状态卡上，省得用户去翻日志。
    const skipIndex = events.findIndex((item) => item.event_type === "skip");
    if (skipIndex >= 0) {
      const didSomethingAfter = events
        .slice(0, skipIndex)
        .some((item) => item.event_type === "action" || item.event_type === "action_start");
      if (!didSomethingAfter) {
        $("status-warn").appendChild(el("div", "warn-line", `⚠ ${events[skipIndex].text}`));
      }
    }
  } catch (error) {
    toast(error.message || "读取状态失败");
  }
}

/** 清空这个会话的群聊留档与摘要（调试用）。 */
async function clearChatContext() {
  const sessionId = $("status-session").value;
  if (!sessionId) return;
  const snapshot = ui.status || {};
  const count = Number(snapshot.chat_history_count || 0);
  const hasSummary = Boolean((snapshot.chat_summary || "").trim());
  const ok = await confirmDialog({
    title: "清空群聊上下文？",
    message:
      `会清掉「${sessionId}」保存的 ${count} 条群聊留档` +
      (hasSummary ? "和已有的摘要" : "") +
      "。她的世界状态、记忆、日程都不受影响，但接下来她看不到之前的群聊了。",
    confirmText: "清空",
  });
  if (!ok) return;
  try {
    const result = await apiPost("state/action", { session: sessionId, action: "clear_context" });
    toast(`已清空 ${result.removed ?? 0} 条群聊留档${result.had_summary ? "与摘要" : ""}`);
    refreshStatus();
  } catch (error) {
    toast(error.message || "清空失败");
  }
}

async function stateAction(action, extra = {}) {
  const sessionId = $("status-session").value;
  if (!sessionId) {
    // 以前这里直接 return：没选会话时点任何按钮都毫无反应，看起来像"按钮坏了"
    toast("先在上面选一个会话；如果列表是空的，去「会话白名单」把群加回来");
    return;
  }
  if (ui.stateActionPending) {
    // 上一次请求还没回来：这次直接忽略（连着点只是浪费，等会儿会一口气生效）
    toast("上一次还在处理，这次点击已忽略");
    return;
  }
  ui.stateActionPending = true;
  try {
    const result = await apiPost("state/action", {
      session: sessionId,
      action,
      ...extra,
    });
    if (result && result.ok === false && result.note) {
      // 后端明确说了"她正在忙，稍等"这类原因时，优先显示它
      toast(result.note);
      return;
    }
    if (result.messages && result.messages.length) {
      toast(`已发送：${result.messages.join(" / ")}`);
    } else if (result.notes && result.notes.length) {
      toast(result.notes.join("；"));
    } else if (action === "interrupt") {
      // 取消是两步：先发取消信号（立刻回），再等状态真的清干净。所以这里说清
      // 现在到底是"已请求取消/正在停"还是"已经停下"，而不是只丢一句"已打断"。
      toast(
        result.note ||
          (result.interrupted ? "已停止：手头的动作停下了" : "她现在没有在做动作")
      );
      if (result.cancelling) {
        // 还在停：过一会儿再拉一次状态，好让按钮/状态显示跟上（还在停 → 变成没在忙）
        setTimeout(refreshStatus, 1500);
      }
    } else if (action === "wake") {
      toast(result.was_sleeping ? "已把她叫醒" : "她本来就没在睡");
    } else {
      toast("已执行");
    }
    refreshStatus();
  } catch (error) {
    toast(error.message || "执行失败");
  } finally {
    ui.stateActionPending = false;
  }
}

/* ================================================================== */
/* 数据访问                                                            */
/* ================================================================== */

function nodes() {
  return ui.config.world.nodes || (ui.config.world.nodes = []);
}

function edges() {
  return ui.config.world.edges || (ui.config.world.edges = []);
}

function actions() {
  return ui.config.world.actions || (ui.config.world.actions = []);
}

function zones() {
  return ui.config.world.zones || (ui.config.world.zones = []);
}

function zoneEdges() {
  return ui.config.world.zone_edges || (ui.config.world.zone_edges = []);
}

function defaultZoneId() {
  const first = zones()[0];
  return first ? first.id : "";
}

/** 节点属于哪个区域（没写归属就算第一个区域）。 */
function zoneOfNode(node) {
  return (node && node.zone_id) || defaultZoneId();
}

function nodesInZone(zoneId) {
  return nodes().filter((node) => zoneOfNode(node) === zoneId);
}

function zoneItems() {
  return zones().map((zone) => ({
    id: zone.id,
    name: zone.name || zone.id,
    desc: zone.note || `${nodesInZone(zone.id).length} 个地点`,
  }));
}

function schedules() {
  return ui.config.schedules.schedules || (ui.config.schedules.schedules = []);
}

function nodeItems() {
  // 按区域分组：地点多了以后，选地点时先看区域再看地点
  const zoneNames = {};
  zones().forEach((zone) => {
    zoneNames[zone.id] = zone.name || zone.id;
  });
  return nodes().map((node) => ({
    id: node.id,
    name: node.name || node.id,
    desc: node.prompt || "",
    tag: node.id,
    group: zoneNames[zoneOfNode(node)] || "未分组",
  }));
}

/** 会话 id 的短名字，用在标记的悬浮提示里。 */
function sessionShortName(sessionId) {
  if (!sessionId) return "";
  const parts = String(sessionId).split(":");
  const platform = parts[0] || "";
  const type = (parts[1] || "").replace("Message", "");
  const id = parts.slice(2).join(":");
  return `${platform}/${type}/${id}`;
}

/** 拉取所有会话的简要状态（地图页一次看全「她分别在哪个群、在哪」）。 */
async function loadOverview() {
  try {
    const data = await apiGet("states");
    ui.overview = data.sessions || [];
    renderMap();
    renderSessionList();
  } catch (error) {
    ui.overview = [];
  }
}

function actionItems() {
  return actions().map((action) => ({
    id: action.id,
    name: action.name || action.id,
    desc: action.description || describeAction(action),
    tag:
      (action.scope === "node" ? "限地点" : "全局") +
      (action.enabled === false ? " · 已停用" : ""),
    group: groupOfAction(action),
  }));
}

function toolItems() {
  // 第一条是"引用全局配置"的选项：动作只说"我要联网搜索"，用哪个工具由全局决定
  const pinned = {
    id: GLOBAL_SEARCH_TOOL,
    name: GLOBAL_SEARCH_LABEL,
    desc:
      "用「设置 → 高级功能 → 联网搜索」里配的工具。以后换搜索工具只改那一处，" +
      "这个动作不用跟着改。\n",
    group: "本插件",
  };
  if (!ui.tools.length) {
    return [pinned, { id: "", name: "（AstrBot 还没有注册任何工具）", desc: "", group: "其它" }];
  }
  return [pinned, ...ui.tools.map((tool) => ({
    id: tool.name,
    name:
      (tool.source === "official" ? "官方 · " : tool.plugin ? `插件 · ` : "") + tool.name,
    desc:
      (tool.source === "official"
        ? "官方内置工具（AstrBot 自带，不用额外装插件）。\n"
        : tool.plugin
          ? `来自插件「${tool.plugin}」。\n`
        : "") +
      (isSelfSendTool(tool.name)
        ? "⚠ 这是「直接把消息发到当前会话」的内置工具：插件里选它不会生效（会绕过回复管线，导致表情包识别、分段回复、发送前插件都不生效）。\n"
        : "") + (tool.description || ""),
    group: toolGroup(tool),
  }))];
}

/** 工具按来源分组：官方搜索 / 官方其它 / 插件（按提供它的插件名分）。 */
function toolGroup(tool) {
  const name = String(tool.name || "");
  if (tool.source === "official") {
    return /^web_search_|^tavily_|^exa_|^firecrawl_|^bocha|^anysearch/i.test(name)
      ? "官方 · 搜索"
      : "官方 · 其它";
  }
  const owner = String(tool.plugin || "").trim();
  if (owner) return `插件 · ${owner}`;
  if (/^web_search_|search$/i.test(name)) return "插件 · 搜索";
  return "插件 · 其它";
}

/** AstrBot 内置的直发消息工具：插件不会调用它们。 */
function isSelfSendTool(name) {
  return ["send_message_to_user", "send_message", "send_msg", "reply_message"].includes(
    String(name || "").trim().toLowerCase(),
  );
}

function describeAction(action) {
  const category = action.category === "continuous" ? "持续" : "瞬时";
  const level = { template: "模板", single: "单轮", tool: "工具" }[action.llm_level] || "";
  const scope = action.scope === "node" ? `仅 ${(action.allowed_nodes || []).join("/")}` : "全局";
  return `${category} · ${level} · ${scope}`;
}

