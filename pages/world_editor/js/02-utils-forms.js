/* ================================================================== */
/* 基础工具                                                            */
/* ================================================================== */

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function option(value, label) {
  const node = document.createElement("option");
  node.value = value;
  node.textContent = label;
  return node;
}

function num(value, fallback = 0) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

/**
 * 读一个「必须为正」的配置数字：留空 / 0 / 认不出的值一律退回默认值。
 *
 * 记忆那几项（上限、保护期、衰减）在后端就是 ``or 默认值`` 的写法——0 不是什么
 * 「关掉」，而是「没填」。设置页必须按同一套口径显示，否则用户看到 0 会以为
 * 容量闸/衰减被关掉了（记忆上限填 0 还可能让人以为一条都不留）。
 */
function positiveNum(value, fallback) {
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

/** 字节数给人看（图片资产库的占用）。 */
function formatBytes(value) {
  const size = num(value, 0);
  if (size < 1024) return `${Math.round(size)} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.classList.remove("hidden");
  window.clearTimeout(toast._timer);
  // 4 秒：多行提示（配置提醒、保存失败的几行摘要）按 2.6 秒根本读不完
  toast._timer = window.setTimeout(() => node.classList.add("hidden"), 4000);
}

/**
 * 复制一段文本。
 * 插件页跑在沙箱 iframe 里，clipboard 权限不一定给，所以失败时退回"选中 + 复制"。
 */
function copyText(text) {
  const fallback = () => {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "readonly");
    area.style.position = "fixed";
    area.style.top = "-1000px";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (error) {
      ok = false;
    }
    area.remove();
    toast(ok ? "已复制" : "复制失败：可以手动选中再复制");
  };
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    navigator.clipboard.writeText(text).then(() => toast("已复制"), fallback);
    return;
  }
  fallback();
}

/**
 * 让一个按钮进入"处理中"状态，返回恢复用的函数。

 * 那些要调模型的按钮（生成候选、出题、从聊天挑…）动辄几秒到几十秒，
 * 不置灰、不写"生成中"的话，用户看到的就是"点了没反应"。
 */
function busyButton(button, text = "处理中…") {
  if (!button) return () => {};
  const original = button.textContent;
  button.disabled = true;
  button.textContent = text;
  return () => {
    button.disabled = false;
    button.textContent = original;
  };
}

function setSaveState(text) {
  $("save-state").textContent = text || "";
}

/** 标记"有未保存的改动"（保存成功后会自动热加载）。 */
/**
 * 这个改动落在哪个域：`world`（世界配置）/ `schedules`（日程）/ `sessions`（会话）。
 *
 * 以前这里一律当成"当前设置标签"，于是改日程也会在「全局设置」的某个标签上点圆点、
 * 保存时还把世界配置一起提交（复核报告 P1-2 后半 + 脏点问题）。
 * 现在按**改动发生在哪一页**判断：用户正在操作的控件所在的 section 就是答案。
 */
function dirtyDomainNow() {
  const active = typeof document !== "undefined" ? document.activeElement : null;
  const host = active && active.closest ? active.closest("section.tab") : null;
  const tab = host ? String(host.id || "").replace(/^tab-/, "") : "";
  if (tab === "schedules") return "schedules";
  if (tab === "sessions") return "sessions";
  return "world";
}

const DIRTY_DOMAIN_LABELS = { world: "世界配置", schedules: "日程", sessions: "会话" };

/** 未保存改动的域（给状态行用的小结）。 */
function dirtyDomainText() {
  const names = Array.from(ui.dirtyDomains || [])
    .filter((key) => DIRTY_DOMAIN_LABELS[key])
    .map((key) => DIRTY_DOMAIN_LABELS[key]);
  return names.join("、");
}

function markDirty(domain = "") {
  ui.dirty = true;
  // 版本号只增不减：保存成功时用它判断"这次提交之后有没有人又改过"
  ui.editRevision = (ui.editRevision || 0) + 1;
  const key = String(domain || dirtyDomainNow() || "world");
  if (ui.dirtyDomains) ui.dirtyDomains.add(key);
  setSaveState(`有未保存的改动（${dirtyDomainText() || DIRTY_DOMAIN_LABELS[key] || "世界配置"}）`);
  // 只有**世界配置**的改动才在设置标签上点圆点（日程 / 会话不在设置里，点了反而误导）；
  // 而且点的是"改动发生的那一档"，不是"当前焦点停在哪一档"。
  if (key === "world" && ui.settingsTab) {
    ui.dirtyTabs.add(ui.settingsTab);
    renderSettingsTabs();
  }
}

/**
 * 给一个表单容器挂一次「change 委托」：里面任何控件改过就算这个域有改动。
 *
 * 为什么要这么兜一层（用户 m29086 的日程描述改了存不下来）：`inputField` /
 * `checkboxField` 这些通用控件**本身不调 markDirty**——只有少数专用控件会在自己的
 * change 里调。于是像「日程描述」这种直接复用通用控件的字段，改完编辑器不认，
 * 保存按钮说「没有要保存的改动」，刷新就丢了。与其逐个控件打补丁（漏一个就再犯一次），
 * 不如在**容器**上统一听 change。`[data-no-dirty]` 是给纯展示的小开关留的口子。
 */
function bindDirtyChange(container, domain) {
  if (!container) return container;
  if (container.dataset && container.dataset.dirtyBound === "1") return container;
  if (container.dataset) container.dataset.dirtyBound = "1";
  container.addEventListener("change", (event) => {
    const target = event.target;
    if (!target || (target.closest && target.closest("[data-no-dirty]"))) return;
    markDirty(domain || "");
  });
  return container;
}

/** 当前性别对应的称呼：她 / 他 / ta。 */
function pronoun() {
  const gender = (ui.config.world && ui.config.world.gender) || "female";
  if (gender === "male") return "他";
  if (gender === "other") return "ta";
  return "她";
}

/**
 * 把编辑器界面上写死的「她」换成当前称呼。
 * 只处理自己写的说明文字；带 data-keep-text 的容器（记忆内容、状态、日志等）跳过，
 * 避免改动用户/模型产生的原文。
 */
function applyPronoun(root) {
  if (!root) return;
  const replacement = pronoun();
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    let skip = false;
    // 一路查到最外层：data-keep-text 通常挂在列表容器上（如 #memory-list），
    // 而这里的 root 可能是刚插入的那一小块 DOM，所以不能在中途提前停。
    for (let parent = node.parentElement; parent; parent = parent.parentElement) {
      if (parent.dataset && parent.dataset.keepText) {
        skip = true;
        break;
      }
    }
    if (!skip) nodes.push(node);
  }
  nodes.forEach((node) => {
    const text = node.nodeValue;
    if (!text) return;
    // 只换界面文案里写死的「她」（默认称呼就是她）；
    // 「他」在用户自己的内容里到处都是（动作名「提醒他喝水」、群友说的话），不能动。
    const next = text.replace(/她/g, replacement);
    if (next !== text) node.nodeValue = next;
  });
}

/**
 * 表单是"点一下重绘一次"的，单次替换会漏掉之后新生成的文字，
 * 所以监听 DOM 变化，新增节点一出现就替换称呼。
 */
function watchPronoun() {
  const root = $("app");
  if (!root || watchPronoun._observer) return;
  const observer = new MutationObserver((mutations) => {
    mutations.forEach((mutation) => {
      mutation.addedNodes.forEach((node) => {
        if (node.nodeType === 1) applyPronoun(node);
        else if (node.nodeType === 3 && node.parentElement) applyPronoun(node.parentElement);
      });
    });
  });
  observer.observe(root, { childList: true, subtree: true });
  watchPronoun._observer = observer;
}

async function apiGet(endpoint, params = {}) {
  const query = { ...params };
  if (ui.token) query.token = ui.token;
  return bridge.apiGet(endpoint, query);
}

async function apiPost(endpoint, body = {}) {
  const payload = { ...body };
  if (ui.token) payload.token = ui.token;
  return bridge.apiPost(endpoint, payload);
}

/** 带悬停说明的问号图标（由全局浮层接管显示，避免撑开滚动容器或触发回流抖动）。 */
function tipBox(text) {
  if (!text) return null;
  const span = el("span", "tip", "?");
  span.setAttribute("data-tip", text);
  span.setAttribute("aria-label", text);
  span.tabIndex = 0;
  return span;
}

/** 全局单一浮层提示：挂在 body、pointer-events: none、视口边界自动防溢出。 */
function initFloatingTips() {
  if (initFloatingTips._bound || typeof document === "undefined") return;
  initFloatingTips._bound = true;

  let activeTarget = null;
  let bubble = null;

  const ensureBubble = () => {
    if (bubble && bubble.isConnected) return bubble;
    bubble = document.getElementById("vw-floating-tip");
    if (!bubble) {
      bubble = document.createElement("div");
      bubble.id = "vw-floating-tip";
      bubble.className = "floating-tip hidden";
      bubble.setAttribute("role", "tooltip");
      bubble.dataset.keepText = "1";
      document.body.appendChild(bubble);
    }
    return bubble;
  };

  const hideTip = () => {
    activeTarget = null;
    if (bubble) bubble.classList.add("hidden");
  };

  const showTip = (target) => {
    if (!target || !target.isConnected) return;
    const text = target.getAttribute("data-tip");
    if (!text) return;
    activeTarget = target;
    const node = ensureBubble();
    node.textContent = text;
    node.classList.remove("hidden");
    node.style.left = "0px";
    node.style.top = "0px";

    const rect = target.getBoundingClientRect();
    const tipRect = node.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    const vh = window.innerHeight || document.documentElement.clientHeight || 720;
    const margin = 10;

    let left = rect.left + rect.width / 2 - tipRect.width / 2;
    left = Math.max(margin, Math.min(vw - tipRect.width - margin, left));

    let top = rect.top - tipRect.height - 8;
    if (top < margin) {
      top = Math.min(vh - tipRect.height - margin, rect.bottom + 8);
    }
    top = Math.max(margin, top);

    node.style.left = `${Math.round(left)}px`;
    node.style.top = `${Math.round(top)}px`;
  };

  document.addEventListener("mouseover", (event) => {
    const tip = event.target && event.target.closest ? event.target.closest(".tip[data-tip]") : null;
    if (!tip) return;
    showTip(tip);
  });

  document.addEventListener("mouseout", (event) => {
    if (!activeTarget) return;
    const tip = event.target && event.target.closest ? event.target.closest(".tip[data-tip]") : null;
    if (tip !== activeTarget) return;
    const related = event.relatedTarget;
    if (related && activeTarget.contains(related)) return;
    hideTip();
  });

  document.addEventListener("focusin", (event) => {
    const tip = event.target && event.target.closest ? event.target.closest(".tip[data-tip]") : null;
    if (tip) showTip(tip);
  });

  document.addEventListener("focusout", (event) => {
    if (activeTarget && event.target === activeTarget) hideTip();
  });

  document.addEventListener("scroll", hideTip, true);
  document.addEventListener("mousedown", hideTip, true);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideTip();
  });
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initFloatingTips);
  } else {
    initFloatingTips();
  }
}

function fieldHead(label, hint, onRestore) {
  const head = el("div", "field-head");
  head.appendChild(el("span", "", label));
  const tip = tipBox(hint);
  if (tip) head.appendChild(tip);
  if (onRestore) {
    // 「恢复默认」：默认文案来自后端（core/defaults.py），前端不复制一份
    const button = el("button", "icon-btn restore-btn", "↺");
    button.type = "button";
    button.title = "恢复成内置默认";
    button.addEventListener("click", (event) => {
      event.preventDefault();
      onRestore();
    });
    head.appendChild(button);
  }
  return head;
}

/* ---- 通用表单控件（每个都支持 hint 悬停说明） ---- */

/**
 * 组合框：点一下就把候选列表展开，同时也允许直接输入新值。
 * （原生 datalist 要先打字才会展开，这里换成"点开即显示全部候选 + 输入即过滤"。）
 */
function comboField(label, value, options, onChange, opts = {}) {
  const wrapper = el("div", "field combo-field");
  wrapper.appendChild(fieldHead(label, opts.hint));
  const box = el("div", "combo");
  const input = document.createElement("input");
  input.type = "text";
  input.value = value ?? "";
  if (opts.placeholder) input.placeholder = opts.placeholder;
  box.appendChild(input);

  const caret = el("button", "combo-caret", "▾");
  caret.type = "button";
  caret.title = "展开候选";
  box.appendChild(caret);

  const panel = el("div", "combo-panel hidden");
  box.appendChild(panel);
  wrapper.appendChild(box);

  const all = Array.from(new Set((options || []).map((item) => String(item))))
    .filter((item) => item)
    .sort();
  let cursor = -1;

  function visible() {
    const keyword = input.value.trim().toLowerCase();
    if (!keyword) return all;
    return all.filter((item) => item.toLowerCase().includes(keyword));
  }

  function commit(text) {
    input.value = text;
    onChange(text);
  }

  function close() {
    panel.classList.add("hidden");
    cursor = -1;
  }

  function draw() {
    const items = visible();
    panel.innerHTML = "";
    if (!items.length) {
      panel.appendChild(
        el(
          "div",
          "combo-empty",
          all.length ? "没有匹配的分组，直接输入就是新建一个" : "还没有别的分组，直接输入即可",
        ),
      );
    }
    items.forEach((item, index) => {
      const row = el("div", `combo-item${index === cursor ? " cursor" : ""}`, item);
      row.addEventListener("mousedown", (event) => {
        // mousedown 早于 input 的 blur，先抢下来再关面板
        event.preventDefault();
        commit(item);
        close();
      });
      panel.appendChild(row);
    });
    panel.classList.remove("hidden");
  }

  caret.addEventListener("mousedown", (event) => {
    event.preventDefault();
    if (panel.classList.contains("hidden")) draw();
    else close();
  });
  input.addEventListener("focus", draw);
  input.addEventListener("click", draw);
  input.addEventListener("input", () => {
    cursor = -1;
    draw();
  });
  input.addEventListener("change", () => commit(input.value.trim()));
  input.addEventListener("blur", () => window.setTimeout(close, 120));
  input.addEventListener("keydown", (event) => {
    const items = visible();
    if (event.key === "Escape") {
      close();
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!items.length) return;
      event.preventDefault();
      cursor = (cursor + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      draw();
      return;
    }
    if (event.key === "Enter" && cursor >= 0 && items[cursor]) {
      event.preventDefault();
      commit(items[cursor]);
      close();
    }
  });
  return wrapper;
}

function inputField(label, value, onChange, opts = {}) {
  const wrapper = el("label");
  if (opts.adv) wrapper.dataset.adv = "1";
  wrapper.appendChild(
    fieldHead(label, opts.hint, opts.onRestore
      ? () => {
          const text = String(opts.onRestore() ?? "");
          input.value = text;
          onChange(text);
          markDirty();
        }
      : null),
  );
  const input = document.createElement("input");
  input.type = opts.type || "text";
  if (opts.min !== undefined) input.min = opts.min;
  if (opts.max !== undefined) input.max = opts.max;
  if (opts.step !== undefined) input.step = opts.step;
  if (opts.placeholder) input.placeholder = opts.placeholder;
  if (opts.list && opts.list.length) {
    const listId = `dl-${Math.random().toString(36).slice(2, 8)}`;
    const datalist = document.createElement("datalist");
    datalist.id = listId;
    opts.list.forEach((item) => datalist.appendChild(option(String(item), String(item))));
    wrapper.appendChild(datalist);
    input.setAttribute("list", listId);
  }
  input.value = value ?? "";
  input.addEventListener("change", () => onChange(input.value));
  if (opts.onInput) input.addEventListener("input", () => opts.onInput(input.value));
  wrapper.appendChild(input);
  return wrapper;
}

function textareaField(label, value, onChange, opts = {}) {
  const wrapper = el("label");
  if (opts.adv) wrapper.dataset.adv = "1";
  wrapper.appendChild(
    fieldHead(label, opts.hint, opts.onRestore
      ? () => {
          const text = String(opts.onRestore() ?? "");
          input.value = text;
          onChange(text);
          markDirty();
        }
      : null),
  );
  const input = document.createElement("textarea");
  input.value = value ?? "";
  if (opts.placeholder) input.placeholder = opts.placeholder;
  if (opts.rows) input.rows = opts.rows;
  input.addEventListener("change", () => onChange(input.value));
  wrapper.appendChild(input);
  return wrapper;
}

/** 一行里的小输入框（关系表 / 亲密度分级那种密集编辑用）。 */
function cellInput(value, onInput, opts = {}) {
  const input = document.createElement("input");
  input.type = opts.type || "text";
  input.value = value ?? "";
  if (opts.placeholder) input.placeholder = opts.placeholder;
  if (opts.min !== undefined) input.min = opts.min;
  if (opts.max !== undefined) input.max = opts.max;
  if (opts.step !== undefined) input.step = opts.step;
  if (opts.title) input.title = opts.title;
  if (opts.width) input.style.width = `${opts.width}px`;
  input.addEventListener("change", () => {
    onInput(input.value);
    markDirty();
  });
  return input;
}

function cellCheck(label, checked, onChange, title = "") {
  const wrap = el("label", "cell-check");
  if (title) wrap.title = title;
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = Boolean(checked);
  box.addEventListener("change", () => {
    onChange(box.checked);
    markDirty();
  });
  wrap.appendChild(box);
  wrap.appendChild(el("span", "", label));
  return wrap;
}

/** 一行里的小下拉框（关系表选档位这种"从固定几项里挑一个"用）。 */
function cellSelect(value, options, onChange, opts = {}) {
  const select = document.createElement("select");
  (options || []).forEach((item) => {
    select.appendChild(option(String(item.value), String(item.label)));
  });
  select.value = String(value ?? "");
  if (opts.title) select.title = opts.title;
  if (opts.width) select.style.width = `${opts.width}px`;
  select.addEventListener("change", () => {
    onChange(select.value);
    markDirty();
  });
  return select;
}

/**
 * 关系表：每行一种关系。以前是一整块 JSON，改一个上限都得对着括号数数。
 * 槽位决定"同类关系只能有一个"（例如 romance 槽位里男友和女友不能并存）。
 */
/* ==================== 「手感」滑块 ====================
 *
 * 新用户脑子里想的是"话多话少""粘不粘人"，不是 max_llm_text_per_hour。
 * 一个滑块 = 一组本来要一起调才自洽的字段（自主发言上限调高了、预算还卡着，
 * 行为就自相矛盾）。规矩：
 *
 * - **每个滑块管的字段互不重叠**，不然拖完 A 再拖 B，A 的效果就没了；
 * - **中间那档 = 内置默认值**，老用户拖到中间等于没改；
 * - 拖动只写它管的那几个字段，别的一律不碰；
 * - 明细摊开给用户看——只有滑块没有明细就是黑箱。
 */

const KNOB_LEVEL_NAMES = ["很低", "偏低", "标准", "偏高", "很高"];

const KNOBS = [
  {
    id: "chat_freq",
    label: "主动说话频率",
    hint: "她主动找你的频率；被叫到时回话不算。",
    levels: [
      { "limits.max_autonomous_per_hour": 2, "limits.max_llm_text_per_hour": 8,
        "limits.max_llm_plan_per_hour": 4 },
      { "limits.max_autonomous_per_hour": 4, "limits.max_llm_text_per_hour": 14,
        "limits.max_llm_plan_per_hour": 7 },
      { "limits.max_autonomous_per_hour": 6, "limits.max_llm_text_per_hour": 20,
        "limits.max_llm_plan_per_hour": 10 },
      { "limits.max_autonomous_per_hour": 10, "limits.max_llm_text_per_hour": 30,
        "limits.max_llm_plan_per_hour": 16 },
      { "limits.max_autonomous_per_hour": 16, "limits.max_llm_text_per_hour": 45,
        "limits.max_llm_plan_per_hour": 24 },
    ],
  },
  {
    id: "group_lively",
    label: "群聊活跃度",
    hint: "群里热闹时，她插话的意愿。",
    levels: [
      { "decider.interject_threshold": 0.75, "decider.interject_cooldown_minutes": 40,
        "decider.min_messages_to_interject": 4, "limits.max_share_per_hour": 1 },
      { "decider.interject_threshold": 0.68, "decider.interject_cooldown_minutes": 30,
        "decider.min_messages_to_interject": 3, "limits.max_share_per_hour": 2 },
      { "decider.interject_threshold": 0.6, "decider.interject_cooldown_minutes": 20,
        "decider.min_messages_to_interject": 2, "limits.max_share_per_hour": 4 },
      { "decider.interject_threshold": 0.5, "decider.interject_cooldown_minutes": 12,
        "decider.min_messages_to_interject": 2, "limits.max_share_per_hour": 6 },
      { "decider.interject_threshold": 0.4, "decider.interject_cooldown_minutes": 6,
        "decider.min_messages_to_interject": 1, "limits.max_share_per_hour": 10 },
    ],
  },
  {
    id: "clingy",
    label: "私聊粘人程度",
    hint: "她多久会想你、主动来找你。",
    levels: [
      { "profile.miss_growth_per_min": 0.0005, "profile.miss_threshold": 0.8,
        "profile.miss_push_daily_max": 1, "profile.miss_cooldown_min_minutes": 40,
        "profile.miss_cooldown_max_minutes": 120, "profile.miss_push_threshold": 0.9,
        "profile.miss_loneliness_weight": 0.4,
        "state_dynamics.desire_growth_per_min": 0.00012,
        "state_dynamics.desire_push_threshold": 0.9 },
      { "profile.miss_growth_per_min": 0.0008, "profile.miss_threshold": 0.7,
        "profile.miss_push_daily_max": 1, "profile.miss_cooldown_min_minutes": 25,
        "profile.miss_cooldown_max_minutes": 90, "profile.miss_push_threshold": 0.8,
        "profile.miss_loneliness_weight": 0.6,
        "state_dynamics.desire_growth_per_min": 0.00018,
        "state_dynamics.desire_push_threshold": 0.85 },
      { "profile.miss_growth_per_min": 0.0012, "profile.miss_threshold": 0.6,
        "profile.miss_push_daily_max": 2, "profile.miss_cooldown_min_minutes": 15,
        "profile.miss_cooldown_max_minutes": 60, "profile.miss_push_threshold": 0.70,
        "profile.miss_loneliness_weight": 0.8,
        "state_dynamics.desire_growth_per_min": 0.000231,
        "state_dynamics.desire_push_threshold": 0.75 },
      { "profile.miss_growth_per_min": 0.0018, "profile.miss_threshold": 0.5,
        "profile.miss_push_daily_max": 3, "profile.miss_cooldown_min_minutes": 10,
        "profile.miss_cooldown_max_minutes": 45, "profile.miss_push_threshold": 0.6,
        "profile.miss_loneliness_weight": 1.0,
        "state_dynamics.desire_growth_per_min": 0.0003,
        "state_dynamics.desire_push_threshold": 0.65 },
      { "profile.miss_growth_per_min": 0.0026, "profile.miss_threshold": 0.4,
        "profile.miss_push_daily_max": 5, "profile.miss_cooldown_min_minutes": 5,
        "profile.miss_cooldown_max_minutes": 30, "profile.miss_push_threshold": 0.5,
        "profile.miss_loneliness_weight": 1.2,
        "state_dynamics.desire_growth_per_min": 0.0004,
        "state_dynamics.desire_push_threshold": 0.55 },
    ],
  },
  {
    id: "verbosity",
    label: "一次说几句",
    hint: "一条回复最多拆成几句。",
    levels: [
      { "limits.max_messages_per_say": 1, "reply_style.dense_max_lines": 2,
        "reply_style.dense_window_minutes": 15 },
      { "limits.max_messages_per_say": 2, "reply_style.dense_max_lines": 3,
        "reply_style.dense_window_minutes": 12 },
      { "limits.max_messages_per_say": 3, "reply_style.dense_max_lines": 4,
        "reply_style.dense_window_minutes": 10 },
      { "limits.max_messages_per_say": 5, "reply_style.dense_max_lines": 6,
        "reply_style.dense_window_minutes": 8 },
      { "limits.max_messages_per_say": 6, "reply_style.dense_max_lines": 8,
        "reply_style.dense_window_minutes": 5 },
    ],
  },
  {
    id: "mood_swing",
    label: "情绪起伏",
    hint: "被逗乐或被惹到的难易，以及情绪回得快不快。",
    levels: [
      { "state_dynamics.chat_valence_cap": 0.02, "state_dynamics.chat_valence_daily_cap": 0.06,
        "state_dynamics.valence_decay_per_min": 0.022 },
      { "state_dynamics.chat_valence_cap": 0.035, "state_dynamics.chat_valence_daily_cap": 0.1,
        "state_dynamics.valence_decay_per_min": 0.018 },
      { "state_dynamics.chat_valence_cap": 0.05, "state_dynamics.chat_valence_daily_cap": 0.15,
        "state_dynamics.valence_decay_per_min": 0.014 },
      { "state_dynamics.chat_valence_cap": 0.08, "state_dynamics.chat_valence_daily_cap": 0.25,
        "state_dynamics.valence_decay_per_min": 0.010 },
      { "state_dynamics.chat_valence_cap": 0.12, "state_dynamics.chat_valence_daily_cap": 0.4,
        "state_dynamics.valence_decay_per_min": 0.006 },
    ],
  },
  {
    id: "life_rich",
    label: "生活丰富度",
    hint: "她独处时身边发生小事的频率；越高越热闹，也越费模型。",
    levels: [
      { "events.micro_per_hour": 0.3, "events.small_per_hour": 0.1,
        "events.big_per_hour": 0.01, "events.min_gap_minutes": 120 },
      { "events.micro_per_hour": 0.6, "events.small_per_hour": 0.2,
        "events.big_per_hour": 0.015, "events.min_gap_minutes": 60 },
      { "events.micro_per_hour": 1, "events.small_per_hour": 0.3,
        "events.big_per_hour": 0.028, "events.min_gap_minutes": 30 },
      { "events.micro_per_hour": 2, "events.small_per_hour": 0.6,
        "events.big_per_hour": 0.04, "events.min_gap_minutes": 15 },
      { "events.micro_per_hour": 4, "events.small_per_hour": 1.2,
        "events.big_per_hour": 0.08, "events.min_gap_minutes": 5 },
    ],
  },
  {
    id: "whimsy",
    label: "任性度",
    hint: "行为交给模型自由发挥的比例；越高越常临时起意。",
    levels: [
      { "decider.llm_rate_min": 0.01, "decider.llm_rate_max": 0.15,
        "state_dynamics.mood_override_duration": 180, "events.photo_tendency": 0.1,
        "events.genre_cooldown_minutes": 480 },
      { "decider.llm_rate_min": 0.03, "decider.llm_rate_max": 0.28,
        "state_dynamics.mood_override_duration": 360, "events.photo_tendency": 0.2,
        "events.genre_cooldown_minutes": 300 },
      { "decider.llm_rate_min": 0.05, "decider.llm_rate_max": 0.4,
        "state_dynamics.mood_override_duration": 600, "events.photo_tendency": 0.3,
        "events.genre_cooldown_minutes": 180 },
      { "decider.llm_rate_min": 0.09, "decider.llm_rate_max": 0.55,
        "state_dynamics.mood_override_duration": 900, "events.photo_tendency": 0.45,
        "events.genre_cooldown_minutes": 90 },
      { "decider.llm_rate_min": 0.15, "decider.llm_rate_max": 0.75,
        "state_dynamics.mood_override_duration": 1500, "events.photo_tendency": 0.6,
        "events.genre_cooldown_minutes": 30 },
    ],
  },
  {
    id: "memory_diligence",
    label: "记忆勤奋度",
    hint: "记忆和画像记多细；越高越完整，也越费模型。",
    levels: [
      { "profile.digest_chars": 40, "profile.digest_limit": 3,
        "context.chat_compress_threshold": 400, "context.summary_refresh_minutes": 30,
        "context.chat_answered_lines": 25 },
      { "profile.digest_chars": 50, "profile.digest_limit": 4,
        "context.chat_compress_threshold": 300, "context.summary_refresh_minutes": 20,
        "context.chat_answered_lines": 32 },
      { "profile.digest_chars": 60, "profile.digest_limit": 5,
        "context.chat_compress_threshold": 200, "context.summary_refresh_minutes": 10,
        "context.chat_answered_lines": 40 },
      { "profile.digest_chars": 80, "profile.digest_limit": 7,
        "context.chat_compress_threshold": 100, "context.summary_refresh_minutes": 6,
        "context.chat_answered_lines": 50 },
      { "profile.digest_chars": 100, "profile.digest_limit": 10,
        "context.chat_compress_threshold": 60, "context.summary_refresh_minutes": 3,
        "context.chat_answered_lines": 60 },
    ],
  },
  {
    id: "self_disclosure",
    label: "分享自己的事",
    hint: "谈资开着时，她多愿意讲自己的经历。",
    levels: [
      { "topics.recall_limit": 0, "topics.proactive_limit": 0,
        "topics.proactive_min_importance": 0.8 },
      { "topics.recall_limit": 1, "topics.proactive_limit": 1,
        "topics.proactive_min_importance": 0.65 },
      { "topics.recall_limit": 3, "topics.proactive_limit": 1,
        "topics.proactive_min_importance": 0.5 },
      { "topics.recall_limit": 5, "topics.proactive_limit": 2,
        "topics.proactive_min_importance": 0.35 },
      { "topics.recall_limit": 8, "topics.proactive_limit": 3,
        "topics.proactive_min_importance": 0.2 },
    ],
  },
];

/** 每个滑块 5 档的人话名字：滑块上只显示这个，不再显示“标准（3/5）”。 */
const KNOB_LEVEL_LABELS = {
  chat_freq: ["很少", "偶尔", "正常", "常主动", "很主动"],
  group_lively: ["安静", "少插话", "正常", "爱接话", "很活跃"],
  clingy: ["独立", "偶尔想", "正常", "黏人", "很黏"],
  verbosity: ["一句", "两句", "三句", "一小段", "长一点"],
  mood_swing: ["平稳", "稳", "正常", "敏感", "起伏大"],
  life_rich: ["安静", "偶尔", "正常", "热闹", "很热闹"],
  whimsy: ["规律", "偶尔", "正常", "随性", "很任性"],
  memory_diligence: ["少记", "简单", "正常", "细致", "很细"],
  self_disclosure: ["不说", "偶尔", "正常", "常分享", "很爱讲"],
};

/** 第一屏放这 5 个；其余收进“更多”。 */
const KNOB_CORE_IDS = ["chat_freq", "group_lively", "clingy", "verbosity", "life_rich"];

/** 一键预设只改核心滑块，不碰任何功能开关。 */
const KNOB_PRESETS = [
  {
    id: "quiet",
    label: "安静",
    desc: "少主动、少插话、短句",
    levels: { chat_freq: 2, group_lively: 2, verbosity: 2, clingy: 2 },
  },
  {
    id: "standard",
    label: "标准",
    desc: "默认节奏",
    levels: { chat_freq: 3, group_lively: 3, verbosity: 3, clingy: 3 },
  },
  {
    id: "lively",
    label: "热闹",
    desc: "常开口、爱接话、长一点",
    levels: { chat_freq: 4, group_lively: 4, verbosity: 4, clingy: 3 },
  },
  {
    id: "clingy",
    label: "黏人",
    desc: "更常想你、更常找你",
    levels: { chat_freq: 4, group_lively: 3, verbosity: 3, clingy: 5 },
  },
];

/** 一个滑块当前档位的人话名字。 */
function knobLevelName(knob, level) {
  const labels = KNOB_LEVEL_LABELS[knob.id];
  const safe = Math.min(5, Math.max(1, Number(level) || 3));
  return labels ? labels[safe - 1] : KNOB_LEVEL_NAMES[safe - 1];
}

/** 这个预设是否正好等于当前核心档位。 */
function knobPresetMatches(world, preset) {
  return Object.keys(preset.levels).every((id) => {
    const knob = KNOBS.find((item) => item.id === id);
    return knob && knobLevel(world, knob) === preset.levels[id];
  });
}

/** 应用预设：只写它管的滑块，不改任何功能开关。 */
function applyKnobPreset(world, preset) {
  Object.keys(preset.levels).forEach((id) => {
    const knob = KNOBS.find((item) => item.id === id);
    if (!knob) return;
    world.ui_knobs = world.ui_knobs || {};
    world.ui_knobs[id] = preset.levels[id];
    applyKnobLevel(world, knob, preset.levels[id]);
  });
  markDirty();
}

/** 设置页摘要卡用的一句话。 */
function handfeelSummary(world) {
  const core = KNOB_CORE_IDS.map((id) => KNOBS.find((knob) => knob.id === id)).filter(Boolean);
  const standard = core.every((knob) => knobLevel(world, knob) === 3 && !knobTouched(world, knob));
  if (standard) return "当前：标准（推荐）";
  const short = {
    chat_freq: "主动",
    group_lively: "群聊",
    clingy: "粘人",
    verbosity: "句数",
    life_rich: "生活",
  };
  return `当前：${core
    .map((knob) => `${short[knob.id] || knob.label} ${knobLevelName(knob, knobLevel(world, knob))}`)
    .join(" · ")}`;
}

function getPath(obj, path) {
  return String(path)
    .split(".")
    .reduce((node, key) => (node == null ? undefined : node[key]), obj);
}

function setPath(obj, path, value) {
  const keys = String(path).split(".");
  let node = obj;
  for (let i = 0; i < keys.length - 1; i += 1) {
    if (node[keys[i]] == null || typeof node[keys[i]] !== "object") node[keys[i]] = {};
    node = node[keys[i]];
  }
  node[keys[keys.length - 1]] = value;
}

/** 这一档写在配置里的位置（1~5）；没记过就是标准档。 */
function knobLevel(world, knob) {
  const stored = Number(((world.ui_knobs || {})[knob.id] || 3));
  return Math.min(5, Math.max(1, Number.isFinite(stored) ? stored : 3));
}

/** 用户是不是在这一档上手动改过字段（改过就把滑块旁标一句，别让人以为是滑块没生效）。 */
function topicSettings(world) {
  const topics = world.topics || {};
  const defaults = { recall_limit: 3, proactive_limit: 1, proactive_min_importance: 0.5, share_purpose_weight: 1, experience_willingness: 0.5, expression_length: 120 };
  const soft = {share_purpose_weight: ["chat_freq", [0.25,0.6,1,1.4,1.8]], experience_willingness: ["self_disclosure", [0,0.25,0.5,0.75,1]], expression_length: ["verbosity", [40,80,120,180,240]]};
  const overrides = topics.overrides || {};
  const knob = KNOBS.find((item) => item.id === "self_disclosure");
  const hasLevel = Number.isInteger((world.ui_knobs || {}).self_disclosure);
  const mapped = knob.levels[knobLevel(world, knob) - 1];
  const values = {}, sources = {};
  Object.keys(defaults).forEach((name) => {
    const item = overrides[name] || (topics.settings_version !== 1 && name in topics
      ? { mode: "custom", value: topics[name] } : { mode: "auto" });
    let value = num(topics[name], defaults[name]);
    let source = "base";
    if (soft[name]) {
      const [id, levels] = soft[name];
      const level = (world.ui_knobs || {})[id];
      if (Number.isInteger(level) && level >= 1 && level <= 5) { value = levels[level - 1]; source = "handfeel"; }
    } else if (hasLevel) { value = mapped[`topics.${name}`]; source = "handfeel"; }
    if (item.mode === "custom") { value = num(item.value, defaults[name]); source = "custom"; }
    value = ["proactive_min_importance", "experience_willingness"].includes(name) ? Math.min(1, Math.max(0, value)) : name === "share_purpose_weight" ? Math.max(0, value) : Math.max(0, Math.trunc(value));
    if (topics.enabled === false && name !== "proactive_min_importance") { value = 0; source = "hard_gate"; }
    values[name] = value; sources[name] = source;
  });
  return { values, sources };
}

function topicOverride(world, name, mode, value) {
  world.topics = world.topics || {};
  const topics = world.topics;
  // Preserve every legacy explicit field before marking the configuration migrated.
  topics.overrides = topics.overrides || {};
  ["recall_limit", "proactive_limit", "proactive_min_importance", "share_purpose_weight", "experience_willingness", "expression_length"].forEach((key) => {
    if (!topics.overrides[key]) topics.overrides[key] = topics.settings_version !== 1 && key in topics
      ? { mode: "custom", value: topics[key] } : { mode: "auto" };
  });
  // 新格式的版本号是 2（老格式才是 1）：1 表示字段是裸值、没有 overrides；
  // 写 2 之后后端与前端都按 overrides 说话，裸字段只剩"迁移前先保住"的作用。
  topics.settings_version = 2;
  topics.overrides[name] = mode === "custom" ? { mode, value: Number(value) } : { mode: "auto" };
}

function topicSettingControl(world, name, label) {
  const box = el("div", "topic-param-tile");
  const effective = topicSettings(world);
  const item = (world.topics.overrides || {})[name] || { mode: "auto" };
  const sourceText = {
    base: "基础配置",
    handfeel: "预设自动",
    custom: "手动覆盖",
    hard_gate: "全局禁用",
  };

  const head = el("div", "topic-param-head");
  head.appendChild(
    fieldHead(label, "手动修改后将作为固定自定义值保存，点击「恢复自动」可切回默认策略。"),
  );
  const tools = el("div", "topic-param-tools");
  const sourceBadge = el("span", "pill topic-param-source", "");
  const reset = el("button", "ghost small topic-param-reset", "恢复自动");
  reset.type = "button";
  tools.appendChild(sourceBadge);
  tools.appendChild(reset);
  head.appendChild(tools);
  box.appendChild(head);

  const ctrlRow = el("div", "topic-param-control");
  const input = document.createElement("input");
  input.type = "number";
  input.min = "0";
  if (["proactive_min_importance", "experience_willingness"].includes(name)) {
    input.max = "1";
  }
  input.step = ["proactive_min_importance", "experience_willingness", "share_purpose_weight"].includes(name)
    ? "0.05"
    : "1";
  input.value = String(item.mode === "custom" ? item.value : effective.values[name]);
  const effNote = el("span", "muted topic-param-eff", "");
  ctrlRow.appendChild(input);
  ctrlRow.appendChild(effNote);
  box.appendChild(ctrlRow);

  function draw() {
    const current = topicSettings(world);
    const src = current.sources[name];
    sourceBadge.textContent = sourceText[src] || src;
    sourceBadge.classList.toggle("on", src === "custom");
    reset.classList.toggle("hidden", src !== "custom");
    effNote.textContent = `生效值：${current.values[name]}`;
  }

  input.addEventListener("change", () => {
    topicOverride(world, name, "custom", input.value);
    markDirty();
    draw();
  });
  reset.addEventListener("click", () => {
    topicOverride(world, name, "auto");
    markDirty();
    input.value = String(topicSettings(world).values[name]);
    draw();
  });

  draw();
  return box;
}

function knobTouched(world, knob) {
  if (knob.id === "self_disclosure") return Object.values(topicSettings(world).sources).includes("custom");
  const values = knob.levels[knobLevel(world, knob) - 1];
  return Object.keys(values).some((path) => Number(getPath(world, path)) !== Number(values[path]));
}

function applyKnobLevel(world, knob, level) {
  if (knob.id === "self_disclosure") {
    world.ui_knobs = world.ui_knobs || {};
    world.ui_knobs.self_disclosure = Math.min(5, Math.max(1, level));
    return;
  }
  const values = knob.levels[Math.min(5, Math.max(1, level)) - 1];
  Object.keys(values).forEach((path) => setPath(world, path, values[path]));
}

/**
 * 配置字段的中文人话。
 *
 * 说明文字只有后端一份（core/models.py 的 FIELD_LABELS，跟着 /defaults 一起下发），
 * 前端不另抄一张表；取不到就退回字段路径，至少不会显示成空的。
 */
function fieldLabel(path) {
  const map = (ui.defaults && ui.defaults.field_labels) || {};
  return map[path] || path;
}

/** 「性格与习惯」滑块。向导的「她的性格」那一步也直接嵌这个（compact 模式）。 */
function knobEditor(world, onChange, options = {}) {
  world.ui_knobs = world.ui_knobs || {};
  const compact = options.compact === true;
  const showDetails = options.showDetails !== false;
  const showTouched = options.showTouched !== false;
  const box = el("div", "full knob-box");

  function renderRow(knob) {
    const row = el("div", "knob-row");
    const head = el("div", "knob-head");
    head.appendChild(el("span", "knob-label", knob.label));
    const levelText = el("span", "knob-level", "");
    head.appendChild(levelText);
    row.appendChild(head);

    const slider = document.createElement("input");
    slider.type = "range";
    slider.min = "1";
    slider.max = "5";
    slider.step = "1";
    slider.value = String(knobLevel(world, knob));
    slider.className = "knob-slider";
    row.appendChild(slider);

    const scale = el("div", "knob-scale");
    scale.appendChild(el("span", "", knobLevelName(knob, 1)));
    scale.appendChild(el("span", "", knobLevelName(knob, 3)));
    scale.appendChild(el("span", "", knobLevelName(knob, 5)));
    row.appendChild(scale);

    if (knob.hint) row.appendChild(el("p", "muted knob-hint", knob.hint));

    let body = null;
    let custom = null;
    let reset = null;
    if (showDetails) {
      const detail = document.createElement("details");
      detail.className = "knob-detail";
      const summary = document.createElement("summary");
      summary.appendChild(el("span", "", "高级：影响哪些设置"));
      detail.appendChild(summary);
      custom = el("div", "knob-custom");
      custom.appendChild(el("span", "muted", "这项有几个参数被单独改过。"));
      reset = el("button", "knob-reset", "恢复标准");
      reset.type = "button";
      reset.title = "把这一项恢复成标准档";
      reset.addEventListener("click", () => {
        world.ui_knobs[knob.id] = 3;
        applyKnobLevel(world, knob, 3);
        markDirty();
        draw();
        if (typeof onChange === "function") onChange();
      });
      custom.appendChild(reset);
      detail.appendChild(custom);
      body = el("div", "knob-detail-body");
      detail.appendChild(body);
      row.appendChild(detail);
    }

    function draw() {
      const level = knobLevel(world, knob);
      const touchedNow = knobTouched(world, knob);
      slider.value = String(level);
      levelText.textContent = knobLevelName(knob, level);
      if (custom) custom.style.display = showTouched && touchedNow ? "" : "none";
      if (!body) return;
      const values = knob.levels[level - 1];
      body.innerHTML = "";
      Object.keys(values).forEach((path) => {
        const now = Number(
          knob.id === "self_disclosure"
            ? topicSettings(world).values[path.split(".")[1]]
            : getPath(world, path),
        );
        const want = Number(values[path]);
        const changed = now !== want;
        const item = el("div", "knob-detail-row");
        const nameCell = el("div", "knob-detail-name");
        nameCell.appendChild(el("span", "", fieldLabel(path)));
        item.appendChild(nameCell);
        item.appendChild(el("span", "", `${want}`));
        if (changed) item.appendChild(el("span", "muted", `现在是 ${now}`));
        body.appendChild(item);
      });
    }

    slider.addEventListener("input", () => {
      world.ui_knobs[knob.id] = Number(slider.value);
      applyKnobLevel(world, knob, Number(slider.value));
      markDirty();
      draw();
      if (typeof onChange === "function") onChange();
    });
    draw();
    return row;
  }

  KNOBS.filter((knob) => !compact || KNOB_CORE_IDS.includes(knob.id)).forEach((knob) => {
    box.appendChild(renderRow(knob));
  });

  if (compact) {
    const rest = KNOBS.filter((knob) => !KNOB_CORE_IDS.includes(knob.id));
    if (rest.length) {
      const more = document.createElement("details");
      more.className = "knob-more";
      const summary = document.createElement("summary");
      summary.appendChild(el("span", "", `更多（${rest.length} 项）`));
      more.appendChild(summary);
      const body = el("div", "knob-more-body");
      rest.forEach((knob) => body.appendChild(renderRow(knob)));
      more.appendChild(body);
      box.appendChild(more);
    }
  }
  return box;
}

/** 设置页里的摘要文字：面板里调完立刻能看见。 */
function updateHandfeelSummary() {
  const node = ui.handfeelSummaryNode;
  if (node && node.isConnected) node.textContent = handfeelSummary(ui.config.world);
}

/** 「性格与习惯」面板：预设 + 5 个核心滑块 + 更多 4 项。 */
//: 「恢复默认」能勾的那几块（用户 m08826）：只重置勾中的，人设/记忆/谈资默认不勾。
const RESET_SECTIONS = [
  {
    key: "basic",
    label: "全局基础值",
    desc: "名额、上下文、媒体这些数字（跟这一版的默认值走）",
    on: true,
  },
  {
    key: "actions",
    label: "动作库",
    desc: "动作的说明与参数回到内置版本（她自己整理过的会被覆盖）",
    on: true,
  },
  {
    key: "agent",
    label: "Agent 预算",
    desc: "步数、超时、审批档位、模型槽位",
    on: true,
  },
  { key: "topics", label: "谈资设置", desc: "谈资系统的开关与名额（素材不删）", on: false },
  { key: "meme", label: "表情包设置", desc: "额度与判定（收藏的图不删）", on: false },
  { key: "persona", label: "人设", desc: "名字、性别、角色卡", on: false },
  {
    key: "memory",
    label: "记忆与关系",
    desc: "人设记忆、人物档案、好感度（清了就找不回来）",
    on: false,
  },
];

async function openManualEditor() {
  let text = "";
  try {
    const out = await apiGet("manual");
    text = String((out && out.text) || "");
  } catch (error) {
    toast(`读不出说明书：${error && error.message ? error.message : error}`);
    return;
  }
  openFormDialog({
    title: "插件说明书（给她看的）",
    hint: "介绍这个插件：她跑在什么里、有哪些动作和本事、边界在哪。原样进提示词，保存后下一轮生效。",
    wide: true,
    fields: [{ key: "text", label: "说明书（Markdown）", type: "textarea", rows: 20 }],
    values: { text },
    confirmText: "保存",
    onSubmit: async (values) => {
      const result = await apiPost("manual/save", { text: String(values.text || "") });
      if (result && result.ok) {
        toast(`保存了（${result.chars || 0} 字）`);
        return true;
      }
      toast(`没保存：${(result && result.reason) || "不知道原因"}`);
      return false;
    },
  });
}

function openResetDefaults() {
  const backdrop = el("div", "wizard-backdrop handfeel-backdrop");
  const card = el("div", "wizard-card handfeel-card");
  const head = el("div", "wizard-head");
  head.appendChild(el("div", "wizard-title", "恢复默认"));
  const close = el("button", "icon-btn", "✕");
  close.type = "button";
  close.title = "关闭";
  close.addEventListener("click", () => backdrop.remove());
  head.appendChild(close);
  card.appendChild(head);
  card.appendChild(
    el(
      "p",
      "muted wizard-hint",
      "只把勾中的那几块变回这一版的默认值，没勾的一律不动。新版改过的动作说明、基础值也在里面——老配置享受不到的，在这里补回来。",
    ),
  );
  const body = el("div", "wizard-body");
  const picked = new Set();
  RESET_SECTIONS.forEach((item) => {
    const row = el("label", "reset-row");
    const box = el("input");
    box.type = "checkbox";
    box.checked = item.on === true;
    if (box.checked) picked.add(item.key);
    box.addEventListener("change", () => {
      if (box.checked) picked.add(item.key);
      else picked.delete(item.key);
      refresh();
    });
    const text = el("span", "reset-text");
    text.appendChild(el("strong", "", item.label));
    text.appendChild(el("span", "muted", item.desc));
    row.appendChild(box);
    row.appendChild(text);
    body.appendChild(row);
  });
  card.appendChild(body);
  const footer = el("div", "wizard-foot");
  const cancel = el("button", "ghost", "取消");
  cancel.type = "button";
  cancel.addEventListener("click", () => backdrop.remove());
  const go = el("button", "primary", "恢复这几块");
  go.type = "button";
  function refresh() {
    go.disabled = picked.size === 0;
    go.textContent = picked.size ? `恢复选中的 ${picked.size} 块` : "至少勾一块";
  }
  go.addEventListener("click", async () => {
    const sections = [...picked];
    go.disabled = true;
    go.textContent = "正在恢复…";
    try {
      await apiPost("config/reset", { sections });
      toast("已经恢复；页面重新读一遍配置");
      backdrop.remove();
      window.location.reload();
    } catch (err) {
      toast(`恢复失败：${err.message || err}`);
      refresh();
    }
  });
  footer.appendChild(cancel);
  footer.appendChild(go);
  card.appendChild(footer);
  refresh();
  backdrop.appendChild(card);
  document.body.appendChild(backdrop);
}

function openHandfeel() {
  const world = ui.config.world;
  const backdrop = el("div", "wizard-backdrop handfeel-backdrop");
  const card = el("div", "wizard-card handfeel-card");
  const head = el("div", "wizard-head");
  head.appendChild(el("div", "wizard-title", "性格与习惯"));
  const close = el("button", "icon-btn", "✕");
  close.type = "button";
  close.title = "关闭";
  close.addEventListener("click", () => backdrop.remove());
  head.appendChild(close);
  card.appendChild(head);
  card.appendChild(
    el(
      "p",
      "muted wizard-hint",
      "先选整体感觉；想细调再拖下面的滑块。改完点「完成」，再点页面右上角「保存」才会生效。",
    ),
  );

  const presetRow = el("div", "wizard-preset-grid");
  const body = el("div", "wizard-body handfeel-body");

  function drawPresets() {
    presetRow.innerHTML = "";
    KNOB_PRESETS.forEach((preset) => {
      const button = el(
        "button",
        `wizard-preset${knobPresetMatches(world, preset) ? " on" : ""}`,
      );
      button.type = "button";
      button.appendChild(el("span", "wizard-preset-title", preset.label));
      button.appendChild(el("span", "wizard-preset-desc", preset.desc));
      button.addEventListener("click", () => {
        applyKnobPreset(world, preset);
        drawPresets();
        drawBody();
        updateHandfeelSummary();
      });
      presetRow.appendChild(button);
    });
  }

  function drawBody() {
    body.innerHTML = "";
    body.appendChild(
      knobEditor(
        world,
        () => {
          drawPresets();
          updateHandfeelSummary();
        },
        { compact: true, showDetails: true },
      ),
    );
  }

  card.appendChild(presetRow);
  card.appendChild(body);

  const foot = el("div", "wizard-foot");
  const done = el("button", "primary", "完成");
  done.type = "button";
  done.addEventListener("click", () => backdrop.remove());
  foot.appendChild(done);
  card.appendChild(foot);
  backdrop.appendChild(card);
  document.body.appendChild(backdrop);

  backdrop.addEventListener("click", (event) => {
    if (event.target === backdrop) backdrop.remove();
  });
  const onKey = (event) => {
    if (event.key === "Escape") {
      backdrop.remove();
      document.removeEventListener("keydown", onKey);
    }
  };
  document.addEventListener("keydown", onKey);

  drawPresets();
  drawBody();
  updateHandfeelSummary();
}

/** 设置页摘要卡里的当前值 + 「调整」按钮。 */
function handfeelCard(world) {
  const box = el("div", "full handfeel-card-summary");
  const summary = el("p", "knob-summary", handfeelSummary(world));
  ui.handfeelSummaryNode = summary;
  box.appendChild(summary);
  const row = el("div", "row");
  const button = el("button", "ghost small", "调整…");
  button.type = "button";
  button.title = "打开完整面板，细调说话频率、群聊活跃度、粘人程度等";
  button.addEventListener("click", () => openHandfeel());
  row.appendChild(button);
  box.appendChild(row);
  return box;
}

/**
 * 可折叠的编辑块：平时收成一行摘要，点开才铺开改。
 *
 * 「关系表 / 亲密度分级」一屏放不下，又一年改不了几次——不该让它们把整页撑成一堵墙。
 * 标题仍然走 ``fieldHead``，所以设置搜索照样搜得到。
 */
function foldEditor(title, hint) {
  const box = el("details", "full fold-editor");
  const summary = document.createElement("summary");
  summary.appendChild(fieldHead(title, hint));
  const note = el("span", "fold-note muted", "");
  summary.appendChild(note);
  box.appendChild(summary);
  box._note = note;
  return box;
}

function profileLevelOptions(world) {
  const levels = (world && world.profile && Array.isArray(world.profile.levels)
    ? world.profile.levels
    : []);
  return levels.map((item, idx) => ({
    value: String(idx),
    label: `#${idx} · ${item.name || "未命名档位"}`,
  }));
}

