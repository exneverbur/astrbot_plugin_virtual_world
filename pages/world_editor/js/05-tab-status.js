/* ================================================================== */
/* 实时状态                                                             */
/* ================================================================== */

/** 手改群名片（走平台的 set_group_card）。 */
async function saveNickname() {
  const sessionId = $("status-session").value;
  const text = String($("status-nickname").value || "").trim();
  if (!sessionId) return;
  if (!text) {
    toast("名片不能为空");
    return;
  }
  try {
    const result = await apiPost("state/action", {
      session: sessionId,
      action: "set_nickname",
      text,
    });
    // 这一组里的每个群都会改一遍，回执里说清改了几个
    toast(result.ok ? result.note || "群名片已改" : result.reason || "改名片失败");
    refreshStatus();
  } catch (error) {
    toast(error.message || "改名片失败");
  }
}

/** 锁定 / 解锁 / 恢复原名。 */
async function nicknameAction(action) {
  const sessionId = $("status-session").value;
  if (!sessionId) return;
  try {
    const result = await apiPost("state/action", { session: sessionId, action });
    if (action === "refresh_nickname") {
      toast(result.ok ? `读到了她现在的群名片：「${result.card}」` : result.note || "没读到群名片");
    } else {
      toast(result.note || "已执行");
    }
    refreshStatus();
  } catch (error) {
    toast(error.message || "执行失败");
  }
}

/** 所有"选会话"的控件（顶栏那个是**唯一真相**，其余都跟它走）。 */
const SCOPE_SESSION_IDS = [
  "status-session",
  "memory-session",
  "debug-session",
  "log-session",
  "map-session",
  "schedule-session",
  "contacts-session",
];

function scopeSession() {
  const top = $("status-session");
  return top ? String(top.value || "") : "";
}

/**
 * 把"当前会话"同步到所有页面自己的选择器上。
 *
 * 为什么要有这一层（复核报告 P2-3）：以前顶栏选了 B，记忆页可能还停在 A——
 * 页面看着同一个会话，查的却是另一条。现在**只有一个 scope**：
 * 任何一个选择器改了，其余全部跟上，正在看的那一页立刻重读。
 */
function setScopeSession(value, sourceId = "") {
  const wanted = String(value || "");
  SCOPE_SESSION_IDS.forEach((id) => {
    if (id === sourceId) return;
    const select = $(id);
    if (!select) return;
    if (String(select.value || "") !== wanted) select.value = wanted;
  });
  updateScopeNote();
  return wanted;
}

/** 顶栏那一行小字：这个会话属于哪一档（角色组 / 具体会话）。 */
function updateScopeNote() {
  const note = $("scope-note");
  if (!note) return;
  const value = scopeSession();
  if (!value) {
    note.textContent = "";
    return;
  }
  // 组代表会话 → 说她"这一处"共享；组里的成员会话 → 说明它就是这条会话本身
  const group = typeof groupOwning === "function" ? groupOwning(value) : null;
  const label = (typeof sessionLabel === "function" && sessionLabel(value)) || value;
  if (group && String(group.representative || group.representative_session || "") === value) {
    note.textContent = `角色组共享（${group.name || "这一组"}）`;
  } else if (group) {
    note.textContent = `具体会话：${label}`;
  } else {
    note.textContent = `具体会话：${label}`;
  }
}

/** 换了会话之后，把**当前这一页**的数据重读一遍（别的页切过去时会自己按新会话读）。 */
function refreshScopePage() {
  // 导航是 `#tabs` 里一排 button[data-tab]（不是 .nav-item）
  const active = document.querySelector("#tabs button.active");
  const tab = active ? String(active.dataset.tab || "") : "";
  // 与 showTab() 里那张表保持同一套函数名（那些才是真正会按会话重读的入口）
  const loaders = {
    status: "refreshStatus",
    events: "loadEvents",
    materials: "refreshMaterialsPage",
    memories: "refreshMemoriesPage",
    logs: "loadLogs",
    debug: "refreshDebugPage",
    contacts: "loadContacts",
    map: "loadOverview",
  };
  const name = loaders[tab];
  if (!name) return;
  const fn = window[name];
  if (typeof fn === "function") fn();
}

function renderSessionSelects() {
  const options = scopeOptions();
  SCOPE_SESSION_IDS.forEach((id) => {
    const select = $(id);
    if (!select) return;
    const previous = select.value;
    select.innerHTML = "";
    if (!options.length) {
      select.appendChild(option("", "（还没有白名单会话）"));
      return;
    }
    options.forEach((item) => select.appendChild(option(item.value, item.label)));
    select.value = options.some((item) => item.value === previous)
      ? previous
      : options[0].value;
  });
  // 全部先对齐到顶栏那一份，再刷新那句说明
  setScopeSession(scopeSession());
}

/**
 * 编辑器里所有"选会话"的地方都列这个：会话组 + 没进组的会话。
 *
 * ``withMembers``：连组里的成员会话也一起列（日程的落点需要——勾组是把话落在组代表那里，
 * 想指定"就说给这个群听"得能单独勾到它）。
 * ``onlyFor``：只列"这个会话那一组"的东西（它自己那个组 + 组里的会话）。
 * 日程的落点用它——落点只在"她这一处"里挑，跨组选了也没意义。
 */
function scopeOptions({ withMembers = false, onlyFor = "" } = {}) {
  const options = [];
  const grouped = new Set();
  const ownerOf = new Map();
  const scopeOwner = onlyFor ? groupOwning(onlyFor) : null;
  groups().forEach((group) => {
    if (onlyFor && (!scopeOwner || String(group.id) !== String(scopeOwner.id))) return;
    (group.sessions || []).forEach((id) => {
      grouped.add(id);
      ownerOf.set(id, group);
    });
    options.push({
      value: group.id,
      label: `组：${group.name || group.id}（${(group.sessions || []).length} 个会话）`,
      desc: (group.sessions || []).join("、") || "（还没有成员）",
    });
  });
  ui.sessions.forEach((session) => {
    const owner = ownerOf.get(session.session_id);
    if (onlyFor) {
      const belongs = owner && scopeOwner && String(owner.id) === String(scopeOwner.id);
      const isSelf = String(session.session_id) === String(onlyFor);
      if (!belongs && !isSelf) return;
    }
    if (owner && !withMembers) return;
    options.push({
      value: session.session_id,
      label: `${session.note ? session.note + " · " : ""}${session.session_id}`,
      desc:
        (session.type === "private" ? "私聊" : "群聊") +
        (owner ? ` · 属于「${owner.name || owner.id}」` : ""),
    });
  });
  // 兜底：onlyFor 指向一个已经不在名单里的会话（删过又加、id 变了）时，
  // 别给一个空列表让人没法选——退回"全都列出来"。
  if (onlyFor && !options.length) return scopeOptions({ withMembers });
  return options;
}

/**
 * 这里传进来的可能是**会话 id**，也可能是**组 id**。
 *
 * 「选会话」那一排下拉的第一个选项就是组（`options[0].value` = 组 id），
 * 只认会话 id 的话就会返回 null → 日程的落点列表直接空掉（删过会话又加回来时最容易撞上）。
 */
function groupOwning(sessionId) {
  const wanted = String(sessionId || "");
  if (!wanted) return null;
  const all = groups();
  return (
    all.find((group) => String(group.id) === wanted) ||
    all.find((group) =>
      (group.sessions || []).some((id) => String(id) === wanted),
    ) ||
    null
  );
}

const PLAN_SOURCES = {
  rule: "规则决策",
  llm: "大模型自己安排",
  schedule: "日程的后续步骤",
  forced: "极端保护（强制）",
};

/** 把计划渲染成人话，而不是一坨 JSON。 */
function formatPlan(plan) {
  if (!plan) return "（没有进行中的计划——她现在是自由状态，等下一轮 tick 再决定）";
  const lines = [];
  const source = PLAN_SOURCES[plan.source] || plan.source;
  if (source) lines.push(`来源：${source}`);
  if (plan.reason) lines.push(`原因：${plan.reason}`);
  const steps = plan.steps || [];
  const current = Number(plan.current_step || 0);
  if (steps.length) lines.push("步骤：");
  steps.forEach((step, index) => {
    const mark = index < current ? "✅" : index === current ? "▶" : "·";
    const definition = actions().find((item) => item.id === step.action);
    const name = definition ? definition.name || definition.id : step.action;
    const where = step.target_node ? ` → ${nodeLabel(step.target_node)}` : "";
    const what = (step.messages || []).length ? `：${step.messages.join(" / ")}` : "";
    lines.push(`${mark} ${name}${where}${what}`);
  });
  if (plan.valid_for) lines.push(`有效期：${Math.round(Number(plan.valid_for) / 60)} 分钟`);
  return lines.join("\n") || "（计划是空的）";
}

/** 数值条的颜色规则：精力越高越好，孤独/无聊越低越好，其余两种算中性。 */
const VALUE_TONES = {
  energy: "high",
  loneliness: "low",
  boredom: "low",
  curiosity: "neutral",
  affect: "neutral",
  valence: "polar",
  // 欲求是"想要多少"：高不算坏事，跟好奇心一样按中性上色
  desire: "neutral",
  // 睡眠压力跟孤独/无聊一样"越高越要留神"：0.40 有点困、0.70 快睡了
  sleep_pressure: "low",
};

function valueToneClass(key, value) {
  const tone = VALUE_TONES[key] || "neutral";
  if (tone === "neutral") return "neutral";
  // 换算成"该不该留神"：值越大越需要留神；
  // polar 是"以 0.5 为中性"的两极量（效价），只有偏负才需要留神。
  const worry =
    tone === "high" ? 1 - value : tone === "polar" ? Math.max(0, 0.5 - value) * 2 : value;
  if (worry < 0.4) return "good";
  if (worry < 0.7) return "mid";
  return "bad";
}

