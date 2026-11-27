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
  });
  return box;
}

function toggleSelectAll(listId, selectionKey) {
  const boxes = Array.from($(listId).querySelectorAll("input.row-check"));
  if (!boxes.length) return;
  const allOn = boxes.every((box) => box.checked);
  ui[selectionKey] = new Set();
  boxes.forEach((box) => {
    box.checked = !allOn;
    const row = box.closest(".log-item") || box.closest(".list-item");
    if (row) row.classList.toggle("checked", !allOn);
    if (!allOn) ui[selectionKey].add(Number(box.dataset.id));
  });
}

async function deleteSelected(kind) {
  const isMemory = kind === "memory";
  const ids = Array.from(ui[isMemory ? "memorySelection" : "logSelection"] || []);
  if (!ids.length) {
    toast("先勾选要删除的条目");
    return;
  }
  const ok = await confirmDialog({
    title: `删除选中的 ${ids.length} 条${isMemory ? "记忆" : "日志"}？`,
    message: "删除后无法恢复。",
    confirmText: "删除",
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
  const session = $(isMemory ? "memory-session" : "log-session").value;
  const label = isMemory ? "记忆" : "日志";
  const ok = await confirmDialog({
    title: `清空这个会话的全部${label}？`,
    message: session
      ? `只清空「${session}」的${label}，其它会话不受影响。删除后无法恢复。`
      : `清空全部${label}。删除后无法恢复。`,
    confirmText: "清空",
  });
  if (!ok) return;
  const result = await apiPost(isMemory ? "memories/clear" : "logs/clear", {
    session: session || "",
  });
  toast(`已清空 ${result.removed ?? 0} 条${label}`);
  if (isMemory) loadMemories();
  else loadLogs();
}

async function loadLogs() {
  const session = $("log-session").value;
  const list = $("log-list");
  if (!session) {
    list.textContent = "还没有白名单会话。";
    return;
  }
  ui.logSelection = new Set();
  try {
    const data = await apiGet("logs", {
      session,
      type: $("log-type").value,
      q: $("log-keyword").value.trim(),
      limit: $("log-limit").value,
    });
    fillLogTypes(data.types || []);
    list.innerHTML = "";
    (data.events || []).forEach((event) => {
      const meta = eventMeta(event);
      const item = el("div", "log-item");
      item.dataset.type = event.event_type;
      const time = el("div", "log-time");
      time.appendChild(el("div", "", `t=${event.world_time}`));
      time.appendChild(el("div", "", formatClock(event.created_at)));
      item.appendChild(time);
      item.appendChild(el("div", "log-icon", meta.icon));
      item.appendChild(el("div", "log-text", event.text || meta.label));
      item.addEventListener("click", () => showLogDetail(item, event));
      item.classList.add("selectable");
      item.insertBefore(rowCheckbox(item, event.id, "logSelection"), item.firstChild);
      list.appendChild(item);
    });
    if (!(data.events || []).length) {
      list.appendChild(el("p", "muted", "没有符合条件的记录。"));
    }
  } catch (error) {
    list.innerHTML = "";
    list.appendChild(el("p", "muted", error.message || "读取日志失败"));
  }
}

function showLogDetail(item, event) {
  document
    .querySelectorAll("#log-list .log-item")
    .forEach((node) => node.classList.remove("selected"));
  item.classList.add("selected");
  const box = $("log-detail");
  if (!box) return;
  const meta = eventMeta(event);
  const raw = {
    id: event.id,
    world_time: event.world_time,
    time: formatClock(event.created_at),
    event_type: event.event_type,
    explanation: event.text,
    detail: event.detail,
  };

  box.innerHTML = "";
  // 1) 先说人话
  const head = el("div", "detail-head");
  head.appendChild(el("span", "log-badge", `${meta.icon} ${meta.label}`));
  head.appendChild(el("span", "muted", `t=${event.world_time} · ${formatClock(event.created_at)}`));
  head.appendChild(el("span", "muted", `#${event.id}`));
  box.appendChild(head);
  box.appendChild(el("p", "detail-text", event.text || meta.label));

  // 2) 结构化字段：把 detail 里能读的都摊开
  const detail = event.detail && typeof event.detail === "object" ? event.detail : {};
  const pairs = Object.entries(detail).filter(
    ([, value]) => value !== null && value !== undefined && value !== "" && String(value) !== "{}",
  );
  if (pairs.length) {
    const list = el("dl", "detail-facts");
    pairs.forEach(([key, value]) => {
      list.appendChild(el("dt", "", key));
      list.appendChild(
        el(
          "dd",
          "",
          typeof value === "object" ? JSON.stringify(value, null, 0) : String(value),
        ),
      );
    });
    box.appendChild(list);
  }

  // 3) 原始数据折叠在最后，一个字段都不少
  const rawBox = el("details", "detail-raw");
  rawBox.appendChild(el("summary", "", "原始数据（JSON）"));
  rawBox.appendChild(el("pre", "pre", JSON.stringify(raw, null, 2)));
  box.appendChild(rawBox);
}

/* ================================================================== */
/* 通讯录：她认识的人（画像 / 关系 / 好感度）                            */
/* ================================================================== */

function contactBadge(text, className = "pill") {
  return el("span", className, text);
}

function formatStamp(seconds) {
  if (!seconds) return "还没说过话";
  const date = new Date(Number(seconds) * 1000);
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

async function loadContacts() {
  const list = $("contacts-list");
  if (!list) return;
  const session = $("contacts-session") ? $("contacts-session").value : "";
  list.innerHTML = "<p class='muted'>加载中…</p>";
  try {
    const data = await apiGet("profile/people", { session });
    ui.contacts = data.people || [];
    if ($("contacts-note")) {
      const bits = [];
      bits.push(data.enabled ? "画像：开" : "画像：关");
      bits.push(
        data.consolidate_enabled ? "睡眠整理：开" : "睡眠整理：关",
      );
      bits.push(`提示词里最多带 ${data.digest_limit || 5} 个其他人`);
      $("contacts-note").textContent = bits.join(" · ");
    }
    if (ui.contactUser && !ui.contacts.some((item) => item.user_id === ui.contactUser)) {
      ui.contactUser = "";
    }
    if (!ui.contactUser && ui.contacts.length) {
      ui.contactUser = ui.contacts[0].user_id;
    }
    renderContactsList();
    renderContactPlaces();
    if (ui.contactUser) {
      await loadContactDetail(ui.contactUser);
    } else {
      $("contacts-title").textContent = "还没有认识的人";
      $("contacts-detail").innerHTML =
        "<p class='muted'>等她在群里见过人之后，这里就有画像了。</p>";
    }
  } catch (error) {
    list.innerHTML = `<p class='muted'>读取失败：${error.message || error}</p>`;
  }
}

/** 通讯录里那张小头像：先出头字，取到 QQ 头像再盖上去（用户 m13421）。 */
function contactAvatar(item) {
  const box = el("span", "contact-avatar-box");
  const label = String(item.name || item.user_id || "?").trim();
  box.appendChild(el("span", "contact-avatar-initial", label ? Array.from(label)[0] : "?"));
  const img = el("img", "contact-avatar");
  img.alt = "";
  img.dataset.qq = String(item.user_id || "");
  img.addEventListener("load", () => img.classList.add("loaded"));
  box.appendChild(img);
  return box;
}

/** 名单画完之后再补头像：网络慢不拖住列表，取不到就留着头字。 */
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
    /* 头像只是装饰：取不到就留着头字，不打扰用户 */
  }
}

/** 一个会话在人话里叫什么：有备注用备注，没有就按「群/私聊 + 号码」。 */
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

/** 同一个人在几个地方各叫什么（用户 m14014）。 */
function contactPlaces(cards) {
  return Object.entries(cards || {})
    .map(([sessionId, card]) => ({ where: sessionPlaceLabel(sessionId), card: String(card || "") }))
    .filter((item) => item.card);
}

function renderContactsList() {
  const box = $("contacts-list");
  const keyword = ($("contacts-search") ? $("contacts-search").value : "").trim();
  box.innerHTML = "";
  const rows = ui.contacts.filter((item) => {
    if (!keyword) return true;
    return (
      String(item.name || "").includes(keyword) ||
      String(item.user_id || "").includes(keyword) ||
      String(item.digest || "").includes(keyword) ||
      String(item.qq_name || "").includes(keyword)
    );
  });
  if (!rows.length) {
    box.appendChild(el("p", "muted", keyword ? "没有匹配的人。" : "还没有认识的人。"));
    return;
  }
  rows.forEach((item) => {
    const row = el("div", "contact-row");
    row.classList.toggle("active", item.user_id === ui.contactUser);
    row.dataset.user = item.user_id;
    const head = el("div", "contact-row-head");
    head.appendChild(contactAvatar(item));
    head.appendChild(el("strong", "", item.name || item.user_id));
    (item.bonds || []).forEach((bond) => {
      head.appendChild(contactBadge(bond, "pill pill-bond"));
    });
    (item.claims || []).forEach((bond) => {
      head.appendChild(contactBadge(`${bond}？`, "pill pill-claim"));
    });
    row.appendChild(head);
    const meta = el(
      "div",
      "contact-row-meta",
      `${item.level || "陌生人"} · 好感 ${Math.round(Number(item.affinity) || 0)} · 聊过 ${item.message_count || 0} 句 · ${formatStamp(item.last_seen_at)}`,
    );
    row.appendChild(meta);
    const places = contactPlaces(item.cards);
    if (places.length > 1) {
      row.appendChild(
        el(
          "div",
          "contact-row-cards",
          "在 " +
            places
              .map((place) => `${place.where}叫「${place.card}」`)
              .join(" · "),
        ),
      );
    }
    if (item.digest) {
      row.appendChild(el("div", "contact-row-digest", item.digest));
    }
    box.appendChild(row);
  });
  fillAvatars(box);
}

function renderContactPlaces() {
  const box = $("contacts-places");
  if (!box) return;
  box.innerHTML = "";
  const options = scopeOptions({ withMembers: true });
  if (!options.length) {
    box.appendChild(el("p", "muted", "还没有白名单会话。"));
    return;
  }
  options.forEach((item) => {
    box.appendChild(el("div", "contact-place", item.label));
  });
}

/** 好感日志里的来源标签：一眼看出这次是谁改的。 */
const AFFINITY_SOURCE_LABELS = {
  chat: "她自己判断",
  presence: "混脸熟",
  decay: "慢慢回落",
  consolidate: "睡眠整理",
  remember: "当场记住",
  manual: "手动改的",
};

async function loadContactDetail(userId) {
  const session = $("contacts-session") ? $("contacts-session").value : "";
  const box = $("contacts-detail");
  box.innerHTML = "<p class='muted'>加载中…</p>";
  try {
    const data = await apiGet("profile/person", { session, user_id: userId });
    ui.contactDetail = data;
    renderContactDetail(data);
  } catch (error) {
    box.innerHTML = `<p class='muted'>读取失败：${error.message || error}</p>`;
  }
}

function renderContactDetail(data) {
  const box = $("contacts-detail");
  const person = data.person || {};
  ui.contactUser = data.user_id;
  $("contacts-title").textContent = `${person.name || data.user_id}（QQ ${data.user_id}）`;
  box.innerHTML = "";
  renderContactsList();

  // 零、她对他已知的概况：认识多久、聊过多少、群名片、关系上限
  const metaCard = el("div", "contact-section");
  const metaBits = [];
  if (person.days_known) metaBits.push(`认识 ${person.days_known} 天`);
  if (person.message_count) metaBits.push(`聊过 ${person.message_count} 句`);
  if (person.qq_name) metaBits.push(`昵称「${person.qq_name}」`);
  const cards = Object.entries(person.cards || {});
  cards.forEach(([sessionId, card]) => {
    if (card) metaBits.push(`在「${sessionPlaceLabel(sessionId)}」叫「${card}」`);
  });
  const caps = (data.bonds_config || [])
    .filter((item) => (person.affinities || []).includes(item.name))
    .map((item) => Number(item.cap) || 0);
  const capIndex = caps.length ? Math.max(...caps) : null;
  const levels = (data.levels_config || [])
    .map((item) => item.name)
    .filter(Boolean);
  if (capIndex !== null && levels.length) {
    const capName = levels[Math.max(0, Math.min(capIndex, levels.length - 1))] || "";
    metaBits.push(`关系上限：${capName}级`);
  }
  metaCard.appendChild(
    el("h3", "", `概况${person.digest ? `｜${person.digest}` : ""}`),
  );
  metaCard.appendChild(
    el("p", "hint-line", metaBits.join("；") || "才刚认识，还没聊过几句。"),
  );
  metaCard.appendChild(
    el(
      "p",
      "hint-line",
      "好感度：说话时每轮由她自己判断（有每轮与每天上限），他露个面也会长一点（混脸熟），" +
        "长期不理则每天慢慢回落。",
    ),
  );
  box.appendChild(metaCard);

  // 一、关系：这一页只放摘要（一长条关系表会把整页顶下去），要改点「管理关系…」进弹窗
  const bondCard = el("div", "contact-section");
  const bondHead = el("div", "section-head");
  bondHead.appendChild(el("h3", "", "关系"));
  const bondEdit = el("button", "ghost tiny", "管理关系…");
  bondEdit.type = "button";
  bondEdit.addEventListener("click", openBondDialog);
  bondHead.appendChild(bondEdit);
  bondCard.appendChild(bondHead);
  const bonds = data.bonds || [];
  const bondSummary = el("div", "bond-summary");
  bonds
    .filter((item) => item.status === "current")
    .forEach((item) => bondSummary.appendChild(el("span", "pill pill-bond", item.type)));
  bonds
    .filter((item) => item.status === "claimed")
    .forEach((item) =>
      bondSummary.appendChild(el("span", "pill pill-claim", `${item.type}（他自称）`)),
    );
  const pastCount = bonds.filter((item) => item.status === "past").length;
  if (pastCount) bondSummary.appendChild(el("span", "pill pill-past", `曾经 ${pastCount} 段`));
  if (!bonds.length) bondSummary.appendChild(el("span", "muted", "还没定过关系。"));
  bondCard.appendChild(bondSummary);
  box.appendChild(bondCard);

  // 二、好感度：这一页只留一条概要（数值 + 当前档位），滑杆和分级说明点「调整…」进弹窗
  const affinityCard = el("div", "contact-section");
  const affinityHead = el("div", "section-head");
  affinityHead.appendChild(el("h3", "", "好感度"));
  const affinityEdit = el("button", "ghost tiny", "调整…");
  affinityEdit.type = "button";
  affinityEdit.addEventListener("click", openAffinityDialog);
  affinityHead.appendChild(affinityEdit);
  affinityCard.appendChild(affinityHead);
  const affinityValue = Math.round(Number(person.affinity) || 0);
  const affinityBar = el("div", "affinity-bar");
  const affinityFill = el("i");
  // -100~100 映射到 0~100%：中点 50% 就是"不好不坏"
  affinityFill.style.width = `${Math.max(0, Math.min(100, (affinityValue + 100) / 2))}%`;
  affinityBar.appendChild(affinityFill);
  const affinitySummary = el("div", "affinity-summary");
  affinitySummary.appendChild(affinityBar);
  affinitySummary.appendChild(el("span", "affinity-value", `${affinityValue} / 100`));
  affinitySummary.appendChild(
    el("span", "pill", person.level ? person.level.name : "陌生人"),
  );
  affinityCard.appendChild(affinitySummary);
  // 她想不想这个人：这是"正在发生的状态"，不是设置，所以留在页面上
  const missInfo = data.miss || {};
  const missValue = Number(missInfo.value || 0);
  const missThreshold = Number(data.miss_threshold || 0.7);
  affinityCard.appendChild(
    el(
      "p",
      "hint-line",
      missInfo.waiting
        ? `想念：0.00 —— 刚聊过（或者她刚主动找过他），`
          + `再过 ${Number(missInfo.ready_in_minutes || 0)} 分钟才开始攒`
          + "（这是设计如此：每次直接跟她说话都会清零重来）"
        : `想念：${missValue.toFixed(2)} / ${missThreshold.toFixed(2)}`
          + (missValue >= missThreshold
            ? "——到点了，她会主动去找这个人"
            : "（越接近阈值越想找人；孤独感越高涨得越快）"),
    ),
  );
  box.appendChild(affinityCard);

  // 二点二、信赖值（T15-S3）：-1 ~ +1，0 是"还没判断"。**只读**——
  // 它只靠事件与夜间整理里的小额评估变化，没有手动加减的入口（用户拍板）。
  const trustValue = Math.max(-1, Math.min(1, Number(person.trust) || 0));
  const trustLabel = (value) => {
    if (value >= 0.6) return "基本不用怀疑";
    if (value >= 0.3) return "信得过";
    if (value >= 0.1) return "多半会信";
    if (value > -0.1) return "还没判断";
    if (value > -0.3) return "多留个心眼";
    if (value > -0.6) return "不太信";
    return "基本不信";
  };
  const trustCard = el("div", "contact-section");
  const trustHead = el("div", "section-head");
  trustHead.appendChild(el("h3", "", "信赖值"));
  trustHead.appendChild(el("span", "pill", trustLabel(trustValue)));
  trustCard.appendChild(trustHead);
  const trustBar = el("div", "affinity-bar");
  const trustFill = el("i");
  // -1~+1 映射到 0~100%：中点 50% 就是"还没判断"
  trustFill.style.width = `${Math.max(0, Math.min(100, (trustValue + 1) * 50))}%`;
  if (trustValue < 0) trustFill.classList.add("negative");
  trustBar.appendChild(trustFill);
  const trustSummary = el("div", "affinity-summary");
  trustSummary.appendChild(trustBar);
  trustSummary.appendChild(
    el(
      "span",
      "affinity-value",
      `${trustValue > 0 ? "+" : ""}${trustValue.toFixed(1)} / ±1.0`,
    ),
  );
  trustCard.appendChild(trustSummary);
  const trustNotes = Array.isArray(person.trust_notes) ? person.trust_notes.slice(0, 3) : [];
  if (trustNotes.length) {
    const trustList = el("div", "list");
    trustList.appendChild(el("p", "hint-line", "最近几次变化："));
    trustNotes.forEach((item) => {
      const delta = Number(item.delta) || 0;
      trustList.appendChild(
        el(
          "div",
          "contact-line muted",
          `${formatStamp(item.at)} ${delta >= 0 ? "+" : ""}${delta.toFixed(2)}`
            + `（${item.reason || "没写原因"}）`,
        ),
      );
    });
    trustCard.appendChild(trustList);
  }
  trustCard.appendChild(
    el(
      "p",
      "hint-line",
      "这一项只靠日常相处和事件慢慢变：兑现过的承诺、给过的建议、帮过的忙才算，"
        + "而且要有原话对得上。30 天没互动，负信赖会慢慢淡回中间。"
        + "它只是她心里的印象，不是「听谁的」的概率。",
    ),
  );
  box.appendChild(trustCard);

  // 二点五、她记着的账：记了就会对他冷一档，所以这里要写清现在算不算数
  const grudge = data.grudge;
  const grudgeCard = el("div", "contact-section");
  grudgeCard.appendChild(el("h3", "", "她记着的账"));
  if (grudge) {
    const days = Number(grudge.days || 0);
    grudgeCard.appendChild(
      el(
        "p",
        "hint-line",
        days < 1
          ? `${grudge.reason}（今天记的）`
          : `${grudge.reason}（${formatStamp(grudge.at)} 记的，已经 ${Math.ceil(days)} 天）`,
      ),
    );
  } else {
    grudgeCard.appendChild(el("p", "hint-line", "没记：他没做过让她记着的事。"));
  }
  grudgeCard.appendChild(
    el(
      "p",
      "hint-line",
      grudge
        ? "她现在对他冷一档：只在跟他说话时提这件事，别人面前不说。"
        : "记了账就会让他这一档冷下来（只在跟他说话时）。",
    ),
  );
  const grudgeRow = el("div", "row");
  const grudgeInput = el("input");
  grudgeInput.placeholder = "手动记一笔：他答应的事又没做";
  grudgeInput.dataset.act = "grudge-text";
  const grudgeAdd = el("button", "small", "记一笔");
  grudgeAdd.dataset.act = "grudge-add";
  grudgeRow.appendChild(grudgeInput);
  grudgeRow.appendChild(grudgeAdd);
  if (grudge) {
    const grudgeResolve = el("button", "small primary", "算了");
    grudgeResolve.dataset.act = "grudge-resolve";
    const grudgeDelete = el("button", "small danger", "删掉");
    grudgeDelete.dataset.act = "grudge-delete";
    grudgeRow.appendChild(grudgeResolve);
    grudgeRow.appendChild(grudgeDelete);
  }
  grudgeCard.appendChild(grudgeRow);
  box.appendChild(grudgeCard);

  // 三、称呼与备注
  const fieldCard = el("div", "contact-section");
  fieldCard.appendChild(el("h3", "", "称呼与备注"));
  const callMe = el("input");
  callMe.placeholder = "他让你怎么称呼自己";
  callMe.value = person.call_me || "";
  callMe.dataset.act = "field-call-me";
  const callHim = el("input");
  callHim.placeholder = "你怎么称呼他";
  callHim.value = person.call_him || "";
  callHim.dataset.act = "field-call-him";
  const note = el("input");
  note.placeholder = "备注（只给你看，不进模型）";
  note.value = person.note || "";
  note.dataset.act = "field-note";
  const digest = el("input");
  digest.placeholder = "缩略版画像（给别人看的那一行）";
  digest.value = person.digest || "";
  digest.dataset.act = "field-digest";
  [callMe, callHim, note, digest].forEach((node) => fieldCard.appendChild(node));
  const saveFields = el("button", "primary tiny", "保存这些字段");
  saveFields.dataset.act = "fields-save";
  fieldCard.appendChild(saveFields);
  box.appendChild(fieldCard);

  // 四、事实列表
  const factCard = el("div", "contact-section");
  factCard.appendChild(el("h3", "", "关于他（事实）"));
  const factRows = el("div", "list");
  // 攒多了会很长：置顶的永远在，其余默认只显示最近几条，想看全部再展开
  const allFacts = data.facts || [];
  const pinnedFacts = allFacts.filter((item) => item.pinned);
  const restFacts = allFacts.filter((item) => !item.pinned);
  const FACT_PREVIEW = 8;
  const visibleFacts = [...pinnedFacts, ...restFacts.slice(0, FACT_PREVIEW)];
  const hiddenFacts = restFacts.slice(FACT_PREVIEW);
  const factRow = (item, target = factRows) => {
    const row = el("div", "contact-line");
    const kind = el("span", "pill", item.kind || "其他");
    row.appendChild(kind);
    const text = el("span", "", item.text || "");
    if (item.pinned) text.classList.add("pinned");
    row.appendChild(text);
    if (item.status && item.status !== "active") {
      row.appendChild(el("span", "muted", `（${item.status === "past" ? "已过期" : "待确认"}）`));
    }
    if (item.evidence) {
      row.appendChild(el("span", "muted", `｜原话：${item.evidence}`));
    }
    if (item.last_confirmed_at) {
      row.appendChild(
        el("span", "muted", `｜${formatStamp(item.last_confirmed_at)}`),
      );
    }
    const pin = el("button", "ghost tiny", item.pinned ? "取消置顶" : "置顶");
    pin.dataset.act = "fact-pin";
    pin.dataset.id = item.id;
    pin.dataset.pinned = item.pinned ? "0" : "1";
    row.appendChild(pin);
    const drop = el("button", "ghost tiny", "删");
    drop.dataset.act = "fact-delete";
    drop.dataset.id = item.id;
    row.appendChild(drop);
    target.appendChild(row);
  };
  // 注意：不能写成 forEach(factRow)——forEach 会把「下标」当第二个参数传进去，
  // target 就成了数字，appendChild 直接报错（画像整块读不出来）。
  visibleFacts.forEach((item) => factRow(item));
  if (hiddenFacts.length) {
    const more = el("details", "contact-more");
    more.appendChild(el("summary", "", `还有 ${hiddenFacts.length} 条（展开）`));
    const moreBox = el("div", "list");
    hiddenFacts.forEach((item) => factRow(item, moreBox));
    more.appendChild(moreBox);
    factRows.appendChild(more);
  }
  if (!(data.facts || []).length) {
    factRows.appendChild(el("p", "muted", "还没记下关于他的事。"));
  }
  factCard.appendChild(factRows);
  const factAdd = el("div", "contact-inline");
  const kindSelect = el("select");
  ["基本信息", "喜好", "厌恶", "习惯", "关系", "约定", "近况", "other"].forEach((kind) =>
    kindSelect.appendChild(option(kind, kind)),
  );
  const factInput = el("input");
  factInput.placeholder = "例如：喜欢猫 / 生日是 10 月 3 日";
  factInput.dataset.act = "fact-input";
  const factButton = el("button", "primary tiny", "记下");
  factButton.dataset.act = "fact-add";
  factAdd.appendChild(kindSelect);
  factAdd.appendChild(factInput);
  factAdd.appendChild(factButton);
  factCard.appendChild(factAdd);
  const forget = el("button", "danger tiny", "忘掉这个人");
  forget.dataset.act = "person-forget";
  factCard.appendChild(forget);
  box.appendChild(factCard);
}

/** 预览整理的结果：提示词、模型原话、解析出来的 JSON 都摆出来。 */
/**
 * 关系编辑弹窗：当前 / 他自称 / 曾经 + 加关系。
 * 每一行改完就地重画（数据已经由 loadContacts 重新取过），不用关掉再开。
 */
function openBondDialog() {
  openCustomDialog({
    title: "关系",
    hint: "「她认定」是她自己的判断；「他自称」只是他说过、还没被认下。标了唯一的类型，同一个人身上只会有一条。",
    confirmText: "关闭",
    hideCancel: true,
    onSubmit: () => true,
    build: (body) => {
      const paint = () => {
        body.innerHTML = "";
        const detail = ui.contactDetail || {};
        const bonds = detail.bonds || [];
        const groups = [
          { key: "current", title: "她认定的", hint: "" },
          { key: "claimed", title: "他自称的", hint: "认不认由她决定" },
          { key: "past", title: "曾经的", hint: "留着当记录，也可以删掉" },
        ];
        groups.forEach((group) => {
          const rows = bonds.filter((item) => item.status === group.key);
          if (!rows.length) return;
          const block = el("div", "bond-group");
          const head = el("div", "bond-group-title");
          head.appendChild(el("span", "", group.title));
          head.appendChild(el("span", "muted", `${rows.length}${group.hint ? ` · ${group.hint}` : ""}`));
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
                ? `${item.type}（${item.since_text || "？"} → ${item.until_text || "？"}）`
                : group.key === "claimed"
                  ? `${item.type}（他自称${item.since_text ? `，${item.since_text}` : ""}）`
                  : item.since_text
                    ? `${item.type}（${item.since_text} 起）`
                    : item.type;
            row.appendChild(el("span", pillClass, text));
            const box = el("div", "row-item");
            if (group.key === "current") {
              const close = el("button", "small ghost", "解除");
              close.dataset.act = "bond-close";
              close.dataset.id = item.id;
              box.appendChild(close);
            } else if (group.key === "claimed") {
              const accept = el("button", "small primary", "认下");
              accept.dataset.act = "bond-accept";
              accept.dataset.id = item.id;
              box.appendChild(accept);
              const drop = el("button", "small danger", "删掉");
              drop.dataset.act = "bond-delete";
              drop.dataset.id = item.id;
              box.appendChild(drop);
            } else {
              const drop = el("button", "small danger", "删掉");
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
        if (!bonds.length) body.appendChild(el("p", "muted", "还没定过关系。"));

        const add = el("div", "bond-add");
        const bondSelect = el("select");
        (detail.bonds_config || []).forEach((item) =>
          bondSelect.appendChild(option(item.name, item.unique ? `${item.name}（唯一）` : item.name)),
        );
        const assertSelect = el("select");
        assertSelect.appendChild(option("她的判断", "她认定"));
        assertSelect.appendChild(option("他自称", "他自称"));
        const addButton = el("button", "primary small", "加关系");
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

/** 好感度弹窗：滑杆 + 当前档位说明 + 最近 8 次变化。 */
function openAffinityDialog() {
  openCustomDialog({
    title: "好感度",
    hint: "0 是陌生人，越高越亲近；说话时每轮由她自己判断（有每轮与每天上限），他露个面也会长一点，长期不理每天慢慢回落。",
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
            `现在这一级：${person.level ? person.level.name : "陌生人"}` +
              (person.level && person.level.prompt ? `——${person.level.prompt}` : ""),
          ),
        );
        if (person.level && (person.level.deny || []).length) {
          body.appendChild(el("p", "hint-line", `还不能：${(person.level.deny || []).join("、")}`));
        }

        const logs = detail.affinity_logs || [];
        if (logs.length) {
          const list = el("div", "list");
          list.appendChild(el("p", "hint-line", "最近 8 次变化："));
          logs.slice(0, 8).forEach((item) => {
            const sourceText = AFFINITY_SOURCE_LABELS[String(item.source || "")] || "";
            list.appendChild(
              el(
                "div",
                "contact-line muted",
                `${formatStamp(item.at)} ${Number(item.delta) >= 0 ? "+" : ""}${Math.round(Number(item.delta) * 10) / 10}` +
                  `（${item.reason || "没写原因"}${sourceText ? `｜${sourceText}` : ""}）`,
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

function renderConsolidatePreview(result) {
  const box = $("contacts-detail");
  if (!box) return;
  const card = el("div", "contact-section contact-preview");
  card.appendChild(el("h3", "", "整理预览（没有写库）"));
  card.appendChild(el("p", "hint-line", result.note || ""));
  const parsed = result.parsed || {};
  const summary = [];
  if ((parsed.memories || []).length) summary.push(`要点 ${parsed.memories.length} 条`);
  if ((parsed.facts || []).length) summary.push(`关于他的事 ${parsed.facts.length} 条`);
  if ((parsed.relations || []).length) summary.push(`关系 ${parsed.relations.length} 条`);
  if ((parsed.digests || {}) && Object.keys(parsed.digests || {}).length) {
    summary.push(`缩略版 ${Object.keys(parsed.digests).length} 份`);
  }
  if (parsed.dream) summary.push("做了一个梦");
  card.appendChild(el("p", "", summary.join("、") || "模型没给出可用的改动"));
  const raw = el("pre", "contact-preview-raw");
  raw.textContent = (result.raw || "").slice(0, 1200);
  card.appendChild(el("p", "hint-line", "模型原话："));
  card.appendChild(raw);
  const promptBox = el("details", "contact-preview-prompt");
  promptBox.appendChild(el("summary", "", "看喂进去的提示词"));
  const user = el("pre", "contact-preview-raw");
  user.textContent = ((result.preview || {}).user || "").slice(0, 4000);
  promptBox.appendChild(user);
  card.appendChild(promptBox);
  box.insertBefore(card, box.firstChild);
}

async function contactAction(node) {
  const act = node.dataset.act;
  const session = $("contacts-session").value;
  const userId = ui.contactUser;
  if (!session || !userId) return;
  const detail = ui.contactDetail || {};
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
      await apiPost("profile/bond", { session, user_id: userId, action: "accept", id: node.dataset.id, policy: "replace" });
    } else if (act === "bond-delete") {
      await apiPost("profile/bond", { session, user_id: userId, action: "delete", id: node.dataset.id });
    } else if (act === "fact-add") {
      const box = node.parentElement;
      const kind = box.querySelector("select").value;
      const input = box.querySelector("input");
      if (!input.value.trim()) throw new Error("先写点什么");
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
      const slider = node.parentElement.querySelector("input[type=range]");
      await apiPost("profile/affinity", {
        session,
        user_id: userId,
        value: Number(slider.value),
        reason: "主人手动调的",
      });
    } else if (act === "grudge-add") {
      const input = node.parentElement.querySelector("[data-act=grudge-text]");
      const reason = (input && input.value.trim()) || "";
      if (!reason) {
        toast("先写一句她记着的事");
        return;
      }
      await apiPost("profile/grudge", { session, user_id: userId, action: "add", reason });
    } else if (act === "grudge-resolve") {
      await apiPost("profile/grudge", { session, user_id: userId, action: "resolve" });
    } else if (act === "grudge-delete") {
      await apiPost("profile/grudge", { session, user_id: userId, action: "delete" });
    } else if (act === "fields-save") {
      const box = node.parentElement;
      await apiPost("profile/person", {
        session,
        user_id: userId,
        call_me: box.querySelector("[data-act=field-call-me]").value,
        call_him: box.querySelector("[data-act=field-call-him]").value,
        note: box.querySelector("[data-act=field-note]").value,
        digest: box.querySelector("[data-act=field-digest]").value,
      });
    } else if (act === "person-forget") {
      // 插件页在 sandbox 的 iframe 里跑，没有 allow-modals：
      // window.confirm 会被浏览器拦掉（点了没反应），只能用自己的弹窗
      const sure = await confirmDialog({
        title: "忘掉这个人",
        message: "画像、事实、关系、好感记录都会删掉，而且没法撤回。",
        confirmText: "忘掉他",
      });
      if (!sure) return;
      await apiPost("profile/forget", { session, user_id: userId });
      ui.contactUser = "";
    } else {
      return;
    }
    toast("改好了");
    await loadContacts();
  } catch (error) {
    toast(error.message || "没改成");
  }
}

async function loadMemories() {
  const list = $("memory-list");
  list.innerHTML = "<p class='muted'>加载中…</p>";
  ui.memorySelection = new Set();
  try {
    const session = $("memory-session").value;
    const params = {
      session,
      node_id: $("memory-node").value,
      type: $("memory-type").value,
      scope: $("memory-scope").value,
      q: $("memory-keyword").value,
    };
    const [data, stats] = await Promise.all([
      apiGet("memories", params),
      apiGet("memories/stats", { session }),
    ]);
    const statsBox = $("memory-stats");
    statsBox.innerHTML = "";
    [
      `总数 ${stats.total}`,
      `场景 ${stats.by_type?.scene || 0}`,
      `内心 ${stats.by_type?.inner || 0}`,
      `互动 ${stats.by_type?.interaction || 0}`,
      `今日新增 ${stats.today_added}`,
      `今日召回 ${stats.today_recalled}`,
      `平均权重 ${stats.avg_weight}`,
    ].forEach((text) => statsBox.appendChild(el("span", "", text)));

    // 上次整理到底干了什么：不写这一行，"记忆没变化"永远只能靠猜
    try {
      const session = $("memory-session") ? $("memory-session").value : "";
      const logs = await apiGet("logs", { session, type: "consolidate", limit: 3 });
      const rows = logs.events || [];
      if (rows.length) {
        const last = rows[0];
        statsBox.appendChild(
          el("span", "", `上次整理：${last.text || "（没写说明）"}`),
        );
      } else {
        statsBox.appendChild(el("span", "", "上次整理：还没有跑过（她睡下 20 分钟后会整理一次）"));
      }
    } catch (error) {
      statsBox.appendChild(el("span", "", "上次整理：读不到"));
    }

    list.innerHTML = "";
    (data.memories || []).forEach((memory) => {
      const item = el("div", "list-item");
      item.classList.add("selectable");
      item.appendChild(rowCheckbox(item, memory.id, "memorySelection"));
      const info = el("div");
      info.appendChild(el("div", "", memory.content));
      info.appendChild(
        el(
          "div",
          "meta",
          `${memoryStamp(memory.created_at)} · [${memory.id}] ${memory.scope} · ${
            memory.node_id || "无节点"
          } · ${memory.type} · 权重 ${Number(memory.weight).toFixed(
            2,
          )} · 召回 ${memory.recall_count}` +
            // 整理过的记忆正文会换成要点、原文挪到 context：不标出来会以为"整理没跑"
            (memory.tier === "gist" ? "　· 已整理成要点" : "　· 原文"),
        ),
      );
      item.appendChild(info);
      const box = el("div", "inline");
      const more = el("button", "small", "详情");
      more.title = "看这条记忆的完整字段（含整理前的原文）";
      more.addEventListener("click", () => openMemoryDetail(memory));
      const edit = el("button", "small", "编辑");
      edit.addEventListener("click", () => openMemoryDialog(memory));
      const del = el("button", "small danger", "删除");
      del.addEventListener("click", async () => {
        const ok = await confirmDialog({
          title: "删除这条记忆？",
          message: `删掉之后就再也想不起来了：\n${memory.content}`,
          confirmText: "删除",
        });
        if (!ok) return;
        await apiPost("memories/delete", { id: memory.id });
        loadMemories();
      });
      box.appendChild(edit);
      box.appendChild(del);
      box.insertBefore(more, edit);
      item.appendChild(box);
      list.appendChild(item);
    });
    if (!(data.memories || []).length) list.appendChild(el("p", "muted", "没有符合条件的记忆。"));
  } catch (error) {
    list.innerHTML = "";
    list.appendChild(el("p", "muted", error.message || "加载失败"));
  }
}

async function addMemory() {
  const session = $("memory-session").value;
  if (!session) {
    toast("先选择一个会话");
    return;
  }
  openMemoryDialog(null, {
    session_id: session,
    node_id: $("memory-node").value || "",
    type: $("memory-type").value || "scene",
    scope: $("memory-scope").value || "",
    weight: 0.6,
  });
}

const MEMORY_TYPE_CHOICES = [
  { value: "scene", label: "场景（在这个地方发生过什么）" },
  { value: "interaction", label: "互动（和谁聊过什么）" },
  { value: "relation", label: "关系（对某个人的印象）" },
  { value: "inner", label: "内心（她自己的想法）" },
  { value: "event", label: "事件（某件具体的事）" },
];

const MEMORY_SCOPE_CHOICES = [
  { value: "", label: "用全局设置里的默认作用域" },
  { value: "node", label: "只属于这个地点" },
  { value: "group", label: "本会话都能想起" },
  { value: "persona", label: "同一个人格在哪都能想起" },
  { value: "group_persona", label: "本会话 + 该人格" },
  { value: "global", label: "所有会话共享" },
];

/** 记忆编辑 / 新增弹窗。memory 为 null 表示新增。 */
function openMemoryDialog(memory, preset = {}) {
  const base = memory || preset;
  const editing = Boolean(memory);
  openFormDialog({
    title: editing ? `编辑记忆 #${memory.id}` : "新增记忆",
    hint: "记忆会在「同一个会话 + 同一个地点」被召回，写清楚「谁、聊了什么、她怎么想」最有用。",
    confirmText: editing ? "保存" : "添加",
    fields: [
      {
        key: "content",
        label: "记忆内容",
        type: "textarea",
        rows: 3,
        placeholder: "例如：小明说他最近加班很累，我有点心疼",
        hint: "会原样写进提示词，尽量一句话说完。",
      },
      {
        key: "type",
        label: "类型",
        type: "select",
        options: MEMORY_TYPE_CHOICES,
        hint: "只是分类标签，影响筛选和提示词里的措辞。",
      },
      {
        key: "scope",
        label: "作用域",
        type: "select",
        options: MEMORY_SCOPE_CHOICES,
        hint: "决定这条记忆能被哪些会话/地点想起来。",
      },
      {
        key: "node_id",
        label: "绑定地点",
        type: "select",
        options: [{ value: "", label: "（不限地点）" }].concat(
          nodes().map((node) => ({ value: node.id, label: node.name || node.id })),
        ),
        hint: "绑到某个地点后，只有她在那儿时才会想起；不限地点则哪里都能想起。",
      },
      {
        key: "weight",
        label: "权重",
        type: "number",
        step: "0.05",
        min: "0",
        max: "1",
        hint: "0~1，越高越容易被想起来（0.5 左右比较合适）。",
      },
      {
        key: "emotion",
        label: "情绪标签",
        type: "text",
        placeholder: "例如：开心 / 心疼 / 有点介意",
        hint: "选填，会显示在记忆后面，影响她复述时的语气。",
      },
    ],
    values: {
      content: base.content || "",
      type: base.type || "scene",
      scope: base.scope || "",
      node_id: base.node_id || "",
      weight: base.weight ?? 0.6,
      emotion: base.emotion || "",
    },
    onSubmit: async (values) => {
      if (!values.content) {
        toast("记忆内容不能为空");
        return false;
      }
      if (editing) {
        const payload = { id: memory.id, ...values };
        // 「用默认作用域」在编辑时表示"不改"，否则会把 scope 写成空串，
        // 而空作用域在召回时匹配不上任何模式，等于这条记忆再也想不起来。
        if (!payload.scope) payload.scope = memory.scope || "";
        await apiPost("memories/update", payload);
      } else {
        if (!base.session_id) {
          toast("先选择一个会话");
          return false;
        }
        await apiPost("memories/create", { session_id: base.session_id, ...values });
      }
      toast(editing ? "已保存" : "已添加");
      loadMemories();
      return true;
    },
  });
}