function profileLevelName(world, idx) {
  const levels = (world && world.profile && Array.isArray(world.profile.levels)
    ? world.profile.levels
    : []);
  const n = Number(idx);
  if (!Number.isFinite(n) || n < 0 || !levels.length) return `#${idx ?? 0}`;
  const clamped = Math.min(levels.length - 1, Math.max(0, Math.round(n)));
  return `#${clamped} ${levels[clamped].name || "未命名"}`;
}

/** 构造模态框内单个带标签表单项。 */
function schemaDialogField(labelText, control, hintText = "", full = false) {
  const label = el("label", `schema-modal-field${full ? " is-full" : ""}`);
  label.appendChild(el("span", "schema-modal-label", labelText));
  label.appendChild(control);
  if (hintText) label.appendChild(el("span", "schema-modal-hint", hintText));
  return label;
}

/** 弹窗新增或编辑单条关系类型（支持完整 slot / group / 别名 / 区间 / 开关）。 */
function openBondEditDialog(world, index, onSaved) {
  world.profile = world.profile || {};
  if (!Array.isArray(world.profile.bonds)) world.profile.bonds = [];
  const isNew = index === null || index === undefined || index < 0;
  const source = isNew
    ? { name: "", slot: "", group: "", floor: 0, cap: 2, aliases: [], unique: false, negative: false }
    : world.profile.bonds[index] || {};
  const levelOpts = profileLevelOptions(world);

  openCustomDialog({
    title: isNew ? "新增关系类型" : `编辑关系类型：${source.name || "未命名"}`,
    hint: "「最低 / 最高档」决定该关系对应的亲密度生效区间；绑定时好感低于最低档下限会自动抬升。",
    confirmText: isNew ? "添加关系" : "保存修改",
    onSubmit: (state) => {
      const name = String(state.name.value || "").trim();
      if (!name) throw new Error("请填写关系名称");
      const dup = world.profile.bonds.findIndex(
        (b, i) => i !== index && String(b.name || "").trim() === name,
      );
      if (dup >= 0) throw new Error(`已存在同名关系「${name}」`);

      const floorIdx = Math.max(0, Math.round(num(state.floor.value, 0)));
      const capIdx = Math.max(floorIdx, Math.round(num(state.cap.value, floorIdx)));
      const nextItem = {
        ...source,
        name,
        slot: String(state.slot.value || "").trim(),
        group: String(state.group.value || "").trim(),
        floor: floorIdx,
        cap: capIdx,
        aliases: String(state.aliases.value || "")
          .split(/[，,]/)
          .map((s) => s.trim())
          .filter(Boolean),
        unique: !!state.uniqueInput.checked,
        negative: !!state.negativeInput.checked,
      };
      if (isNew) {
        world.profile.bonds.push(nextItem);
      } else {
        const oldName = String(source.name || "");
        world.profile.bonds[index] = nextItem;
        if (oldName && world.profile.default_bond === oldName) {
          world.profile.default_bond = name;
        }
      }
      markDirty();
      if (typeof onSaved === "function") onSaved();
      return true;
    },
    build: (body, state) => {
      const grid = el("div", "schema-modal-grid");

      const nameInput = el("input");
      nameInput.placeholder = "例如：好友 / 男友 / 同事";
      nameInput.value = source.name || "";
      state.name = nameInput;
      grid.appendChild(schemaDialogField("关系名称", nameInput));

      const aliasInput = el("input");
      aliasInput.placeholder = "多个别名用逗号分隔，如：男朋友，对象";
      aliasInput.value = (source.aliases || []).join("，");
      state.aliases = aliasInput;
      grid.appendChild(schemaDialogField("识别别名", aliasInput));

      const makeLevelSelect = (val) => {
        const sel = document.createElement("select");
        if (!levelOpts.length) sel.appendChild(option("0", "#0 · 默认"));
        levelOpts.forEach((o) => sel.appendChild(option(o.value, o.label)));
        sel.value = String(val ?? 0);
        return sel;
      };

      const floorSel = makeLevelSelect(source.floor ?? 0);
      state.floor = floorSel;
      grid.appendChild(schemaDialogField("最低亲密档位（下限）", floorSel, "绑定此关系后至少享受该档位称呼与权限。"));

      const capSel = makeLevelSelect(source.cap ?? 2);
      state.cap = capSel;
      grid.appendChild(schemaDialogField("最高亲密档位（上限）", capSel, "普通关系好感再高也不会突破该档上限。"));

      const slotInput = el("input");
      slotInput.placeholder = "如 romance（留空则无全局槽位互斥）";
      slotInput.value = source.slot || "";
      state.slot = slotInput;
      grid.appendChild(schemaDialogField("独占槽位（slot）", slotInput, "配合「全局唯一」生效：同槽关系全会话组仅限一人。"));

      const groupInput = el("input");
      groupInput.placeholder = "如 close（留空则与其余关系并存）";
      groupInput.value = source.group || "";
      state.group = groupInput;
      grid.appendChild(schemaDialogField("同人互斥组（group）", groupInput, "同组关系在同一联系人身上仅保留最新一条（如朋友升男友）。"));

      body.appendChild(grid);

      const switches = el("div", "schema-modal-switches");
      const mkSwitch = (titleText, descText, checked) => {
        const wrap = el("label", "schema-modal-switch-row");
        const info = el("div", "schema-modal-switch-info");
        info.appendChild(el("strong", "", titleText));
        info.appendChild(el("span", "muted", descText));
        wrap.appendChild(info);
        const ctrl = uiSwitchControl(!!checked, null);
        wrap.appendChild(ctrl);
        return { wrap, input: ctrl.querySelector("input") };
      };
      const uniq = mkSwitch("全局唯一（unique）", "全会话组内同一槽位仅允许绑定给一名联系人。", source.unique);
      const neg = mkSwitch("负面关系（negative）", "标记为讨厌/敌对关系，不触发想念与主动联系。", source.negative);
      state.uniqueInput = uniq.input;
      state.negativeInput = neg.input;
      switches.appendChild(uniq.wrap);
      switches.appendChild(neg.wrap);
      body.appendChild(switches);
    },
  });
}