/** 「睡眠压力」那一条：不是常规数值（改不了、也不在 values 里），只在用得上的时候露出来。 */
const SLEEP_ROW = {
  key: "sleep_pressure",
  label: "睡眠压力",
  hint: "攒够了就撑不住要睡：0.40 有点困、0.70 快睡了；睡一觉会落下来。",
};

/** 什么时候才显示这一条：在夜间睡眠时段里，或者已经困了（压力 ≥ 0.40，即"有点困"档）。 */
function sleepRowVisible(data) {
  const sleep = (data || {}).sleep || {};
  const night = (data || {}).night || {};
  const pressure = num(sleep.pressure, 0);
  return Boolean(night.now) || Boolean(night.sleeping) || pressure >= 0.4;
}

function renderValueRows(values, data) {
  const box = $("status-values");
  if (!box) return;
  box.innerHTML = "";
  ui.valueDraft = {};
  ATTRS.forEach((attr) => {
    const value = num(values[attr.key], 0.5);
    const row = el("div", "value-row");
    // 语义色调交给 CSS 上色：数值大号字、进度条发光都跟着它走
    row.classList.add(`tone-${valueToneClass(attr.key, value)}`);
    row.appendChild(el("span", "value-label", attr.label));
    if (ui.valuesEdit) {
      const slider = document.createElement("input");
      slider.type = "range";
      slider.min = "0";
      slider.max = "1";
      slider.step = "0.01";
      slider.value = String(value);
      slider.title = attr.hint || "";
      const readout = el("span", "value-num", value.toFixed(2));
      slider.addEventListener("input", () => {
        const next = num(slider.value, 0.5);
        ui.valueDraft[attr.key] = next;
        readout.textContent = next.toFixed(2);
      });
      ui.valueDraft[attr.key] = value;
      row.appendChild(slider);
      row.appendChild(readout);
    } else {
      const bar = el("div", "value-bar");
      const fill = el("div", `value-fill ${valueToneClass(attr.key, value)}`);
      fill.style.width = `${Math.round(value * 100)}%`;
      bar.appendChild(fill);
      bar.title = attr.hint || "";
      row.appendChild(bar);
      row.appendChild(el("span", "value-num", value.toFixed(2)));
    }
    box.appendChild(row);
  });

  // 睡眠压力：接在那几条常规数值下面；不该显示的时候整条不进 DOM
  if (data && sleepRowVisible(data)) {
    const pressure = num((data.sleep || {}).pressure, 0);
    const tone = valueToneClass(SLEEP_ROW.key, pressure);
    const row = el("div", "value-row");
    row.classList.add(`tone-${tone}`);
    row.appendChild(el("span", "value-label", SLEEP_ROW.label));
    const bar = el("div", "value-bar");
    const fill = el("div", `value-fill ${tone}`);
    fill.style.width = `${Math.round(pressure * 100)}%`;
    bar.appendChild(fill);
    bar.title = SLEEP_ROW.hint;
    row.appendChild(bar);
    row.appendChild(el("span", "value-num", pressure.toFixed(2)));
    box.appendChild(row);
  }

  if (ui.valuesEdit) {
    const row = el("div", "row-item");
    const save = el("button", "ghost", "保存数值");
    save.type = "button";
    save.title = "把上面的数值写回她的状态（会记一条日志）";
    save.addEventListener("click", async () => {
      const sessionId = $("status-session").value;
      if (!sessionId) return;
      try {
        await apiPost("state/action", {
          session: sessionId,
          action: "set_values",
          values: ui.valueDraft,
        });
        ui.valuesEdit = false;
        toast("数值已更新");
        refreshStatus();
      } catch (error) {
        toast(error.message || "保存失败");
      }
    });
    const cancel = el("button", "ghost", "取消");
    cancel.type = "button";
    cancel.addEventListener("click", () => {
      ui.valuesEdit = false;
      refreshStatus();
    });
    row.appendChild(save);
    row.appendChild(cancel);
    box.appendChild(row);
  }

  const button = $("values-edit");
  if (button) button.textContent = ui.valuesEdit ? "完成" : "编辑数值";
  const hint = $("status-values-hint");
  if (hint) {
    hint.textContent = ui.valuesEdit
      ? "改完点「保存数值」写回状态。"
      : "可以点击右上角「编辑数值」进行修改。";
  }
}

/** 状态卡的一行：左边一个灰色小标签，右边是内容。 */
function statusLine(box, label, value, tone = "") {
  const row = el("div", `status-line${tone ? ` ${tone}` : ""}`);
  if (label) row.appendChild(el("span", "status-key", label));
  const text = el("span", "status-val");
  text.textContent = value;
  row.appendChild(text);
  box.appendChild(row);
  return row;
}

/** 状态卡里带进度条的一行：进度条 + 后面的说明文字。 */
function statusMeter(box, label, ratio, note) {
  const row = el("div", "status-line");
  row.appendChild(el("span", "status-key", label));
  const meter = el("div", "status-meter");
  const bar = el("div", "bar");
  const fill = document.createElement("i");
  const safe = Math.min(1, Math.max(0, Number(ratio) || 0));
  fill.style.width = `${Math.round(safe * 100)}%`;
  bar.appendChild(fill);
  meter.appendChild(bar);
  meter.appendChild(el("span", "status-note", note));
  row.appendChild(meter);
  box.appendChild(row);
  return row;
}

/** 「还有多久」说成人话。 */
function countdownText(minutes) {
  const value = Math.max(0, Math.round(Number(minutes) || 0));
  if (value < 1) return "马上就到";
  if (value < 60) return `还有 ${value} 分钟`;
  const hours = Math.floor(value / 60);
  const rest = value % 60;
  return rest ? `还有 ${hours} 小时 ${rest} 分` : `还有 ${hours} 小时`;
}

/** 「多久以前」说成人话。 */
function agoText(seconds) {
  const value = Math.max(0, Math.round(Number(seconds) || 0));
  if (value < 5) return "刚刚";
  if (value < 60) return `${value} 秒前`;
  if (value < 3600) return `${Math.floor(value / 60)} 分钟前`;
  return `${Math.floor(value / 3600)} 小时前`;
}

/** 「多长时间」说成人话（不加"还有"）。 */
function durationText(minutes) {
  const value = Math.max(0, Math.round(Number(minutes) || 0));
  if (value < 60) return `${value} 分钟`;
  const hours = Math.floor(value / 60);
  const rest = value % 60;
  return rest ? `${hours} 小时 ${rest} 分` : `${hours} 小时`;
}

/** 一个动作 / 一步计划显示成活的名字。 */
function actionLabel(id) {
  if (!id) return "";
  const definition = actions().find((item) => item.id === id);
  return definition ? definition.name || definition.id : id;
}

/** 左栏「当前状态」：没选会话时的占位。 */
function setStatusEmpty(text) {
  $("status-head").innerHTML = "";
  renderHero(null, "");
  ["status-time", "status-progress", "status-runtime"].forEach((id) => {
    const box = $(id);
    if (!box) return;
    box.innerHTML = "";
    statusLine(box, "", text, "muted");
  });
  $("status-warn").innerHTML = "";
}

/**
 * 人物面板顶部：头像取名字首字，下面是「名字 + 一行摘要」。
 * 数据全部来自已有的状态快照，不额外请求。
 */
/** 状态页顶部头像：有 QQ 号就拉真头像，取不到退回名字首字（用户 m14014）。
 *  结果按 URL 记在内存里，来回切会话不重复请求。
 */
const HERO_AVATAR_CACHE = new Map();

function fillHeroAvatar(box, qq, label) {
  if (!box) return;
  const initial = label ? Array.from(label)[0] : "？";
  box.textContent = initial;
  box.classList.remove("photo");
  box.style.backgroundImage = "";
  if (!/^\d{5,12}$/.test(qq)) return;
  const url = `https://q1.qlogo.cn/g?b=qq&nk=${qq}&s=100`;
  const state = HERO_AVATAR_CACHE.get(url);
  const apply = () => {
    box.textContent = "";
    box.classList.add("photo");
    box.style.backgroundImage = `url("${url}")`;
  };
  if (state === true) {
    apply();
    return;
  }
  if (state === false) return;
  HERO_AVATAR_CACHE.set(url, "loading");
  const img = new Image();
  img.onload = () => {
    HERO_AVATAR_CACHE.set(url, true);
    apply();
  };
  img.onerror = () => {
    HERO_AVATAR_CACHE.set(url, false);
  };
  img.src = url;
}