/** 弹窗新增或编辑单个亲密分级档位（含可视化动作点选器）。 */
function openLevelEditDialog(world, index, onSaved) {
  world.profile = world.profile || {};
  if (!Array.isArray(world.profile.levels)) world.profile.levels = [];
  const isNew = index === null || index === undefined || index < 0;
  const source = isNew
    ? { name: "", min_affinity: 0, max_affinity: 20, address: "你", deny: [], proactive_per_day: 0, prompt: "" }
    : world.profile.levels[index] || {};

  openCustomDialog({
    title: isNew ? "新增亲密度档位" : `编辑亲密度档位：#${index} ${source.name || "未命名"}`,
    hint: "按好感度区间自动匹配档位；「受限动作」会在提示词中要求角色克制分寸，但仍保留群聊其余成员的使用权。",
    confirmText: isNew ? "添加档位" : "保存修改",
    onSubmit: (state) => {
      const name = String(state.name.value || "").trim();
      if (!name) throw new Error("请填写档位名称");
      const minAff = Math.max(-100, Math.min(100, num(state.minAff.value, 0)));
      const maxAff = Math.max(minAff, Math.min(100, num(state.maxAff.value, minAff)));
      const nextItem = {
        ...source,
        name,
        min_affinity: minAff,
        max_affinity: maxAff,
        address: String(state.address.value || "").trim(),
        proactive_per_day: Math.max(0, Math.min(20, Math.round(num(state.proactive.value, 0)))),
        deny: Array.from(state.denySet),
        prompt: String(state.prompt.value || "").trim(),
      };
      if (isNew) {
        world.profile.levels.push(nextItem);
      } else {
        world.profile.levels[index] = nextItem;
      }
      markDirty();
      if (typeof onSaved === "function") onSaved();
      return true;
    },
    build: (body, state) => {
      const grid = el("div", "schema-modal-grid cols-3");

      const nameInput = el("input");
      nameInput.placeholder = "例如：陌生 / 熟人 / 亲密";
      nameInput.value = source.name || "";
      state.name = nameInput;
      grid.appendChild(schemaDialogField("档位名称", nameInput));

      const addressInput = el("input");
      addressInput.placeholder = "留空则直接称呼姓名";
      addressInput.value = source.address || "";
      state.address = addressInput;
      grid.appendChild(schemaDialogField("对对方的称呼", addressInput));

      const proInput = el("input");
      proInput.type = "number";
      proInput.min = "0";
      proInput.max = "20";
      proInput.value = String(source.proactive_per_day ?? 0);
      state.proactive = proInput;
      grid.appendChild(schemaDialogField("每日主动联系上限", proInput, "填 0 表示此档位不主动发起联系。"));

      const minInput = el("input");
      minInput.type = "number";
      minInput.min = "-100";
      minInput.max = "100";
      minInput.value = String(source.min_affinity ?? 0);
      state.minAff = minInput;
      grid.appendChild(schemaDialogField("好感度下限 (-100~100)", minInput));

      const maxInput = el("input");
      maxInput.type = "number";
      maxInput.min = "-100";
      maxInput.max = "100";
      maxInput.value = String(source.max_affinity ?? 20);
      state.maxAff = maxInput;
      grid.appendChild(schemaDialogField("好感度上限 (-100~100)", maxInput));

      body.appendChild(grid);

      // 受限动作点选器：从 world.actions 自动收集候选动作，同时兼容手动补充未知 ID
      const denySet = new Set((source.deny || []).map((id) => String(id || "").trim()).filter(Boolean));
      state.denySet = denySet;
      const worldActions = Array.isArray(world.actions) ? world.actions : [];
      const knownIds = new Set(worldActions.map((a) => String(a.id || "").trim()).filter(Boolean));
      const allActionEntries = [
        ...worldActions
          .filter((a) => a && a.id)
          .map((a) => ({ id: String(a.id), name: String(a.name || a.id) })),
        ...Array.from(denySet)
          .filter((id) => !knownIds.has(id))
          .map((id) => ({ id, name: id })),
      ];

      const pickerWrap = el("div", "schema-action-picker");
      const pickerHead = el("div", "schema-action-picker-head");
      const countBadge = el("span", "agent-count-pill", "");
      pickerHead.appendChild(el("span", "schema-modal-label", "该档位受限动作（点击切换选中）"));
      pickerHead.appendChild(countBadge);
      pickerWrap.appendChild(pickerHead);

      const searchInput = el("input", "schema-action-search");
      searchInput.placeholder = "筛选动作名称或 ID…";
      pickerWrap.appendChild(searchInput);

      const chipsBox = el("div", "schema-action-chips");
      pickerWrap.appendChild(chipsBox);

      const customRow = el("div", "schema-action-custom");
      const customInput = el("input");
      customInput.placeholder = "补充自定义动作 ID（输入后回车或点添加）";
      const customBtn = el("button", "ghost small", "添加 ID");
      customBtn.type = "button";
      const addCustomId = () => {
        const val = String(customInput.value || "").trim();
        if (!val) return;
        denySet.add(val);
        if (!allActionEntries.some((item) => item.id === val)) {
          allActionEntries.push({ id: val, name: val });
        }
        customInput.value = "";
        paintChips();
      };
      customInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          event.stopPropagation();
          addCustomId();
        }
      });
      customBtn.addEventListener("click", addCustomId);
      customRow.appendChild(customInput);
      customRow.appendChild(customBtn);
      pickerWrap.appendChild(customRow);

      const paintChips = () => {
        const kw = String(searchInput.value || "").trim().toLowerCase();
        countBadge.textContent = denySet.size ? `已选 ${denySet.size} 项` : "未限制任何动作";
        chipsBox.innerHTML = "";
        const visible = allActionEntries.filter(
          (item) =>
            !kw ||
            item.name.toLowerCase().includes(kw) ||
            item.id.toLowerCase().includes(kw),
        );
        if (!visible.length) {
          chipsBox.appendChild(el("span", "muted", "没有匹配的候选动作，可在下方补充自定义 ID。"));
          return;
        }
        visible.forEach((item) => {
          const active = denySet.has(item.id);
          const chip = el("button", `schema-action-chip${active ? " selected" : ""}`);
          chip.type = "button";
          chip.title = item.id;
          chip.textContent = item.name === item.id ? item.id : `${item.name} (${item.id})`;
          chip.addEventListener("click", () => {
            if (denySet.has(item.id)) denySet.delete(item.id);
            else denySet.add(item.id);
            paintChips();
          });
          chipsBox.appendChild(chip);
        });
      };
      searchInput.addEventListener("input", paintChips);
      paintChips();
      body.appendChild(pickerWrap);

      const promptArea = document.createElement("textarea");
      promptArea.rows = 4;
      promptArea.placeholder = "描述处在此亲密档位时，角色的语气、互动边界与行为倾向…";
      promptArea.value = source.prompt || "";
      state.prompt = promptArea;
      body.appendChild(
        schemaDialogField(
          "档位提示词指令",
          promptArea,
          "写入对话系统提示词，用于引导角色把握当下关系分寸。",
          true,
        ),
      );
    },
  });
}

/** 关系类型编辑器：结构化数据表 + 默认初始关系选择器 + 弹窗精编。 */
function bondsEditor(world, opts = {}) {
  world.profile = world.profile || {};
  if (!Array.isArray(world.profile.bonds)) world.profile.bonds = [];
  const box = el("div", "schema-editor");

  const toolbar = el("div", "schema-toolbar");
  const defaultWrap = el("label", "schema-default-picker");
  defaultWrap.appendChild(el("span", "muted", "新联系人初始默认关系"));
  const defaultSelect = document.createElement("select");
  defaultSelect.title = "首次遇到陌生联系人时自动绑定的默认关系";
  defaultSelect.addEventListener("change", () => {
    world.profile.default_bond = defaultSelect.value;
    world.profile.bond_chosen = true;
    markDirty();
    redraw();
    if (typeof opts.onChange === "function") opts.onChange();
  });
  defaultWrap.appendChild(defaultSelect);
  toolbar.appendChild(defaultWrap);

  const addBtn = el("button", "primary small", "＋ 新增关系类型");
  addBtn.type = "button";
  addBtn.addEventListener("click", () => {
    openBondEditDialog(world, -1, () => {
      redraw();
      if (typeof opts.onChange === "function") opts.onChange();
    });
  });
  toolbar.appendChild(addBtn);
  box.appendChild(toolbar);

  const tableHost = el("div", "table-wrap");
  box.appendChild(tableHost);

  const syncDefaultSelect = () => {
    defaultSelect.innerHTML = "";
    (world.profile.bonds || []).forEach((item) => {
      const name = String(item.name || "");
      defaultSelect.appendChild(option(name, name || "未命名"));
    });
    const fallbackName = String((world.profile.bonds[0] || {}).name || "");
    const targetVal = String(world.profile.default_bond || fallbackName);
    if ((world.profile.bonds || []).some((item) => String(item.name || "") === targetVal)) {
      defaultSelect.value = targetVal;
    } else if (fallbackName) {
      defaultSelect.value = fallbackName;
    }
  };

  function redraw() {
    syncDefaultSelect();
    tableHost.innerHTML = "";
    const bonds = world.profile.bonds || [];
    if (!bonds.length) {
      tableHost.appendChild(el("p", "ui-empty-note", "暂未配置任何关系类型，请点击右上角新增。"));
      return;
    }

    const table = el("table", "data-table schema-table");
    const thead = document.createElement("thead");
    thead.innerHTML =
      "<tr><th>关系名称与别名</th><th>亲密度区间</th><th>槽位与互斥组</th><th>属性标记</th><th class='col-actions'>操作</th></tr>";
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    const defaultName = defaultSelect.value;
    bonds.forEach((item, index) => {
      const tr = document.createElement("tr");

      // 列 1：名称 + 默认标记 + 别名
      const tdName = document.createElement("td");
      const nameTop = el("div", "schema-cell-top");
      nameTop.appendChild(el("strong", "", item.name || "未命名"));
      if (item.name && item.name === defaultName) {
        nameTop.appendChild(el("span", "pill pill-bond", "默认"));
      }
      tdName.appendChild(nameTop);
      if ((item.aliases || []).length) {
        tdName.appendChild(el("div", "schema-sub", `别名：${(item.aliases || []).join("、")}`));
      }
      tr.appendChild(tdName);

      // 列 2：亲密度区间
      const tdRange = document.createElement("td");
      tdRange.appendChild(
        el(
          "span",
          "schema-range-pill",
          `${profileLevelName(world, item.floor ?? 0)} → ${profileLevelName(world, item.cap ?? 0)}`,
        ),
      );
      tr.appendChild(tdRange);

      // 列 3：槽位 / 互斥组
      const tdScope = document.createElement("td");
      const scopeBits = [];
      if (item.slot) scopeBits.push(`槽位: ${item.slot}`);
      if (item.group) scopeBits.push(`互斥组: ${item.group}`);
      tdScope.appendChild(
        el("span", scopeBits.length ? "schema-mono-text" : "muted", scopeBits.join(" · ") || "自由并存"),
      );
      tr.appendChild(tdScope);

      // 列 4：属性徽章
      const tdFlags = document.createElement("td");
      const flagBox = el("div", "schema-flags");
      if (item.unique) flagBox.appendChild(el("span", "pill", "全局唯一"));
      if (item.negative) flagBox.appendChild(el("span", "pill badge-bad", "负面关系"));
      if (!item.unique && !item.negative) flagBox.appendChild(el("span", "muted", "常规"));
      tdFlags.appendChild(flagBox);
      tr.appendChild(tdFlags);

      // 列 5：操作
      const tdOps = el("td", "col-actions");
      const ops = el("div", "row-actions");
      const editBtn = el("button", "ghost tiny", "编辑");
      editBtn.type = "button";
      editBtn.addEventListener("click", () => {
        openBondEditDialog(world, index, () => {
          redraw();
          if (typeof opts.onChange === "function") opts.onChange();
        });
      });
      const delBtn = el("button", "ghost danger tiny", "删除");
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        const sure = await confirmDialog({
          title: "删除关系类型",
          message: `确定删除关系类型「${item.name || "未命名"}」吗？已绑定该关系的联系人不会自动清除历史文本，但不再按此规则判定区间。`,
          confirmText: "确认删除",
        });
        if (!sure) return;
        world.profile.bonds.splice(index, 1);
        markDirty();
        redraw();
        if (typeof opts.onChange === "function") opts.onChange();
      });
      ops.appendChild(editBtn);
      ops.appendChild(delBtn);
      tdOps.appendChild(ops);
      tr.appendChild(tdOps);

      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    tableHost.appendChild(table);
  }

  redraw();
  return box;
}