function renderHero(data, stateLabel) {
  const avatar = $("hero-avatar");
  const nameBox = $("hero-name");
  const subBox = $("hero-sub");
  if (!avatar || !nameBox || !subBox) return;
  const kpiBox = $("hero-kpis");
  if (kpiBox) kpiBox.innerHTML = "";
  avatar.classList.remove("is-idle", "is-busy", "is-sleeping");
  if (!data) {
    avatar.textContent = "？";
    nameBox.textContent = "（还没选会话）";
    subBox.textContent = "先去「会话」页把群或私聊加进白名单。";
    renderLockscreenState(null, "");
    return;
  }
  const base = String(data.nickname_base || "").trim();
  const nickname = String(data.nickname || "").trim();
  const label = base || sessionShortName(data.session_id || "") || nickname;
  // 她自己有 QQ 号就用真头像（用户 m14014），没有 QQ 号（合成身份）才退回名字首字。
  fillHeroAvatar(avatar, String(data.self_id || "").trim(), label);
  const sleeping = data.state === "sleeping" || data.state === "napping";
  const action = data.current_action || {};
  avatar.classList.add(sleeping ? "is-sleeping" : action.type ? "is-busy" : "is-idle");
  nameBox.textContent = label || "（还没设置群名片）";
  const where = [data.zone_name, data.node_name].filter(Boolean).join(" · ");
  const doing = action.desc || (action.type ? actionLabel(action.type) : "");
  const dayMood = data.day_mood || {};
  subBox.textContent = [
    stateLabel || data.state || "",
    dayMood.label ? `今日基调：${dayMood.label}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  renderLockscreenState(data, stateLabel);

  // 人物面板下方四张指标卡：一眼看全"在哪、在做什么、心情、下一个节点"
  if (!kpiBox) return;
  const next = data.next_schedule || null;
  const tickSeconds = Math.max(1, Math.round(Number(data.tick_seconds || 60)));
  let doingNote = "";
  if (action.type) {
    const leftTicks = Math.max(
      0,
      Number(action.duration_ticks || 0) - Number(action.elapsed_ticks || 0),
    );
    if (leftTicks > 0) {
      doingNote = `剩 ${durationText(Math.round((leftTicks * tickSeconds) / 60))}`;
    }
  }
  [
    { label: "地点", value: where || "（未知）", tone: "accent" },
    { label: "正在做", value: doing || "没在做什么", note: doingNote, tone: "accent" },
    { label: "心情", value: data.mood || "（未记录）", tone: "violet" },
    {
      label: "下一条日程",
      value: next ? `${next.time} ${next.actions || ""}`.trim() : "没有启用的日程",
      note: next ? countdownText(next.in_minutes) : "",
      tone: "gold",
    },
  ].forEach((item) => {
    const tile = el("div", `kpi kpi-${item.tone}`);
    tile.appendChild(el("span", "kpi-label", item.label));
    tile.appendChild(el("span", "kpi-value", item.value));
    if (item.note) tile.appendChild(el("span", "kpi-note", item.note));
    // 卡片里放不下时折两行；再长就让鼠标悬停看全文（同时给 title 兜底）
    const full = [item.value, item.note].filter(Boolean).join(" · ");
    if (Array.from(full).length > 14) {
      tile.dataset.full = full;
      tile.title = full;
    }
    kpiBox.appendChild(tile);
  });
}

/**
 * 左栏「当前状态」三小节：
 *   时间与日程 → 现在几点/时段、世界时间对照、下一条日程倒计时
 *   正在进行   → 当前动作进度、计划进度、区域 · 地点
 *   互动与运行 → 最近活跃的人、未回应的群聊、刚聊过什么、本小时额度、通道状态
 */
function renderStatusSections(data, stateLabel) {
  const head = $("status-head");
  head.innerHTML = "";
  const style = data.style || {};
  const styleCell = String(style.cell || "").trim();
  const cellLabels = {
    "calm+positive": "舒坦",
    "calm+neutral": "平静",
    "calm+negative": "低落",
    "stirred+positive": "轻快",
    "stirred+neutral": "平静",
    "stirred+negative": "不痛快",
    "excited+positive": "兴奋",
    "excited+neutral": "心潮起伏",
    "excited+negative": "恼火",
  };
  // 后端给的格子机器名是 aXvY（心潮档 × 效价档）；上面那张表是语义别名，
  // 认得就用别名，认不出就按档位名拼一个，别把 a2v2 这种原样甩给用户
  const cellLabel = (key) => {
    if (!key) return "";
    if (cellLabels[key]) return cellLabels[key];
    const hit = /^a([0-4])v([0-4])$/.exec(key);
    if (!hit) return key;
    const arousal = ["静", "平", "微起", "起", "激动"][Number(hit[1])];
    const valence = ["很差", "偏差", "一般", "偏好", "很好"][Number(hit[2])];
    return [arousal, valence].filter(Boolean).join(" · ") || key;
  };
  const dayMood = data.day_mood || {};
  [
    `状态：${stateLabel}`,
    `心情：${data.mood}`,
    dayMood.label
      ? `今天的调子：${dayMood.label}${dayMood.enabled === false ? "（已关，不影响数值）" : ""}`
      : "",
    styleCell
      ? `这一轮：${cellLabel(styleCell)}${
          Number(style.say_limit || 0) ? ` · 最多 ${style.say_limit} 条` : ""
        }${data.storm ? " · 正在气头上" : ""}`
      : "",
    `tick：${data.world_time}`,
    `名片：${data.nickname || "（未设置）"}`,
  ]
    .filter(Boolean)
    .forEach((text) => head.appendChild(el("span", "chip", text)));
  $("status-warn").innerHTML = "";

  // ---------------- 时间与日程 ----------------
  const timeBox = $("status-time");
  timeBox.innerHTML = "";
  const clock = String(data.clock_text || "").replace(/^现在是：/, "");
  statusLine(timeBox, "现在", clock || "（读不到系统时间）");
  const tickSeconds = Math.max(1, Math.round(Number(data.tick_seconds || 60)));
  statusLine(
    timeBox,
    "世界时间",
    `第 ${data.world_time} 个 tick（1 tick ≈ ${tickSeconds} 秒）· 已推进 ${
      data.world_elapsed_text || "0 分钟"
    }`,
  );
  const next = data.next_schedule;
  if (next) {
    statusLine(
      timeBox,
      "下一条日程",
      `${countdownText(next.in_minutes)} · ${next.weekday} ${next.time} · ${
        next.actions || "（没配动作）"
      }${next.auto_travel ? " · 自动先走过去" : ""}`,
    );
  } else {
    statusLine(timeBox, "下一条日程", "没有启用的日程", "muted");
  }
  // 别的插件留下的状态（今日穿搭、背包…）：记在她这儿的状态槽
  const slots = data.external_state || {};
  const slotKeys = Object.keys(slots);
  if (slotKeys.length) {
    slotKeys.forEach((key) => {
      const info = slots[key] || {};
      const label = String(info.label || key);
      const text = String(info.text || "").trim();
      const at = Number(info.at || 0);
      const when = at ? `（${agoText(Math.max(0, Date.now() / 1000 - at))}拿到的）` : "";
      statusLine(timeBox, label, `${text}${when}`.trim() || "（空）", "muted");
    });
  }

  // ---------------- 今天做过的事（今日记） ----------------
  const journalBox = $("status-journal");
  journalBox.innerHTML = "";
  const journal = data.today_journal || {};
  const journalLines = journal.lines || [];
  if (journalLines.length) {
    statusLine(journalBox, "做了", `${journalLines.length} 件事`);
    journalLines.forEach((row) => {
      statusLine(journalBox, String(row.part || ""), String(row.text || ""));
    });
  } else {
    statusLine(journalBox, "", "今天还没做什么", "muted");
  }
  if (Number(journal.failed || 0) > 0) {
    statusLine(journalBox, "没做成", `${Number(journal.failed)} 次`, "muted");
  }
  const journalOpen = journal.open || [];
  const journalChanges = journal.changes || [];
  journalOpen.forEach((text) => statusLine(journalBox, "还没做完", String(text), "muted"));
  journalChanges.forEach((text) => statusLine(journalBox, "中途变了", String(text), "muted"));

  // ---------------- 正在进行 ----------------
  const progressBox = $("status-progress");
  progressBox.innerHTML = "";
  const action = data.current_action || {};
  if (action.type) {
    const done = Number(action.elapsed_ticks || 0);
    const total = Math.max(1, Number(action.duration_ticks || 1));
    const label = action.desc || actionLabel(action.type) || action.type;
    const totalText = durationText(Math.round((total * tickSeconds) / 60));
    const doneText = durationText(Math.round((done * tickSeconds) / 60));
    statusMeter(
      progressBox,
      "当前动作",
      done / total,
      `${label}（${doneText} / ${totalText}，${done}/${total} tick${
        action.interruptible === false ? "，不可打断" : ""
      }）`,
    );
  } else {
    statusMeter(progressBox, "当前动作", 0, "没在做什么");
  }
  const plan = data.current_plan;
  const steps = plan && plan.steps ? plan.steps : [];
  if (steps.length) {
    const index = Math.min(Number(plan.current_step || 0), steps.length);
    const step = steps[Math.min(index, steps.length - 1)] || {};
    const where = step.target_node ? ` → ${nodeLabel(step.target_node)}` : "";
    statusMeter(
      progressBox,
      "计划进度",
      index / steps.length,
      `第 ${Math.min(index + 1, steps.length)}/${steps.length} 步：${actionLabel(
        step.action,
      )}${where}`,
    );
  } else {
    statusMeter(progressBox, "计划进度", 0, "没有进行中的计划");
  }
  const travel = data.travel || [];
  statusLine(
    progressBox,
    "可以走到",
    travel.length
      ? travel.map((item) => `${item.name} ${item.ticks} tick`).join("、")
      : "（这里没有连到别的地方）",
    travel.length ? "" : "muted",
  );

  // ---------------- 互动与运行 ----------------
  const runtimeBox = $("status-runtime");
  runtimeBox.innerHTML = "";
  const presence = data.user_presence || [];
  const tickAgo = (item) => {
    const ticks = Number(data.world_time || 0) - Number(item.world_time || 0);
    return ticks > 0 ? `${durationText(Math.round((ticks * tickSeconds) / 60))}前` : "刚刚";
  };
  // 一行最多摆这么多人：再多就变成一堵墙，想知道全量去看日志
  const presenceShown = 4;
  const presenceTotal = Math.max(Number(data.user_presence_total || 0), presence.length);
  const presenceText = presence.length
    ? presence
        .slice(0, presenceShown)
        .map((item) => `${item.name || item.user_id}（${tickAgo(item)}）`)
        .join("、") +
      (presenceTotal > Math.min(presence.length, presenceShown)
        ? `　等 ${presenceTotal} 人`
        : "")
    : "还没人跟她说过话";
  statusLine(
    runtimeBox,
    `最近活跃${presenceTotal ? `（共 ${presenceTotal} 人，显示 ${Math.min(
      presence.length,
      presenceShown,
    )} 个）` : ""}`,
    presenceText,
    presence.length ? "" : "muted",
  );
  statusLine(
    runtimeBox,
    "对话上下文",
    `上次发言后新增 ${Number(data.chat_unreplied_count || 0)} 行，历史 ${
      Number(data.chat_replied_count || 0)
    } 行（留档 ${data.chat_history_count || 0} 条）`,
  );
  const chatNote = String(data.chat_note || "").trim();
  statusLine(
    runtimeBox,
    "刚聊过",
    chatNote || "（还没记下之前聊过什么）",
    chatNote ? "" : "muted",
  );
  statusLine(
    runtimeBox,
    "决策意愿",
    `${Number(data.willingness || 0).toFixed(2)}（这一轮问大模型的概率 ${Math.round(
      Number(data.llm_sample_rate || 0) * 100,
    )}%）`,
  );
  // 插话被哪道闸拦住：光看频率看不出瓶颈在哪
  const interjectLabels = {
    allowed: "开口",
    cooldown: "插话冷却",
    engage: "无人回应冷却",
    hourly: "每小时上限",
    reply_cd: "刚回过话",
    disabled: "插话已关闭",
  };
  const interject = data.interject || {};
  const interjectParts = Object.keys(interject).map(
    (key) => `${interjectLabels[key] || key} ${interject[key]}`,
  );
  if (interjectParts.length) {
    statusLine(
      runtimeBox,
      "插话（本小时）",
      `想插话时被拦住：${interjectParts.join(" · ")}`,
    );
  }
  // 工具被熔断时摆出来，并给一个"立即重试"，不用等退避结束
  const breakers = data.tool_breakers || [];
  if (breakers.length) {
    const box = el("div", "status-line");
    box.appendChild(el("span", "status-key", "暂不可用"));
    const body = el("span", "status-val");
    breakers.forEach((item, index) => {
      if (index) body.appendChild(el("span", "", "　"));
      const text = `${item.tool}（剩 ${item.seconds_left} 秒）`;
      body.appendChild(el("span", "", text));
      const retry = el("button", "ghost small", "重试");
      retry.type = "button";
      retry.title = item.reason || "立即解除这个工具的熔断";
      retry.addEventListener("click", async () => {
        try {
          await apiPost("state/action", {
            session: data.session_id,
            action: "reset_tools",
            tool: item.tool,
          });
          toast(`${item.tool} 已解除，可以再试`);
          refreshStatus();
        } catch (error) {
          toast(error.message || "解除失败");
        }
      });
      body.appendChild(retry);
    });
    box.appendChild(body);
    runtimeBox.appendChild(box);
  }
  const budget = data.budget || {};
  const budgetParts = [
    ["计划", "plan"],
    ["回话", "text"],
    ["补参", "tool_param"],
    ["分享", "share"],
    ["自主", "autonomous"],
  ]
    .filter(([, key]) => budget[key])
    .map(([label, key]) => `${label} ${budget[key].left}/${budget[key].limit}`);
  statusLine(
    runtimeBox,
    "本小时额度",
    budgetParts.length ? budgetParts.join(" · ") : "（没有额度配置）",
    budgetParts.length ? "" : "muted",
  );
  const chatMood = data.chat_mood || {};
  if (chatMood.daily_cap) {
    const spent = Number(chatMood.spent || 0);
    statusLine(
      runtimeBox,
      "聊天的情绪额度",
      `今天 ${spent >= 0 ? "+" : ""}${spent.toFixed(3)} / ${Number(chatMood.daily_cap).toFixed(2)}`
        + `（单轮最多 ${Number(chatMood.turn_cap || 0).toFixed(3)}）`
        + "｜日常聊天改的是好感度，心情的量程留给真发生的事",
      "",
    );
  }
  const miss = data.miss || {};
  const missPeople = miss.people || [];
  if (missPeople.length || miss.push_cap) {
    const parts = missPeople.slice(0, 3).map((item) => {
      if (item.waiting) {
        return `${item.name}（刚聊过，${item.ready_in_minutes} 分钟后才会开始想）`;
      }
      const flag = item.will_reach_out ? "，到点了会去找" : "";
      return `${item.name} ${Number(item.value || 0).toFixed(2)}${flag}`;
    });
    const quota = miss.push_cap
      ? `今天还能主动找 ${Number(miss.push_left || 0)}/${miss.push_cap} 次`
      : "";
    statusLine(
      runtimeBox,
      "想找的人",
      (parts.length ? parts.join(" · ") : "（暂时没惦记谁）")
        + `｜阈值 ${Number(miss.threshold || 0).toFixed(2)} 就会主动去找`
        + (quota ? `｜${quota}` : "")
        + (miss.enabled === false ? "｜（主动找人已关闭）" : ""),
      "",
    );
  }
  const topics = data.open_topics || [];
  if (topics.length) {
    statusLine(
      runtimeBox,
      "还没聊完的",
      topics
        .map(
          (item) =>
            `${item.who_name || item.who || "某人"}：${item.text}`
            + (Number(item.asked) ? `（已问 ${item.asked} 次）` : ""),
        )
        .join("；"),
      "",
    );
  }
  const channel = data.channel || {};
  const blocked = Number(channel.send_blocked_seconds || 0);
  statusLine(
    runtimeBox,
    "发送通道",
    blocked
      ? `⚠ 刚发送失败，${blocked} 秒内不再尝试（失败不重发）`
      : "正常",
    blocked ? "warn" : "",
  );
  const lastLLM = channel.last_llm || {};
  let llmText = "还没调用过";
  let llmTone = "muted";
  if (channel.has_llm === false) {
    llmText = "没有接上模型";
    llmTone = "warn";
  } else if (lastLLM.at) {
    llmText = `${agoText(lastLLM.ago_seconds)}调用${
      lastLLM.ok ? "成功" : `失败：${lastLLM.error || "未知原因"}`
    }`;
    llmTone = lastLLM.ok ? "" : "warn";
  }
  statusLine(
    runtimeBox,
    "模型通道",
    `${channel.llm_provider ? channel.llm_provider : "跟随当前会话供应商"} · ${llmText}`,
    llmTone,
  );
  const briefEl = $("wb-details-brief");
  if (briefEl) {
    briefEl.textContent = `tick #${data.world_time ?? 0} · 留档 ${Number(data.chat_history_count || 0)} 条 · ${
      blocked ? "⚠ 发送通道异常" : "通道正常"
    }`;
  }
  renderAgency(data);
}

/* ---------------- T12 Step 2：她自己的打算 ---------------- */

const AGENCY_MODE_TONES = {
  comply: "",
  negotiate: "warn",
  ask_first: "warn",
  partial: "warn",
};

/**
 * 「她自己的打算」卡：当前那条打算（来源 / 强度 / 还剩多久）+ 最近十次选择。
 *
 * 读的是 `/state` 快照里现成的 `agency` 字段（后端 `engine.agency_section` 算好的），
 * 没有新增接口。整块在「正在进行」那一栏下面，跟着 `renderStatusSections` 每次重画；
 * 后端没给（老版本 / 读失败）就画一句"暂时没有"，不报错、不占位。
 */
function renderAgency(data) {
  const drawerHost = $("wb-details-agency-host");
  const progress = $("status-progress");
  const card = drawerHost || (progress ? progress.closest(".status-card") : null);
  if (!card) return;
  let block = card.querySelector(".agency-block");
  if (!block) {
    block = el("section", "status-block agency-block");
    block.appendChild(el("h3", "", "她自己的打算"));
    const host = drawerHost ? null : progress && progress.closest(".status-block");
    if (host && host.parentNode === card) card.insertBefore(block, host.nextSibling);
    else card.appendChild(block);
  }
  // 只留标题：正文每次重画（不能每次新建一块，不然卡片会越堆越多）
  while (block.children.length > 1) block.removeChild(block.lastChild);
  const body = el("div", "status-lines");
  block.appendChild(body);
  const agency = data && data.agency ? data.agency : {};
  const intention = agency.intention || null;
  if (intention && intention.text) {
    statusLine(body, "当前打算", String(intention.text), "");
    statusLine(
      body,
      "来路",
      `${intention.origin_label || "来路不明"} · ${intention.state_label || "刚立下"}`,
      "",
    );
    statusMeter(
      body,
      "还剩多少劲",
      num(intention.strength, 0),
      `${intention.strength_label || "说不清"}${
        Number(intention.expires_at || 0)
          ? `｜还有 ${formatCountdown(intention.expires_at)}`
          : ""
      }`,
    );
    if (intention.alternative) {
      statusLine(body, "另一条路", String(intention.alternative), "muted");
    }
  } else {
    statusLine(body, "当前打算", "（暂时没有，手头没什么非做不可的事）", "muted");
  }
  statusLine(
    body,
    "本周让位",
    `${num(agency.yield_week, 0)} 次（一共 ${num(agency.yield_total, 0)} 次没照做）`,
    "",
  );
  const recent = Array.isArray(agency.recent) ? agency.recent.slice(0, 10) : [];
  if (!recent.length) {
    statusLine(body, "最近的选择", "（还没记下什么）", "muted");
    return;
  }
  const list = el("div", "agency-recent");
  recent.forEach((item) => list.appendChild(agencyRow(item)));
  body.appendChild(list);
}

/** 一条选择 / 一次意图收尾画成一行：左边是个小牌，右边是他当时让她做的事。 */
function agencyRow(item) {
  const row = el("div", "agency-row");
  const at = num(item.at, 0);
  const when = at ? agoText(Math.max(0, Date.now() / 1000 - at)) : "";
  if (item.kind === "intention") {
    const tag = el("span", "agency-tag", item.state_label || "收尾");
    row.appendChild(tag);
    row.appendChild(el("span", "agency-text", item.text || "（那件事）"));
    row.appendChild(el("span", "agency-when", `${when}放下`));
    return row;
  }
  const mode = String(item.mode || "comply");
  const tag = el(
    "span",
    `agency-tag${AGENCY_MODE_TONES[mode] ? ` ${AGENCY_MODE_TONES[mode]}` : ""}`,
    item.mode_label || mode,
  );
  row.appendChild(tag);
  const text = item.request || "（他没说清楚要做什么）";
  row.appendChild(el("span", "agency-text", text));
  row.appendChild(
    el("span", "agency-when", item.changed ? `${when}真的改了动作` : when),
  );
  return row;
}

/* ---------------- 数值曲线：她的近期状态 ---------------- */

const HISTORY_WINDOWS = [
  { hours: 6, label: "6 小时" },
  { hours: 24, label: "24 小时" },
  { hours: 72, label: "3 天" },
];

function renderHistoryWindows() {
  const box = $("history-windows");
  if (!box) return;
  box.innerHTML = "";
  HISTORY_WINDOWS.forEach((item) => {
    const button = el("button", `pill${ui.historyHours === item.hours ? " on" : ""}`, item.label);
    button.type = "button";
    button.addEventListener("click", () => {
      ui.historyHours = item.hours;
      renderHistoryWindows();
      renderHistory();
    });
    box.appendChild(button);
  });
}

async function renderHistory() {
  const sessionId = $("status-session").value;
  const canvas = $("history-canvas");
  if (!canvas || !sessionId || ui.historyBusy) return;
  ui.historyBusy = true;
  let data = null;
  try {
    data = await apiGet("state/history", { session: sessionId, hours: ui.historyHours });
  } catch (error) {
    data = null;
  } finally {
    ui.historyBusy = false;
  }
  const points = (data && data.points) || [];
  ui.historyPoints = points;
  drawHistoryChart(canvas, points);
  const metrics = (data && data.metrics) || {};
  $("history-metrics").textContent = points.length
    ? `起伏 ${num(metrics.swing_per_hour, 0).toFixed(2)}/小时 · 峰值心潮 ${num(
        metrics.peak_arousal,
        0,
      ).toFixed(2)} · 低谷 ${Math.round(num(metrics.low_minutes, 0))} 分钟`
    : "还没有足够的数据";
  $("history-empty").classList.toggle("hidden", points.length >= 2);
}

/** 两条线：心潮（蓝）与效价（橙），虚线是效价的中性位。 */
function drawHistoryChart(canvas, points) {
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(320, canvas.clientWidth || 640);
  const height = 184;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  canvas.style.height = `${height}px`;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  // 图例放右上角：挤在左下角会和 0.0 这条网格线的刻度叠在一起
  const pad = { left: 30, right: 12, top: 30, bottom: 12 };
  const innerW = width - pad.left - pad.right;
  const innerH = height - pad.top - pad.bottom;
  const style = getComputedStyle(document.body);
  const line = style.getPropertyValue("--line").trim() || "#e2e6ec";
  const muted = style.getPropertyValue("--muted").trim() || "#7a8798";
  const accent = style.getPropertyValue("--accent").trim() || "#5b7cfa";
  const second = style.getPropertyValue("--chart-2").trim() || "#e08c3c";

  ctx.strokeStyle = line;
  ctx.fillStyle = muted;
  ctx.font = "10px ui-monospace, Menlo, Consolas, monospace";
  ctx.lineWidth = 1;
  [0, 0.5, 1].forEach((level) => {
    const y = pad.top + innerH * (1 - level);
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
    ctx.fillText(level.toFixed(1), 4, y + 3);
  });
  if (points.length < 2) return;

  const first = points[0].at;
  const last = points[points.length - 1].at;
  const span = Math.max(1, last - first);
  const xOf = (at) => pad.left + (innerW * (at - first)) / span;
  const yOf = (value) => pad.top + innerH * (1 - Math.max(0, Math.min(1, value)));

  // 效价的中性位：0.5
  ctx.setLineDash([3, 3]);
  ctx.strokeStyle = line;
  ctx.beginPath();
  ctx.moveTo(pad.left, yOf(0.5));
  ctx.lineTo(width - pad.right, yOf(0.5));
  ctx.stroke();
  ctx.setLineDash([]);

  const series = [
    // 颜色跟着 CSS 的 token 走，换主题不用回来改这里
    { key: "affect", color: accent, label: "心潮" },
    { key: "valence", color: second, label: "效价" },
  ];
  series.forEach((item) => {
    ctx.strokeStyle = item.color;
    ctx.lineWidth = 1.8;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    ctx.beginPath();
    points.forEach((point, index) => {
      const x = xOf(point.at);
      const y = yOf(num(point[item.key], 0.5));
      if (index === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  });
  // 图例：右上角一排，色块 + 文字
  ctx.font = "10px ui-monospace, Menlo, Consolas, monospace";
  const legendWidths = series.map((item) => 14 + ctx.measureText(item.label).width);
  let legendX = width - pad.right - legendWidths.reduce((acc, value) => acc + value + 12, -12);
  series.forEach((item, index) => {
    ctx.fillStyle = item.color;
    ctx.beginPath();
    ctx.roundRect(legendX, pad.top - 19, 10, 3, 2);
    ctx.fill();
    ctx.fillStyle = muted;
    ctx.fillText(item.label, legendX + 14, pad.top - 15);
    legendX += legendWidths[index] + 12;
  });
}

/* ================================================================== */
/* 她遇上什么事：能力值雷达 + 当前这件事 + 历史事件                      */
/* ================================================================== */

ui.radarValues = null;
ui.eventModalOpen = false;
ui.eventModalFocus = "";
ui.eventModalOpenRows = new Set();
ui.eventPending = false;
ui.renderSigs = {};

/**
 * 状态页每几秒会刷新一次：内容没变就别重画。
 *
 * 重画会把入场动画和弹窗滚动位置一起重置——看起来像页面在闪，
 * 而且鼠标停在历史事件里翻细节时突然跳回顶部。
 */
function renderOnce(key, signature) {
  ui.renderSigs = ui.renderSigs || {};
  if (ui.renderSigs[key] === signature) return false;
  ui.renderSigs[key] = signature;
  return true;
}

/** 一条线索此刻的状态：进行中 / 等群友 / 挂着没演完 / 已完结。 */
function eventStatusMeta(thread) {
  if (!thread || thread.status !== "open") {
    return { key: "closed", label: "已完结", cls: "closed" };
  }
  if (thread.waiting_help) {
    return { key: "help", label: "等群友拿主意", cls: "help" };
  }
  if (thread.suspended) {
    return { key: "idle", label: "挂着没演完", cls: "idle" };
  }
  return { key: "open", label: "进行中", cls: "open" };
}

function eventClockText(at) {
  const stamp = Number(at || 0);
  if (!stamp) return "";
  const date = new Date(stamp * 1000);
  const pad = (value) => String(value).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** 事件里的时间：刚发生说人话，久远的写日期。 */
function eventTimeText(at, now) {
  const stamp = Number(at || 0);
  if (!stamp) return "";
  const diff = Math.max(0, num(now, Date.now() / 1000) - stamp);
  if (diff < 90) return "刚刚";
  if (diff < 3600) return `${Math.round(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.round(diff / 3600)} 小时前`;
  if (diff < 86400 * 3) return `${Math.round(diff / 86400)} 天前`;
  return eventClockText(stamp);
}

/** 「还有多久」说成人话（下一幕什么时候来）。 */
function eventWaitText(at, now) {
  const left = Number(at || 0) - num(now, Date.now() / 1000);
  if (!Number.isFinite(left) || left <= 0) return "马上就到";
  if (left < 90) return `${Math.round(left)} 秒`;
  if (left < 5400) return `${Math.round(left / 60)} 分钟`;
  return `${(left / 3600).toFixed(1)} 小时`;
}

function eventBadge(text, cls = "") {
  return el("span", `event-badge${cls ? ` ${cls}` : ""}`, text);
}

/* ---------------- 能力值雷达（替身面板那种） ---------------- */

const RADAR_KEYS = ["stamina", "wits", "dexterity", "composure"];

function radarPoints(values, cx, cy, radius) {
  const count = values.length || 1;
  return values.map((value, index) => {
    const angle = -Math.PI / 2 + (index * 2 * Math.PI) / count;
    const safe = Math.max(0, Math.min(1, num(value, 0)));
    return [cx + Math.cos(angle) * radius * safe, cy + Math.sin(angle) * radius * safe];
  });
}

function radarPointText(points) {
  return points.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
}

/**
 * 画四维发光动态能力雷达。支持从零展开动画、数值补间、雷达扫描光束、
 * 顶点呼吸脉冲与悬浮提示，并返回 ``highlight(key)`` 供右侧进度条双向联动。
 */
function renderAbilityRadar(box, abilities, opts = {}) {
  if (!box) return { highlight: () => {} };
  const items = RADAR_KEYS.map((key) => {
    const item = (abilities || {})[key] || {};
    return {
      key,
      label: item.label || key,
      value: num(item.value, 0),
      hint: item.hint || "",
    };
  });
  if (!items.some((item) => item.value > 0)) {
    box.innerHTML = "";
    box.appendChild(el("div", "ui-empty-note", "还没有能力值数据。"));
    return { highlight: () => {} };
  }

  const width = 320;
  const height = 290;
  const cx = 160;
  const cy = 148;
  const radius = 94;
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("class", "radar radar-v2");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "能力值雷达图");

  const palette = getComputedStyle(document.body);
  const accentCol = palette.getPropertyValue("--accent").trim() || "#4c8dff";
  const okCol = palette.getPropertyValue("--ok").trim() || "#35c98b";

  const defs = document.createElementNS(svgNS, "defs");

  // 多边形面积渐变
  const fillGrad = document.createElementNS(svgNS, "linearGradient");
  fillGrad.setAttribute("id", "radar-fill");
  fillGrad.setAttribute("x1", "0%");
  fillGrad.setAttribute("y1", "0%");
  fillGrad.setAttribute("x2", "100%");
  fillGrad.setAttribute("y2", "100%");
  [
    ["0%", accentCol, "0.42"],
    ["100%", okCol, "0.24"],
  ].forEach(([offset, color, opacity]) => {
    const stop = document.createElementNS(svgNS, "stop");
    stop.setAttribute("offset", offset);
    stop.setAttribute("stop-color", color);
    stop.setAttribute("stop-opacity", opacity);
    fillGrad.appendChild(stop);
  });
  defs.appendChild(fillGrad);

  // 高亮描边渐变
  const strokeGrad = document.createElementNS(svgNS, "linearGradient");
  strokeGrad.setAttribute("id", "radar-stroke");
  strokeGrad.setAttribute("x1", "0%");
  strokeGrad.setAttribute("y1", "0%");
  strokeGrad.setAttribute("x2", "100%");
  strokeGrad.setAttribute("y2", "100%");
  [
    ["0%", accentCol],
    ["100%", okCol],
  ].forEach(([offset, color]) => {
    const stop = document.createElementNS(svgNS, "stop");
    stop.setAttribute("offset", offset);
    stop.setAttribute("stop-color", color);
    strokeGrad.appendChild(stop);
  });
  defs.appendChild(strokeGrad);

  // 扫描扇形渐变
  const sweepGrad = document.createElementNS(svgNS, "linearGradient");
  sweepGrad.setAttribute("id", "radar-sweep-grad");
  sweepGrad.setAttribute("x1", "0%");
  sweepGrad.setAttribute("y1", "0%");
  sweepGrad.setAttribute("x2", "100%");
  sweepGrad.setAttribute("y2", "100%");
  [
    ["0%", accentCol, "0.22"],
    ["100%", accentCol, "0"],
  ].forEach(([offset, color, opacity]) => {
    const stop = document.createElementNS(svgNS, "stop");
    stop.setAttribute("offset", offset);
    stop.setAttribute("stop-color", color);
    stop.setAttribute("stop-opacity", opacity);
    sweepGrad.appendChild(stop);
  });
  defs.appendChild(sweepGrad);

  // 柔光滤镜
  const glow = document.createElementNS(svgNS, "filter");
  glow.setAttribute("id", "radar-glow");
  glow.setAttribute("x", "-30%");
  glow.setAttribute("y", "-30%");
  glow.setAttribute("width", "160%");
  glow.setAttribute("height", "160%");
  const blur = document.createElementNS(svgNS, "feGaussianBlur");
  blur.setAttribute("stdDeviation", "3.2");
  blur.setAttribute("result", "coloredBlur");
  const merge = document.createElementNS(svgNS, "feMerge");
  const mn1 = document.createElementNS(svgNS, "feMergeNode");
  mn1.setAttribute("in", "coloredBlur");
  const mn2 = document.createElementNS(svgNS, "feMergeNode");
  mn2.setAttribute("in", "SourceGraphic");
  merge.appendChild(mn1);
  merge.appendChild(mn2);
  glow.appendChild(blur);
  glow.appendChild(merge);
  defs.appendChild(glow);
  svg.appendChild(defs);

  // 外罗盘圈与刻度
  const compass = document.createElementNS(svgNS, "circle");
  compass.setAttribute("cx", String(cx));
  compass.setAttribute("cy", String(cy));
  compass.setAttribute("r", String(radius + 8));
  compass.setAttribute("class", "radar-compass-ring");
  svg.appendChild(compass);

  for (let i = 0; i < 16; i += 1) {
    const a = (i * Math.PI) / 8;
    const r1 = radius + 6;
    const r2 = i % 4 === 0 ? radius + 12 : radius + 9;
    const tick = document.createElementNS(svgNS, "line");
    tick.setAttribute("x1", (cx + Math.cos(a) * r1).toFixed(1));
    tick.setAttribute("y1", (cy + Math.sin(a) * r1).toFixed(1));
    tick.setAttribute("x2", (cx + Math.cos(a) * r2).toFixed(1));
    tick.setAttribute("y2", (cy + Math.sin(a) * r2).toFixed(1));
    tick.setAttribute("class", "radar-compass-ring");
    svg.appendChild(tick);
  }

  // 同心网格与刻度数字
  [0.25, 0.5, 0.75, 1].forEach((ratio) => {
    const ring = document.createElementNS(svgNS, "polygon");
    ring.setAttribute("points", radarPointText(radarPoints(items.map(() => ratio), cx, cy, radius)));
    ring.setAttribute("class", ratio === 1 ? "radar-ring-v2 outer" : "radar-ring-v2");
    svg.appendChild(ring);

    const scaleTxt = document.createElementNS(svgNS, "text");
    scaleTxt.setAttribute("class", "radar-axis-tick");
    scaleTxt.setAttribute("x", String(cx + 4));
    scaleTxt.setAttribute("y", (cy - radius * ratio + 3).toFixed(1));
    scaleTxt.textContent = String(Math.round(ratio * 100));
    svg.appendChild(scaleTxt);
  });

  // 射线骨架
  const spokes = document.createElementNS(svgNS, "g");
  spokes.setAttribute("class", "radar-spokes-v2");
  items.forEach((_item, index) => {
    const angle = -Math.PI / 2 + (index * 2 * Math.PI) / items.length;
    const line = document.createElementNS(svgNS, "line");
    line.setAttribute("x1", String(cx));
    line.setAttribute("y1", String(cy));
    line.setAttribute("x2", (cx + Math.cos(angle) * radius).toFixed(1));
    line.setAttribute("y2", (cy + Math.sin(angle) * radius).toFixed(1));
    spokes.appendChild(line);
  });
  svg.appendChild(spokes);

  // 雷达旋转扫描光束（~48度扇形）
  const sweepWrap = document.createElementNS(svgNS, "g");
  sweepWrap.setAttribute("class", "radar-sweep-wrap");
  sweepWrap.style.transformOrigin = `${cx}px ${cy}px`;
  const sweepAngle = (48 * Math.PI) / 180;
  const sx1 = cx;
  const sy1 = cy - radius;
  const sx2 = cx + Math.sin(sweepAngle) * radius;
  const sy2 = cy - Math.cos(sweepAngle) * radius;
  const sweepPath = document.createElementNS(svgNS, "path");
  sweepPath.setAttribute(
    "d",
    `M ${cx} ${cy} L ${sx1.toFixed(1)} ${sy1.toFixed(1)} A ${radius} ${radius} 0 0 1 ${sx2.toFixed(1)} ${sy2.toFixed(1)} Z`,
  );
  sweepPath.setAttribute("fill", "url(#radar-sweep-grad)");
  sweepWrap.appendChild(sweepPath);
  svg.appendChild(sweepWrap);

  // 发光数据多边形
  const shape = document.createElementNS(svgNS, "polygon");
  shape.setAttribute("class", "radar-shape-v2");
  shape.setAttribute("filter", "url(#radar-glow)");
  svg.appendChild(shape);

  const pulses = [];
  const dots = [];
  const hits = [];
  const labelGroups = [];

  const tooltip = el("div", "radar-tooltip hidden");
  const setActiveKey = (activeKey, notify = false) => {
    items.forEach((item, index) => {
      const on = activeKey === item.key;
      if (dots[index]) {
        dots[index].classList.toggle("is-active", on);
        dots[index].setAttribute("r", on ? "6.2" : "4.5");
      }
      if (labelGroups[index]) {
        labelGroups[index].classList.toggle("is-active", on);
      }
    });
    const picked = items.find((item) => item.key === activeKey);
    if (picked) {
      tooltip.textContent = `${picked.label} ${picked.value.toFixed(2)}${picked.hint ? ` · ${picked.hint}` : ""}`;
      tooltip.classList.remove("hidden");
    } else {
      tooltip.classList.add("hidden");
    }
    if (notify && typeof opts.onHover === "function") {
      opts.onHover(activeKey);
    }
  };

  items.forEach((item, index) => {
    const pulse = document.createElementNS(svgNS, "circle");
    pulse.setAttribute("class", "radar-pulse");
    pulse.setAttribute("r", "4.5");
    pulse.style.animationDelay = `${index * 0.55}s`;
    svg.appendChild(pulse);
    pulses.push(pulse);

    const dot = document.createElementNS(svgNS, "circle");
    dot.setAttribute("class", "radar-dot-v2");
    dot.setAttribute("r", "4.5");
    dot.setAttribute("filter", "url(#radar-glow)");
    svg.appendChild(dot);
    dots.push(dot);

    const hit = document.createElementNS(svgNS, "circle");
    hit.setAttribute("r", "16");
    hit.setAttribute("fill", "transparent");
    hit.style.cursor = "pointer";
    hit.addEventListener("mouseenter", () => setActiveKey(item.key, true));
    hit.addEventListener("mouseleave", () => setActiveKey(null, true));
    svg.appendChild(hit);
    hits.push(hit);

    // 轴标签组（名称 + 分数）
    const angle = -Math.PI / 2 + (index * 2 * Math.PI) / items.length;
    const lx = cx + Math.cos(angle) * (radius + 26);
    const ly = cy + Math.sin(angle) * (radius + 22);
    const anchor =
      Math.abs(Math.cos(angle)) < 0.2 ? "middle" : Math.cos(angle) > 0 ? "start" : "end";

    const g = document.createElementNS(svgNS, "g");
    g.setAttribute("class", "radar-label-group");
    const nameEl = document.createElementNS(svgNS, "text");
    nameEl.setAttribute("class", "radar-label-name");
    nameEl.setAttribute("x", lx.toFixed(1));
    nameEl.setAttribute("y", (ly - 5).toFixed(1));
    nameEl.setAttribute("text-anchor", anchor);
    nameEl.setAttribute("dominant-baseline", "middle");
    nameEl.textContent = item.label;

    const scoreEl = document.createElementNS(svgNS, "text");
    scoreEl.setAttribute("class", "radar-label-score");
    scoreEl.setAttribute("x", lx.toFixed(1));
    scoreEl.setAttribute("y", (ly + 10).toFixed(1));
    scoreEl.setAttribute("text-anchor", anchor);
    scoreEl.setAttribute("dominant-baseline", "middle");
    scoreEl.textContent = item.value.toFixed(2);

    g.appendChild(nameEl);
    g.appendChild(scoreEl);
    g.addEventListener("mouseenter", () => setActiveKey(item.key, true));
    g.addEventListener("mouseleave", () => setActiveKey(null, true));
    svg.appendChild(g);
    labelGroups.push(g);
  });

  const paint = (values) => {
    const points = radarPoints(values, cx, cy, radius);
    shape.setAttribute("points", radarPointText(points));
    points.forEach(([x, y], index) => {
      const fx = x.toFixed(1);
      const fy = y.toFixed(1);
      if (pulses[index]) {
        pulses[index].setAttribute("cx", fx);
        pulses[index].setAttribute("cy", fy);
      }
      if (dots[index]) {
        dots[index].setAttribute("cx", fx);
        dots[index].setAttribute("cy", fy);
      }
      if (hits[index]) {
        hits[index].setAttribute("cx", fx);
        hits[index].setAttribute("cy", fy);
      }
    });
  };

  const target = items.map((item) => item.value);
  const from =
    opts.animateFromZero || !Array.isArray(ui.radarValues) || ui.radarValues.length !== target.length
      ? target.map(() => 0.05)
      : ui.radarValues;
  ui.radarValues = target;
  paint(from);

  box.innerHTML = "";
  box.appendChild(svg);
  box.appendChild(tooltip);

  const changed = from.some((value, index) => Math.abs(value - target[index]) > 0.001);
  if (changed) {
    const started = performance.now();
    const duration = opts.animateFromZero ? 560 : 420;
    const step = (at) => {
      const t = Math.min(1, (at - started) / duration);
      const eased = 1 - (1 - t) ** 3;
      paint(target.map((value, index) => from[index] + (value - from[index]) * eased));
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  } else {
    paint(target);
  }

  return {
    highlight: (key) => setActiveKey(key, false),
  };
}

/* ---------------- 一幕：她选了什么 → 判定 → 结果 ---------------- */

function eventStepRow(step) {
  const row = el("li", "event-step");
  row.appendChild(el("span", "event-step-index", String(step.index || "")));
  const body = el("div", "event-step-body");
  const head = el("div", "event-step-head");
  head.appendChild(el("span", "event-step-desc", step.desc || "（没有选择）"));
  if (step.tier_label) head.appendChild(el("span", `tier-chip ${step.tier || ""}`, step.tier_label));
  body.appendChild(head);
  if (step.result) body.appendChild(el("p", "event-step-result", step.result));
  const meta = [];
  if (step.ability) meta.push(`拼的是${step.ability}`);
  const delta = Object.entries(step.ability_delta || {})
    .map(([name, value]) => `${name} ${Number(value) > 0 ? "+" : ""}${value}`)
    .join("、");
  if (delta) meta.push(delta);
  if (meta.length) body.appendChild(el("p", "event-step-meta muted", meta.join(" · ")));
  row.appendChild(body);
  return row;
}

function eventTimeline(steps) {
  const timeline = el("ol", "event-timeline");
  (steps || []).forEach((step) => timeline.appendChild(eventStepRow(step)));
  if (!(steps || []).length) {
    timeline.appendChild(el("li", "event-step empty muted", "还没有分幕（微事件只写结果）。"));
  }
  return timeline;
}

/** 当前这件事：详情 + 「立即推进一幕」/「立刻完结」。 */
function currentEventNote(thread, pending, now) {
  const meta = eventStatusMeta(thread);
  if (meta.key === "help") {
    return `在等群友拿主意，${formatCountdown((pending || {}).until)}后自己动手`;
  }
  if (thread.pending_followup) {
    return `下一幕：${eventWaitText(thread.next_step_at, now)}后（待续：「${thread.pending_followup}」）`;
  }
  return `${thread.step_count || 0} 幕 · 开始于 ${eventTimeText(thread.opened_at, now)}`;
}

function renderCurrentEvent(box, badgeBox, data) {
  if (!box) return;
  box.innerHTML = "";
  ui.eventNoteNode = null;
  const now = num(data.now, Date.now() / 1000);
  const threads = data.threads || [];
  const active = threads.find((item) => item.is_active && item.status === "open") || null;
  const pending = data.pending_help || {};
  const meta = active ? eventStatusMeta(active) : null;
  if (badgeBox) {
    badgeBox.textContent = meta ? meta.label : "";
    badgeBox.className = `pane-badge${meta ? ` ${meta.cls}` : ""}`;
  }
  if (!active) {
    box.appendChild(
      el(
        "div",
        "ui-empty-note",
        "当前无进行中事件。可在上方输入事件内容或点选示例直接投递。",
      ),
    );
    return;
  }

  const titleRow = el("div", "event-title-row");
  titleRow.appendChild(el("h4", "event-title", active.title || "一件事"));
  if (active.tier_label) titleRow.appendChild(eventBadge(active.tier_label, "tier"));
  if (active.place_name) titleRow.appendChild(eventBadge(active.place_name, "place"));
  if (active.genre) titleRow.appendChild(eventBadge(active.genre, "genre"));
  if (active.critical) titleRow.appendChild(eventBadge("危险", "danger"));
  box.appendChild(titleRow);
  if (active.hook) box.appendChild(el("p", "event-hook event-hook-quote", active.hook));
  box.appendChild(eventTimeline(active.steps));

  const foot = el("div", "event-foot");
  const note = el("span", "event-foot-note muted", currentEventNote(active, pending, now));
  ui.eventNoteNode = note;
  foot.appendChild(note);

  const actions = el("span", "row-item");
  if (active.can_advance) {
    const advance = el("button", "ghost small", "立即推进一幕");
    advance.type = "button";
    advance.title = "不等那个间隔了，现在就往下演一幕";
    advance.addEventListener("click", () => eventAction("advance_event", active.id));
    actions.appendChild(advance);
  }
  if (active.can_close) {
    const close = el("button", "danger small", "立刻完结");
    close.type = "button";
    close.title = "这件事就此收尾，写一句总结后结束";
    close.addEventListener("click", () => closeEventThread(active));
    actions.appendChild(close);
  }
  if (actions.childNodes.length) foot.appendChild(actions);
  box.appendChild(foot);
}

/** 最近的事件预览（最多 3 条）：点击直接跳到「事件档案」展开对应那一条。 */
function renderRecentThreads(box, data) {
  if (!box) return;
  box.innerHTML = "";
  const now = num(data.now, Date.now() / 1000);
  const activeId = data.active_id || "";
  const others = (data.threads || []).filter((item) => item.id !== activeId).slice(0, 3);
  if (!others.length) {
    box.appendChild(el("div", "ui-empty-note", "还没有别的事件线索。"));
    return;
  }
  others.forEach((thread) => {
    const meta = eventStatusMeta(thread);
    const row = el("button", "event-recent-row");
    row.type = "button";
    row.appendChild(el("span", `event-dot ${meta.cls}`));
    row.appendChild(el("span", "event-recent-title", thread.title || "一件事"));
    row.appendChild(eventBadge(meta.label, `status ${meta.cls}`));
    if (thread.tier_label) row.appendChild(eventBadge(thread.tier_label, "tier"));
    row.appendChild(
      el(
        "span",
        "event-recent-meta muted",
        `${thread.step_count || 0} 幕 · ${eventTimeText(thread.updated_at || thread.opened_at, now)}`,
      ),
    );
    row.addEventListener("click", () => openEventArchiveItem(thread.id));
    box.appendChild(row);
  });
}

/* ---------------- 锁屏时钟与全屏陪伴视图 ---------------- */

const LOCKSCREEN_IDLE_KEY = "vw-lockscreen-idle-seconds";
const LOCKSCREEN_IDLE_CHOICES = [0, 30, 60, 180, 300, 600, 1800];
let lockscreenClockTimer = null;
let lockscreenIdleTimer = null;
let lockscreenHideTimer = null;
let lockscreenEnteredAt = 0;
let lockscreenBound = false;

function normalizeLockscreenIdleSeconds(raw) {
  const n = Number(raw);
  if (!Number.isFinite(n)) return 300;
  if (n <= 0) return 0;
  return Math.max(15, Math.min(7200, Math.round(n)));
}

function readLockscreenIdleSeconds() {
  const world = ui.config && ui.config.world;
  if (world && Object.prototype.hasOwnProperty.call(world, "ui_lockscreen_idle_seconds")) {
    return normalizeLockscreenIdleSeconds(world.ui_lockscreen_idle_seconds);
  }
  try {
    const saved = window.localStorage.getItem(LOCKSCREEN_IDLE_KEY);
    if (saved !== null && saved !== "") return normalizeLockscreenIdleSeconds(saved);
  } catch (error) {
    /* ignore */
  }
  return 300;
}

function syncLockscreenSelectControl(selectEl, value) {
  if (!selectEl) return;
  const target = String(value);
  const hasOpt = Array.from(selectEl.options || []).some((opt) => opt.value === target);
  if (!hasOpt) {
    const opt = document.createElement("option");
    opt.value = target;
    opt.textContent = value === 0 ? "关闭自动锁屏" : `${value} 秒`;
    selectEl.appendChild(opt);
  }
  selectEl.value = target;
}

function setLockscreenIdleSeconds(sec, persist = true) {
  const next = normalizeLockscreenIdleSeconds(sec);
  syncLockscreenSelectControl($("lockscreen-idle-select"), next);
  try {
    window.localStorage.setItem(LOCKSCREEN_IDLE_KEY, String(next));
  } catch (error) {
    /* ignore */
  }
  if (persist) {
    if (!ui.config) ui.config = {};
    if (!ui.config.world) ui.config.world = {};
    if (ui.config.world.ui_lockscreen_idle_seconds !== next) {
      ui.config.world.ui_lockscreen_idle_seconds = next;
      const rawJson = document.querySelector("#world-json-editor textarea");
      if (rawJson) rawJson.value = JSON.stringify(ui.config.world, null, 2);
      markDirty("world");
    }
  }
  resetLockscreenIdleTimer();
  return next;
}

function syncLockscreenConfigFromWorld() {
  const sec = readLockscreenIdleSeconds();
  setLockscreenIdleSeconds(sec, false);
}

function renderLockscreenClock() {
  const now = new Date();
  const hh = String(now.getHours()).padStart(2, "0");
  const mm = String(now.getMinutes()).padStart(2, "0");
  const ss = String(now.getSeconds()).padStart(2, "0");
  const hmEl = $("lock-hm");
  const secEl = $("lock-sec");
  const dateEl = $("lock-date");

  if (hmEl) hmEl.textContent = `${hh}:${mm}`;
  if (secEl) secEl.textContent = `:${ss}`;
  if (dateEl) {
    const weekNames = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
    const h = now.getHours();
    const period =
      h < 5
        ? "凌晨"
        : h < 9
          ? "早晨"
          : h < 12
            ? "上午"
            : h < 14
              ? "中午"
              : h < 18
                ? "午后"
                : h < 22
                  ? "傍晚"
                  : "夜晚";
    dateEl.textContent = `${now.getMonth() + 1}月${now.getDate()}日 · ${weekNames[now.getDay()]} · ${period}`;
  }
}

function renderLockscreenState(data, stateLabel) {
  const avatar = $("lock-avatar");
  const nameEl = $("lock-name");
  const stateEl = $("lock-state-pill");
  const subEl = $("lock-where-doing");
  const moodEl = $("lock-mood");
  const thoughtEl = $("lock-thought");
  const nextEl = $("lock-next");
  if (!avatar || !nameEl) return;

  if (!data) {
    avatar.textContent = "♡";
    nameEl.textContent = "SOLIS 陪伴视图";
    if (stateEl) stateEl.textContent = "待接入";
    if (subEl) subEl.textContent = "尚未选中活跃会话";
    if (moodEl) moodEl.classList.add("hidden");
    if (thoughtEl) thoughtEl.classList.add("hidden");
    if (nextEl) nextEl.classList.add("hidden");
    return;
  }

  const base = String(data.nickname_base || "").trim();
  const nickname = String(data.nickname || "").trim();
  const worldBot = (ui.config && ui.config.world && ui.config.world.bot_name) || "";
  const label = base || worldBot || sessionShortName(data.session_id || "") || nickname || "她";
  fillHeroAvatar(avatar, String(data.self_id || "").trim(), label);
  nameEl.textContent = label;
  if (stateEl) {
    stateEl.textContent = stateLabel || data.state || "在线";
    stateEl.classList.toggle("is-sleeping", data.state === "sleeping" || data.state === "napping");
  }

  const action = data.current_action || {};
  const where = [data.zone_name, data.node_name].filter(Boolean).join(" · ");
  const doing = action.desc || (action.type ? actionLabel(action.type) : "");
  if (subEl) {
    subEl.textContent = [where || "所在地点未知", doing ? `正在${doing}` : "静静待着"]
      .filter(Boolean)
      .join(" · ");
  }

  if (moodEl) {
    if (data.mood) {
      moodEl.textContent = data.mood;
      moodEl.title = data.mood;
      moodEl.classList.remove("hidden");
    } else {
      moodEl.classList.add("hidden");
    }
  }

  if (thoughtEl) {
    const thoughts = Array.isArray(data.thoughts) ? data.thoughts : [];
    const lastThought = thoughts.length ? String((thoughts[thoughts.length - 1] || {}).content || "").trim() : "";
    const reasoning = data.last_reasoning || {};
    const hintText = lastThought || String(reasoning.why || reasoning.situation || "").trim();
    if (hintText) {
      thoughtEl.textContent = `“${hintText}”`;
      thoughtEl.classList.remove("hidden");
    } else {
      thoughtEl.classList.add("hidden");
    }
  }

  if (nextEl) {
    const next = data.next_schedule || null;
    if (next) {
      const cd = next.in_minutes != null ? `（${countdownText(next.in_minutes)}）` : "";
      nextEl.textContent = `下一条日程：${next.time || ""} ${next.actions || ""} ${cd}`.trim();
      nextEl.classList.remove("hidden");
    } else {
      nextEl.classList.add("hidden");
    }
  }
}

function hasBlockingModalOpen() {
  return Boolean(document.querySelector(".modal:not(.hidden), .wizard-backdrop:not(.hidden)"));
}

function isLockscreenActive() {
  const overlay = $("vw-lockscreen");
  return Boolean(overlay && !overlay.classList.contains("hidden") && overlay.classList.contains("is-visible"));
}

function enterLockscreen() {
  const overlay = $("vw-lockscreen");
  const app = $("app");
  if (!overlay || !app || app.classList.contains("hidden")) return;

  if (lockscreenHideTimer) {
    window.clearTimeout(lockscreenHideTimer);
    lockscreenHideTimer = null;
  }
  const moreMenu = $("wb-more-menu");
  if (moreMenu && moreMenu.open) moreMenu.open = false;

  if (typeof applyDashboardTheme === "function" && typeof readDashboardTheme === "function") {
    applyDashboardTheme(readDashboardTheme(), false);
  }
  syncLockscreenConfigFromWorld();
  renderLockscreenClock();
  const snap = ui.status || null;
  renderLockscreenState(snap, snap ? stateLabelOf(snap.state, snap) : "");

  if (lockscreenClockTimer) window.clearInterval(lockscreenClockTimer);
  lockscreenClockTimer = window.setInterval(renderLockscreenClock, 1000);

  lockscreenEnteredAt = Date.now();
  overlay.classList.remove("hidden");
  overlay.setAttribute("aria-hidden", "false");
  void overlay.offsetWidth;
  overlay.classList.add("is-visible");
  document.body.classList.add("is-lockscreen-active");

  if (lockscreenIdleTimer) {
    window.clearTimeout(lockscreenIdleTimer);
    lockscreenIdleTimer = null;
  }
}

function exitLockscreen() {
  const overlay = $("vw-lockscreen");
  if (!overlay) return;
  overlay.classList.remove("is-visible");
  document.body.classList.remove("is-lockscreen-active");

  if (lockscreenClockTimer) {
    window.clearInterval(lockscreenClockTimer);
    lockscreenClockTimer = null;
  }
  if (lockscreenHideTimer) window.clearTimeout(lockscreenHideTimer);
  lockscreenHideTimer = window.setTimeout(() => {
    overlay.classList.add("hidden");
    overlay.setAttribute("aria-hidden", "true");
    lockscreenHideTimer = null;
  }, 460);

  resetLockscreenIdleTimer();
}

function resetLockscreenIdleTimer() {
  if (lockscreenIdleTimer) {
    window.clearTimeout(lockscreenIdleTimer);
    lockscreenIdleTimer = null;
  }
  if (isLockscreenActive()) return;
  const app = $("app");
  if (!app || app.classList.contains("hidden")) return;

  const sec = readLockscreenIdleSeconds();
  if (sec <= 0) return;

  lockscreenIdleTimer = window.setTimeout(() => {
    if (hasBlockingModalOpen()) {
      resetLockscreenIdleTimer();
      return;
    }
    enterLockscreen();
  }, sec * 1000);
}

function initLockscreen() {
  if (lockscreenBound || typeof document === "undefined") return;
  lockscreenBound = true;

  syncLockscreenConfigFromWorld();

  const enterBtn = $("lockscreen-enter");
  if (enterBtn) enterBtn.addEventListener("click", () => enterLockscreen());

  const exitBtn = $("lockscreen-exit-btn");
  if (exitBtn) {
    exitBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      exitLockscreen();
    });
  }

  const idleSel = $("lockscreen-idle-select");
  if (idleSel) {
    idleSel.addEventListener("click", (event) => event.stopPropagation());
    idleSel.addEventListener("change", (event) => {
      event.stopPropagation();
      setLockscreenIdleSeconds(Number(idleSel.value), true);
    });
  }

  const overlay = $("vw-lockscreen");
  if (overlay) {
    overlay.addEventListener("click", () => {
      if (Date.now() - lockscreenEnteredAt < 450) return;
      exitLockscreen();
    });
  }

  let lastMove = 0;
  const bump = () => resetLockscreenIdleTimer();
  ["pointerdown", "wheel", "touchstart"].forEach((evt) => {
    document.addEventListener(evt, bump, { passive: true });
  });
  document.addEventListener("pointermove", () => {
    const now = Date.now();
    if (now - lastMove < 2000) return;
    lastMove = now;
    bump();
  }, { passive: true });
  document.addEventListener("keydown", (event) => {
    if (isLockscreenActive()) {
      if (Date.now() - lockscreenEnteredAt < 450) return;
      if (event.target && event.target.tagName === "SELECT") return;
      exitLockscreen();
      return;
    }
    bump();
  });

  document.addEventListener("click", (event) => {
    const menu = $("wb-more-menu");
    if (menu && menu.open && !menu.contains(event.target)) {
      menu.open = false;
    }
  });
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initLockscreen);
  } else {
    initLockscreen();
  }
}

/* ---------------- 历史事件弹窗 ---------------- */