/** 亲密度分级编辑器：好感光谱条预览 + 结构化卡片列表 + 排序与弹窗动作点选器。 */
function levelsEditor(world, opts = {}) {
  world.profile = world.profile || {};
  if (!Array.isArray(world.profile.levels)) world.profile.levels = [];
  const box = el("div", "schema-editor");

  const toolbar = el("div", "schema-toolbar");
  toolbar.appendChild(
    el(
      "span",
      "muted",
      "按好感度区间 (-100 ~ +100) 从低到高依次排列；点击上方色段或右侧「编辑」即可修改称呼、受限动作与提示词。",
    ),
  );
  const addBtn = el("button", "primary small", "＋ 新增档位");
  addBtn.type = "button";
  addBtn.addEventListener("click", () => {
    openLevelEditDialog(world, -1, () => {
      redraw();
      if (typeof opts.onChange === "function") opts.onChange();
    });
  });
  toolbar.appendChild(addBtn);
  box.appendChild(toolbar);

  const spectrumWrap = el("div", "level-spectrum-wrap");
  box.appendChild(spectrumWrap);

  const listHost = el("div", "level-v2-list");
  box.appendChild(listHost);

  const SPECTRUM_PALETTE = [
    "#e5534b",
    "#e08b36",
    "#8b949e",
    "#3b82f6",
    "#06b6d4",
    "#10b981",
    "#8b5cf6",
    "#ec4899",
  ];

  function moveLevel(idx, delta) {
    const levels = world.profile.levels;
    const target = idx + delta;
    if (target < 0 || target >= levels.length) return;
    const [picked] = levels.splice(idx, 1);
    levels.splice(target, 0, picked);
    markDirty();
    redraw();
    if (typeof opts.onChange === "function") opts.onChange();
  }

  function redraw() {
    const levels = world.profile.levels || [];
    spectrumWrap.innerHTML = "";
    listHost.innerHTML = "";

    if (!levels.length) {
      listHost.appendChild(el("p", "ui-empty-note", "暂未配置任何亲密度分级，请点击右上角新增。"));
      return;
    }

    // 好感光谱条 (-100 ~ +100)
    const bar = el("div", "level-spectrum-bar");
    levels.forEach((item, index) => {
      const minV = Math.max(-100, Math.min(100, Number(item.min_affinity) || 0));
      const maxV = Math.max(minV, Math.min(100, Number(item.max_affinity) || 0));
      const leftPct = ((minV + 100) / 200) * 100;
      const widthPct = Math.max(3, ((maxV - minV) / 200) * 100);
      const seg = el("button", "level-spectrum-seg", `#${index} ${item.name || "未命名"}`);
      seg.type = "button";
      seg.style.left = `${leftPct}%`;
      seg.style.width = `${Math.min(100 - leftPct, widthPct)}%`;
      seg.style.setProperty("--seg-color", SPECTRUM_PALETTE[index % SPECTRUM_PALETTE.length]);
      seg.title = `#${index} ${item.name || "未命名"}：好感 ${levelNum(item.min_affinity)} ~ ${levelNum(item.max_affinity)}（点击编辑）`;
      seg.addEventListener("click", () => {
        openLevelEditDialog(world, index, () => {
          redraw();
          if (typeof opts.onChange === "function") opts.onChange();
        });
      });
      bar.appendChild(seg);
    });
    spectrumWrap.appendChild(bar);
    const axis = el("div", "level-spectrum-axis");
    axis.innerHTML = "<span>-100（最低）</span><span>0（中性起点）</span><span>+100（最高）</span>";
    spectrumWrap.appendChild(axis);

    // 清晰卡片列表
    levels.forEach((item, index) => {
      const row = el("div", "level-v2-row");
      const main = el("div", "level-v2-main");

      const head = el("div", "level-v2-head");
      const idxBadge = el("span", "level-v2-index", `#${index}`);
      idxBadge.style.setProperty("--seg-color", SPECTRUM_PALETTE[index % SPECTRUM_PALETTE.length]);
      head.appendChild(idxBadge);
      head.appendChild(el("strong", "level-v2-name", item.name || "未命名档位"));
      head.appendChild(
        el(
          "span",
          "schema-range-pill",
          `好感 ${levelNum(item.min_affinity)} ~ ${levelNum(item.max_affinity)}`,
        ),
      );
      head.appendChild(el("span", "pill", `称呼「${item.address || "按姓名"}」`));
      head.appendChild(
        el(
          "span",
          "pill",
          Number(item.proactive_per_day) ? `每日主动 ${levelNum(item.proactive_per_day)} 次` : "不主动联系",
        ),
      );
      const denyCount = (item.deny || []).length;
      head.appendChild(
        el(
          "span",
          denyCount ? "pill badge-bad" : "pill",
          denyCount ? `受限 ${denyCount} 项动作` : "无受限动作",
        ),
      );
      main.appendChild(head);

      if (item.prompt || denyCount) {
        const subBits = [];
        if (denyCount) subBits.push(`受限：${(item.deny || []).slice(0, 5).join("、")}${denyCount > 5 ? " 等" : ""}`);
        if (item.prompt) subBits.push(`提示词：${item.prompt}`);
        main.appendChild(el("div", "level-v2-sub", subBits.join(" ｜ ")));
      }
      row.appendChild(main);

      const ops = el("div", "level-v2-ops");
      const upBtn = el("button", "ghost tiny", "↑");
      upBtn.type = "button";
      upBtn.title = "上移档位";
      upBtn.disabled = index === 0;
      upBtn.addEventListener("click", () => moveLevel(index, -1));

      const downBtn = el("button", "ghost tiny", "↓");
      downBtn.type = "button";
      downBtn.title = "下移档位";
      downBtn.disabled = index === levels.length - 1;
      downBtn.addEventListener("click", () => moveLevel(index, 1));

      const editBtn = el("button", "ghost tiny", "编辑");
      editBtn.type = "button";
      editBtn.addEventListener("click", () => {
        openLevelEditDialog(world, index, () => {
          redraw();
          if (typeof opts.onChange === "function") opts.onChange();
        });
      });

      const delBtn = el("button", "ghost danger tiny", "删除");
      delBtn.type = "button";
      delBtn.addEventListener("click", async () => {
        const sure = await confirmDialog({
          title: "删除亲密度档位",
          message: `确定删除「#${index} ${item.name || "未命名"}」吗？删除后后续档位下标将自动前移，请留意关系表的区间引用。`,
          confirmText: "确认删除",
        });
        if (!sure) return;
        world.profile.levels.splice(index, 1);
        markDirty();
        redraw();
        if (typeof opts.onChange === "function") opts.onChange();
      });

      ops.appendChild(upBtn);
      ops.appendChild(downBtn);
      ops.appendChild(editBtn);
      ops.appendChild(delBtn);
      row.appendChild(ops);

      listHost.appendChild(row);
    });
  }

  redraw();
  return box;
}

/** 摘要行里显示的好感数字：空值当 0，别让摘要出现 "undefined"。 */
function levelNum(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? String(parsed) : "0";
}

function splitIds(value) {
  return String(value || "")
    .split(/[，,\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function selectField(label, value, choices, onChange, opts = {}) {
  const wrapper = el("label");
  if (opts.adv) wrapper.dataset.adv = "1";
  wrapper.appendChild(fieldHead(label, opts.hint));
  const node = document.createElement("select");
  choices.forEach((choice) => {
    // 三种写法都认：字符串、[值, 文案] 数组、{ key, label } 对象。
    // 以前只判 typeof === "object"，数组会走进对象分支取到 undefined，
    // 结果下拉框看着是空的（「从这一档算熟人」就这么空过）。
    let choiceValue;
    let choiceLabel;
    if (Array.isArray(choice)) {
      [choiceValue, choiceLabel] = choice;
    } else if (choice && typeof choice === "object") {
      choiceValue = choice.key;
      choiceLabel = choice.label;
    } else {
      choiceValue = choice;
      choiceLabel = choice;
    }
    node.appendChild(option(choiceValue, choiceLabel));
  });
  node.value = value ?? "";
  node.addEventListener("change", () => onChange(node.value));
  wrapper.appendChild(node);
  return wrapper;
}

/**
 * 会真的动这台机器上文件的开关：开启前必须先看声明、再点一次确认。
 *
 * 依据（用户 2026-10-19）：`astrbot_file_write_tool` / `astrbot_file_edit_tool`
 * 能写任意路径，VW 没给它们加沙箱；「执行代码」更是直接在这台机器上跑。
 * 光在提示里写一句"有安全风险"没人当回事，所以做成**开启前的拦截**：
 * 弹窗里说清楚"别在个人电脑或重要服务器上开"，点了才真的打开。
 */
const AGENT_FILE_POWER_WARNING =
  "开启后她能真的改动这台机器上的文件（写、改、删，甚至执行代码），出的问题就直接落在你自己的东西上。" +
  "建议只在隔离环境里用（虚拟机、容器、专用测试机）；不要在个人电脑或重要的服务器上打开。";

function checkboxField(label, checked, onChange, opts = {}) {
  const wrapper = el("label", "inline");
  if (opts.adv) wrapper.dataset.adv = "1";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = !!checked;
  input.addEventListener("change", async () => {
    const next = input.checked;
    if (next && opts.confirm) {
      const ok = await confirmDialog({
        title: opts.confirmTitle || `确定要开启「${label}」吗？`,
        message: opts.confirm,
        confirmText: "我明白风险，开启",
        danger: true,
      });
      if (!ok) {
        // 没点确认就回到关闭：不能让她莫名其妙拿到这份权限
        input.checked = false;
        return;
      }
    }
    onChange(next);
  });
  wrapper.appendChild(input);
  wrapper.appendChild(el("span", "", label));
  const tip = tipBox(opts.hint);
  if (tip) wrapper.appendChild(tip);
  return wrapper;
}

/** 分钟滑块：一个数字的连续档位（比如"同一个群两次之间至少隔几分钟"）。
 *  注意：和下面的 `sliderField`（0~1 的亲密度滑块）不是一回事，别同名。 */
function minuteSliderField(label, value, onChange, opts = {}) {
  const wrapper = el("div", "field");
  if (opts.adv) wrapper.dataset.adv = "1";
  const min = opts.min ?? 0;
  const unit = opts.unit || "分钟";
  const head = el("div", "knob-head");
  head.appendChild(el("span", "knob-label", label));
  const readout = el("span", "knob-level", `${num(value, min)} ${unit}`);
  head.appendChild(readout);
  wrapper.appendChild(head);
  if (opts.hint) wrapper.appendChild(el("p", "muted knob-hint", opts.hint));
  const slider = document.createElement("input");
  slider.type = "range";
  slider.className = "knob-slider";
  slider.min = String(min);
  slider.max = String(opts.max ?? 240);
  slider.step = String(opts.step ?? 5);
  slider.value = String(num(value, min));
  slider.addEventListener("input", () => {
    readout.textContent = `${slider.value} ${unit}`;
  });
  slider.addEventListener("change", () => onChange(num(slider.value, min)));
  wrapper.appendChild(slider);
  return wrapper;
}

/** 单选按钮组（比下拉更直观）。 */
function pillsField(label, value, choices, onChange, opts = {}) {
  const wrapper = el("div", "field");
  if (opts.adv) wrapper.dataset.adv = "1";
  wrapper.appendChild(fieldHead(label, opts.hint));
  const row = el("div", "pill-row");
  choices.forEach((choice) => {
    const button = el("button", `pill${choice.key === value ? " on" : ""}`, choice.label);
    button.type = "button";
    if (choice.hint) {
      button.setAttribute("data-tip", choice.hint);
      button.setAttribute("title", choice.hint);
    }
    button.addEventListener("click", () => onChange(choice.key));
    row.appendChild(button);
  });
  wrapper.appendChild(row);
  return wrapper;
}

/** 「调试输出」：按用途分块列出，想发哪几类就勾哪几类。 */
function echoTypesField(world) {
  const wrapper = el("div", "field echo-field");
  wrapper.appendChild(
    fieldHead(
      "调试输出",
      "把群里本来看不见的事作为消息发出来，用来排查「她为什么这么做」。\n" +
        "只补上听不到的部分：她自己说过的话照常只发一次，不会重复。\n" +
        "一个都不勾 = 关闭调试输出。\n" +
        "这些消息不会被当成「她说的话」：不进聊天上下文、不计无人回应保护、不影响数值。",
    ),
  );

  /** 每个类型各自的显示方式：关（不在表里）/ 完整 full / 精简 compact。 */
  const modes = () => {
    const table =
      world.echo_modes && typeof world.echo_modes === "object" ? world.echo_modes : {};
    if (Object.keys(table).length) return table;
    // 老配置（勾选列表 + 全局精简）在页面里直接迁过来
    const migrated = {};
    (Array.isArray(world.echo_types) ? world.echo_types : []).forEach((name) => {
      migrated[name] = world.echo_compact ? "compact" : "full";
    });
    world.echo_modes = migrated;
    return migrated;
  };
  const chosen = () => Object.keys(modes());
  const setMode = (key, value) => {
    const table = { ...modes() };
    if (!value || value === "off") delete table[key];
    else table[key] = value;
    world.echo_modes = table;
  };
  const nextMode = (key) => {
    const now = modes()[key];
    if (now === "full") return "compact";
    if (now === "compact") return "off";
    return "full";
  };
  const MODE_LABELS = { full: "完整", compact: "精简" };

  /** 常用的一批：排查"她为什么这么做"最需要的几类。 */
  const COMMON_ECHO_TYPES = [
    "plan",
    "action_start",
    "action_done",
    "action",
    "search",
    "tool_call",
    "tool_result",
    "skip",
  ];

  const toolbar = el("div", "echo-toolbar");
  const counted = el(
    "span",
    "hint",
    `已选 ${chosen().length} / ${ECHO_TYPE_CHOICES.length} 类`,
  );
  const buttons = el("div", "row-item");
  const quick = [
    ["全选（完整）", () => setAll("full", true)],
    ["常用", () => setAll("full", false, COMMON_ECHO_TYPES)],
    ["清空", () => setAll("off")],
  ];
  function setAll(mode, everything, only = null) {
    const table = {};
    if (mode !== "off") {
      ECHO_TYPE_CHOICES.forEach((item) => {
        if (everything || (only || []).includes(item.key)) table[item.key] = mode;
      });
    }
    world.echo_modes = table;
  }
  quick.forEach(([text, run]) => {
    const button = el("button", "ghost", text);
    button.type = "button";
    button.addEventListener("click", () => {
      run();
      renderSettings();
    });
    buttons.appendChild(button);
  });
  toolbar.appendChild(counted);
  toolbar.appendChild(buttons);

  /** 每一类一个可点的小卡片：图标 + 名字，说明放在悬停提示里。 */
  const typeButton = (choice) => {
    const mode = modes()[choice.key] || "";
    const box = el("button", `echo-chip${mode ? " on" : ""}`);
    box.type = "button";
    box.appendChild(el("span", "echo-icon", choice.icon));
    box.appendChild(el("span", "", choice.label));
    if (mode) box.appendChild(el("span", "echo-mode", MODE_LABELS[mode] || mode));
    const tip = `${choice.hint || ""}\n点击切换：关 → 完整 → 精简。`;
    box.setAttribute("data-tip", tip.trim());
    box.setAttribute("title", tip.trim());
    box.addEventListener("click", () => {
      setMode(choice.key, nextMode(choice.key));
      markDirty();
      renderSettings();
    });
    return box;
  };

  const groups = el("div", "echo-groups");
  // 扩展注册的类型排在最后，一个扩展一组
  const allGroups = [...ECHO_GROUPS, ...EXT_ECHO_GROUPS];
  const allChoices = [...ECHO_TYPE_CHOICES, ...EXT_ECHO_CHOICES];
  allGroups.forEach((group) => {
    const items = allChoices.filter((item) => (item.group || "core") === group.key);
    if (!items.length) return;
    const block = el("div", "echo-group");
    const head = el("div", "echo-group-head");
    const title = el("span", "echo-group-title", group.label);
    if (group.hint) {
      title.setAttribute("data-tip", group.hint);
      title.setAttribute("title", group.hint);
    }
    head.appendChild(title);
    const table = modes();
    const onCount = items.filter((item) => table[item.key]).length;
    head.appendChild(el("span", "hint", `${onCount}/${items.length}`));
    const toggle = el("button", "ghost tiny", onCount === items.length ? "取消本组" : "全选本组");
    toggle.type = "button";
    toggle.addEventListener("click", () => {
      const keys = items.map((item) => item.key);
      const next = { ...modes() };
      keys.forEach((key) => {
        if (onCount === items.length) delete next[key];
        else next[key] = "full";
      });
      world.echo_modes = next;
      renderSettings();
    });
    head.appendChild(toggle);
    block.appendChild(head);
    const row = el("div", "echo-grid");
    items.forEach((item) => row.appendChild(typeButton(item)));
    block.appendChild(row);
    groups.appendChild(block);
  });

  wrapper.appendChild(toolbar);
  wrapper.appendChild(
    el(
      "p",
      "muted",
      "点一个类型切换显示方式：关 → 完整（带参数与结果）→ 精简（只留要点）。",
    ),
  );
  wrapper.appendChild(groups);
  return wrapper;
}

/** 自由文本的标签编辑：加一个删一个，不用手写逗号分隔。 */
function tagField(label, values, onChange, opts = {}) {
  const wrapper = el("div", "field");
  wrapper.appendChild(fieldHead(label, opts.hint));
  let current = Array.isArray(values) ? values.slice() : [];
  const list = el("div", "pill-row");

  const emit = () => onChange(current.slice());

  const paint = () => {
    list.innerHTML = "";
    current.forEach((word, index) => {
      const chip = el("span", "pill on");
      chip.appendChild(el("span", "", String(word)));
      const remove = el("button", "ghost", "×");
      remove.type = "button";
      remove.title = "删掉这个词";
      remove.style.padding = "0 4px";
      remove.addEventListener("click", () => {
        current = current.slice();
        current.splice(index, 1);
        emit();
        paint();
      });
      chip.appendChild(remove);
      list.appendChild(chip);
    });
    if (!current.length) {
      list.appendChild(el("span", "hint", opts.emptyText || "（还没有，下面加一个）"));
    }
  };

  const row = el("div", "row-item");
  const input = document.createElement("input");
  input.type = "text";
  input.className = "grow";
  input.placeholder = opts.placeholder || "输入内容后按回车";
  const add = () => {
    const word = input.value.trim();
    input.value = "";
    if (!word || current.includes(word)) return;
    current = current.concat([word]);
    emit();
    paint();
  };
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      add();
    }
  });
  const button = el("button", "ghost", "添加");
  button.type = "button";
  button.addEventListener("click", add);
  row.appendChild(input);
  row.appendChild(button);

  wrapper.appendChild(list);
  wrapper.appendChild(row);
  paint();
  return wrapper;
}

/** 时长输入：数字 + 单位（内部统一按秒存储）。 */
function timeField(label, seconds, onChange, opts = {}) {
  const wrapper = el("div", "field");
  wrapper.appendChild(fieldHead(label, opts.hint));
  const row = el("div", "row-item");
  const total = Math.max(0, num(seconds));
  let unit = "second";
  let value = total;
  if (total >= 3600 && total % 3600 === 0) {
    unit = "hour";
    value = total / 3600;
  } else if (total >= 60 && total % 60 === 0) {
    unit = "minute";
    value = total / 60;
  }
  const input = document.createElement("input");
  input.type = "number";
  input.min = "0";
  input.className = "w-md";
  input.value = value;
  const unitSelect = document.createElement("select");
  unitSelect.className = "w-md";
  unitSelect.appendChild(option("second", "秒"));
  unitSelect.appendChild(option("minute", "分钟"));
  unitSelect.appendChild(option("hour", "小时"));
  unitSelect.value = unit;
  const emit = () => {
    const factor = unitSelect.value === "hour" ? 3600 : unitSelect.value === "minute" ? 60 : 1;
    onChange(Math.max(0, Math.round(num(input.value) * factor)));
  };
  input.addEventListener("change", emit);
  unitSelect.addEventListener("change", () => {
    // 切换单位时保持"读起来一样"的数值，避免 30 分钟变成 30 小时
    const factor = unitSelect.value === "hour" ? 3600 : unitSelect.value === "minute" ? 60 : 1;
    const previous = unitSelect.dataset.previous === "hour" ? 3600 : unitSelect.dataset.previous === "minute" ? 60 : 1;
    input.value = Math.round((num(input.value) * previous) / factor);
    unitSelect.dataset.previous = unitSelect.value;
    emit();
  });
  unitSelect.dataset.previous = unit;
  row.appendChild(input);
  row.appendChild(unitSelect);
  wrapper.appendChild(row);
  return wrapper;
}

