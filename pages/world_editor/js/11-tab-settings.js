/* ================================================================== */
/* 全局设置                                                            */
/* ================================================================== */

/** 全局设置的分组：小节标题 → 标签页。标题改了这里要跟着改。 */
const SETTINGS_TABS = [
  {
    key: "profile",
    label: "她是谁",
    hint: "名字、性别、角色卡、声音样例",
    sections: ["persona", "persona_brief"],
  },
  {
    key: "state",
    label: "状态与外观",
    hint: "数值怎么变、她的本事、睡觉、群名片",
    sections: ["状态变化速度", "她的本事（能力值）", "睡眠与打断", "群名片同步"],
  },
  {
    key: "talk",
    label: "说话与决策",
    hint: "多久开口、说什么、怎么分句",
    sections: [
      "性格与习惯",
      "孤独感与插话",
      "无人回应时的处理",
      "说话频率与预算",
      "说话节奏",
      "追问",
      "私聊",
      "表达变奏",
      "接龙与复读",
      "热冷路径记账",
      "谈资",
      // 语义检索（向量索引）属于"怎么翻旧事"，归这一档；以前它不在任何分类里，
      // 于是被兜底到「基础」页（复核报告 P2-5）。
      "语义检索（向量索引）",
      "boredom_online",
    ],
  },
  {
    key: "world",
    label: "世界与生活",
    hint: "世界规则、初始状态、事件、工具、天气",
    sections: [
      "世界与生活",
      "她的初始状态",
      "事件",
      "作息与夜晚",
      "干涉与线索",
      "工具",
      "天气",
      // 表情包总开关与自动收图（用户 m00001）：以前素材页那几块面板保存后会跳到
      // world 档，而 world 档里根本没有表情包一节 —— 跳过去等于把设置页藏空。
      // 现在这里真的有一节，跳转目标存在，也顺手把两个总开关放进来看得见。
      "表情包",
    ],
  },
  {
    key: "mind",
    label: "记忆与上下文",
    hint: "记得什么、怎么把信息喂给模型",
    sections: [
      "记忆",
      // 记忆的容量/衰减参数（用户要求挂到设置页）：单独一段，挂在「记忆」下面
      "memory_budget",
      // 知识卡也归这一档（用户 m00001）：它是"记住的东西"，不该另开一级 tab
      "知识卡",
      "dream",
      "用户画像",
      "上下文",
      "图片转述",
    ],
  },
  {
    key: "advanced",
    label: "高级功能",
    hint: "不常改的：Agent 自主能力、联网搜索、存储",
    sections: ["Agent（自主能力）", "联网搜索", "存储"],
  },
  {
    key: "extensions",
    label: "扩展",
    hint: "装了哪些扩展包，以及它们各自的配置",
    sections: ["扩展"],
  },
  {
    key: "debug",
    label: "调试与安全",
    hint: "管理员、排查用，以及不许做的事",
    sections: ["管理员", "调试输出", "内容安全与隐私"],
  },
];

function settingsTabOf(section) {
  // 按"稳定 key"归口：标题是给人看的（会随性别变成她/他/ta），不能拿它当身份
  const key = typeof section === "string"
    ? section
    : String((section && section.dataset && section.dataset.sectionKey) || "");
  const title = typeof section === "string"
    ? section
    : String((section && section.dataset && section.dataset.sectionTitle) || "");
  const found = SETTINGS_TABS.find(
    (item) => item.sections.includes(key) || item.sections.includes(title),
  );
  return found ? found.key : SETTINGS_TABS[0].key;
}

const SETTINGS_MODE_KEY = "vw-settings-mode";

/** 常用 / 全部设置：默认常用，选择记在本机。 */
function readSettingsMode() {
  try {
    return window.localStorage.getItem(SETTINGS_MODE_KEY) === "advanced"
      ? "advanced"
      : "common";
  } catch (error) {
    return "common";
  }
}

function setSettingsMode(mode) {
  ui.settingsMode = mode === "advanced" ? "advanced" : "common";
  try {
    window.localStorage.setItem(SETTINGS_MODE_KEY, ui.settingsMode);
  } catch (error) {
    /* 隐私模式记不住就记不住 */
  }
  renderSettingsMode();
}

function renderSettingsMode() {
  const advanced = ui.settingsMode === "advanced";
  const hub = $("settings-hub");
  const form = $("settings-form");
  const passwordCard = $("settings-password-card");
  const bar = document.querySelector("#tab-settings .settings-bar");
  const hits = $("settings-search-hits");
  if (hub) hub.classList.toggle("hidden", advanced);
  if (bar) bar.classList.toggle("hidden", !advanced);
  if (form) form.classList.toggle("hidden", !advanced);
  if (passwordCard) passwordCard.classList.toggle("hidden", !advanced);
  if (hits && !advanced) hits.classList.add("hidden");
  if (advanced) {
    applySettingsTabs();
  } else {
    renderSettingsHub();
  }
}

/** 点常用卡片的「编辑」：切到全部设置并落到对应分类。 */
function openSettingsTab(tab) {
  ui.settingsTab = tab || SETTINGS_TABS[0].key;
  setSettingsMode("advanced");
  const form = $("settings-form");
  if (form && form.scrollIntoView) {
    form.scrollIntoView({ block: "start", behavior: "smooth" });
  }
}

function renderSettingsHub() {
  const box = $("settings-hub");
  if (!box) return;
  const world = ui.config.world || {};
  const gender = (GENDERS.find((item) => item.key === world.gender) || {}).label || "未设置";
  const personaMode =
    { astrbot: "跟随 AstrBot", plugin: "用插件这份", append: "AstrBot + 插件" }[
      (world.persona || {}).mode || "astrbot"
    ] || "跟随 AstrBot";
  const model = (ui.config.providers || {}).llm || "跟随插件";
  const safety = [
    ...((world.content_safety || {}).blocked_words || []),
    ...((world.content_safety || {}).message_blocklist || []),
    ...((world.content_safety || {}).session_blocklist || []),
  ].length;
  const cards = [
    {
      title: "她是谁",
      desc: "名字、性别、角色卡",
      tab: "profile",
      values: [
        ["名字", world.bot_name || "未设置"],
        ["性别", gender],
        ["人设", personaMode],
      ],
    },
    {
      title: "世界与生活",
      desc: "世界名称、时区、初始状态",
      tab: "world",
      values: [
        ["世界", world.name || "小世界"],
        ["时区", world.timezone || "Asia/Shanghai"],
        ["初始状态", "默认"],
      ],
    },
    {
      title: "说话与决策",
      desc: "主动程度、群聊活跃度、自主能力",
      tab: "talk",
      values: [
        ["性格", handfeelSummary(world).replace(/^当前：/, "")],
        ["自主能力", world.agent && world.agent.enabled ? "开启" : "关闭"],
        ["表达变奏", world.variation && world.variation.enabled === false ? "关闭" : "开启"],
      ],
    },
    {
      title: "运行与模型",
      desc: "主模型、辅助模型、工具",
      tab: "talk",
      values: [
        ["主模型", String(model)],
        ["辅助模型", String((ui.config.providers || {}).helper || "跟随插件")],
        ["可用工具", `${(ui.tools || []).length} 个`],
      ],
    },
    {
      title: "安全与调试",
      desc: "访问密码、内容安全、调试",
      tab: "debug",
      values: [
        ["访问密码", ui.passwordRequired ? "独立密码" : "跟随 AstrBot"],
        ["内容安全", safety ? `${safety} 条规则` : "未配置"],
        ["调试输出", "在全部设置里"],
      ],
    },
  ];

  box.innerHTML = "";
  const head = el("div", "settings-hub-head");
  const copy = el("div");
  copy.appendChild(el("h2", "", "常用设置"));
  copy.appendChild(
    el("p", "muted", "只显示最常改的 5 组；完整参数在「全部设置」里，随时可以切回去。"),
  );
  head.appendChild(copy);
  const all = el("button", "ghost", "全部设置");
  all.type = "button";
  all.addEventListener("click", () => setSettingsMode("advanced"));
  head.appendChild(all);
  box.appendChild(head);

  const grid = el("div", "settings-hub-grid");
  cards.forEach((item) => {
    const card = el("div", "card settings-hub-card");
    const cardHead = el("div", "settings-hub-card-head");
    cardHead.appendChild(el("h3", "", item.title));
    cardHead.appendChild(el("span", "muted", item.desc));
    card.appendChild(cardHead);
    const values = el("div", "settings-hub-values");
    item.values.forEach(([key, value]) => {
      values.appendChild(el("span", "", key));
      values.appendChild(el("span", "", value));
    });
    card.appendChild(values);
    const foot = el("div", "settings-hub-card-foot");
    const edit = el("button", "ghost small", "编辑");
    edit.type = "button";
    edit.addEventListener("click", () => openSettingsTab(item.tab));
    foot.appendChild(edit);
    card.appendChild(foot);
    grid.appendChild(card);
  });
  box.appendChild(grid);
}

function renderSettingsTabs() {
  const box = $("settings-tabs");
  if (!box) return;
  box.innerHTML = "";
  const current = ui.settingsTab || SETTINGS_TABS[0].key;
  SETTINGS_TABS.forEach((tab) => {
    const button = el("button", `settings-tab${tab.key === current ? " active" : ""}`);
    button.type = "button";
    button.title = tab.hint;
    const label = tab.key === "profile" ? `${pronoun()}是谁` : tab.label;
    button.appendChild(el("span", "", label));
    if (ui.dirtyTabs.has(tab.key)) {
      button.appendChild(el("i", "dirty-dot", ""));
    }
    button.addEventListener("click", () => {
      ui.settingsTab = tab.key;
      applySettingsTabs();
    });
    box.appendChild(button);
  });
}

/** 按当前选中的标签显示/隐藏小节（分类只影响显示，world JSON 一点不动）。 */
function applySettingsTabs() {
  const form = $("settings-form");
  if (!form) return;
  const current = ui.settingsTab || SETTINGS_TABS[0].key;
  Array.from(form.children).forEach((section) => {
    if (!section.classList.contains("card-section")) return;
    section.classList.toggle("hidden", settingsTabOf(section) !== current);
  });
  const passwordCard = $("settings-password-card");
  if (passwordCard) {
    passwordCard.classList.toggle(
      "hidden",
      ui.settingsMode !== "advanced" || current !== "debug",
    );
  }
  const rawEditor = $("world-json-editor");
  if (rawEditor) rawEditor.classList.toggle("hidden", current !== "debug");
  // 「扩展」第一次被点开时才去拉数据（进页面不拉、也不轮询）：装了什么扩展
  // 跟 world.json 无关，没必要在别的分栏上付这次请求。
  if (current === "extensions") {
    const extensions = form.querySelector('[data-section-key="扩展"]');
    if (extensions && typeof extensions._loadExtensions === "function") {
      extensions._loadExtensions();
    }
  }
  renderSettingsTabs();
}

/** 设置搜索：按小节标题、字段名、字段说明找，点结果直接跳到对应标签。 */
function searchSettings(keyword) {
  const box = $("settings-search-hits");
  if (!box) return;
  const word = String(keyword || "").trim().toLowerCase();
  if (!word) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const hits = [];
  const form = $("settings-form");
  Array.from(form.children).forEach((section) => {
    if (!section.classList.contains("card-section")) return;
    const title = String(section.dataset.sectionTitle || "");
    const tab = settingsTabOf(section);
    const headMatch = title.toLowerCase().includes(word);
    const fields = Array.from(section.querySelectorAll(".field-head")).map((head) =>
      String(head.textContent || "").trim(),
    );
    const tips = Array.from(section.querySelectorAll("[data-tip]")).map((node) =>
      String(node.getAttribute("data-tip") || ""),
    );
    const fieldHit = fields.find((item) => item.toLowerCase().includes(word));
    const tipHit = tips.find((item) => item.toLowerCase().includes(word));
    if (!headMatch && !fieldHit && !tipHit) return;
    // 命中的**具体字段**（没命中字段就是整节）：点结果要能落到它身上（P2-4）
    const fieldNode = fieldHit
      ? Array.from(section.querySelectorAll(".field-head")).find(
          (head) => String(head.textContent || "").trim() === fieldHit,
        )
      : null;
    hits.push({
      tab,
      title,
      label: headMatch ? title : fieldHit || title,
      tip: tipHit ? tipHit.slice(0, 80) + "…" : "",
      field: fieldHit || "",
      node: fieldNode ? fieldNode.closest(".field") || fieldNode : null,
    });
  });
  box.innerHTML = "";
  box.classList.remove("hidden");
  if (!hits.length) {
    box.appendChild(el("span", "muted", "没找到这个设置项"));
    return;
  }
  hits.slice(0, 12).forEach((hit) => {
    const item = el("button", "settings-hit");
    item.type = "button";
    item.appendChild(el("b", "", hit.label));
    item.appendChild(el("span", "muted", `（${hit.title}）`));
    if (hit.tip) item.title = hit.tip;
    item.addEventListener("click", () => {
      ui.settingsTab = hit.tab;
      applySettingsTabs();
      const form = $("settings-form");
      const target = Array.from(form.children).find(
        (section) => String(section.dataset.sectionTitle || "") === hit.title,
      );
      const focusNode = (hit.node && hit.node.isConnected ? hit.node : target) || target;
      // 高级字段默认收在 <details> 里：**先把它和所有祖先展开**，否则"定位到了看不见"
      if (focusNode) {
        let node = focusNode;
        while (node && node !== form) {
          if (node.tagName === "DETAILS") node.open = true;
          node = node.parentElement;
        }
        if (focusNode.scrollIntoView) {
          focusNode.scrollIntoView({ block: "center", behavior: "smooth" });
        }
        // 高亮两秒：列表里点完立刻能看出落点
        focusNode.classList.add("settings-hit-target");
        window.setTimeout(() => focusNode.classList.remove("settings-hit-target"), 2000);
        const focusable = focusNode.querySelector("input, select, textarea, button");
        if (focusable && focusable.focus) focusable.focus({ preventScroll: true });
      }
      box.classList.add("hidden");
    });
    box.appendChild(item);
  });
}

function settingsSection(title, note, tipText, key = "") {
  const section = el("div", "card-section");
  section.dataset.sectionKey = key || title;
  section.dataset.sectionTitle = title;
  const heading = el("h3");
  heading.appendChild(el("span", "", title));
  const tip = tipBox(tipText);
  if (tip) heading.appendChild(tip);
  section.appendChild(heading);
  if (note) section.appendChild(el("p", "section-note", note));
  const fields = el("div", "fields");
  section.appendChild(fields);
  section._fields = fields;
  return section;
}

/**
 * 把标了 ``adv`` 的字段收进小节底部的「高级设置」。
 *
 * 用得着的没几个、但一个都不能少的那些（频率、预算、上限、阈值）留在这儿：
 * 默认收起，页面第一眼只剩真正要改的东西。
 */
const ADVANCED_LABELS = {
  "事件": [
    "大事件两步之间至少隔多久（分钟）",
    "「最近发生在我身上的事」最多带几条",
    "一条线索最多几步",
    "一条线索最长多久（分钟）",
    "事件里她一次最多说几句",
    "事件发言的硬顶",
    "两件事之间至少隔多久（分钟）",
    "一条线索里最多调用几次动作",
    "每一幕出图的概率",
    "事件出图用哪些动作",
    "判定结果影响情绪",
    "题材的尺度边界（可留空）",
    "最近几件用过的题材先不重复",
    "推迟一次隔多久再检查（分钟）",
    "同一条日程一天最多推迟几次",
    "同一条日程一天最多推迟多久（分钟）",
  ],
  "上下文": [
    "别处同时听到的带多少行",
    "没回过的那批每条最多多少字",
    "已经回过的那批每条最多多少字",
    "「刚聊过什么」有效期（分钟）",
    "引用旧消息最多写多少字",
    "攒到多少条开始压缩",
    "压缩后保留多少条原文",
    "两次压缩至少间隔（分钟）",
    "一次最多带几张图（没配转述模型时）",
  ],
  "图片转述": [
    "最多记住多少张图",
    "缓存保留多少天",
    "摘要最多多少字",
  ],
  "说话节奏": [
    "每个字停顿（秒）",
    "单条最多停顿（秒）",
    "回答前先等几秒（安静期）",
    "安静期最长等多久（秒）",
    "群里 @ 她时先等几秒",
    "@ 时最多等几秒",
    "说话密度统计窗口（分钟）",
    "窗口内说几句算太密",
  ],
};

function fieldLabelOf(node) {
  if (!node || !node.querySelector) return "";
  const head = node.querySelector(".field-head > span");
  if (head) return String(head.textContent || "").trim();
  const own = node.querySelector(":scope > span");
  return own ? String(own.textContent || "").trim() : "";
}

function collapseAdvancedFields(form) {
  Array.from(form.querySelectorAll(":scope > .card-section")).forEach((section) => {
    const fields = section.querySelector(":scope > .fields");
    if (!fields) return;
    const wanted = new Set(ADVANCED_LABELS[String(section.dataset.sectionTitle || "")] || []);
    const advanced = Array.from(fields.children).filter((node) => {
      if (node.dataset && node.dataset.adv === "1") return true;
      const label = fieldLabelOf(node);
      return Boolean(label) && wanted.has(label);
    });
    if (!advanced.length) return;
    const box = document.createElement("details");
    box.className = "adv-fields";
    const summary = document.createElement("summary");
    summary.appendChild(el("span", "", `高级设置（${advanced.length} 项）`));
    box.appendChild(summary);
    const inner = el("div", "fields adv-inner");
    advanced.forEach((node) => inner.appendChild(node));
    box.appendChild(inner);
    fields.appendChild(box);
  });
}

/* --- 存储（高级功能） --- */

/**
 * 存储卡（用户 m00001）：只读状态 + 阈值/保留天数 + 「立即清理一次 / 刷新」。
 *
 * 状态只在建卡时取一次、点按钮再取一次 —— 不做 30 秒轮询：设置页可以挂很久，
 * 而「磁盘还剩多少、上次维护是什么时候」本来就是"要看的时候看一眼"的信息，
 * 定时拉只会在后台一直发请求。
 */
function storageCard(world) {
  const section = settingsSection(
    "存储",
    "数据目录占多大、磁盘还剩多少，旧快照和旧记录留多久。",
    "磁盘写满会让所有写入失败，她那一轮直接不说话。这里是只读快照，点「刷新」再看一次。",
  );
  if (!world.storage) world.storage = {};
  const storage = world.storage;
  const box = el("div", "status-box");
  const lines = {};
  [
    ["free", "磁盘可用"],
    ["data", "数据目录占用"],
    ["db", "state.db"],
    ["wal", "state.db-wal"],
    ["shm", "state.db-shm"],
    ["top", "最大的文件"],
    ["write", "最近一次写失败"],
    ["snapshot", "旧快照清理"],
    ["vacuum", "自动缩库"],
    ["error", "读取"],
  ].forEach(([key, label]) => {
    lines[key] = statusLine(box, label, "正在读…");
  });
  section._fields.appendChild(box);

  const say = (key, text, tone = "") => {
    const row = lines[key];
    if (!row) return;
    const node = row.querySelector(".status-val");
    if (node) node.textContent = text;
    row.classList.remove("bad", "warn", "muted");
    if (tone) row.classList.add(tone);
  };
  const clock = (value) => {
    const ts = Number(value) || 0;
    return ts > 0 ? new Date(ts * 1000).toLocaleString() : "";
  };
  const VACUUM_MODES = { "": "还没跑过", none: "不用回收", full: "全量回收", incremental: "增量回收" };

  const load = async () => {
    try {
      const data = await apiGet("storage");
      if (!data || data.ok === false) {
        throw new Error((data && data.error) || "接口没返回 ok");
      }
      say(
        "free",
        `${formatBytes(data.free_bytes)}${data.low_space ? "（低于告警线）" : ""}`,
        data.low_space ? "bad" : "",
      );
      say(
        "data",
        `${formatBytes(data.data_bytes)}${data.over_limit ? "（超过上限）" : ""}`,
        data.over_limit ? "bad" : "",
      );
      say("db", formatBytes(data.db_bytes));
      say("wal", formatBytes(data.wal_bytes));
      say("shm", formatBytes(data.shm_bytes));
      const top = Array.isArray(data.top_files) ? data.top_files : [];
      say(
        "top",
        top.length
          ? top.map((item) => `${item.name} ${formatBytes(item.bytes)}`).join("、")
          : "这一项没读到文件清单",
        top.length ? "" : "muted",
      );
      const writeError = String(data.last_write_error || "").trim();
      if (writeError) {
        const at = clock(data.last_write_error_at);
        say("write", `${writeError}${at ? `（${at}）` : ""}`, "bad");
      } else {
        say("write", "目前没有写失败", "muted");
      }
      const snapshot = data.snapshot || {};
      const cleanedAt = clock(snapshot.last_at);
      // 没跑过清理时 `deleted` / `freed_bytes` 都是 0；写成「上次删 0 个、腾出 0 B」
      // 读起来像"刚跑过、什么都没删"，所以先看有没有跑过
      say(
        "snapshot",
        cleanedAt
          ? `上次删 ${num(snapshot.deleted)} 个、腾出 ${formatBytes(snapshot.freed_bytes)}`
            + `（${cleanedAt}）；每类留 ${num(snapshot.keep)} 份`
          : `还没清理过；每类留 ${num(snapshot.keep)} 份`,
      );
      const vacuum = data.vacuum || {};
      const ranAt = clock(vacuum.last_run_at);
      say(
        "vacuum",
        `${vacuum.enabled ? "开着" : "关着"}；`
          + `${VACUUM_MODES[String(vacuum.mode || "")] || String(vacuum.mode || "还没跑过")}；`
          + `空闲页 ${num(vacuum.freelist_pages)}${ranAt ? `（${ranAt}）` : ""}`,
      );
      say("error", "正常", "muted");
      return true;
    } catch (error) {
      say("error", `暂时读不到存储状态：${error && error.message ? error.message : error}`, "bad");
      return false;
    }
  };

  section._fields.appendChild(el("div", "sub-title", "阈值与保留"));
  section._fields.appendChild(
    inputField(
      "磁盘至少留多少 MB",
      num(storage.min_free_mb, 500),
      (value) => (storage.min_free_mb = num(value)),
      { hint: "可用空间低于这个数就告警。默认 500。", type: "number", min: "0", max: "102400", step: "50" },
    ),
  );
  section._fields.appendChild(
    inputField(
      "数据目录最多多少 MB",
      num(storage.max_data_mb, 300),
      (value) => (storage.max_data_mb = num(value)),
      { hint: "数据目录超过这个大小就告警。默认 300。", type: "number", min: "0", max: "102400", step: "50" },
    ),
  );
  section._fields.appendChild(
    inputField(
      "每类旧快照留几份",
      num(storage.keep_snapshots, 1),
      (value) => (storage.keep_snapshots = num(value)),
      { hint: "五类快照各留几份；填 0 就不自动清。默认 1 份。", type: "number", min: "0", max: "50", step: "1" },
    ),
  );
  section._fields.appendChild(
    checkboxField(
      "自动清旧快照",
      storage.auto_clean_snapshots !== false,
      (value) => (storage.auto_clean_snapshots = value),
      { hint: "启动和每日维护时按上面的份数删；关掉只算不删。" },
    ),
  );
  section._fields.appendChild(
    checkboxField(
      "每天自动缩库",
      storage.vacuum_enabled !== false,
      (value) => (storage.vacuum_enabled = value),
      { hint: "把删掉的空闲页还给文件系统；关掉库只涨不缩。" },
    ),
  );
  section._fields.appendChild(
    inputField(
      "决策批次留几天",
      num(storage.decision_batch_keep_days, 14),
      (value) => (storage.decision_batch_keep_days = num(value)),
      { hint: "一天清一次，只删更老的；0 = 不清。默认 14 天。", type: "number", min: "0", max: "3650", step: "1" },
    ),
  );
  section._fields.appendChild(
    inputField(
      "状态历史留几天",
      num(storage.state_history_keep_days, 30),
      (value) => (storage.state_history_keep_days = num(value)),
      { hint: "另有按条数裁剪兜底；0 = 不清。默认 30 天。", type: "number", min: "0", max: "3650", step: "1" },
    ),
  );
  section._fields.appendChild(
    inputField(
      "事件记录留几天",
      num(storage.event_keep_days, 30),
      (value) => (storage.event_keep_days = num(value)),
      { hint: "另有按条数裁剪兜底；0 = 不清。默认 30 天。", type: "number", min: "0", max: "3650", step: "1" },
    ),
  );

  const actions = el("div", "row-item");
  const maintain = el("button", "small", "立即清理一次");
  maintain.type = "button";
  maintain.title = "清旧快照、按保留天数删旧记录，再回收空闲页";
  maintain.addEventListener("click", async () => {
    const sure = await confirmDialog({
      title: "立即清理一次",
      message:
        "会删掉超过保留份数的旧快照、超过保留天数的旧记录，并回收数据库空闲页。"
        + "主库 state.db、world.json、会话与图片都不动。",
      confirmText: "清理",
    });
    if (!sure) return;
    maintain.disabled = true;
    try {
      const result = await apiPost("storage/maintenance");
      if (!result || result.ok === false) {
        throw new Error((result && result.error) || "维护没返回 ok");
      }
      const removed = result.removed || {};
      const total = Object.keys(removed).reduce((sum, key) => sum + num(removed[key]), 0);
      const snapshot = result.snapshot || {};
      toast(`清理好了：删掉 ${total} 项，腾出 ${formatBytes(snapshot.freed_bytes)}`);
      await load();
    } catch (error) {
      toast(`清理失败：${error && error.message ? error.message : error}`);
    } finally {
      maintain.disabled = false;
    }
  });
  const refresh = el("button", "small", "刷新");
  refresh.type = "button";
  refresh.addEventListener("click", async () => {
    refresh.disabled = true;
    try {
      await load();
    } finally {
      refresh.disabled = false;
    }
  });
  actions.appendChild(maintain);
  actions.appendChild(refresh);
  section._fields.appendChild(actions);

  load();
  return section;
}

/* --- 扩展（「扩展」分栏：扩展包自己声明的配置） --- */

/**
 * 扩展设置：后端一直有 `GET/POST /extensions`，前端以前只画动作列表，
 * 所以搬史那三项（enabled / keywords / daily_limit）等于没有界面。
 *
 * 这里完全照扩展自己声明的 `settings` 画：`bool` → 复选框，`number` → 数字框
 * （带 min/max/step），`string` 和未知 kind → 单行文本。没装扩展就是一句空态，
 * 不报错、不轮询、不自动保存（点各自卡片上的「保存」才发）。
 */
function extensionsCard() {
  const section = settingsSection(
    "扩展",
    "装了哪些扩展包，以及它们各自的配置。字段由扩展包自己声明，这里只照着画。",
    "没装扩展时这里是空的；装了之后改完点卡片上的「保存」才生效。",
  );
  // 扩展的值不写在 world.json 里：别让它们点亮「有未保存的改动」
  section.dataset.noDirty = "1";
  const state = { loaded: false, loading: false };
  const list = el("div", "status-card");
  section._fields.appendChild(list);

  const showNote = (text) => {
    list.innerHTML = "";
    list.appendChild(el("p", "muted", text));
  };

  const extensionCard = (item, meta = {}, panelMap = {}) => {
    const card = el("div", "card");
    const head = el("h2", "", String(item.title || item.name || "扩展"));
    const version = String(item.version || "").trim();
    if (version) head.appendChild(el("span", "muted", `v${version}`));
    card.appendChild(head);
    const desc = String(item.description || "").trim();
    if (desc) card.appendChild(el("p", "muted", desc));

    const panelInfo = panelMap && item.name ? panelMap[item.name] : null;
    if (panelInfo && typeof panelInfo === "object" && Object.keys(panelInfo).length) {
      const pRow = el("p", "muted");
      pRow.textContent = Object.entries(panelInfo)
        .map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`)
        .join(" ｜ ");
      card.appendChild(pRow);
    }

    // 只改这一张卡自己的副本：点「保存」时才拼成 {values: {扩展名: {...}}}
    const values = Object.assign({}, item.values || {});
    const fields = el("div", "fields");
    const specs = Array.isArray(item.settings) ? item.settings : [];
    const resolveChoices = (spec, kind) => {
      if (kind === "session_select") {
        return [{ value: "", label: "（未指定）" }].concat(
          ((meta && meta.sessions) || []).map((s) => ({
            value: String(s.session_id || ""),
            label: String(s.label || s.session_id || ""),
          })),
        );
      }
      if (kind === "node_multiselect") {
        return ((meta && meta.nodes) || []).map((n) => ({
          value: String(n.id || ""),
          label: String(n.name || n.id || ""),
        }));
      }
      if (kind === "model_slot") {
        const slots = (meta && meta.model_slots) || {};
        return ["helper", "creator", "llm", "event", "judge", "consolidate"].map((sk) => ({
          value: sk,
          label: slots[sk] ? `${sk} (${slots[sk]})` : sk,
        }));
      }
      return (Array.isArray(spec.choices) ? spec.choices : []).map((c) =>
        typeof c === "object" && c !== null
          ? { value: String(c.value ?? c.id ?? ""), label: String(c.label ?? c.value ?? "") }
          : { value: String(c), label: String(c) },
      );
    };

    specs.forEach((spec) => {
      const key = String((spec && spec.key) || "");
      if (!key) return;
      const label = String(spec.label || key);
      const hint = String(spec.hint || "");
      const kind = String((spec && spec.kind) || "string");
      const raw = values[key] !== undefined ? values[key] : spec.default;
      if (kind === "bool") {
        fields.appendChild(
          checkboxField(label, Boolean(raw), (next) => { values[key] = Boolean(next); }, { hint }),
        );
        return;
      }
      if (kind === "number" || kind === "slider") {
        const opts = { hint, type: kind === "slider" ? "range" : "number" };
        if (spec.min !== undefined && spec.min !== null) opts.min = String(spec.min);
        if (spec.max !== undefined && spec.max !== null) opts.max = String(spec.max);
        if (spec.step !== undefined && spec.step !== null) opts.step = String(spec.step);
        fields.appendChild(
          inputField(
            label,
            raw === undefined || raw === null ? "" : num(raw),
            (next) => { values[key] = num(next); },
            opts,
          ),
        );
        return;
      }
      if (kind === "textarea") {
        const wrap = el("label", "field");
        wrap.appendChild(el("span", "", label));
        const ta = el("textarea");
        ta.rows = 3;
        ta.value = raw === undefined || raw === null ? "" : String(raw);
        ta.addEventListener("input", () => { values[key] = ta.value; });
        wrap.appendChild(ta);
        if (hint) wrap.appendChild(el("small", "muted", hint));
        fields.appendChild(wrap);
        return;
      }
      if (kind === "select" || kind === "session_select" || kind === "model_slot") {
        const wrap = el("label", "field");
        wrap.appendChild(el("span", "", label));
        const sel = el("select");
        const choices = resolveChoices(spec, kind);
        const cur = raw === undefined || raw === null ? "" : String(raw);
        choices.forEach((ch) => {
          const opt = el("option", "", ch.label);
          opt.value = ch.value;
          if (ch.value === cur) opt.selected = true;
          sel.appendChild(opt);
        });
        sel.addEventListener("change", () => { values[key] = sel.value; });
        wrap.appendChild(sel);
        if (hint) wrap.appendChild(el("small", "muted", hint));
        fields.appendChild(wrap);
        return;
      }
      if (kind === "multiselect" || kind === "node_multiselect") {
        const wrap = el("div", "field");
        wrap.appendChild(el("span", "", label));
        const chosen = new Set(Array.isArray(raw) ? raw.map(String) : []);
        const box = el("div", "row-item");
        resolveChoices(spec, kind).forEach((ch) => {
          box.appendChild(
            checkboxField(ch.label, chosen.has(ch.value), (checked) => {
              if (checked) chosen.add(ch.value);
              else chosen.delete(ch.value);
              values[key] = Array.from(chosen);
            }),
          );
        });
        wrap.appendChild(box);
        if (hint) wrap.appendChild(el("small", "muted", hint));
        fields.appendChild(wrap);
        return;
      }
      // string 与未知 kind：单行文本
      fields.appendChild(
        inputField(
          label,
          raw === undefined || raw === null ? "" : String(raw),
          (next) => { values[key] = next; },
          { hint },
        ),
      );
    });
    card.appendChild(fields);

    const row = el("div", "row-item");
    const save = el("button", "small", "保存");
    save.type = "button";
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        const result = await apiPost("extensions", {
          values: { [String(item.name || "")]: values },
        });
        if (!result || result.ok === false) {
          throw new Error((result && result.error) || "保存没返回 ok");
        }
        toast("已保存");
      } catch (error) {
        toast(`保存失败：${error && error.message ? error.message : error}`);
      } finally {
        save.disabled = false;
      }
    });
    row.appendChild(save);
    card.appendChild(row);
    return card;
  };

  const load = async (force = false) => {
    if (state.loading || (state.loaded && !force)) return;
    state.loading = true;
    showNote("正在读扩展…");
    try {
      const data = await apiGet("extensions");
      const items = Array.isArray(data && data.extensions) ? data.extensions : [];
      state.loaded = true;
      if (!items.length) {
        showNote("还没有装扩展包。");
        return;
      }
      list.innerHTML = "";
      const meta = (data && data.meta) || {};
      const panelMap = (data && data.panel) || {};
      items.forEach((item) => list.appendChild(extensionCard(item, meta, panelMap)));
    } catch (error) {
      showNote(`暂时读不到扩展：${error && error.message ? error.message : error}`);
    } finally {
      state.loading = false;
    }
  };

  section._loadExtensions = load;
  return section;
}

/* --- 知识卡（记忆与上下文） --- */

const KNOWLEDGE_PAGE_SIZE = 50;

/** 知识卡列表（用户 m00001）：搜索、翻页、多选删除。删卡走 confirmDialog。 */
function knowledgeCard() {
  const section = settingsSection(
    "知识卡",
    "她查过、记下来的东西：一条一个主题，带摘要和关键词。用之前会先看置信度与新鲜度。",
    "过期（expired）的卡不会再被翻出来用，但也不会自己消失；确认没用了就删掉。",
  );
  const state = { q: "", offset: 0, total: 0, items: [], selected: new Set(), loading: false };

  const bar = el("div", "row-item knowledge-bar");
  const search = document.createElement("input");
  search.type = "search";
  search.id = "knowledge-card-search";
  search.className = "knowledge-search";
  search.placeholder = "搜主题 / 摘要 / 关键词，回车";
  search.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    state.q = String(search.value || "").trim();
    state.offset = 0;
    load();
  });
  // `type="search"` 的 ✕ 清空不会触发 keydown：清空了就按空条件重拉一次，
  // 否则列表还停在旧关键词的结果上，看起来像"清空没生效"。
  search.addEventListener("input", () => {
    if (String(search.value || "").trim()) return;
    if (!state.q) return;
    state.q = "";
    state.offset = 0;
    load();
  });
  bar.appendChild(search);
  const countText = el("span", "section-note", "");
  bar.appendChild(countText);
  section._fields.appendChild(bar);

  const list = el("div", "knowledge-list");
  list.id = "knowledge-card-list";
  section._fields.appendChild(list);

  const actions = el("div", "row-item");
  const prev = el("button", "small", "上一页");
  prev.type = "button";
  prev.disabled = true;
  prev.addEventListener("click", () => {
    if (state.offset <= 0) return;
    state.offset = Math.max(0, state.offset - KNOWLEDGE_PAGE_SIZE);
    load();
  });
  const next = el("button", "small", "下一页");
  next.type = "button";
  next.disabled = true;
  next.addEventListener("click", () => {
    if (state.offset + KNOWLEDGE_PAGE_SIZE >= state.total) return;
    state.offset += KNOWLEDGE_PAGE_SIZE;
    load();
  });
  const remove = el("button", "danger small", "删除选中");
  remove.type = "button";
  remove.id = "knowledge-card-delete";
  remove.disabled = true;
  remove.addEventListener("click", async () => {
    const ids = Array.from(state.selected);
    if (!ids.length) {
      toast("先勾选要删的知识卡");
      return;
    }
    const sure = await confirmDialog({
      title: "删除知识卡",
      message: `删掉这 ${ids.length} 张知识卡？删完她就想不起来了，也不能撤回。`,
      confirmText: "删除",
    });
    if (!sure) return;
    remove.disabled = true;
    try {
      const result = await apiPost("knowledge/cards/delete", { ids });
      if (!result || result.ok === false) {
        throw new Error((result && result.error) || "删除没返回 ok");
      }
      toast(`删掉了 ${num(result.deleted)} 张知识卡`);
      state.selected.clear();
      await load();
    } catch (error) {
      toast(`删除失败：${error && error.message ? error.message : error}`);
    } finally {
      remove.disabled = state.selected.size === 0;
    }
  });
  actions.appendChild(remove);
  actions.appendChild(prev);
  actions.appendChild(next);
  section._fields.appendChild(actions);

  const renderRows = () => {
    list.innerHTML = "";
    prev.disabled = state.offset <= 0;
    next.disabled = state.offset + KNOWLEDGE_PAGE_SIZE >= state.total;
    remove.disabled = state.selected.size === 0;
    countText.textContent = state.total
      ? `共 ${state.total} 张，这一页 ${state.offset + 1}–`
        + `${Math.min(state.total, state.offset + state.items.length)} 张`
      : "";
    if (!state.items.length) {
      list.appendChild(el("p", "section-note knowledge-empty", "还没有知识卡。她查到的东西会先落在这里。"));
      return;
    }
    state.items.forEach((item) => {
      const row = el("div", "knowledge-row");
      const pick = document.createElement("input");
      pick.type = "checkbox";
      pick.className = "knowledge-pick";
      pick.checked = state.selected.has(item.id);
      pick.addEventListener("change", () => {
        if (pick.checked) state.selected.add(item.id);
        else state.selected.delete(item.id);
        remove.disabled = state.selected.size === 0;
      });
      row.appendChild(pick);
      const main = el("div", "knowledge-main");
      const head = el("div", "knowledge-head");
      head.appendChild(el("span", "knowledge-subject", String(item.subject || "（没有主题）")));
      head.appendChild(
        el("span", "knowledge-conf", `置信度 ${Math.round(num(item.confidence) * 100)}%`),
      );
      const status = String(item.status || "active");
      if (status !== "active") head.appendChild(el("span", "knowledge-tag", status));
      main.appendChild(head);
      const summary = String(item.summary || "").trim();
      if (summary) main.appendChild(el("p", "knowledge-summary", summary));
      const meta = [];
      const keywords = Array.isArray(item.keywords) ? item.keywords.filter(Boolean) : [];
      if (keywords.length) meta.push(`关键词：${keywords.join(" / ")}`);
      const created = num(item.created_at);
      if (created > 0) meta.push(`记于 ${new Date(created * 1000).toLocaleString()}`);
      meta.push(`用过 ${num(item.use_count)} 次`);
      main.appendChild(el("div", "knowledge-meta", meta.join(" · ")));
      row.appendChild(main);
      list.appendChild(row);
    });
  };

  const load = async () => {
    if (state.loading) return;
    state.loading = true;
    countText.textContent = "正在读…";
    try {
      const params = { limit: KNOWLEDGE_PAGE_SIZE, offset: state.offset };
      if (state.q) params.q = state.q;
      const data = await apiGet("knowledge/cards", params);
      if (!data || data.ok === false) {
        throw new Error((data && data.error) || "接口没返回 ok");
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
      list.appendChild(
        el(
          "p",
          "section-note",
          `暂时读不到知识卡：${error && error.message ? error.message : error}`,
        ),
      );
      countText.textContent = "";
    } finally {
      state.loading = false;
    }
  };

  load();
  return section;
}

/* --- 表情包（世界与生活） --- */

/**
 * 表情包总开关（用户 m00001 第 4 条）：素材页那几块面板保存后会 `ui.settingsTab = "world"`，
 * 以前 world 档里根本没有这一节，跳过去等于把设置页的可见小节藏空。
 * 现在 world 档真的有一节，这里放两个总开关 + 一个去素材页挑图的入口。
 */
function memeSettingsCard(world) {
  const section = settingsSection(
    "表情包",
    "她能不能发表情包、要不要自己收图。挑图、清洗和额度在「素材 → 表情包」里。",
    "总开关关掉后聊天里不会出现表情包动作；已经收的图和记录都不会被删。",
  );
  if (!world.meme) world.meme = {};
  const meme = world.meme;
  section._fields.appendChild(
    checkboxField(
      "打开表情包",
      meme.enabled !== false,
      (value) => {
        meme.enabled = value;
        memeMasterField();
        memeMasterBox();
      },
      { hint: "关掉之后聊天里不会出现表情包动作；已收的图与记录都不会被删除。" },
    ),
  );
  // 收图没有"看到就全收"这一档（用户 2026-10-29 拍板）：开关与字段一起删了，
  // 收图只有一条路——「收图与评审」里攒池、拼图、通过才收藏。
  const actions = el("div", "row-item");
  const jump = el("button", "small", "去素材页挑图");
  jump.type = "button";
  jump.addEventListener("click", () => {
    showTab("materials");
    showMaterialPane("meme");
  });
  actions.appendChild(jump);
  section._fields.appendChild(actions);
  return section;
}

/* --- Agent 预设与插件工坊三档共享辅助（顶层作用域，供设置页与 Agent 页共用） --- */
const PLUGIN_FORGE_MODES = [
  ["off", "关闭（不写也不装插件）"],
  ["draft", "仅生成草稿（人工在 Agent 页审阅后安装）"],
  ["auto", "允许自动安装（高风险：直接装入 AstrBot 生效）"],
];

function pluginForgeModeOf(agent) {
  const a = agent || {};
  if (a.plugin_forge_risk_accepted && a.plugin_forge_enabled && a.plugin_forge_auto_install) {
    return "auto";
  }
  if (a.plugin_forge_risk_accepted && a.plugin_forge_enabled) {
    return "draft";
  }
  return "off";
}

function applyPluginForgeMode(agent, mode) {
  const a = agent || {};
  if (mode === "auto") {
    a.plugin_forge_risk_accepted = true;
    a.plugin_forge_enabled = true;
    a.plugin_forge_auto_install = true;
  } else if (mode === "draft") {
    a.plugin_forge_risk_accepted = true;
    a.plugin_forge_enabled = true;
    a.plugin_forge_auto_install = false;
  } else {
    a.plugin_forge_risk_accepted = false;
    a.plugin_forge_enabled = false;
    a.plugin_forge_auto_install = false;
  }
}

const AGENT_PRESETS = {
  readonly: {
    label: "保守只读",
    hint: "仅允许查记录、查资料与提问，不生成/发文件，不改世界，不写代码。",
    forge: "off",
    values: {
      enabled: true,
      history_lookup_enabled: true,
      research_enabled: true,
      ask_user_enabled: true,
      inspect_capability_enabled: true,
      artifact_generation_enabled: false,
      file_send_enabled: false,
      world_edit_enabled: false,
      code_execution_enabled: false,
    },
  },
  standard: {
    label: "日常推荐",
    hint: "开放查资料、写发产物文件与世界/官方技能编辑，关闭跑代码与自动装插件。",
    forge: "off",
    values: {
      enabled: true,
      history_lookup_enabled: true,
      research_enabled: true,
      ask_user_enabled: true,
      inspect_capability_enabled: true,
      artifact_generation_enabled: true,
      file_send_enabled: true,
      world_edit_enabled: true,
      code_execution_enabled: false,
    },
  },
  power: {
    label: "开发放权",
    hint: "日常能力全部开启，并允许执行代码与生成插件草稿（需先确认风险）。",
    forge: "draft",
    confirm: true,
    values: {
      enabled: true,
      history_lookup_enabled: true,
      research_enabled: true,
      ask_user_enabled: true,
      inspect_capability_enabled: true,
      artifact_generation_enabled: true,
      file_send_enabled: true,
      world_edit_enabled: true,
      code_execution_enabled: true,
    },
  },
};

async function applyAgentPreset(agent, presetKey) {
  const preset = AGENT_PRESETS[presetKey];
  if (!preset || !agent) return false;
  if (preset.confirm) {
    const ok = await confirmDialog({
      title: `确定切换到「${preset.label}」吗？`,
      message: AGENT_FILE_POWER_WARNING,
      confirmText: "我明白风险，开启",
      danger: true,
    });
    if (!ok) return false;
  }
  Object.assign(agent, preset.values);
  applyPluginForgeMode(agent, preset.forge || "off");
  return true;
}

async function confirmPluginForgeChange(agent, nextMode, selectWrap) {
  const prevMode = pluginForgeModeOf(agent);
  if (nextMode !== "off" && prevMode === "off") {
    const ok = await confirmDialog({
      title: "确定要开启插件工坊吗？",
      message: AGENT_FILE_POWER_WARNING,
      confirmText: "我明白风险，开启",
      danger: true,
    });
    if (!ok) {
      const sel = selectWrap && selectWrap.querySelector("select");
      if (sel) sel.value = prevMode;
      return false;
    }
  }
  applyPluginForgeMode(agent, nextMode);
  markDirty();
  return true;
}

function renderSettings() {
  const world = ui.config.world;
  world.default_state = world.default_state || {};
  world.state_dynamics = world.state_dynamics || {};
  world.limits = world.limits || {};
  world.engagement = world.engagement || {};
  world.nickname_sync = world.nickname_sync || {};
  world.content_safety = world.content_safety || {};
  world.reply_style = world.reply_style || {};
  world.variation = world.variation || {};
  world.vision = world.vision || {};
  const form = $("settings-form");
  // **设置页任何一处改动都要算"有未保存的改动"**：过去只在少数控件（滑块、文本域、按钮组）
  // 里自己调 markDirty，普通复选框和数字框（"要不要开这个功能""等几分钟"）改完是哑的——
  // 按保存只回一句「没有要保存的改动」，看着像没生效。这里统一挂一次（innerHTML 清空不会
  // 影响 form 自身的监听），标 `[data-no-dirty]` 的控件除外（那种是纯展示用的小开关）。
  bindDirtyChange(form, "world");
  form.innerHTML = "";
  form.className = "form settings";

  /* --- 世界与生活 --- */
  const worldBase = settingsSection(
    "世界与生活",
    "世界名称、时区、世界规则；她的初始状态也在这里。",
    "世界规则每次对话都会带上，用一两句话说明「她在过自己的生活、不要解释设定」就够了。",
  );
  const worldFull = el("div", "full");
  worldFull.appendChild(
    textareaField("世界规则（全局提示词）", world.global_prompt || "", (value) => (world.global_prompt = value), {
      hint:
        "每次和她对话都会带上这段规则。用一两句话说明「她在过自己的生活、不要解释设定」就够了，不要写太长。",
      rows: 4,
    }),
  );
  worldBase._fields.appendChild(worldFull);
  worldBase._fields.appendChild(
    inputField("世界名称", world.name || "小世界", (value) => (world.name = value), {
      hint: "只用于展示。",
    }),
  );
  worldBase._fields.appendChild(
    inputField("时区", world.timezone || "Asia/Shanghai", (value) => (world.timezone = value), {
      hint: "日程按这个时区判断几点。系统缺少时区数据时自动退回本机时间。",
    }),
  );
  form.appendChild(worldBase);

  /* --- 她 / 他 / ta（人设）：构成"这个人"的设置都收在这一节 --- */
  world.persona = world.persona || { mode: "astrbot", text: "" };
  const personaSection = settingsSection(
    pronoun(),
    "构成这个人的东西都在这一节：称呼与名字、说话的样子（角色卡）、给打杂模型的摘要。",
    "标题跟着性别走，默认沿用 AstrBot 那份人格；想让她不随会话漂移就选「用这一份」。",
    "persona",
  );
  personaSection._fields.appendChild(
    pillsField(
      "性别",
      world.gender || "female",
      GENDERS,
      (value) => {
        world.gender = value;
        renderSettings();
        applyPronoun($("app"));
      },
      {
        hint:
          "决定文案里的称呼：女→她、男→他、塑料袋→ta。这一页的标题和界面文字都会跟着变。",
      },
    ),
  );
  personaSection._fields.appendChild(
    inputField("Bot 名称", world.bot_name || "", (value) => (world.bot_name = value), {
      hint:
        "互动动作文案里的 {bot} 会替换成这个名字，例如「（小鲸鱼抱了你一下）」。留空时先用群名片原名，再回落到「她」。",
      placeholder: "例如：小鲸鱼",
    }),
  );
  personaSection._fields.appendChild(
    selectField(
      "人设来源",
      world.persona.mode || "astrbot",
      [
        { key: "astrbot", label: "跟随 AstrBot（每个会话各自的人格）" },
        { key: "plugin", label: "用下面这一份（所有会话共用）" },
        { key: "append", label: "AstrBot 那份 + 下面这一份（接在后面）" },
      ],
      (value) => {
        world.persona.mode = value;
        renderSettings();
      },
      {
        hint: "「跟随 AstrBot」= 现在的行为：换会话 / 改组时她的人设可能跟着变。",
      },
    ),
  );
  const personaText = textareaField(
    "角色卡（她是谁）",
    world.persona.text || "",
    (value) => (world.persona.text = value),
    {
      rows: 12,
      hint: "她是谁、怎么说话、在意什么。留空时自动回落到 AstrBot 那份，避免人格设定丢失。",
      placeholder: "例如：你是……（身份、说话习惯、喜欢和讨厌的事）",
    },
  );
  // 角色卡是这一页最该先看的东西：让它独占一行，别跟别的字段挤在网格里
  personaText.classList.add("full");
  const personaImport = el("button", "small ghost", "从 AstrBot 导入当前人设");
  personaImport.type = "button";
  personaImport.title = "把 AstrBot 给这个会话选的人格抄进上面的框里，之后它就跟着预设走";
  personaImport.addEventListener("click", async () => {
    try {
      // 借白名单里第一条会话去问 AstrBot 现在用哪份人格（人格一般是全局的，
      // 但 AstrBot 是"按会话 / 配置文件"解析的，所以随便挑一条能读到的）
      const session = String((ui.sessions[0] || {}).session_id || "");
      const data = await apiGet("persona-source", { session });
      const text = String(data.text || "");
      if (!text.trim()) {
        toast("AstrBot 这个会话没读到人格，先在 AstrBot 里给这个会话选一份");
        return;
      }
      world.persona.text = text;
      world.persona.mode = "plugin";
      markDirty();
      renderSettings();
      toast(`已导入 ${data.chars || text.length} 字，点右上角「保存」后生效。`);
    } catch (error) {
      toast(error.message || "读取失败");
    }
  });
  personaText.appendChild(personaImport);
  personaSection._fields.appendChild(personaText);

  /* --- 优化人设：先体检、再逐条接受（绝不自动覆盖） --- */
  const reviewFull = el("div", "full");
  const reviewRow = el("div", "row");
  const reviewButton = el("button", "small primary", "优化人设…");
  reviewButton.type = "button";
  reviewButton.title = "让生成器模型先体检这份角色卡，再把改动一条条列出来给你挑";
  const evalButton = el("button", "small ghost", "生成测评剧本…");
  evalButton.type = "button";
  evalButton.title = "写一份考卷：同一份剧本跑不同模型，盲选哪版更像她（不会进提示词）";
  const historyButton = el("button", "small ghost", "改动历史…");
  historyButton.type = "button";
  historyButton.title = "改坏了随时翻回去：每次保存 / 应用预设 / 优化人设之前都留了一版";
  const reviewNote = el("span", "muted", "先体检，再给你逐条挑；只写你点过的那些");
  reviewRow.appendChild(reviewButton);
  reviewRow.appendChild(evalButton);
  reviewRow.appendChild(historyButton);
  reviewRow.appendChild(reviewNote);
  reviewFull.appendChild(reviewRow);
  personaSection._fields.appendChild(reviewFull);
  historyButton.addEventListener("click", () => openHistoryModal());

  evalButton.addEventListener("click", async () => {
    const sessionId = $("status-session") ? $("status-session").value : "";
    let data = {};
    evalButton.disabled = true;
    reviewNote.textContent = "出题中…（要调一次生成器模型）";
    try {
      data = await apiPost("eval-script", { session: sessionId, rounds: 20 });
    } catch (error) {
      reviewNote.textContent = error.message || "生成失败";
      evalButton.disabled = false;
      return;
    }
    evalButton.disabled = false;
    reviewNote.textContent = `出了 ${data.count} 轮题，确认后开跑`;
    openEvalModal(data.rounds || []);
  });

  reviewButton.addEventListener("click", async () => {
    const sessionId = $("status-session") ? $("status-session").value : "";
    let report = {};
    reviewButton.disabled = true;
    reviewNote.textContent = "体检中…（要调一次生成器模型）";
    try {
      report = await apiPost("persona/review", { session: sessionId });
    } catch (error) {
      reviewNote.textContent = error.message || "体检失败";
      reviewButton.disabled = false;
      return;
    }
    reviewButton.disabled = false;
    reviewNote.textContent = `原文 ${report.persona_chars} 字｜${report.length_hint || ""}`;

    const lines = [];
    if ((report.ok_points || []).length) {
      lines.push("已经写得好的：");
      report.ok_points.forEach((item) => lines.push(`· ${item}`));
    }
    (report.issues || []).forEach((item) => {
      lines.push(`【${item.level}／${item.kind}】${item.detail}`);
      if (item.quote) lines.push(`    原文：${item.quote}`);
    });
    (report.questions || []).forEach((item) => lines.push(`？${item}`));
    if (!report.rewrite.length && !report.add.length) {
      openFormDialog({
        title: "体检结果",
        hint: lines.join("\n") || "没发现问题。",
        fields: [],
        confirmText: "知道了",
        onSubmit: () => true,
      });
      return;
    }
    openReviewModal(report, lines);
  });


  /* --- 声音样例：页面上只放"已采用"，候选池挪进弹窗 --- */
  const sampleFull = el("div", "full");
  sampleFull.appendChild(fieldHead("声音样例"));
  sampleFull.appendChild(
    el(
      "p",
      "muted",
      "只有下面这份「已采用」会进提示词（每轮抽 2~3 条相关的；一条都没有时整段不出现）。"
        + "候选先攒在弹窗里，挑中的才挪进来；每条都能改文字、换场景。",
    ),
  );
  const sampleList = el("div", "sample-list");
  sampleFull.appendChild(sampleList);
  const candidateRow = el("div", "row");
  const candidateOpen = el("button", "small primary", "挑选候选…");
  candidateOpen.type = "button";
  candidateOpen.title = "候选池：生成出来的、从聊天里挑出来的句子都先攒在这里";
  const candidateGenerate = el("button", "small primary", "生成候选…");
  candidateGenerate.type = "button";
  const candidateFromChat = el("button", "small", "从近期聊天挑");
  candidateFromChat.type = "button";
  candidateRow.appendChild(candidateOpen);
  candidateRow.appendChild(candidateGenerate);
  candidateRow.appendChild(candidateFromChat);
  const candidateNote = el("span", "muted", "");
  candidateRow.appendChild(candidateNote);
  sampleFull.appendChild(candidateRow);
  const sampleNote = el("span", "muted", "");
  sampleFull.appendChild(sampleNote);
  personaSection._fields.appendChild(sampleFull);

  ui.voiceSamples = [];
  ui.voiceCandidates = [];
  ui.voiceScenes = [];
  ui.voiceMax = 12;
  ui.voiceCandidatesMax = 80;
  const voicePicked = new Set();

  function voiceSceneLabel(scene) {
    const hit = ui.voiceScenes.find((one) => one.id === scene);
    return hit ? String(hit.label).split("：")[0] : "";
  }

  function renderVoiceSummary() {
    candidateNote.textContent =
      `候选池 ${ui.voiceCandidates.length}/${ui.voiceCandidatesMax} 条`;
  }

  /** 候选池弹窗：勾选要采用的，✕ 从候选里删掉。 */
  function openCandidatePicker() {
    openCustomDialog({
      title: "候选池",
      hint: "勾中的会加进「已采用」；✕ 是从候选里删掉。候选池里的句子不进提示词。",
      confirmText: "采用选中",
      build: (body) => {
        const list = el("div", "sample-list");
        body.appendChild(list);
        const foot = el("div", "row");
        const note = el("span", "muted", "");
        const clear = el("button", "small ghost", "清空候选池");
        clear.type = "button";
        clear.addEventListener("click", async () => {
          if (!ui.voiceCandidates.length) return;
          const yes = await confirmDialog({
            title: "清空候选池",
            message: `确定要删掉全部 ${ui.voiceCandidates.length} 条候选吗？（已采用的不受影响）`,
            confirmText: "清空",
          });
          if (!yes) return;
          ui.voiceCandidates = [];
          voicePicked.clear();
          persistVoiceSamples();
          draw();
        });
        foot.appendChild(clear);
        foot.appendChild(note);
        body.appendChild(foot);

        function draw() {
          list.innerHTML = "";
          if (!ui.voiceCandidates.length) {
            list.appendChild(
              el(
                "p",
                "muted",
                "还没有候选。关掉这个弹窗，用「生成候选」让她按场景说几句，" +
                  "或者「从近期聊天挑」翻她自己说过的话。",
              ),
            );
          }
          ui.voiceCandidates.forEach((item) => {
            const row = el("div", "sample-item");
            const head = el("div", "sample-item-head");
            const box = document.createElement("input");
            box.type = "checkbox";
            box.checked = voicePicked.has(item.id);
            box.addEventListener("change", () => {
              if (box.checked) voicePicked.add(item.id);
              else voicePicked.delete(item.id);
              draw();
            });
            head.appendChild(box);
            const label = voiceSceneLabel(item.scene);
            if (label) head.appendChild(el("span", "tag", label));
            if (item.source === "chat") head.appendChild(el("span", "tag", "来自聊天"));
            const del = el("button", "icon-btn", "✕");
            del.type = "button";
            del.title = "从候选里删掉这一条";
            del.addEventListener("click", () => {
              ui.voiceCandidates = ui.voiceCandidates.filter((one) => one !== item);
              voicePicked.delete(item.id);
              persistVoiceSamples();
              draw();
            });
            head.appendChild(del);
            row.appendChild(head);
            row.appendChild(el("div", "sample-item-text", item.text));
            if (item.context) {
              row.appendChild(el("div", "muted", `当时对方说：${item.context}`));
            }
            list.appendChild(row);
          });
          note.textContent =
            `${ui.voiceCandidates.length}/${ui.voiceCandidatesMax} 条` +
            (voicePicked.size ? `，选了 ${voicePicked.size} 条` : "");
        }
        draw();
      },
      onSubmit: async () => {
        const picked = ui.voiceCandidates.filter((item) => voicePicked.has(item.id));
        if (!picked.length) {
          $("dialog-error").textContent = "先勾几条要采用的";
          return false;
        }
        const room = Math.max(0, ui.voiceMax - ui.voiceSamples.length);
        if (picked.length > room) {
          $("dialog-error").textContent = `样例库最多 ${ui.voiceMax} 条，还能再加 ${room} 条`;
          return false;
        }
        adoptCandidates(picked);
        persistVoiceSamples();
        toast(`已采用 ${picked.length} 条，点右上角「保存」后生效。`);
        return true;
      },
    });
  }

  function adoptCandidates(picked) {
    picked.forEach((item) => {
      ui.voiceSamples.push({
        id: `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`,
        scene: item.scene || "",
        label: item.label || "",
        move: item.move || "",
        text: item.text,
        source: item.source || "model",
      });
    });
    const takenIds = new Set(picked.map((item) => item.id));
    ui.voiceCandidates = ui.voiceCandidates.filter((one) => !takenIds.has(one.id));
    voicePicked.clear();
  }

  /** 改一条已采用的样例：文字 / 场景 / 动作说明。 */
  function editVoiceSample(item) {
    openFormDialog({
      title: "编辑样例",
      hint: "这一句会作为她的口吻样本，宁缺毋滥；不宜写成指定她照说的台词。",
      fields: [
        { key: "text", label: "内容", type: "textarea", rows: 3, value: item.text || "" },
        {
          key: "scene",
          label: "场景（决定什么时候抽到它）",
          type: "select",
          value: item.scene || "",
          options: [
            { value: "", label: "不限（任何时候都可能抽到）" },
            ...ui.voiceScenes.map((one) => ({ value: one.id, label: one.label })),
          ],
        },
        {
          key: "move",
          label: "动作说明（可留空）",
          type: "text",
          value: item.move || "",
          placeholder: "例如：把脸埋进抱枕里",
        },
      ],
      confirmText: "保存",
      onSubmit: async (values) => {
        const text = String(values.text || "").trim();
        if (!text) {
          $("dialog-error").textContent = "内容不能为空";
          return false;
        }
        item.text = text.slice(0, 120);
        item.scene = String(values.scene || "");
        item.move = String(values.move || "").trim().slice(0, 20);
        item.source = item.source || "model";
        persistVoiceSamples();
        toast("已修改，点右上角「保存」后生效。");
        return true;
      },
    });
  }

  function renderVoiceSamples() {
    sampleList.innerHTML = "";
    if (!ui.voiceSamples.length) {
      sampleList.appendChild(
        el("p", "muted", "还没有样例。点上面的「挑选候选…」选几条「采用」，它们才会进提示词。"),
      );
    }
    ui.voiceSamples.forEach((item) => {
      const row = el("div", "sample-item");
      const head = el("div", "sample-item-head");
      const label = voiceSceneLabel(item.scene) || item.label || "样例";
      head.appendChild(el("span", "tag", String(label).split("：")[0]));
      if (item.move) head.appendChild(el("span", "muted", item.move));
      const edit = el("button", "icon-btn", "✎");
      edit.type = "button";
      edit.title = "改这一条的文案 / 场景 / 动作说明";
      edit.addEventListener("click", () => editVoiceSample(item));
      head.appendChild(edit);
      const del = el("button", "icon-btn", "✕");
      del.type = "button";
      del.title = "删掉这一条";
      del.addEventListener("click", () => {
        ui.voiceSamples = ui.voiceSamples.filter((one) => one !== item);
        persistVoiceSamples();
        renderVoiceSamples();
      });
      head.appendChild(del);
      row.appendChild(head);
      row.appendChild(el("div", "sample-item-text", item.text));
      sampleList.appendChild(row);
    });
    sampleNote.textContent = `${ui.voiceSamples.length}/${ui.voiceMax} 条`;
    renderVoiceSummary();
  }

  /**
   * 样例和候选池跟着**设置页那份内存配置**走，和别的字段一样：改完标脏，点保存才落盘。
   *
   * 以前这里直接调 `voice-samples/save` 写盘，编辑器的内存却不知道——随后点右上角
   * 「保存」就把旧的那份覆盖回去了，于是"挑完候选一保存就没了"。
   */
  function persistVoiceSamples() {
    world.persona = world.persona || {};
    world.persona.samples = ui.voiceSamples;
    world.persona.sample_candidates = ui.voiceCandidates;
    markDirty();
  }

  function pushCandidates(items, source) {
    const seen = new Set(ui.voiceCandidates.map((one) => String(one.text || "")));
    (items || []).forEach((item) => {
      const text = String(item.text || "").trim();
      if (!text || seen.has(text)) return;
      seen.add(text);
      ui.voiceCandidates.push({
        id: `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`,
        scene: item.scene || "",
        label: item.label || "",
        move: item.move || "",
        text,
        context: item.context || "",
        source: item.source || source,
      });
    });
    const over = ui.voiceCandidates.length - ui.voiceCandidatesMax;
    if (over > 0) ui.voiceCandidates = ui.voiceCandidates.slice(over);
    renderVoiceSummary();
  }

  async function generateVoiceSamples() {
    const sessionId = $("status-session") ? $("status-session").value : "";
    if (!sessionId) {
      toast("先在「实时状态」里选一个会话（她要拿这个会话的角色卡去写）");
      return;
    }
    let added = 0;
    // 生成要调一次模型，几秒到几十秒：**弹窗等生成完再关**，
    // 出错也留在弹窗里显示（渲染在 #dialog-error），不然看着就是"点了没反应"。
    await openFormDialog({
      title: "生成声音样例",
      hint: "选择若干场景，每个场景生成三条不同说法。结果先放入候选池，可再逐条挑选。",
      fields: [
        {
          key: "scenes",
          label: "场景",
          type: "checkboxes",
          value: ["daily", "tease", "snap", "ignored", "boundary", "night"].filter(
            (key) => ui.voiceScenes.some((one) => one.id === key),
          ),
          options: ui.voiceScenes.map((one) => ({ value: one.id, label: one.label })),
        },
      ],
      confirmText: "生成",
      onSubmit: async (values) => {
        if (!(values.scenes || []).length) {
          const box = $("dialog-error");
          if (box) box.textContent = "至少选一个场景";
          return false;
        }
        const restore = busyButton($("dialog-ok"), "生成中…（要调一次生成模型）");
        try {
          const data = await apiPost("voice-samples/generate", {
            session: sessionId,
            scenes: values.scenes,
            // 同上：拿编辑器里这份角色卡（向导里可能还没保存）
            persona: ((ui.config.world || {}).persona || {}).text || "",
          });
          const items = [];
          (data.scenes || []).forEach((group) => {
            (group.candidates || []).forEach((cand) => {
              items.push({
                text: cand.text,
                move: cand.move || "",
                scene: group.scene,
                label: group.label,
                source: "model",
              });
            });
          });
          if (!items.length) {
            throw new Error("模型没给出可用的候选，可以再点一次，或者换个「内容生成模型」");
          }
          pushCandidates(items, "model");
          persistVoiceSamples();
          added = items.length;
          return true;
        } finally {
          restore();
        }
      },
    });
    if (added) {
      toast(`候选池新增 ${added} 条，可在「候选池」中挑选，点右上角「保存」后生效。`);
    }
  }

  async function pickCandidatesFromChat() {
    const sessionId = $("status-session") ? $("status-session").value : "";
    if (!sessionId) {
      toast("先在状态页选一个会话");
      return;
    }
    const restore = busyButton(candidateFromChat, "翻聊天记录…");
    let data = {};
    try {
      data = await apiPost("voice-samples/from-chat", { session: sessionId, limit: 12 });
    } catch (error) {
      restore();
      toast(error.message || "挑不出来");
      return;
    }
    restore();
    const found = data.candidates || [];
    if (!found.length) {
      toast(data.note || "这段时间没挑出合适的");
      return;
    }
    pushCandidates(found, "chat");
    persistVoiceSamples();
    toast(`已从聊天中挑出 ${found.length} 条候选，点右上角「保存」后生效。`);
  }

  candidateGenerate.addEventListener("click", generateVoiceSamples);
  candidateFromChat.addEventListener("click", pickCandidatesFromChat);
  candidateOpen.addEventListener("click", openCandidatePicker);
  // 向导要用同一套流程：生成的结果一样进候选池（走内存，点保存才落盘）
  ui.generateVoiceSamples = generateVoiceSamples;

  /**
   * 样例与候选池以**编辑器内存里的配置**为准（跟别的设置一样，点保存才落盘）；
   * 接口只用来拿"有哪些场景 / 上限多少"这类只读信息。
   */
  async function loadVoiceSamples() {
    const persona = world.persona || (world.persona = {});
    ui.voiceSamples = Array.isArray(persona.samples) ? persona.samples : [];
    ui.voiceCandidates = Array.isArray(persona.sample_candidates)
      ? persona.sample_candidates
      : [];
    renderVoiceSamples();
    try {
      const data = await apiGet("voice-samples");
      ui.voiceScenes = data.scenes || [];
      ui.voiceMax = Number(data.max || 12);
      ui.voiceCandidatesMax = Number(data.candidates_max || 80);
      renderVoiceSummary();
    } catch (error) {
      sampleNote.textContent = `读取失败：${error.message || error}`;
    }
  }
  loadVoiceSamples();

  form.appendChild(personaSection);

  /* --- 她的基础状态 --- */
  const stateSection = settingsSection(
    "她的初始状态",
    "刚启用插件时她的状态（0~1，0.5 是中间值）。",
    "数值会随时间自然变化，这里只决定起点。",
  );
  ATTRS.forEach((attr) => {
    stateSection._fields.appendChild(
      inputField(
        attr.label,
        num(world.default_state[attr.key], 0.5),
        (value) => (world.default_state[attr.key] = num(value, 0.5)),
        { hint: attr.hint, type: "number", step: "0.05", min: 0, max: 1 },
      ),
    );
  });
  stateSection._fields.appendChild(
    inputField("初始心情", world.default_state.mood || "平静", (value) => (world.default_state.mood = value), {
      hint: "会随数值变化自动推导出心情，这里只是起点。",
    }),
  );
  // 初始状态归「世界与生活」，不再留在人设页
  if (worldBase && worldBase.parentElement === form) {
    worldBase.insertAdjacentElement("afterend", stateSection);
  } else {
    form.appendChild(stateSection);
  }

  /* --- 她的本事（能力值） --- */
  const abilitySection = settingsSection(
    "她的本事（能力值）",
    "体力 / 智力 / 灵巧 / 心性：她遇上事时用来判断「这件事她做得到吗」，0~1。",
    "这四项是慢变量：只由事件结果改变，睡一觉不会回来。" +
      "精力管「今天累不累」，能力值管「她平时是什么底子」。",
  );
  const abilityFull = el("div", "full");
  abilityFull.appendChild(
    checkboxField(
      "启用能力值",
      world.abilities.enabled !== false,
      (value) => (world.abilities.enabled = value),
      { hint: "关闭后判定一律用固定值，能力值不变、也不写进提示词。" },
    ),
  );
  abilitySection._fields.appendChild(abilityFull);
  [
    ["stamina", "体力", "力气活、熬夜、跑腿"],
    ["wits", "智力", "想办法、应付复杂局面"],
    ["dexterity", "灵巧", "手工、做饭、手稳不稳"],
    ["composure", "心性", "扛压力、忍住不炸"],
  ].forEach(([key, label, hint]) => {
    abilitySection._fields.appendChild(
      inputField(
        label,
        world.abilities[key] ?? 0.6,
        (value) => (world.abilities[key] = Number(value) || 0),
        { hint: `${hint}。新会话从这个值开始，0~1。`, type: "number", min: "0.05", max: "1", step: "0.05" },
      ),
    );
  });
  abilitySection._fields.appendChild(
    inputField(
      "单次变化上限",
      world.abilities.step_limit ?? 0.05,
      (value) => (world.abilities.step_limit = Number(value) || 0),
      { hint: "一件事最多让某项能力值变化多少，默认 0.05。防止一件事就让她脱胎换骨。", type: "number", min: "0.01", max: "0.2", step: "0.01" },
    ),
  );
  abilitySection._fields.appendChild(
    inputField(
      "每日变化上限",
      world.abilities.daily_limit ?? 0.1,
      (value) => (world.abilities.daily_limit = Number(value) || 0),
      { hint: "同一项一天里累计最多变化多少，默认 0.1。数值膨胀是这类系统最容易崩的地方。", type: "number", min: "0.01", max: "1", step: "0.01" },
    ),
  );
  abilitySection._fields.appendChild(
    checkboxField(
      "失败涨经验",
      world.abilities.fail_growth !== false,
      (value) => (world.abilities.fail_growth = value),
      { hint: "失败比成功更容易长能力值——这是「失败了还能再试」的依据，不是靠文案鼓励。", },
    ),
  );
  form.appendChild(abilitySection);

  /* --- 状态变化速度 --- */
  const dynamics = settingsSection(
    "状态变化速度",
    "数值每分钟变化多少。默认值下，精力大约 11 小时掉到 0，孤独大约 20 小时涨满，心潮大约 50 分钟回落干净；"
      + "好奇心过了 0.7 之后涨得越来越慢，不会一路顶死在满值。",
    "觉得她太爱睡觉就调小精力衰减；觉得她太黏人就调小孤独增长；觉得她老跑去上网查东西就调小好奇增长。",
  );
  // 边界按字段语义给，不搞一刀切：变化速度（每分钟/每小时涨落多少）封到 0.5，
  // 比率与阈值（0~1 之间才有意义的那几个）封到 1；越界值写不进去，省得一个手滑
  // 把「每分钟涨 3 点」存下来——那会让她一分钟内从平静冲到满值。
  [
    ["energy_decay_per_min", "精力衰减/分钟", "越大越容易累", 0, 0.5],
    ["loneliness_growth_per_min", "孤独增长/分钟", "越大越容易想找人", 0, 0.5],
    ["curiosity_growth_per_min", "好奇增长/分钟", "越大越想上网查东西", 0, 0.5],
    ["affect_decay_per_min", "心潮回落/分钟", "越大情绪平复得越快（默认 0.02 ≈ 50 分钟从满值回到平静）", 0, 0.5],
    ["valence_decay_per_min", "效价回落/分钟", "越大心情平复得越快（默认 0.014 ≈ 50 分钟回落一半）", 0, 0.5],
    ["chat_valence_cap", "聊天单轮最多推动效价", "一轮聊天最多让心情变化多少。调大她会因为几句夸奖就明显开心；默认 0.05 偏向「心情靠经历，不靠嘴甜」", 0, 1],
    ["chat_valence_daily_cap", "聊天每天最多推动效价", "日常聊天一天最多把心情推多少（正负各算一份）。填 0 = 不限制；日常陪伴改的是好感度，不是心情的量程", 0, 1],
    ["boredom_growth_per_min", "无聊增长/分钟", "越大越想换地方", 0, 0.5],
    ["sleep_energy_recovery_per_min", "睡觉恢复精力/分钟", "越大睡一觉回得越多", 0, 0.5],
    ["nap_energy_recovery_per_min", "小睡恢复精力/分钟", "小睡时的恢复速度", 0, 0.5],
    ["sleep_curiosity_decay_per_min", "睡觉时好奇回落/分钟", "睡一觉把昨天攒的好奇放下（默认 0.0012 ≈ 整觉降 0.58）", 0, 0.5],
    ["sleep_curiosity_floor", "睡醒时最低的好奇", "睡一觉最多把好奇心压到这儿：醒来还是会对新鲜事感兴趣", 0, 1],
    ["atmosphere_multiplier", "地点氛围影响强度", "0 表示地点氛围完全不影响数值", 0, 1],
    ["desire_growth_per_min", "欲求增长/分钟", "越大越想要人碰：默认约三天攒满；累着或心情差时涨得更慢", 0, 0.5],
    ["desire_relief", "被亲近一次降多少", "再乘动作自己的「亲密程度」：抱一下比拍拍肩解渴", 0, 0.5],
    ["desire_tease", "被撩一下涨多少", "只是嘴上撩、没真碰到：再乘关系亲疏，越亲近越管用", 0, 0.5],
    ["desire_sleep_fall_per_hour", "睡觉时欲求回落/小时", "睡一觉起来没那么憋", 0, 0.5],
    ["desire_wake_keep", "睡醒时保留多少", "0~1，睡醒后欲求乘这个系数", 0, 1],
    ["desire_soft_top", "欲求涨到多少后减半", "过了这条线涨速减半，免得一直吊在顶上", 0, 1],
  ].forEach(([key, label, hint, low, high]) => {
    dynamics._fields.appendChild(
      inputField(label, num(world.state_dynamics[key]), (value) => (world.state_dynamics[key] = num(value)), {
        hint,
        type: "number",
        min: low,
        max: high,
        step: "0.0001",
      }),
    );
  });
  dynamics._fields.appendChild(el("div", "sub-title", "今天的基调"));
  dynamics._fields.appendChild(
    checkboxField(
      "每天掷一次今天的基调",
      world.state_dynamics.daily_mood_enabled !== false,
      (value) => {
        world.state_dynamics.daily_mood_enabled = value;
      },
      {
        hint: "每天掷一次：懒散 / 活跃 / 黏人 / 想独处 / 说不上来。只改数值涨落快慢，不改性格。",
      },
    ),
  );
  dynamics._fields.appendChild(
    inputField(
      "基调的作用强度",
      num(world.state_dynamics.daily_mood_strength, 1),
      (value) => (world.state_dynamics.daily_mood_strength = num(value, 1)),
      {
        hint: "0~1。0 = 照样掷、也照样显示，但完全不影响数值；1 = 全量生效。",
        type: "number",
        min: "0",
        max: "1",
        step: "0.1",
      },
    ),
  );
  form.appendChild(dynamics);

  /* --- 说话频率 --- */
  const knobs = settingsSection(
    "性格与习惯",
    "她主动找你的频率、群里接话的意愿、一次说几句、私聊里粘不粘人。",
    "先选一个整体感觉，想细调再打开完整面板。这里改的是全局配置，所有会话共用。",
  );
  knobs._fields.appendChild(handfeelCard(world));
  form.appendChild(knobs);

  const limits = settingsSection(
    "说话频率与预算",
    "控制她多久主动说一次话、每次最多说几句，以及大模型的调用预算。",
    "空群里最容易出问题的就是「自言自语刷屏」，这里的上限就是干这个用的。",
  );
  // 每一项都要有下限和上限（用户 m00001：以前只有 type=number，能填 -5 或 99999）。
  // 口径：次数类一律 0~200（后端把每小时上限当"别刷屏"的闸门，再大就等于没设）；
  // 秒数类的最大档是「一天」= 86400，够表示"基本不限"，又不至于写成天文数字。
  [
    ["max_autonomous_per_hour", "每小时最多自主行动次数", "包括主动搭话、去搜索、换地方", 200],
    ["max_share_per_hour", "每小时最多分享次数", "「分享见闻」这类动作的上限", 200],
    [
      "max_replies_per_hour",
      "每小时最多被动回复次数",
      "被 @ 到 / 私聊 / 明确对她说时给的回复；超过之后这一条不回（仍然由本插件接管，不落回主人格）。默认 200，填 0 = 完全不限制",
      200,
    ],
    ["max_messages_per_say", "每次最多说几句", "一次回复拆成几条消息发送", 200],
    ["max_actions_per_message", "一次最多执行几个动作", "一条消息里允许的动作数量", 200],
    [
      "reply_round_budget_seconds",
      "一次回复的总时限（秒）",
      "从等安静期开始算：到点就不再为刚到的消息重来一版，手上这版照发。默认 120，0 = 不限",
      86400,
    ],
    ["plan_valid_duration", "计划有效期（秒）", "一次 LLM 计划覆盖多长时间，默认 1800（30 分钟）", 86400],
    ["max_action_chain_depth", "动作链最大深度", "防止动作套动作无限循环", 200],
    ["llm_plan_min_interval_seconds", "问计划的间隔（秒）", "两次「问大模型要计划」之间至少隔多久，默认 900", 86400],
    ["max_llm_plan_per_hour", "每小时最多计划决策次数", "降低 token 消耗", 200],
    ["max_llm_text_per_hour", "每小时最多生成发言次数", "超出后她这一轮保持安静（不会再退到一句写死的通用台词）", 200],
    [
      "max_arrival_decisions_per_hour",
      "每小时最多抵达决策次数",
      "她走到一个新地方后立刻做一次决策的上限；这类决策不占自主行动额度，单独限流",
      200,
    ],
    [
      "max_tool_param_per_hour",
      "每小时最多补全工具参数次数",
      "「把意图翻译成工具参数」的辅助模型调用上限，超出后这类动作会跳过",
      200,
    ],
    ["forced_plan_min_interval_seconds", "极端保护最短间隔（秒）", "强制睡觉/强制找人这类兜底行为的最小间隔", 86400],
  ].forEach(([key, label, hint, high]) => {
    limits._fields.appendChild(
      inputField(label, num(world.limits[key]), (value) => (world.limits[key] = num(value)), {
        hint,
        type: "number",
        min: 0,
        max: high,
        step: "1",
      }),
    );
  });
  form.appendChild(limits);

  /* --- 说话节奏 --- */
  const style = settingsSection(
    "说话节奏",
    "她一句一句发消息时的停顿，以及「最近话太密」的判定。",
    "群聊分段回复若同时出现，容易被看出是程序生成；按字数延迟更接近真人打字的节奏。",
  );
  style._fields.appendChild(
    checkboxField(
      "让心情影响这一轮的说话形态",
      world.style_injection !== false,
      (value) => (world.style_injection = value),
      {
        hint: "开启后提示词多一段「这一轮的表达方式」：由心潮 × 效价决定条数、长度与是否用动作代替说话。",
      },
    ),
  );
  style._fields.appendChild(
    checkboxField(
      "分段回复之间模拟打字停顿",
      world.reply_style.typing_delay_enabled !== false,
      (value) => (world.reply_style.typing_delay_enabled = value),
      {
        hint:
          "她一次说好几句时，两条之间会按上一句的字数等一会儿再发。关掉就是几条消息一起冒出来。",
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "每个字停顿（秒）",
      num(world.reply_style.typing_delay_per_char, 0.16),
      (value) => (world.reply_style.typing_delay_per_char = num(value, 0.16)),
      {
        hint: "默认 0.03 秒/字：一句话 20 个字大概等 0.6 秒。",
        type: "number",
        step: "0.005",
        min: 0,
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "单条最多停顿（秒）",
      num(world.reply_style.typing_delay_max, 5),
      (value) => (world.reply_style.typing_delay_max = num(value, 5)),
      {
        hint: "上限。长句子不会一直等下去，默认 2.5 秒。",
        type: "number",
        step: "0.5",
        min: 0,
      },
    ),
  );
  // 引用档位已经去掉（用户 m09933）：不默认引用，只有她自己在说那句话时
  // 写了方括号编号才引用，所以这里没有开关可调了。
  style._fields.appendChild(
    checkboxField(
      "新消息打断还没回完的回复",
      world.reply_style.interrupt_pending !== false,
      (value) => (world.reply_style.interrupt_pending = value),
      {
        hint: "生成回复期间又来新消息：本次生成作废并重来，新消息仍能带上未回复的那几条。",
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "回答前先等几秒（安静期）",
      world.reply_style.merge_wait_seconds ?? 5,
      (value) => (world.reply_style.merge_wait_seconds = num(value, 5)),
      {
        hint:
          "收到消息先等这么久再开口：有新消息就重新计时，连着打字就等他说完一起回。" +
          "0 = 立即回答。",
        type: "number",
        step: "0.5",
        min: 0,
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "安静期最长等多久（秒）",
      world.reply_style.merge_wait_max_seconds ?? 30,
      (value) => (world.reply_style.merge_wait_max_seconds = num(value, 30)),
      {
        hint: "一直有新消息时也不会等超过这么久，免得永远不开口。",
        type: "number",
        step: "1",
        min: 0,
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "群里 @ 她时先等几秒",
      num(world.reply_style.mention_wait_seconds, 3),
      (value) => (world.reply_style.mention_wait_seconds = num(value, 3)),
      {
        hint:
          "群里真的 @ 了她时用的安静期，比上面那项短：" +
          "要留出对方把一句打完的时间。0 = 收到就答。",
        type: "number",
        step: "0.5",
        min: 0,
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "@ 时最多等几秒",
      num(world.reply_style.mention_wait_max_seconds, 10),
      (value) => (world.reply_style.mention_wait_max_seconds = num(value, 10)),
      {
        hint: "对方一直补话时，@ 这一轮的硬顶。0 = 只按上面那一项等，不再延长。",
        type: "number",
        step: "1",
        min: 0,
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "说话密度统计窗口（分钟）",
      num(world.reply_style.dense_window_minutes, 10),
      (value) => (world.reply_style.dense_window_minutes = num(value, 10)),
      {
        hint: "统计「她最近说了多少句」的时间范围。",
        type: "number",
        min: 1,
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "窗口内说几句算太密",
      num(world.reply_style.dense_max_lines, 4),
      (value) => (world.reply_style.dense_max_lines = num(value, 4)),
      {
        hint:
          "超过这个句数，提示词里会提醒她「这轮少说话、多做动作」。她仍然可以开口，只是会被提示收敛。",
        type: "number",
        min: 1,
      },
    ),
  );
  style._fields.appendChild(el("div", "sub-title", "随机打错字与自纠"));
  style._fields.appendChild(
    checkboxField(
      "开启随机打错字并直接发正字",
      world.reply_style.typo_enabled !== false,
      (value) => (world.reply_style.typo_enabled = value),
      {
        hint: "按概率把消息里某个常见字换成错字，再立刻补发正字，并写入聊天记录。",
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "平时打错字概率",
      num(world.reply_style.typo_base_probability, 0.03),
      (value) => (world.reply_style.typo_base_probability = num(value, 0.03)),
      {
        hint: "日常状态下每轮触发随机打错字的概率（0~1，默认 0.03）。",
        type: "number",
        min: 0,
        max: 1,
        step: "0.01",
      },
    ),
  );
  style._fields.appendChild(
    inputField(
      "激动时打错字概率",
      num(world.reply_style.typo_high_arousal_probability, 0.08),
      (value) => (world.reply_style.typo_high_arousal_probability = num(value, 0.08)),
      {
        hint: "心潮较高（>=0.7）时的错字概率（0~1，默认 0.08）。",
        type: "number",
        min: 0,
        max: 1,
        step: "0.01",
      },
    ),
  );
  form.appendChild(style);

  /* --- 追问 --- */
  world.follow_up = world.follow_up || {};
  const followUp = settingsSection(
    "追问",
    "她问完在等你回话，隔几分钟没人接就再问一句。",
    "要不要等由模型自己写在回话里（不再按问号猜）；到点时它还会再看一眼——" +
      "把已经过了多久、追过几次都告诉它，由它判断还值不值得等。你回话、或它觉得不用等了，等待就取消。" +
      "默认等 10 分钟、最多问 1 次。",
    "follow_up",
  );
  followUp._fields.appendChild(
    checkboxField(
      "她问完没回音时追一句",
      world.follow_up.enabled !== false,
      (value) => (world.follow_up.enabled = value),
      {
        hint: "关掉就是问完不管：没人接她也不催。",
      },
    ),
  );
  followUp._fields.appendChild(
    inputField(
      "等多久没回就追（分钟）",
      num(world.follow_up.wait_minutes, 10),
      (value) => (world.follow_up.wait_minutes = num(value, 10)),
      {
        hint: "从她说出那句话算起。太短像是在催，太长她自己也忘了。",
        type: "number",
        min: 0.5,
        step: "0.5",
      },
    ),
  );
  followUp._fields.appendChild(
    inputField(
      "最多追几次",
      num(world.follow_up.max_times, 1),
      (value) => (world.follow_up.max_times = num(value, 1)),
      {
        hint: "追满这么多次还没人接，这件事她就放下了。",
        type: "number",
        min: 1,
        max: 5,
        step: "1",
      },
    ),
  );
  form.appendChild(followUp);

  /* --- 私聊 --- */
  world.profile = world.profile || {};
  const dm = settingsSection(
    "私聊",
    "她想跟某个人单独说两句时，可以直接去私聊，不用你先把它加进会话列表。",
    "以前她只能对「会话页里配好的地方」说话，所以「去私聊一个新朋友」永远发不出去——" +
      "模型写了目标也被解析回当前会话。现在通讯录里有过往来的人都能作为落点：" +
      "已配好的私聊直接用，没配过的按平台拼一个（例如 mika:FriendMessage:12345）。" +
      "拼错、或者平台不让陌生人私聊时会发送失败——那种情况她会在**原会话**说一句" +
      "「刚才想跟 X 单独说两句，消息没发出去」，不会静默。",
    "dm",
  );
  dm._fields.appendChild(
    checkboxField(
      "允许她主动私聊没配过的人",
      world.profile.dm_send_enabled !== false,
      (value) => (world.profile.dm_send_enabled = !!value),
      {
        hint: "关掉就只对会话页里配好的地方说话（老行为）。",
      },
    ),
  );
  dm._fields.appendChild(
    inputField(
      "每天最多主动私聊几次",
      num(world.profile.dm_daily_max, 3),
      (value) => (world.profile.dm_daily_max = num(value, 3)),
      {
        hint: "防止她一高兴挨个敲人；只算新开的私聊，回话不算。",
        type: "number",
        min: 0,
        max: 20,
        step: "1",
      },
    ),
  );
  dm._fields.appendChild(
    inputField(
      "私聊会话 id 怎么写",
      String(world.profile.dm_session_template || ""),
      (value) => (world.profile.dm_session_template = String(value || "").trim()),
      {
        hint: "留空按当前平台自动拼；平台特殊就写模板，用 {user} 代表对方号码。",
        placeholder: "例如 aiocqhttp:FriendMessage:{user}",
      },
    ),
  );
  form.appendChild(dm);

  /* --- 表达变奏 --- */
  world.variation = world.variation || {};
  const variation = settingsSection(
    "表达变奏",
    "同一件事换个说法：偶尔俏皮一点、干巴巴一点，或者故意把话说小。",
    "默认开着。开着时她聊天不会每句都一个腔调：关系够近、这一轮气氛又轻松，她偶尔换个说法；" +
      "正经事、气氛紧张、或者你们还不熟，她会照直说，不会为了一句俏皮话硬凹。" +
      "效果就体现在聊天记录里——嫌她太贫或者太木，调下面的「变奏频率」就行。",
  );
  variation._fields.appendChild(
    checkboxField(
      "允许她换一种说法",
      world.variation.enabled === true,
      (value) => (world.variation.enabled = value),
      {
        hint:
          "关系够近、这一轮气氛又轻松时，她偶尔把同一个意思换个说法；正经事一律直答。",
      },
    ),
  );
  variation._fields.appendChild(
    inputField(
      "变奏频率",
      num(world.variation.rate, 0.15),
      (value) => (world.variation.rate = num(value, 0.15)),
      {
        hint: "每一轮换说法的概率（默认 0.15）。连着几轮都在俏皮会很假，所以别调太高。",
        type: "number",
        step: "0.05",
        min: 0,
        max: 1,
      },
    ),
  );
  variation._fields.appendChild(
    pillsField(
      "变奏力度上限",
      world.variation.magnitude || "strong",
      [
        { key: "none", label: "不发力", hint: "完全不换说法，一律直说" },
        { key: "light", label: "轻", hint: "稍微换个说法，不抢戏" },
        { key: "medium", label: "中", hint: "可以明显打趣，但仍然不改事实" },
        { key: "strong", label: "大", hint: "默认档：允许更放开，风险高的场合仍然会被拦下" },
      ],
      (value) => (world.variation.magnitude = value),
      {
        hint:
          "只是上限：关系一般或者这一轮风险偏高时，实际力度会被自动压到更小的一档。",
      },
    ),
  );
  form.appendChild(variation);

  /* --- 拐话头 --- */
  world.topic_steer = world.topic_steer || {};
  const topicSteer = settingsSection(
    "拐话头",
    "闲聊时她可能不顺着你说，而是把话拐到自己正在做的事、自己的打算、还没回的人身上。",
    "默认开着。开着时，只有闲聊/分享这类回合她才可能拐走（求助、急事、你在难受时一律照旧接话）。",
  );
  topicSteer._fields.appendChild(
    checkboxField(
      "允许她拐自己的话头",
      world.topic_steer.enabled === true,
      (value) => (world.topic_steer.enabled = value),
      { hint: "关掉之后她一律接你的话，不会再拐到自己身上。" },
    ),
  );
  form.appendChild(topicSteer);

  /* --- 接龙与复读 --- */
  world.echo_reply = world.echo_reply || {};
  const echoReply = settingsSection(
    "接龙与复读",
    "群聊连续刷屏或斗图时，由辅助/裁判模型结合人设与当前状态快速决定跟着接、打断队形或潜水。",
    "支持文字复读和图片接龙检测，可调节触发条数与接龙冷却时间。",
    "接龙与复读",
  );
  echoReply._fields.appendChild(
    checkboxField(
      "启用接龙与复读快通道",
      world.echo_reply.enabled !== false,
      (value) => (world.echo_reply.enabled = value),
      { hint: "开启后群里刷复读或接龙时快速判断是否跟一句或打断。" },
    ),
  );
  echoReply._fields.appendChild(
    checkboxField(
      "识别图片与表情包复读",
      world.echo_reply.image_echo_enabled !== false,
      (value) => (world.echo_reply.image_echo_enabled = value),
      { hint: "连续多张图片或斗图也会识别为接龙并在提示词中折叠。" },
    ),
  );
  echoReply._fields.appendChild(
    inputField(
      "文字复读触发条数",
      num(world.echo_reply.trigger_threshold, 3),
      (value) => (world.echo_reply.trigger_threshold = num(value, 3)),
      { hint: "同一句连续出现几条算作文字复读（至少 2 条，默认 3）。", type: "number", min: 2, max: 20, step: "1" },
    ),
  );
  echoReply._fields.appendChild(
    inputField(
      "图片复读触发张数",
      num(world.echo_reply.image_echo_threshold, 3),
      (value) => (world.echo_reply.image_echo_threshold = num(value, 3)),
      { hint: "连续几张图片算作图片接龙（至少 2 张，默认 3）。", type: "number", min: 2, max: 20, step: "1" },
    ),
  );
  echoReply._fields.appendChild(
    inputField(
      "接龙冷却时间（秒）",
      num(world.echo_reply.join_cooldown_seconds, 180),
      (value) => (world.echo_reply.join_cooldown_seconds = num(value, 180)),
      { hint: "跟着接一句后的最小冷却秒数（默认 180 秒）。", type: "number", min: 0, max: 86400, step: "10" },
    ),
  );
  form.appendChild(echoReply);

  /* --- 热冷路径记账 --- */
  world.cold_accounting = world.cold_accounting || {};
  const coldAccounting = settingsSection(
    "热冷路径记账",
    "热路径只保留说话与动作意图，记忆/好感/话题等事后记账在回复发出后异步交给打杂模型完成。",
    "需配置独立打杂模型；未配置时自动保留热路径记账。",
    "热冷路径记账",
  );
  coldAccounting._fields.appendChild(
    checkboxField(
      "启用热冷路径拆分",
      world.cold_accounting.enabled !== false,
      (value) => (world.cold_accounting.enabled = value),
      { hint: "开启后主回复跳过事后记账字段，发言后由打杂模型异步结算。" },
    ),
  );
  form.appendChild(coldAccounting);

  /* --- 谈资 --- */
  world.topics = world.topics || {};
  const topics = settingsSection(
    "谈资",
    "她把自己经历过的事、聊天里听到的新消息攒成一条条谈资，聊天时当话题讲出来；" +
      "同一件事在同一个会话里不会翻来覆去讲第二遍。",
    "默认开着。开着时她会挑几件跟当前话题搭得上的谈资顺口提起，一轮最多提几条、多要紧才提，" +
      "都写在下面；要不要开口还是由她自己决定——允许提不等于必须提。" +
      "效果在「事件」页的「谈资」页签里能看到：每条谈资从哪来、跟谁讲过、发过哪些话。",
  );
  topics._fields.appendChild(
    checkboxField(
      "允许她攒下自己的谈资",
      world.topics.enabled === true,
      (value) => (world.topics.enabled = value),
      { hint: "打开后，她的经历会变成一条条谈资，聊天时能当话题讲；关掉就不再提，页面也不给用。" },
    ),
  );
  topics._fields.appendChild(
    inputField(
      "一件事占住的时长（秒）",
      num(world.topics.claim_ttl_seconds, 120),
      (value) => (world.topics.claim_ttl_seconds = num(value, 120)),
      {
        hint: "她说要讲某件事时会先占住它；万一中途断了，最多占这么久就会放开。",
        type: "number",
        min: 1,
      },
    ),
  );
  topics._fields.appendChild(topicSettingControl(world, "recall_limit", "一轮最多想起几件"));
  topics._fields.appendChild(topicSettingControl(world, "proactive_limit", "一轮最多主动提几件"));
  topics._fields.appendChild(topicSettingControl(world, "proactive_min_importance", "多要紧的事才主动提"));
  topics._fields.appendChild(topicSettingControl(world, "share_purpose_weight", "分享经历目的软权重"));
  topics._fields.appendChild(topicSettingControl(world, "experience_willingness", "自然带经历的意愿（不影响明确追问）"));
  topics._fields.appendChild(topicSettingControl(world, "expression_length", "谈资展开字符建议（不是硬裁剪）"));
  form.appendChild(topics);

  /* --- 语义检索：装配状态与索引清理 --- */
  /* B1-WP4-BEGIN */
  const retrieval = settingsSection(
    "语义检索（向量索引）",
    "配好 embedding 供应商以后，“翻旧事”会走两路一起看：一路按地点和关键词精确找，" +
      "一路把候选送去比语义，两路合起来排序再交给大模型（记忆和谈资都吃这一路）；" +
      "没配就是关着的，检索还是老路子，聊天行为一点不变。",
    "向量模型就在下面选（只列宿主里真登记过的 embedding 供应商——" +
      "AstrBot 插件配置页那个下拉只列聊天供应商，选不到这里的）。" +
      "换供应商等于换向量空间：谈资的旧索引会被当成过期的，后台自动重攒，谈资本身一条不动。" +
      "记忆不用重建——它是每轮现算现比的，不落索引，换模型下一轮就按新的走。",
  );
  // 下拉是真能选的：宿主插件配置页的 `_special: select_provider` 写死了 chat_completion
  // （`dashboard/src/components/shared/ConfigItemRenderer.vue:4`），embedding 供应商在那一页
  // 根本出不来（用户 2026-10-20 反馈）。这里走 `embedding/providers` + `embedding/provider`
  // 两个端点，选完写回插件配置并立即重新装配。
  const retrievalPicker = el("label");
  retrievalPicker.appendChild(
    fieldHead(
      "换一个向量模型",
      "选完立刻生效；宿主里还没建 embedding 供应商的话，先去 AstrBot 的「服务提供商 → 嵌入」加一个。",
    ),
  );
  const retrievalSelect = document.createElement("select");
  retrievalPicker.appendChild(retrievalSelect);
  retrieval._fields.appendChild(retrievalPicker);

  const retrievalBox = el("div", "status-box");
  const retrievalProvider = statusLine(retrievalBox, "当前供应商", "正在读…");
  const retrievalIndexed = statusLine(retrievalBox, "已索引", "正在读…");
  const retrievalPending = statusLine(retrievalBox, "待索引", "正在读…");
  const retrievalSpace = statusLine(retrievalBox, "向量空间", "正在读…");
  const retrievalError = statusLine(retrievalBox, "最近错误", "正在读…");
  // 重建结果单独一行（刷新状态时**不清掉**它：`已索引/待索引` 只说明当前口径，重建的
  // added/cleared 是"这一次点了按钮发生了什么"，混在一起看会以为索引没建）。
  const retrievalRescanResult = statusLine(retrievalBox, "上次重建", "还没重建过");
  retrieval._fields.appendChild(retrievalBox);
  const setRetrievalValue = (row, value) => {
    const node = row.querySelector(".status-val");
    if (node) node.textContent = value;
  };

  const retrievalActions = el("div", "row-item");
  const retrievalClear = el("button", "danger small", "清空索引");
  retrievalClear.type = "button";
  retrievalClear.title = "只清排队记录和向量，谈资本身一条不动";
  retrievalClear.addEventListener("click", async () => {
    const session = $("status-session") ? $("status-session").value : "";
    const scopeText = session
      ? "只清当前选中的会话组的索引"
      : "当前没选会话组，会清掉全部会话组的索引";
    // 二次确认：清索引不可撤回，先说清楚清什么、留什么
    const sure = await confirmDialog({
      title: "清空语义索引",
      message:
        `谈资本身一条都不会少：只清掉「待索引」的排队记录和已经建好的向量，` +
        `之后会重新慢慢索引一遍。${scopeText}。`,
      confirmText: "清空索引",
    });
    if (!sure) return;
    try {
      const result = await apiPost("embedding/index/clear", { scope_id: session });
      toast(
        `清空好了：队列 ${num(result.cleared_queue)} 条、向量 ${num(result.cleared_vectors)} 行`,
      );
      await refreshRetrievalStatus();
    } catch (error) {
      toast(error.message || "清空失败");
    }
  });
  retrievalActions.appendChild(retrievalClear);

  // 「重建索引」：把缺向量的谈资重新排队。和「清空索引」不同，它**只加不减**——老谈资
  // （早于索引功能建的、或者换过向量空间的）靠它才补得上向量，慢是慢在后台一格格算。
  const retrievalRescan = el("button", "small", "重建索引");
  retrievalRescan.type = "button";
  retrievalRescan.title = "把缺向量的谈资重新排队，后台慢慢算，谈资本身不动";
  retrievalRescan.addEventListener("click", async () => {
    const session = $("status-session") ? $("status-session").value : "";
    retrievalRescan.disabled = true;
    try {
      const result = await apiPost("embedding/index/rescan", { scope_id: session });
      const text = result.reason
        ? String(result.reason)
        : `排上 ${num(result.added)} 条，清掉过期 ${num(result.cleared)} 条`;
      setRetrievalValue(retrievalRescanResult, text);
      toast(
        result.reason
          ? text
          : `重建好了：新排队 ${num(result.added)} 条、清掉过期 ${num(result.cleared)} 条，` +
            `向量会在后台慢慢算`,
      );
      await refreshRetrievalStatus();
    } catch (error) {
      setRetrievalValue(retrievalRescanResult, error.message || "重建失败");
      toast(error.message || "重建失败");
    } finally {
      retrievalRescan.disabled = false;
    }
  });
  retrievalActions.appendChild(retrievalRescan);

  // 「重建记忆向量」：记忆的向量是按轮现算 + 缓存，换了模型 = 换了向量空间，旧空间的缓存
  // 下次召回不会命中、留着只占地方。这个按钮只清“不属于当前空间”的行，下一轮自然按新
  // 模型算；没换模型时它几乎什么都不动，所以可以随便点。
  const retrievalMemoryRebuild = el("button", "small", "重建记忆向量");
  retrievalMemoryRebuild.type = "button";
  retrievalMemoryRebuild.title =
    "清掉不属于当前向量空间的记忆向量缓存（记忆本身不动），顺手把剩下的记忆预热一遍";
  retrievalMemoryRebuild.addEventListener("click", async () => {
    retrievalMemoryRebuild.disabled = true;
    try {
      const result = await apiPost("embedding/memory/rebuild", {});
      const text = result.reason
        ? String(result.reason)
        : `清掉旧空间 ${num(result.cleared)} 行，当前空间还有 ${num(result.remaining)} 行`;
      setRetrievalValue(retrievalRescanResult, text);
      toast(result.reason ? text : `记忆向量：${text}`);
      await refreshRetrievalStatus();
      // 「装完就预热」：清完顺手把已有记忆的向量算好，进度在这里一直更新到跑完
      if (result.warm && result.warm.started) {
        watchMemoryWarm();
      } else if (result.warm && result.warm.reason) {
        setRetrievalValue(retrievalRescanResult, `${text}；预热没跑：${result.warm.reason}`);
      }
    } catch (error) {
      setRetrievalValue(retrievalRescanResult, error.message || "重建失败");
      toast(error.message || "重建失败");
    } finally {
      retrievalMemoryRebuild.disabled = false;
    }
  });

  let retrievalWarmTimer = 0;

  /** 轮询预热进度：跑完就停；页面切走或出错也停，绝不留一个永远转的定时器。 */
  function watchMemoryWarm() {
    if (retrievalWarmTimer) window.clearTimeout(retrievalWarmTimer);
    const tick = async () => {
      retrievalWarmTimer = 0;
      let state = null;
      try {
        state = await apiGet("embedding/memory/warm");
      } catch (error) {
        return;
      }
      if (!state) return;
      const warmed = num(state.warmed);
      const total = num(state.total);
      const failed = num(state.failed);
      let line = "";
      if (state.running) {
        line = `预热中：${num(state.done)}/${total || "?"} 条（已算 ${warmed}${
          failed ? `，失败 ${failed}` : ""
        }）`;
      } else if (total) {
        line = `预热完成：算了 ${warmed} 条，跳过已有 ${num(
          state.skipped,
        )} 条${failed ? `，失败 ${failed}` : ""}`;
      } else if (state.reason) {
        line = `预热：${state.reason}`;
      }
      if (line) setRetrievalValue(retrievalRescanResult, line);
      if (state.running) {
        retrievalWarmTimer = window.setTimeout(tick, 1500);
      }
    };
    tick();
  }
  retrievalActions.appendChild(retrievalMemoryRebuild);
  retrieval._fields.appendChild(retrievalActions);

  async function refreshRetrievalProviders() {
    try {
      const data = await apiGet("embedding/providers");
      const choices = Array.isArray(data.providers) ? data.providers : [];
      const current = String(data.current || "");
      retrievalSelect.replaceChildren();
      if (!choices.length) {
        retrievalSelect.appendChild(option("", "宿主里还没有 embedding 供应商"));
        retrievalSelect.disabled = true;
        return;
      }
      if (!current) retrievalSelect.appendChild(option("", "还没选（语义检索关着）"));
      choices.forEach((item) => {
        const id = String(item.id || "");
        const label = String(item.label || "");
        retrievalSelect.appendChild(
          option(id, label && label !== id ? `${label}（${id}）` : id),
        );
      });
      retrievalSelect.disabled = false;
      retrievalSelect.value = current || "";
    } catch (error) {
      retrievalSelect.replaceChildren();
      retrievalSelect.appendChild(option("", error.message || "读不到供应商列表"));
      retrievalSelect.disabled = true;
    }
  }

  retrievalSelect.addEventListener("change", async () => {
    const wanted = retrievalSelect.value;
    retrievalSelect.disabled = true;
    try {
      const result = await apiPost("embedding/provider", { provider_id: wanted });
      if (!wanted) {
        toast("关掉语义检索了：谈资本身不动，只是不再建向量索引");
      } else if (result && num(result.dim) > 0) {
        toast(`换好了：${wanted}，${num(result.dim)} 维；旧索引会被当成过期的、后台重攒`);
      } else {
        toast(result && result.reason ? result.reason : "换好了，但还没装起来（看下面那行）");
      }
      await refreshRetrievalProviders();
      await refreshRetrievalStatus();
    } catch (error) {
      toast(error.message || "换供应商失败");
      await refreshRetrievalProviders();
    } finally {
      retrievalSelect.disabled = false;
    }
  });
  refreshRetrievalProviders();

  async function refreshRetrievalStatus() {
    try {
      const status = await apiGet("embedding/status");
      const provider = String(status.provider_id || "");
      setRetrievalValue(
        retrievalProvider,
        provider ? provider : "未配置（语义检索关着）",
      );
      const pending = num(status.pending_count);
      setRetrievalValue(retrievalIndexed, `${num(status.indexed_count)} 条`);
      setRetrievalValue(
        retrievalPending,
        pending > 0 ? `${pending} 条` : status.pending_note || "0 条",
      );
      setRetrievalValue(
        retrievalSpace,
        status.space_fingerprint || "未配置（关闭语义检索）",
      );
      setRetrievalValue(
        retrievalError,
        status.last_error || status.reason || "没有出错记录",
      );
    } catch (error) {
      setRetrievalValue(retrievalProvider, "读不到");
      setRetrievalValue(retrievalIndexed, "读不到");
      setRetrievalValue(retrievalPending, "读不到");
      setRetrievalValue(retrievalSpace, "读不到");
      setRetrievalValue(retrievalError, error.message || "读取失败");
    }
  }
  refreshRetrievalStatus();
  form.appendChild(retrieval);
  /* B1-WP4-END */

  /* --- Agent（自主能力）：按常用能力 / 高风险扩展 / 审批与上限分组 --- */
  /* B-AGENT-BEGIN */
  world.agent = world.agent || {};
  const agentCard = settingsSection(
    "Agent（自主能力）",
    "分三档控制她能不能后台查资料、写发文件、编辑世界与扩展插件。",
    "「开启 Agent 功能」为总开关；下方按常用能力、高风险系统权限与主人审批分组。改动在点右上角「保存」后生效。",
  );
  agentCard._fields.appendChild(
    el("p", "hint agent-cfg-intro", "Agent 使用的模型在 AstrBot 插件配置里选；改动后点右上角「保存」生效。"),
  );

  const AGENT_COMMON_FIELDS = [
    ["history_lookup_enabled", "查聊天历史", "允许查阅群聊留档、每日经历账与记忆找线索。"],
    ["research_enabled", "办不成先查资料", "某一步没做成时，允许用搜索/知识库查资料再试。"],
    ["artifact_generation_enabled", "生成文件", "允许把结果写成任务产物文档（表格、报告、笔记等）。"],
    ["file_send_enabled", "发送文件", "允许把生成的产物文件直接发送到当前会话或私聊主人。"],
    ["world_edit_enabled", "编辑世界与官方技能", "允许通过 vw_world_edit 增改删回滚世界内容，及读写官方 SKILL.md。"],
    ["ask_user_enabled", "缺信息时问一句", "拿不准时追问一句；这类追问不占正常说话额度。"],
    ["inspect_capability_enabled", "允许查看动作说明", "允许只读查看某个动作的完整说明与使用条件。"],
  ];

  const topBar = el("div", "agent-cfg-bar");
  topBar.appendChild(
    checkboxField(
      "开启 Agent 功能",
      !!world.agent.enabled,
      (value) => {
        world.agent.enabled = !!value;
        markDirty();
        groupsWrap.classList.toggle("is-disabled", !world.agent.enabled);
      },
      { hint: "总开关：关闭时下方所有后台能力均不会启用。" },
    ),
  );
  const presetBar = el("div", "agent-preset-bar");
  presetBar.appendChild(el("span", "muted", "一键预设："));
  Object.entries(AGENT_PRESETS).forEach(([key, preset]) => {
    const btn = el("button", "agent-preset-btn", preset.label);
    btn.type = "button";
    btn.title = preset.hint;
    btn.addEventListener("click", async () => {
      if (!(await applyAgentPreset(world.agent, key))) return;
      markDirty();
      renderSettings();
    });
    presetBar.appendChild(btn);
  });
  topBar.appendChild(presetBar);
  agentCard._fields.appendChild(topBar);

  const groupsWrap = el(
    "div",
    world.agent.enabled ? "agent-cfg-groups" : "agent-cfg-groups is-disabled",
  );

  // 分组 1：常用能力与世界编辑
  const commonGroup = el("div", "agent-cfg-group");
  commonGroup.appendChild(el("div", "agent-cfg-group-title", "常用能力与世界编辑"));
  const commonGrid = el("div", "agent-cfg-grid");
  AGENT_COMMON_FIELDS.forEach(([name, label, hint]) => {
    const checked =
      name === "world_edit_enabled"
        ? world.agent.world_edit_enabled !== false
        : !!world.agent[name];
    commonGrid.appendChild(
      checkboxField(
        label,
        checked,
        (value) => {
          world.agent[name] = !!value;
          markDirty();
        },
        {
          hint,
          confirm: name === "artifact_generation_enabled" ? AGENT_FILE_POWER_WARNING : "",
        },
      ),
    );
  });
  commonGroup.appendChild(commonGrid);
  groupsWrap.appendChild(commonGroup);

  // 分组 2：高风险系统扩展
  const riskGroup = el("div", "agent-cfg-group agent-cfg-group-warn");
  riskGroup.appendChild(el("div", "agent-cfg-group-title", "⚠️ 高风险系统扩展"));
  riskGroup.appendChild(
    el("p", "hint", "涉及代码执行或自动安装扩展插件，请仅在隔离环境或确认安全后开启。"),
  );
  const riskRow = el("div", "agent-cfg-row");
  let forgeSelectWrap = null;
  forgeSelectWrap = selectField(
    "插件工坊模式",
    pluginForgeModeOf(world.agent),
    PLUGIN_FORGE_MODES,
    async (value) => {
      await confirmPluginForgeChange(world.agent, value, forgeSelectWrap);
    },
    { hint: "关闭 / 仅生成草稿供人工点装 / 允许直接装入 AstrBot。" },
  );
  riskRow.appendChild(forgeSelectWrap);
  riskRow.appendChild(
    checkboxField(
      "允许执行代码",
      !!world.agent.code_execution_enabled,
      (value) => {
        world.agent.code_execution_enabled = !!value;
        markDirty();
      },
      {
        hint: "允许在宿主机环境直接执行代码或命令行。",
        confirm: AGENT_FILE_POWER_WARNING,
      },
    ),
  );
  riskGroup.appendChild(riskRow);
  groupsWrap.appendChild(riskGroup);

  // 分组 3：主人审批与频率控制
  const govGroup = el("div", "agent-cfg-group");
  govGroup.appendChild(el("div", "agent-cfg-group-title", "主人审批与频率控制"));
  const govRow = el("div", "agent-cfg-row");
  govRow.appendChild(
    inputField(
      "主人是谁（账号 id）",
      String((world.agent && world.agent.owner_user_id) || ""),
      (value) => {
        world.agent.owner_user_id = String(value || "").trim();
        markDirty();
      },
      { hint: "留空＝视为没有主人（需要主人权限的功能关闭）。" },
    ),
  );
  govRow.appendChild(
    selectField(
      "动系统的事先问主人",
      ownerApprovalModeOf(world),
      OWNER_APPROVAL_MODES,
      (value) => {
        world.agent.owner_approval_mode = value;
        world.agent.owner_approval_enabled = value !== "off";
        markDirty();
      },
      { hint: "非主人发起的系统/插件改动先私聊确认后再动手。" },
    ),
  );
  govGroup.appendChild(govRow);

  const moreDetails = document.createElement("details");
  moreDetails.className = "agent-cfg-more";
  const moreSummary = document.createElement("summary");
  moreSummary.textContent = "频率与协作上限（高级参数）";
  moreDetails.appendChild(moreSummary);
  const moreRow = el("div", "agent-cfg-row");
  moreRow.appendChild(
    inputField(
      "对话内跟进轮数上限",
      String(world.agent.max_followup_rounds ?? 2),
      (value) => {
        world.agent.max_followup_rounds = Math.max(0, Math.min(10, parseInt(value, 10) || 0));
        markDirty();
      },
      {
        type: "number",
        min: 0,
        max: 10,
        hint: "收到后台任务回执后，主对话内自动追问/续接的最大轮数。",
      },
    ),
  );
  moreRow.appendChild(
    inputField(
      "每日主动任务上限",
      String(world.agent.proactive_tasks_per_day ?? 3),
      (value) => {
        world.agent.proactive_tasks_per_day = Math.max(0, Math.min(20, parseInt(value, 10) || 0));
        markDirty();
      },
      {
        type: "number",
        min: 0,
        max: 20,
        hint: "Solis 每天自己主动开启后台 Agent 任务的次数上限（0 = 关闭）。",
      },
    ),
  );
  moreRow.appendChild(
    inputField(
      "借阅查书冷却时间（小时）",
      String(world.agent.kb_book_ask_cooldown_hours ?? 72),
      (value) => {
        world.agent.kb_book_ask_cooldown_hours = Math.max(0, Math.min(720, parseFloat(value) || 0));
        markDirty();
      },
      {
        type: "number",
        min: 0,
        max: 720,
        step: 1,
        hint: "同一知识库书目在多少小时内不再重复向主人发借阅/提问请求。",
      },
    ),
  );
  moreDetails.appendChild(moreRow);
  govGroup.appendChild(moreDetails);
  groupsWrap.appendChild(govGroup);

  agentCard._fields.appendChild(groupsWrap);
  const lookupWrap = el("div", "agent-cfg-lookup");
  lookupWrap.appendChild(agentCapabilityLookup());
  agentCard._fields.appendChild(lookupWrap);
  form.appendChild(agentCard);
  /* B-AGENT-END */

  form.appendChild(searchCard(world));
  form.appendChild(storageCard(world));
  form.appendChild(extensionsCard());

  /**
   * 联网搜索（用户 m10393）：以前这些字段长在 `search_web` 动作上，每个地点配一遍。
   *
   * 现在动作藏起来由系统维护，配置只在这里一份；引擎读 `world.search`，动作上残留的
   * 值只在全局为空时兜底，所以升级前后行为一致。
   */
  function searchCard(worldData) {
    worldData.search = worldData.search || {};
    const search = worldData.search;
    const card = settingsSection(
      "联网搜索",
      "她查东西用一份全局配置：搜哪家、读不读正文、查多深、要不要出处。",
      "搜索工具与阅读工具都得先在 AstrBot 里装好；不选就等于没有这项能力。" +
        "档位是她自己判断的，这里设的是默认档与上限。改动点右上角「保存」后生效。",
    );
    card._fields.appendChild(
      checkboxField(
        "允许联网搜索",
        search.enabled !== false,
        (value) => {
          search.enabled = value === true;
          markDirty();
        },
        { hint: "关掉以后她就不能查网上的东西，问了也只能说不知道。" },
      ),
    );
    card._fields.appendChild(
      pickerField(
        "搜索工具",
        search.tool_names || [],
        toolItems(),
        (chosen) => {
          search.tool_names = chosen;
          markDirty();
          // 选完要重画这一页：不重画的话按钮上还是"点击选择工具…"，
          // 看起来就像点了没反应（2026-10-21 用户实测）。
          renderSettings();
        },
        {
          hint: "搜目录用（返回标题+摘要+链接）。选多个按顺序调、结果合并。",
          empty: "点击选择搜索工具…",
          renderChips: true,
        },
      ),
    );
    if (search.enabled !== false && !effectiveSearchTools(worldData).length) {
      // 「用手机看网页没配置工具」那条提醒以前挂在隐藏动作上，用户既改不了也没必要改；
      // 现在只在真不可用、而且就在能改的地方说这一句（别处不再提醒）。
      card._fields.appendChild(
        el(
          "p",
          "section-note search-empty-hint",
          "还没配搜索工具 —— 她现在查不了网上的东西。选一个就能用；" +
            "不选也没关系，只是没有这项能力。",
        ),
      );
    }
    card._fields.appendChild(
      pickerField(
        "阅读工具",
        search.reader_tool_names || [],
        toolItems(),
        (chosen) => {
          search.reader_tool_names = chosen;
          markDirty();
          // 选完要重画这一页：不重画的话按钮上还是"点击选择工具…"，
          // 看起来就像点了没反应（2026-10-21 用户实测）。
          renderSettings();
        },
        {
          hint: "能传网址、返回正文的工具（把网页转成 markdown）。留空只用摘要。",
          empty: "点击选择阅读工具…",
          renderChips: true,
        },
      ),
    );
    card._fields.appendChild(
      pillsField(
        "默认档位",
        search.depth || "standard",
        SEARCH_DEPTHS,
        (value) => {
          search.depth = value;
          markDirty();
          renderSettings();
        },
        { hint: "她自己也能按事情大小挑更浅或更深的档。" },
      ),
    );
    card._fields.appendChild(
      pillsField(
        "最多开到哪一档",
        search.depth_max || "deep",
        SEARCH_DEPTHS,
        (value) => {
          search.depth_max = value;
          markDirty();
          renderSettings();
        },
        { hint: "设成「标准」就是谁也别想深挖：省时间省钱，但复杂问题会答得浅。" },
      ),
    );
    card._fields.appendChild(
      inputField(
        "最多几条查询",
        search.max_queries ?? 3,
        (value) => {
          search.max_queries = Math.min(5, Math.max(1, num(value, 3)));
          markDirty();
        },
        { hint: "一次最多给几条查询词，1~5。", type: "number", min: 1, max: 5 },
      ),
    );
    card._fields.appendChild(
      inputField(
        "默认读几篇正文",
        search.max_reads ?? 2,
        (value) => {
          search.max_reads = Math.max(0, num(value, 2));
          markDirty();
        },
        {
          hint: "配了阅读工具才生效；读得越多越慢。标准档用这个数。",
          type: "number",
          min: 0,
          max: 6,
        },
      ),
    );
    card._fields.appendChild(
      inputField(
        "最多补查几轮",
        search.rounds ?? 1,
        (value) => {
          search.rounds = Math.max(0, num(value, 1));
          markDirty();
        },
        { hint: "结果太少时换个角度再查；标准档用这个数。", type: "number", min: 0, max: 3 },
      ),
    );
    card._fields.appendChild(
      inputField(
        "太旧的结果直接丢掉",
        search.freshness_days ?? 365,
        (value) => {
          search.freshness_days = Math.max(0, num(value, 365));
          markDirty();
        },
        {
          hint: "按标题/摘要里的日期算；0 = 不按时效过滤。",
          type: "number",
          min: 0,
          max: 3650,
        },
      ),
    );
    card._fields.appendChild(
      inputField(
        "一轮最多查多久（秒）",
        search.budget_seconds ?? 20,
        (value) => {
          search.budget_seconds = Math.max(5, num(value, 20));
          markDirty();
        },
        { hint: "超了就不再补查、直接用手上的材料回答。", type: "number", min: 5, max: 120 },
      ),
    );
    card._fields.appendChild(
      inputField(
        "搜索主题（可选）",
        search.topic || "",
        (value) => {
          search.topic = String(value || "").trim();
          markDirty();
        },
        { hint: "固定查某个主题时写这里；留空就按她当时的意图查。" },
      ),
    );
    card._fields.appendChild(
      inputField(
        "查询模板（可选）",
        search.query_template || "",
        (value) => {
          search.query_template = String(value || "").trim();
          markDirty();
        },
        { hint: "占位符 {topic} 与 {date}，例如「{date} 新闻热点」。" },
      ),
    );
    card._fields.appendChild(
      pillsField(
        "讲结果时带来源",
        search.cite !== false ? "yes" : "no",
        [
          { key: "no", label: "不带", hint: "来源只进日志与调试输出" },
          { key: "yes", label: "带一条", hint: "允许她在末尾补一条参考链接" },
        ],
        (value) => {
          search.cite = value === "yes";
          markDirty();
          renderSettings();
        },
        { hint: "群里通常不想看网址；需要核对来源时再打开。" },
      ),
    );
    return card;
  }

  /**
   * 动作说明的只读查看器。
   *
   * 为什么从 `ui.config.world.actions` 读而不是再拉一个接口：编辑器手里这份就是
   * 引擎真正读的那份配置，看它不会出现"页面显示的和实际生效的不是一回事"。
   */
  function agentCapabilityLookup() {
    const wrapper = el("div", "field");
    const head = document.createElement("div");
    head.appendChild(el("span", "", "看某个动作的说明"));
    head.appendChild(
      tipBox("只读：把这条动作存下来的说明摊开，不会执行它，也不会改配置。"),
    );
    wrapper.appendChild(head);
    const host = ui.config.world || {};
    const list = Array.isArray(host.actions) ? host.actions : [];
    const select = document.createElement("select");
    select.className = "grow";
    list
      .slice()
      .sort((a, b) => String(a.id || "").localeCompare(String(b.id || "")))
      .forEach((item) => {
        const option = document.createElement("option");
        option.value = String(item.id || "");
        option.textContent = `${item.name || item.id || ""}（${item.id || ""}）`;
        select.appendChild(option);
      });
    const output = el("div", "muted");
    const draw = () => {
      const picked = list.find((item) => String(item.id || "") === select.value);
      output.textContent = agentCapabilityText(picked);
    };
    select.addEventListener("change", draw);
    wrapper.appendChild(select);
    wrapper.appendChild(output);
    if (!list.length) {
      output.textContent = "还没有任何动作。";
    } else {
      select.value = String(list[0].id || "");
      draw();
    }
    return wrapper;
  }

  /** 一条动作的只读说明（认不出的字段就说"没写"，不猜、不编）。 */
  function agentCapabilityText(action) {
    if (!action || typeof action !== "object") return "这条动作读不出来。";
    const found = action.discovery && typeof action.discovery === "object" ? action.discovery : {};
    const lines = [`${action.name || action.id || ""}（${action.id || ""}）`];
    const summary = String(found.summary || "").trim();
    const when = String(found.when_to_use || "").trim();
    const limits = Array.isArray(found.key_constraints) ? found.key_constraints : [];
    lines.push(`简述：${summary || "还没有，后台整理之后会有"}`);
    if (when) lines.push(`什么时候用：${when}`);
    if (limits.length) lines.push(`关键限制：${limits.join("；")}`);
    if (found.locked) lines.push("这一段是人工写定的，后台整理不会覆盖它。");
    const description = String(action.description || "").trim();
    if (description) lines.push(`完整说明：${description}`);
    const params = action.params && typeof action.params === "object" ? Object.keys(action.params) : [];
    if (params.length) lines.push(`要填什么：${params.join("、")}`);
    return lines.join("\n");
  }

  /* --- 无聊上网池 --- */
  world.boredom_online = world.boredom_online || {};
  const idleCard = settingsSection(
    "无聊了会自己找点事做",
    "她一个人待着、没什么事干的时候，会自己上网找点事——查点东西、翻翻帖子。" +
      "具体做哪一件不由这里挑：动作自己声明了「无聊时可以顺手做」才会进这个池子。",
    "默认开着。无聊到这个值以上、又闲着的时候，从声明过的动作里按权重抽一件去做；" +
      "同样的动作有冷却，两件事之间也隔一会儿，不会一连串全是同一件。" +
      "池子里没有可做的就照原来的办法决定，所以开着不会让她杵着不动。",
    "boredom_online",
  );
  idleCard._fields.appendChild(
    checkboxField(
      "无聊到一定程度会自己上网找点事做",
      world.boredom_online.enabled !== false,
      (value) => (world.boredom_online.enabled = value),
      { hint: "关掉以后她就只在别人搭话、或按日程安排时才动。" },
    ),
  );
  idleCard._fields.appendChild(
    inputField(
      "无聊到多少会自己找点事上网做",
      world.boredom_online.min_boredom ?? 0.55,
      (value) => (world.boredom_online.min_boredom = num(value, 0.55)),
      {
        type: "number",
        min: 0,
        max: 1,
        step: 0.05,
        hint: "0~1：越大越难无聊。0.55 大概是「闲着没事，但还没到抓耳挠腮」。",
      },
    ),
  );
  idleCard._fields.appendChild(
    inputField(
      "两次上网找事至少隔几分钟",
      world.boredom_online.min_gap_minutes ?? 20,
      (value) => (world.boredom_online.min_gap_minutes = num(value, 20)),
      {
        type: "number",
        min: 0,
        step: 5,
        hint: "两件「自己找的事」之间的最短间隔。写 0 = 不限制。",
      },
    ),
  );
  form.appendChild(idleCard);

  /* --- 无人回应保护 --- */
  const engagement = settingsSection(
    "无人回应时的处理",
    "她主动说话但没人回应时的自我保护，避免一个人自说自话。",
    "默认：连续 3 次没人理就安静 2 小时，冷却结束后计数减半再试。",
  );
  [
    ["unanswered_threshold", "连续几次没人理就安静", "达到这个次数进入冷却"],
    ["silence_window_minutes", "多久算一次「没人理」（分钟）", "发出消息后等这么久还没人说话，就记一次"],
    ["cooldown_after_unanswered", "冷却时长（分钟）", "冷却期间不主动发言"],
    [
      "after_reply_cooldown_minutes",
      "刚回过话后的安静时间（分钟）",
      "被搭话、她也回过之后，这段时间内不主动开口（被动回复不受影响），免得跟刚才的回复挤在一起",
    ],
  ].forEach(([key, label, hint]) => {
    engagement._fields.appendChild(
      inputField(label, num(world.engagement[key]), (value) => (world.engagement[key] = num(value)), {
        hint,
        type: "number",
      }),
    );
  });
  engagement._fields.appendChild(
    checkboxField(
      "她求助没人接时，补一句自我圆场",
      world.events.remind_when_ignored !== false,
      (value) => (world.events.remind_when_ignored = value),
      { hint: "这一句由模型按人设现写（写不出来就不说）。关掉 = 她求助完就安静等，到点自己拿主意。" },
    ),
  );
  form.appendChild(engagement);

  /* --- 孤独感与插话 --- */
  world.decider = world.decider || {};
  const interject = settingsSection(
    "孤独感与插话",
    "控制她什么时候会主动接别人的话。",
    "插话需要同时满足：群里最近有人说话、孤独感高过阈值、没在冷却、且没超过每小时上限。",
  );
  interject._fields.appendChild(
    inputField(
      "孤独感阈值",
      num(world.decider.interject_threshold, 0.6),
      (value) => (world.decider.interject_threshold = num(value, 0.6)),
      {
        hint:
          "孤独感高于这个值（0~1）她才会想插话。调低=更爱接话，调高=更安静。" +
          "（心潮不参与这个判断——它只决定她说话有多动情。）",
        type: "number",
        step: "0.05",
        min: 0,
        max: 1,
      },
    ),
  );
  interject._fields.appendChild(
    checkboxField(
      "允许她主动接话（插话）",
      world.decider.enabled !== false,
      (value) => (world.decider.enabled = value),
      {
        hint:
          "关掉后她不会主动接别人的话，只会按日程和被 @ 时回应。下面的参数在关闭时不生效。",
      },
    ),
  );
  interject._fields.appendChild(
    inputField(
      "多久内算「正在聊」（分钟）",
      num(world.decider.chat_window_minutes, 180),
      (value) => (world.decider.chat_window_minutes = num(value, 180)),
      { hint: "这个时间窗内有人说话，才算群里在聊天。", type: "number" },
    ),
  );
  interject._fields.appendChild(
    inputField(
      "至少几条消息才插话",
      num(world.decider.min_messages_to_interject, 2),
      (value) => (world.decider.min_messages_to_interject = num(value, 2)),
      { hint: "窗口内至少有几条别人的消息，她才考虑接话。", type: "number" },
    ),
  );
  interject._fields.appendChild(
    inputField(
      "插话最短间隔（分钟）",
      num(world.decider.interject_cooldown_minutes, 20),
      (value) => (world.decider.interject_cooldown_minutes = num(value, 20)),
      { hint: "两次主动插话之间至少隔这么久，防止她变成话痨。", type: "number" },
    ),
  );
  // 「带多少条聊天进提示词」在下面的「上下文」卡片里统一配置
  form.appendChild(interject);

  /* --- 睡眠与打断 --- */
  world.sleep = world.sleep || {};
  const sleep = settingsSection(
    "睡眠与打断",
    "她睡觉（或小睡）时怎么回应消息，以及怎么把她叫起来。",
    "睡着时的判定只认「@ 她 + 唤醒词」：命中才会真的打断睡眠、正常回复。",
  );
  sleep._fields.appendChild(
    selectField(
      "睡眠中被叫的回应",
      world.sleep.reply_mode || "template",
      [
        { key: "template", label: "回一句固定文案（推荐）" },
        { key: "silent", label: "完全不回（也不让主人格回）" },
        { key: "normal", label: "照常回复（不拦）" },
      ],
      (value) => (world.sleep.reply_mode = value),
      {
        hint: "睡着时被 @ 但没有唤醒词：固定文案 = 只发模板；完全不回 = 群里不显示并挡下主人格；照常回复 = 不拦。",
      },
    ),
  );
  sleep._fields.appendChild(
    textareaField(
      "固定文案",
      world.sleep.reply_text ?? "zzz…（{bot}睡觉中，要叫她起来吗？）",
      (value) => (world.sleep.reply_text = value),
      {
        hint:
          "睡着时发出去的句子，支持 {bot}（她的名字）和 {user}（叫她的人）。" +
          "留空等于「完全不回」。",
        rows: 2,
      },
    ),
  );
  sleep._fields.appendChild(
    tagField(
      "唤醒词",
      world.sleep.wake_words || [],
      (value) => (world.sleep.wake_words = value),
      {
        hint:
          "消息里出现这些词（并且满足下面那条 @ 的要求）才真的把她叫醒、打断睡眠。" +
          "回车或点「添加」加一个，点词上的 × 删掉。",
        placeholder: "例如：醒醒",
      },
    ),
  );
  sleep._fields.appendChild(
    checkboxField(
      "必须 @ 她才算叫醒",
      world.sleep.wake_requires_mention !== false,
      (value) => (world.sleep.wake_requires_mention = value),
      {
        hint:
          "开启后：群聊中的普通消息（如「起床了」）不会唤醒她，必须 @ 她（私聊同样）。\n" +
          "关掉后：只要消息里出现唤醒词就打断睡眠。",
      },
    ),
  );
  sleep._fields.appendChild(
    checkboxField(
      "睡着时连其他插件一起挡下（方案 A）",
      world.sleep.block_plugins !== false,
      (value) => (world.sleep.block_plugins = value),
      {
        hint: "开启（默认）：没 @ 她的消息在本插件被截住，后续插件也不执行。关闭：只保证本插件不出声。",
      },
    ),
  );
  sleep._fields.appendChild(
    selectField(
      "挡住哪些消息",
      world.sleep.block_scope || "unmentioned",
      [
        { key: "unmentioned", label: "只挡没 @ 她的（推荐）" },
        { key: "all", label: "除指令和唤醒词外全挡（连固定文案也不回）" },
      ],
      (value) => (world.sleep.block_scope = value),
      {
        hint: "只挡没 @ 她的：@ 她仍收到睡眠文案。全挡：只有 /指令 与带唤醒词的 @ 能进来。",
      },
    ),
  );
  sleep._fields.appendChild(el("div", "sub-title", "睡前与睡醒"));
  sleep._fields.appendChild(
    checkboxField(
      "睡前先迷糊一会儿（临睡期）",
      world.sleep.drowsy !== false,
      (value) => (world.sleep.drowsy = value),
      {
        hint: "开启后：到点不立刻躺下，先进入困倦的临睡期（说话断断续续），安静下来才真的睡。",
      },
    ),
  );
  sleep._fields.appendChild(
    checkboxField(
      "睡前让她自己决定要不要说晚安",
      world.sleep.goodnight !== false,
      (value) => (world.sleep.goodnight = value),
      {
        hint: "会带着当前时间和背景问她一次：发给谁、发不发都由她定（不想发就安静地睡）。",
      },
    ),
  );
  sleep._fields.appendChild(
    checkboxField(
      "睡醒让她自己决定要不要说早安",
      world.sleep.goodmorning !== false,
      (value) => (world.sleep.goodmorning = value),
      { hint: "同样由她自己判断：给谁发、发不发都行，一天最多一次。" },
    ),
  );
  form.appendChild(sleep);

  /* --- 记忆 --- */
  const memory = settingsSection(
    "记忆",
    "记忆什么时候能被想起来。",
    "记忆始终绑定「会话 + 人格 + 地点 + 人」，默认不会跨群泄露。",
  );
  memory._fields.appendChild(
    pillsField(
      "记忆作用域",
      world.memory_scope_mode || "group_persona",
      SCOPE_MODES_MEMORY,
      (value) => {
        world.memory_scope_mode = value;
        renderSettings();
      },
      {},
    ),
  );
  memory._fields.appendChild(
    selectField(
      "记忆冲突时",
      world.memory_conflict_policy || "newest",
      [
        { key: "newest", label: "以新记忆为准" },
        { key: "highest_weight", label: "保留权重更高的" },
        { key: "skip_conflict", label: "冲突时保留旧的" },
      ],
      (value) => (world.memory_conflict_policy = value),
      { hint: "同一地点出现互相矛盾的两条记忆（例如「他喜欢我」和「他不喜欢我」）时怎么处理。" },
    ),
  );
  world.memory = world.memory || {};
  memory._fields.appendChild(
    checkboxField(
      "把对话总结成记忆",
      world.memory.dialogue_summary !== false,
      (value) => (world.memory.dialogue_summary = value),
      {
        hint: "开启后把一段对话攒起来交给大模型，压成一句以她视角写的记忆；关闭则聊天内容不进记忆。",
      },
    ),
  );
  memory._fields.appendChild(
    inputField(
      "攒够多少条总结一次",
      num(world.memory.summary_trigger_messages, 10),
      (value) => (world.memory.summary_trigger_messages = num(value, 10)),
      {
        hint: "同一段对话累计到这个条数（含她自己说的话）就总结一次。调小 = 更细碎，调大 = 更省调用。",
        type: "number",
      },
    ),
  );
  memory._fields.appendChild(
    inputField(
      "聊完多久算一段（分钟）",
      num(world.memory.summary_idle_minutes, 30),
      (value) => (world.memory.summary_idle_minutes = num(value, 30)),
      {
        hint: "安静超过这么久就当作这段聊完了，触发一次总结。填 0 表示不按时间触发。",
        type: "number",
      },
    ),
  );
  memory._fields.appendChild(
    checkboxField(
      "她换地点时也总结一次",
      world.memory.summary_on_move !== false,
      (value) => (world.memory.summary_on_move = value),
      {
        hint: "她走开时把该地点聊过的内容总结成一条记忆，挂在那里，下次回去能想起来。",
      },
    ),
  );
  memory._fields.appendChild(
    inputField(
      "记忆一句话最长多少字",
      num(world.memory.summary_max_chars, 60),
      (value) => (world.memory.summary_max_chars = num(value, 60)),
      { hint: "写进提示词里的长度约束，太长会挤占别的上下文。", type: "number" },
    ),
  );
  form.appendChild(memory);

  /* --- 记忆上限与淘汰 --- */
  const memoryBudget = settingsSection(
    "记忆上限与淘汰",
    "留多少条、满了先删谁、多久开始变淡。保存后下一轮对话就按新值算。",
    "容量到顶时按「重复 → 动作噪声 → 久未召回」的顺序淘汰，" +
      "最近被想起过的和钉住的都不会被删；衰减只把权重压下去，不删记录。" +
      "这几项填 0 或留空都按默认值处理。",
    "memory_budget",
  );
  memoryBudget._fields.appendChild(
    inputField(
      "记忆上限（每个会话最多几条）",
      positiveNum(world.memory.memory_limit, 1000),
      (value) => (world.memory.memory_limit = positiveNum(value, 1000)),
      {
        hint: "每个会话最多留多少条记忆；到顶按 重复→噪声→久未召回 淘汰。默认 1000。",
        type: "number",
        min: 1,
        step: 1,
      },
    ),
  );
  form.appendChild(memoryBudget);
  form.appendChild(knowledgeCard());
  /* --- 做梦 --- */
  world.dream = world.dream || {};
  const dreamCard = settingsSection(
    "做梦",
    "她睡觉（小睡或整夜）时会一并整理记忆；本项决定整理时是否同时生成一条梦。",
    "默认开着。梦是单独一类素材：不算事实、不做关系证据、不会把现实改写掉，" +
      "只是低权重的记忆，可能出现在她「想起」的那一段里。梦的要紧程度是 0.4，" +
      "低于「多要紧的事才主动提」的默认门槛，所以她不会自己把梦当谈资讲出来。" +
      "关掉就只整理、不做梦。",
    "dream",
  );
  dreamCard._fields.appendChild(
    checkboxField(
      "睡觉时做一条梦",
      world.dream.enabled === true,
      (value) => (world.dream.enabled = value),
      { hint: "关掉后小睡和整夜整理照跑，只是不再生成梦。" },
    ),
  );
  dreamCard._fields.appendChild(
    inputField(
      "每次小睡做梦的概率",
      num(world.dream.chance, 0.3),
      (value) => (world.dream.chance = num(value, 0.3)),
      {
        hint: "0~1（默认 0.3）：掷不中就只整理、不做梦。",
        type: "number",
        step: "0.05",
        min: 0,
        max: 1,
      },
    ),
  );
  form.appendChild(dreamCard);

  /* --- 工具 --- */
  const toolsSection = settingsSection(
    "工具",
    "工具挂在动作上；这里配置哪些工具是「不分地点都能用」的，以及工具结果怎么处理。",
    "工具只挂在动作上：动作里选好工具就够用了，这里只配置「不分地点都能用」的通用工具。",
  );
  toolsSection._fields.appendChild(
    pickerField(
      "通用工具（任何地点都能用）",
      world.global_allowed_tools || [],
      toolItems(),
      (chosen) => {
        world.global_allowed_tools = chosen;
        renderSettings();
      },
      {
        hint: "这里勾选的工具直接列进提示词，任何地点都能调用。只在一处用的工具请绑到该地点的动作上。",
        empty: "（没有通用工具）",
      },
    ),
  );
  form.appendChild(toolsSection);

  /* --- 事件 --- */
  world.events = world.events || {};
  const eventSection = settingsSection(
    "事件",
    "她一个人待着的时候会不会遇上点事。频率用「每小时大约几次」表示，不是定时器。",
    "微事件只改她自己的状态和记忆；小事件要她做选择、会掷骰；大事件会说，也可能找人商量。",
  );
  eventSection._fields.appendChild(
    checkboxField(
      "启用事件系统",
      world.events.enabled !== false,
      (value) => (world.events.enabled = value),
      { hint: "关掉之后她只按动作和日程生活，不会再有随机事件。" },
    ),
  );
  // 显示兜底不再就地写死：缺键时先看已加载的世界配置，再看「生活丰富度」标准档
  // （KNOBS 里那一档本来就是后端默认 1 / 0.3 / 0.028，同一个数不必抄第三份）。
  const lifeRichLevel = (() => {
    const knob = KNOBS.find((item) => item.id === "life_rich");
    return (knob && knob.levels && knob.levels[2]) || {};
  })();
  [
    ["micro_per_hour", "微事件：每小时几次", "只影响她自己的状态和记忆，群里不主动说。默认 1 次/小时。"],
    ["small_per_hour", "小事件：每小时几次", "她要做个选择、会掷骰。默认 0.3 次/小时（约三个小时一次）。"],
    ["big_per_hour", "大事件：每小时几次", "会说、可能需要找人商量。默认 0.028 次/小时（约一天半一件）。"],
  ].forEach(([key, label, hint]) => {
    eventSection._fields.appendChild(
      inputField(
        label,
        world.events[key] ?? lifeRichLevel[`events.${key}`] ?? 0,
        (value) => (world.events[key] = Number(value) || 0),
        { hint, type: "number", min: "0", max: "12", step: "0.01" },
      ),
    );
  });
  eventSection._fields.appendChild(
    checkboxField(
      "做持续动作时也能出事",
      world.events.while_busy !== false,
      (value) => (world.events.while_busy = value),
      { hint: "做饭、看书、发呆期间也会遇上事；关掉就只在她闲下来时才有。" },
    ),
  );
  eventSection._fields.appendChild(
    checkboxField(
      "睡觉时也出事",
      world.events.in_sleep === true,
      (value) => (world.events.in_sleep = value),
      { hint: "默认关闭：睡着还出事很出戏。" },
    ),
  );
  // 可选值只有三个（后端 events.share_* 的枚举），用下拉而不是文本框：
  // 以前能随手打错一个字母，配置存下去就成了"哪一幕都不说"。
  const EVENT_SHARE_CHOICES = [
    ["silent", "从不说（silent）"],
    ["nodes", "只在开场 / 收尾说（nodes）"],
    ["always", "每一幕都能说（always）"],
  ];
  [
    ["share_micro", "微事件", "silent", "默认 silent：只进状态和记忆，不出声。"],
    ["share_small", "小事件", "nodes", "默认 nodes：只在开场和收尾那两幕说。"],
    ["share_big", "大事件", "always", "默认 always：大事件每一幕都可以说。"],
  ].forEach(([key, label, fallback, hint]) => {
    const current = String(world.events[key] || fallback);
    const known = EVENT_SHARE_CHOICES.some(([value]) => value === current);
    eventSection._fields.appendChild(
      selectField(
        `${label}：要不要说出来`,
        known ? current : fallback,
        EVENT_SHARE_CHOICES,
        (value) => (world.events[key] = value),
        { hint },
      ),
    );
  });
  eventSection._fields.appendChild(
    checkboxField(
      "事件结果写进聊天留档",
      world.events.event_into_chat_log !== false,
      (value) => (world.events.event_into_chat_log = value),
      { hint: "写成「她自己身上发生的事」——不是她说的，但以后聊天时能自然提起。默认开。" },
    ),
  );
  eventSection._fields.appendChild(
    inputField(
      "谁能用 /vw event 投递事件",
      world.events.event_actor || "admin",
      (value) => (world.events.event_actor = value === "all" ? "all" : "admin"),
      { hint: "admin = 只有管理员（默认）；all = 群里所有人都可以给她安排事情。", placeholder: "admin / all" },
    ),
  );
  eventSection._fields.appendChild(
    inputField(
      "每一幕出图的概率",
      num(world.events.photo_tendency ?? world.events.photo_chance, 0.3),
      (value) => (world.events.photo_tendency = num(value, 0.3)),
      {
        hint:
          "事件每推进一幕或完结时各掷一次：同一幕最多一张，" +
          "总张数由下面那项兜着。默认 0.3；填 0 = 关闭。",
        type: "number",
        min: "0",
        max: "1",
        step: "0.05",
      },
    ),
  );
  eventSection._fields.appendChild(
    inputField(
      "一件事最多拍几张",
      num(world.events.photo_max_per_event, 3),
      (value) => (world.events.photo_max_per_event = num(value, 3)),
      {
        hint:
          "同一件事里出图的总张数上限，管着「这件事演太长会不会一路拍下去」。默认 3；填 0 = 不限。",
        type: "number",
        min: "0",
        max: "20",
        step: "1",
      },
    ),
  );
  eventSection._fields.appendChild(
    inputField(
      "事件出图用哪些动作",
      (world.events.photo_actions || []).join(", "),
      (value) =>
        (world.events.photo_actions = String(value)
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean)),
      {
        hint: "按顺序挑第一个启用的动作，写动作 id，用逗号分隔。默认 selfie, take_photo。",
        placeholder: "selfie, take_photo",
      },
    ),
  );
  eventSection._fields.appendChild(
    checkboxField(
      "判定结果影响情绪",
      world.events.result_emotion !== false,
      (value) => (world.events.result_emotion = value),
      {
        hint:
          "大成功 / 成功轻微抬高兴致，失败往下压一点（心潮与效价，保守幅度）。" +
          "关掉 = 判定只改能力值，不改情绪。",
      },
    ),
  );
  eventSection._fields.appendChild(genreEditor(world));
  const scaleFull = el("div", "full");
  scaleFull.appendChild(
    textareaField(
      "题材的尺度边界（可留空）",
      world.events.genre_scale || "",
      (value) => (world.events.genre_scale = value),
      {
        hint: "留空不额外限制。例如「不要写受伤」。与「不生成哪些事件」一正一反，都写进生成提示词。",
        rows: 2,
      },
    ),
  );
  eventSection._fields.appendChild(scaleFull);
  eventSection._fields.appendChild(
    checkboxField(
      "日程到点先问她一下（日程闸门）",
      world.events.schedule_gate !== false,
      (value) => (world.events.schedule_gate = value),
      {
        hint: "她正处理一件事时，睡觉 / 小睡 / 换地方这三类日程会先问她照做、推迟还是算了；其他日程照常执行。",
      },
    ),
  );
  form.appendChild(eventSection);
  form.appendChild(memeSettingsCard(world));

  /* --- 作息与夜晚 --- */
  world.night = world.night || {};
  const nightSection = settingsSection(
    "作息与夜晚",
    "夜晚时段决定「睡觉」这个动作什么时候可选，也决定熬夜的代价。",
    "默认 23:00–07:00 算夜里。起止小时填成一样表示没有夜晚时段：睡觉不受时段限制，熬夜代价也不生效。",
  );
  nightSection._fields.appendChild(
    inputField(
      "夜晚开始（小时，0~23）",
      num(world.night.start_hour, 23),
      (value) => (world.night.start_hour = num(value, 23)),
      {
        hint: "夜晚时段的起始整点，含该点。默认 23。",
        type: "number",
        min: "0",
        max: "23",
        step: "1",
      },
    ),
  );
  nightSection._fields.appendChild(
    inputField(
      "夜晚结束（小时，0~23）",
      num(world.night.end_hour, 7),
      (value) => (world.night.end_hour = num(value, 7)),
      {
        hint: "夜晚时段的结束整点，不含该点。默认 7，即 23:00–07:00 算夜里。",
        type: "number",
        min: "0",
        max: "23",
        step: "1",
      },
    ),
  );
  nightSection._fields.appendChild(
    checkboxField(
      "睡觉只在夜里可选",
      world.night.sleep_only_at_night !== false,
      (value) => (world.night.sleep_only_at_night = value),
      {
        hint:
          "开启后，非夜晚时段不向模型提供「睡觉」动作，模型写出也会被忽略。\n" +
          "关闭后任何时段都可以睡整觉。",
      },
    ),
  );
  nightSection._fields.appendChild(
    inputField(
      "熬夜时精力衰减倍数",
      num(world.events.stay_up_penalty, 1.5),
      (value) => (world.events.stay_up_penalty = num(value, 1.5)),
      {
        hint:
          "夜间醒着、以及为处理事件推迟睡觉时，精力衰减的倍数；两处取较大值，不叠加。\n" +
          "默认 1.5；填 1 表示不惩罚。",
        type: "number",
        min: "1",
        max: "3",
        step: "0.05",
      },
    ),
  );
  form.appendChild(nightSection);

  /* --- 干涉与线索 --- */
  const interveneSection = settingsSection(
    "干涉与线索",
    "需要拿主意的事，她会开口在群里求助——等群友回话，等不到就自己动手。",
    "等待不是冻结：她照常做自己的事、照常接群聊；同类的事不会反复问。",
  );
  interveneSection._fields.appendChild(
    checkboxField(
      "允许她开口求助",
      world.events.intervene_enabled !== false,
      (value) => (world.events.intervene_enabled = value),
      { hint: "关掉 = 这类事件她直接自己拿主意，不会在群里问。" },
    ),
  );
  interveneSection._fields.appendChild(
    checkboxField(
      "群友的建议影响判定",
      world.events.suggest_tools !== false,
      (value) => (world.events.suggest_tools = value),
      { hint: "关掉 = 群友的回应只当普通聊天，不改概率也不改她的选择。" },
    ),
  );
  const redLineFull = el("div", "full");
  redLineFull.appendChild(
    textareaField(
      "不生成哪些事件（每行一条）",
      (world.events.red_lines || []).join("\n"),
      (value) => {
        world.events.red_lines = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
      },
      {
        hint:
          "原样写进生成提示词，例如「不写自伤」「不写违法的事」。" +
          "建议留几条，免得模型把她卷进不该有的剧情。",
        rows: 3,
      },
    ),
  );
  interveneSection._fields.appendChild(redLineFull);
  form.appendChild(interveneSection);

  /* --- 调试输出 --- */
  const debugSection = settingsSection(
    "调试输出",
    "把插件内部的决定与动作也发到群里，方便直接观察她到底做了什么。",
    "平时不要开着：这些是给调试看的，会被群友看到。",
  );
  debugSection._fields.appendChild(
    echoTypesField(world),
  );
  form.appendChild(debugSection);

  /* --- 管理员 --- */
  const adminSection = settingsSection(
    "管理员",
    "除 AstrBot 管理员之外，额外允许使用管理指令的 QQ。",
    "这些 QQ 号能用重载、重置状态、改名片、跑日程等管理指令。",
    "管理员 QQ",
  );
  adminSection._fields.appendChild(
    tagField(
      "管理员 QQ",
      world.admin_ids || [],
      (value) => {
        world.admin_ids = value;
      },
      {
        hint: "这些 QQ 号也能用管理类指令（重载、重置状态、改名片、跑日程、调试）。AstrBot 管理员始终可用。",
        placeholder: "输入 QQ 号后按回车",
        emptyText: "（没有额外管理员：只有 AstrBot 的管理员能用管理指令）",
      },
    ),
  );
  form.appendChild(adminSection);

  /* --- 上下文 --- */
  world.context = world.context || {};
  const contextSection = settingsSection(
    "上下文",
    "群聊记录的留档与提示词用量，以及超出上限时的处理。",
    "留档会持久化，重启后还在；带进提示词的那份可以更小，避免提示词越来越长。",
  );
  contextSection._fields.appendChild(
    inputField(
      "多久内算「还热乎」",
      num(world.decider.chat_window_minutes, 180),
      (value) => (world.decider.chat_window_minutes = num(value, 180)),
      {
        hint: "超过这个时间的聊天不会被带进提示词（也还是留在留档里）。单位：分钟。",
        type: "number",
        min: 1,
      },
    ),
  );
  contextSection._fields.appendChild(
    inputField(
      "留档保留多少条",
      num(world.context.chat_history_max, 300),
      (value) => (world.context.chat_history_max = num(value, 300)),
      {
        hint: "保存在数据库里的原始群聊条数，重启后可以恢复。带进提示词的只有上面那一小份。",
        type: "number",
        min: 20,
      },
    ),
  );
  contextSection._fields.appendChild(
    inputField(
      "每个会话带多少行（还没回过的）",
      num(world.context.chat_lines, 40),
      (value) => {
        world.context.chat_lines = Math.max(1, Math.round(num(value, 40)));
      },
      {
        hint: "同一个人连着说的几句算一行；每个会话各算各的，私聊聊得多不会挤掉群里的。",
        type: "number",
        min: 1,
      },
    ),
  );
  contextSection._fields.appendChild(
    inputField(
      "已回过的那批带多少行",
      num(world.context.chat_answered_lines, 40),
      (value) => {
        world.context.chat_answered_lines = Math.max(1, Math.round(num(value, 40)));
      },
      {
        hint: "「这里刚聊过的（你已经回过话了）」最多带几行，不受那 60 分钟时间窗限制。",
        type: "number",
        min: 1,
      },
    ),
  );
  contextSection._fields.appendChild(
    minuteSliderField(
      "别处同时听到的带多少行",
      num(world.context.chat_elsewhere_lines, 12),
      (value) => {
        world.context.chat_elsewhere_lines = Math.max(1, Math.round(num(value, 12)));
      },
      {
        min: 1,
        max: 40,
        step: 1,
        unit: "行",
        hint: "同一个她在别的群 / 私聊里说的话，只当背景；行数越多提示词越长（标准 12 行）。",
      },
    ),
  );
  contextSection._fields.appendChild(
    checkboxField(
      "把 AstrBot 自己的会话历史也交给她",
      world.context.use_host_history === true,
      (value) => (world.context.use_host_history = value === true),
      {
        hint: "默认不带：宿主那份里常有别的机器人的话、也可能是几小时前的，容易答非所问。",
        confirm: "打开后她会看到 AstrBot 自己记的那段会话历史（可能含别的机器人说过的话、也可能是几小时前的）。确认那段里有她需要的信息再打开。",
      },
    ),
  );
  contextSection._fields.appendChild(
    inputField(
      "聊天记录总字数上限",
      num(world.context.chat_total_chars, 16000),
      (value) => (world.context.chat_total_chars = num(value, 16000)),
      {
        hint: "整段聊天记录（这里 + 已回过 + 别处）的字数预算：超了先丢最早的背景。",
        type: "number",
        min: 400,
      },
    ),
  );
  contextSection._fields.appendChild(
    inputField(
      "「刚聊过什么」有效期（分钟）",
      num(world.context.chat_note_max_minutes, 30),
      (value) => {
        world.context.chat_note_max_minutes = Math.max(0, Math.round(num(value, 30)));
      },
      {
        hint: "她上一轮写的那句话题背景最多挂多久，超时就不带了；0 = 不限。",
        type: "number",
        min: 0,
      },
    ),
  );
  contextSection._fields.appendChild(
    pillsField(
      "留档超出上限时的处理",
      world.context.chat_overflow || "compress",
      [
        {
          key: "discard",
          label: "直接丢弃最早的",
          hint: "不额外调用模型，最省；代价是更早的聊天内容会丢失。",
        },
        {
          key: "compress",
          label: "压成摘要",
          hint: "用「上下文压缩模型」把较早的聊天压成一段摘要，摘要会一直带在提示词里。",
        },
      ],
      (value) => {
        world.context.chat_overflow = value;
        renderSettings();
      },
      {},
    ),
  );
  contextSection._fields.appendChild(
    inputField(
      "一次最多带几张图（没配转述模型时）",
      num(world.context.image_max, 3),
      (value) => (world.context.image_max = Math.max(1, Math.round(num(value, 3)))),
      {
        hint:
          "一次回复最多把几张图直接交给能看图的主模型：超出的先来的旧图会转述成文字。",
        type: "number",
        min: 1,
      },
    ),
  );
  contextSection._fields.appendChild(
    pillsField(
      "聊天记录里的图",
      world.context.chat_image_inline || "auto",
      [
        {
          key: "auto",
          label: "自动",
          hint: "读 AstrBot 里主模型勾选的模态：支持图像就直接把聊天记录里的图发过去，读不到就不发。",
        },
        {
          key: "always",
          label: "总是发",
          hint: "不管检测结果都发（确认主模型能吃图时用）；主模型不支持时会退回纯文字重试。",
        },
        {
          key: "never",
          label: "只发描述",
          hint: "图只以图片转述的文字形式出现，不占用主模型的图像输入。",
        },
      ],
      (value) => {
        world.context.chat_image_inline = value;
        renderSettings();
      },
      {},
    ),
  );
  form.appendChild(contextSection);

  /* --- 用户画像与睡眠整理 --- */
  const profileSection = settingsSection(
    "用户画像",
    "她认识的人：画像、关系、好感度，以及睡着时怎么整理记忆。",
    "画像会在每一轮提示词里给出「你在跟谁说话」；睡眠整理把这段时间的经历消化成记忆与画像，" +
      "一段睡眠最多两次（睡下 20 分钟一次、睡满 5 小时补一次）。",
  );
  profileSection._fields.appendChild(
    pillsField(
      "用户画像",
      world.profile && world.profile.enabled === false ? "off" : "on",
      [
        { key: "on", label: "开", hint: "记画像、记关系与好感度，并写进提示词。" },
        { key: "off", label: "关", hint: "完全不记，也不往提示词里带。" },
      ],
      (value) => {
        world.profile = world.profile || {};
        world.profile.enabled = value === "on";
        renderSettings();
      },
      {},
    ),
  );
  profileSection._fields.appendChild(
    pillsField(
      "睡眠整理",
      world.profile && world.profile.consolidate_enabled === false ? "off" : "on",
      [
        { key: "on", label: "开", hint: "她睡着时消化这段时间的经历（记忆 + 画像）。" },
        { key: "off", label: "关", hint: "不整理；记忆只按日常节奏累积。" },
      ],
      (value) => {
        world.profile = world.profile || {};
        world.profile.consolidate_enabled = value === "on";
        renderSettings();
      },
      {},
    ),
  );
  profileSection._fields.appendChild(
    inputField(
      "睡下多久开始整理（分钟）",
      num(world.profile && world.profile.sleep_consolidate_minutes, 20),
      (value) => {
        world.profile = world.profile || {};
        world.profile.sleep_consolidate_minutes = Math.max(
          1,
          Math.round(num(value, 20)),
        );
      },
      {
        hint: "睡沉了再整理：一段睡眠的第一次整理在这里。",
        type: "number",
        min: 1,
      },
    ),
  );
  profileSection._fields.appendChild(
    inputField(
      "睡满多久补一次（分钟，0 = 只整理一次）",
      num(world.profile && world.profile.sleep_consolidate_late_minutes, 300),
      (value) => {
        world.profile = world.profile || {};
        world.profile.sleep_consolidate_late_minutes = Math.max(
          0,
          Math.round(num(value, 300)),
        );
      },
      {
        hint: "睡到后半段补一次；一段睡眠最多两次。",
        type: "number",
        min: 0,
      },
    ),
  );
  profileSection._fields.appendChild(
    pillsField(
      "小睡也轻整理",
      world.profile && world.profile.nap_consolidate === false ? "off" : "on",
      [
        { key: "on", label: "开", hint: "小睡做要点化 + 刷新缩略版，不碰关系与事实；梦另有一个开关管着（默认开着）。" },
        { key: "off", label: "关", hint: "小睡完全不整理。" },
      ],
      (value) => {
        world.profile = world.profile || {};
        world.profile.nap_consolidate = value === "on";
        renderSettings();
      },
      {},
    ),
  );
  profileSection._fields.appendChild(
    inputField(
      "提示词里最多带几个其他人",
      num(world.profile && world.profile.digest_limit, 5),
      (value) => {
        world.profile = world.profile || {};
        world.profile.digest_limit = Math.max(1, Math.round(num(value, 5)));
      },
      { hint: "当前说话人永远是全文；群里其他人各给一行缩略版。", type: "number", min: 1 },
    ),
  );
  profileSection._fields.appendChild(el("div", "sub-title", "想念"));
  [
    [
      "想念增长/分钟",
      "miss_growth_per_min",
      0.0006,
      "只在她没跟这个人说话时才涨；越大越容易想起某个人。",
      "0.0001",
    ],
    [
      "孤独加成",
      "miss_loneliness_weight",
      0.8,
      "越孤独涨得越快：系数 = 1 + 这个值 × 孤独感（默认 0.8，最多快 1.8 倍）。",
      "0.1",
    ],
    [
      "多少开始想他",
      "miss_threshold",
      0.6,
      "想念超过这个值才写进提示词（「你有点想他们了」）。",
      "0.05",
    ],
    [
      "提示词里最多写几个人",
      "miss_limit",
      3,
      "超过阈值的按想念程度取前几名。",
      "1",
    ],
    [
      "熟到哪一档才会想他",
      "miss_min_level",
      3,
      "关系档位下标，3 = 熟人（默认）：还停在「客气」的人不会出现在想念里；0 = 不限。",
      "1",
    ],
    [
      "聊完多久才会再想他（最短/最长，分钟）",
      "miss_cooldown_min_minutes",
      45,
      "刚聊过（或刚去找过他）之后先等一段，在这两个值之间随机取。",
      "5",
    ],
  ].forEach(([label, key, fallback, hint, step]) => {
    profileSection._fields.appendChild(
      inputField(
        label,
        num(world.profile && world.profile[key], fallback),
        (value) => {
          world.profile = world.profile || {};
          world.profile[key] = Math.max(0, num(value, fallback));
        },
        { hint, type: "number", step },
      ),
    );
  });
  profileSection._fields.appendChild(
    inputField(
      "想念冷却上限（分钟）",
      num(world.profile && world.profile.miss_cooldown_max_minutes, 240),
      (value) => {
        world.profile = world.profile || {};
        world.profile.miss_cooldown_max_minutes = Math.max(0, Math.round(num(value, 240)));
      },
      { hint: "和上面那个「最短」一起组成随机区间，上限不会小于下限。", type: "number", step: "5" },
    ),
  );
  profileSection._fields.appendChild(
    pillsField(
      "想他想得不行就主动找他",
      world.profile && world.profile.miss_push_enabled === false ? "off" : "on",
      [
        { key: "on", label: "开", hint: "想念到「软推」阈值时，她自己决定去哪说（私聊或群里）。" },
        { key: "off", label: "关", hint: "只在提示词里提一句，不主动找。" },
      ],
      (value) => {
        world.profile = world.profile || {};
        world.profile.miss_push_enabled = value === "on";
        renderSettings();
      },
      {},
    ),
  );
  profileSection._fields.appendChild(el("div", "sub-title", "主动问"));
  profileSection._fields.appendChild(
    pillsField(
      "主动问还不知道的事",
      world.profile && world.profile.ask_about_enabled === false ? "off" : "on",
      [
        {
          key: "on",
          label: "开",
          hint: "关系够熟、好奇心又高的时候，她自己找机会问一句对方的事。",
        },
        { key: "off", label: "关", hint: "永远不问，画像只能靠她平时的观察。" },
      ],
      (value) => {
        world.profile = world.profile || {};
        world.profile.ask_about_enabled = value === "on";
        renderSettings();
      },
      {},
    ),
  );
  [
    [
      "熟到第几档才问",
      "ask_about_min_level",
      3,
      "分级表的下标（0 起）：不够熟就不打听，免得像查户口。",
      "1",
    ],
    [
      "每天最多问几件",
      "ask_about_daily_max",
      3,
      "整个会话组一天的总数上限。",
      "1",
    ],
    [
      "对同一个人隔多久再问（小时）",
      "ask_about_person_gap_hours",
      24,
      "同一个人一次只提一件，免得一晚上把生日年龄挨个问一遍。",
      "1",
    ],
    [
      "同一件隔几天才能再问",
      "ask_about_cooldown_days",
      7,
      "问过的记一笔，这段时间里不再重复提。",
      "1",
    ],
  ].forEach(([label, key, fallback, hint, step]) => {
    profileSection._fields.appendChild(
      inputField(
        label,
        num(world.profile && world.profile[key], fallback),
        (value) => {
          world.profile = world.profile || {};
          world.profile[key] = Math.max(0, Math.round(num(value, fallback)));
        },
        { hint, type: "number", step },
      ),
    );
  });
  profileSection._fields.appendChild(
    textareaField(
      "想打听的事（一行一个）",
      (
        (world.profile && world.profile.ask_about_fields) || [
          "性别",
          "生日",
          "年龄",
          "爱吃的东西",
          "所在地",
        ]
      ).join("\n"),
      (value) => {
        world.profile = world.profile || {};
        world.profile.ask_about_fields = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
      },
      {
        rows: 4,
        hint: "留空 = 不问；已经记进画像的那件不会再问。",
      },
    ),
  );
  profileSection._fields.appendChild(el("div", "sub-title", "记仇"));
  profileSection._fields.appendChild(
    pillsField(
      "会不会记着他一笔账",
      world.profile && world.profile.grudge_enabled === false ? "off" : "on",
      [
        { key: "on", label: "开", hint: "他做了让你生气的事（未兑现承诺、失约等），记录一条。" },
        { key: "off", label: "关", hint: "不记，什么都当场过去。" },
      ],
      (value) => {
        world.profile = world.profile || {};
        world.profile.grudge_enabled = value === "on";
        renderSettings();
      },
      {},
    ),
  );
  [
    ["一笔账记几天", "grudge_days", 7, "到期自己就淡了，并写进记忆。", "1"],
    ["同时最多记几笔", "grudge_max", 2, "整个会话组算一份；同一个人最多一笔。", "1"],
    ["一天最多记几笔", "grudge_daily_max", 1, "不让它变成天天记仇。", "1"],
    ["气着时降几档亲密", "grudge_level_drop", 1, "只在这一档的判定上降，关系与好感数值都不动。", "1"],
  ].forEach(([label, key, fallback, hint, step]) => {
    profileSection._fields.appendChild(
      inputField(
        label,
        num(world.profile && world.profile[key], fallback),
        (value) => {
          world.profile = world.profile || {};
          world.profile[key] = Math.max(0, Math.round(num(value, fallback)));
        },
        { hint, type: "number", step },
      ),
    );
  });
  profileSection._fields.appendChild(el("div", "sub-title", "她自己的事"));
  profileSection._fields.appendChild(
    checkboxField(
      "记她自己答应过、想做的事",
      !(world.state_dynamics && world.state_dynamics.own_topic_enabled === false),
      (value) => {
        world.state_dynamics = world.state_dynamics || {};
        world.state_dynamics.own_topic_enabled = value;
      },
      { hint: "「答应给他看照片」这种她自己还没做的事，她会记着并找机会做掉。" },
    ),
  );
  [
    ["同时最多记几件", "own_topic_max", 2, "多了她会变成一个待办清单。", "1"],
    ["一件记几天", "own_topic_days", 3, "到期后清除：要么早已完成，要么她并不在意。", "1"],
  ].forEach(([label, key, fallback, hint, step]) => {
    profileSection._fields.appendChild(
      inputField(
        label,
        num(world.state_dynamics && world.state_dynamics[key], fallback),
        (value) => {
          world.state_dynamics = world.state_dynamics || {};
          world.state_dynamics[key] = Math.max(0, Math.round(num(value, fallback)));
        },
        { hint, type: "number", step },
      ),
    );
  });
  profileSection._fields.appendChild(
    textareaField(
      "称呼黑名单（一行一个）",
      ((world.profile && world.profile.call_name_blacklist) || []).join("\n"),
      (value) => {
        world.profile = world.profile || {};
        world.profile.call_name_blacklist = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
      },
      {
        rows: 3,
        hint: "命中的称呼直接拒绝，她不会这么叫他。",
      },
    ),
  );
  profileSection._fields.appendChild(bondsEditor(world));
  profileSection._fields.appendChild(levelsEditor(world));
  form.appendChild(profileSection);

  /* --- 图片转述 --- */
  const visionSection = settingsSection(
    "图片转述",
    "在插件配置里选好「图片转述模型」之后，群里发送的图片会先转成文字再进入上下文。",
    "只把画面写成文字：类型、文字、画面里真有的东西。" +
      "与话题无关，因此可以按图片缓存，同一张图片只识别一次；" +
      "这张图和正在聊的事有什么关系，交给主模型自己判断。",
  );
  // 看图提示词用内置默认，编辑器不提供修改入口（升级后识别效果才稳定）
  visionSection._fields.appendChild(
    el("p", "hint", "看图使用内置提示词并自动按图片内容去重缓存。"),
  );
  const cacheStats = (ui.config && ui.config.vision_cache) || {};
  visionSection._fields.appendChild(
    el(
      "p",
      "muted full",
      `已记住 ${num(cacheStats.entries, 0)} 张图，累计省下 ${num(
        cacheStats.hits,
        0,
      )} 次识别（本次运行 ${num(cacheStats.session_hits, 0)} 次）。`,
    ),
  );
  const media = (ui.config && ui.config.media) || {};
  // 看图接话（S6）：不依赖意图路由，她自己看一眼觉得有意思就接一句
  visionSection._fields.appendChild(
    checkboxField(
      "看到有意思的图会自己接一句",
      world.media.reaction_enabled !== false,
      (value) => (world.media.reaction_enabled = value),
      {
        hint: "群里有人发图、没点她名：她自己看一眼，觉得有意思就在下一拍接一句。不装意图路由也生效。",
      },
    ),
  );
  visionSection._fields.appendChild(
    minuteSliderField(
      "同一个群两次之间至少隔",
      num(world.media.reaction_cooldown_minutes, 15),
      (value) => (world.media.reaction_cooldown_minutes = value),
      { hint: "标准 15 分钟；拖到 0 就是不限。" },
    ),
  );
  visionSection._fields.appendChild(
    inputField(
      "几分钟内还值得开口",
      num(world.media.reaction_window_minutes, 5),
      (value) => (world.media.reaction_window_minutes = num(value, 5)),
      { hint: "收到图之后过了这么久还没说上话，就不再补了。", type: "number", min: 1 },
    ),
  );
  visionSection._fields.appendChild(
    inputField(
      "多有意思才值得开口（0~3）",
      num(world.media.reaction_interest, 2),
      (value) => (world.media.reaction_interest = num(value, 2)),
      { hint: "0 = 不评，来图就说；2 = 有点意思才说；3 = 只对特别好笑的开口。", type: "number", min: 0, max: 3 },
    ),
  );
  const mediaCount = num(media.count, 0);
  const mediaBytes = num(media.total_bytes, 0);
  const mediaBox = el("div", "full");
  mediaBox.appendChild(
    el(
      "p",
      "muted",
      mediaCount
        ? `本机留了 ${mediaCount} 张图（约 ${formatBytes(mediaBytes)}），保留 ${num(
            (media.limits || {}).retention_days,
            14,
          )} 天、最多 ${num((media.limits || {}).max_total_mb, 512)} MB。`
        : "本机图片资产库还是空的：收进来的图会各留一份副本，平台的临时地址过期了也还找得回来。",
    ),
  );
  const mediaClean = el("button", "ghost small", "清理过期图片…");
  mediaClean.addEventListener("click", async () => {
    try {
      const plan = await apiPost("media/gc", {});
      const count = num(plan.removed_count, 0);
      if (!count) {
        toast("没有需要清理的图片（在保留期内、或者正被引用）");
        return;
      }
      // 插件页在 sandbox iframe 里（没有 allow-modals）：裸 confirm 会被浏览器直接
      // 拦掉并返回 false，点了像"没反应"。统一走 confirmDialog。
      const ok = await confirmDialog({
        title: "清理过期图片",
        message:
          `这一下会删掉 ${count} 张图片（约 ${formatBytes(num(plan.removed_bytes, 0))}）。\n` +
            "只删本机缓存里没人引用的副本，聊天记录里的原图不受影响。要清理吗？",
      });
      if (!ok) {
        return;
      }
      const done = await apiPost("media/gc", { confirm: true });
      toast(`已清理 ${num(done.removed_count, 0)} 张图片`);
      await loadAll();
    } catch (error) {
      toast(error.message || "清理失败");
    }
  });
  mediaBox.appendChild(mediaClean);
  visionSection._fields.appendChild(mediaBox);
  visionSection._fields.appendChild(
    checkboxField(
      "合并转发压成摘要",
      world.vision.forward_summary !== false,
      (value) => {
        world.vision.forward_summary = value;
      },
      {
        hint: "把转发的聊天记录（含里面的图）交给看图模型读一遍，压成一段摘要替换进聊天记录；关掉则只落一句「这是一条转发的聊天记录」。",
      },
    ),
  );
  form.appendChild(visionSection);

  /* --- 简易人设（给打杂模型） --- */
  const briefSection = settingsSection(
    "简易人设（给打杂模型）",
    "生成事件、整理结果时给打杂模型的人设摘要：只留说话风格，不带世界观和背景故事。",
    "按人格缓存：换人格或改主人设之后要重新生成一次（键跟着人设内容变）。没生成过就退回主人设前 200 字。",
    "persona_brief",
  );
  const briefFull = el("div", "full");
  const briefArea = document.createElement("textarea");
  briefArea.rows = 4;
  briefArea.id = "persona-brief-text";
  briefArea.placeholder = "还没有生成，点下面的按钮从主人设生成一段";
  briefFull.appendChild(fieldHead("简易人设"));
  briefFull.appendChild(briefArea);
  const briefRow = el("div", "row");
  const briefGenerate = el("button", "small primary", "从主人设生成");
  briefGenerate.type = "button";
  briefGenerate.addEventListener("click", async () => {
    const sessionId = $("status-session") ? $("status-session").value : "";
    if (!sessionId) {
      toast("先在「实时状态」里选一个会话");
      return;
    }
    briefGenerate.disabled = true;
    briefGenerate.textContent = "生成中…";
    try {
      const data = await apiPost("persona-brief", { session: sessionId, generate: true });
      const state = (data && data.persona_brief) || {};
      briefArea.value = state.brief || "";
      toast("已生成，点右上角「保存」后生效。");
    } catch (error) {
      toast(`生成失败：${error.message || error}`);
    } finally {
      briefGenerate.disabled = false;
      briefGenerate.textContent = "从主人设生成";
    }
  });
  const briefSave = el("button", "small ghost", "保存到这个人格");
  briefSave.type = "button";
  briefSave.addEventListener("click", async () => {
    const sessionId = $("status-session") ? $("status-session").value : "";
    if (!sessionId) {
      toast("先在「实时状态」里选一个会话");
      return;
    }
    try {
      await apiPost("persona-brief", { session: sessionId, brief: briefArea.value });
      toast("已保存（立即生效）");
    } catch (error) {
      toast(`保存失败：${error.message || error}`);
    }
  });
  briefRow.appendChild(briefGenerate);
  briefRow.appendChild(briefSave);
  briefFull.appendChild(briefRow);
  const briefNote = el("p", "muted", "正在读取…");
  briefFull.appendChild(briefNote);
  briefFull.appendChild(
    el("p", "muted", "提示：这段摘要给打杂模型用，主人格用的是完整人设。它不跟预设走，按人格单独存。")
  );
  // 打开页面就把这一份读出来：以前只在点过"生成"之后才填，重开页面看着像是被重置了
  async function loadPersonaBrief({ overwrite = false } = {}) {
    const sessionId = $("status-session") ? $("status-session").value : "";
    if (!sessionId) {
      briefNote.textContent = "先在「实时状态」里选一个会话。";
      return;
    }
    try {
      const data = await apiGet("persona-brief", { session: sessionId });
      const state = (data && data.persona_brief) || {};
      const brief = String(state.brief || "");
      if (!brief) {
        const latest = (state.latest && state.latest.brief) || "";
        const latestAt = Number((state.latest && state.latest.at) || 0);
        if (latest) {
          if (overwrite || !briefArea.value.trim()) briefArea.value = latest;
          const when = latestAt ? `（${agoText(Date.now() / 1000 - latestAt)}）` : "";
          briefNote.textContent =
            `当前会话读出的人设和这份不一致${when}，先显示上次那份；` +
            "点「从主人设生成」会按现在的人设重写。";
        } else {
          briefNote.textContent =
            "还没有生成过：打杂模型会退回到主人设前 200 字。";
        }
        return;
      }
      if (overwrite || !briefArea.value.trim()) briefArea.value = brief;
      const source = state.source === "generated" ? "由主人设生成" : "手动保存";
      const at = Number(state.at || 0);
      const when = at ? ` · ${agoText(Date.now() / 1000 - at)}` : "";
      briefNote.textContent =
        `${source}${when}（按 ${Number(state.persona_chars || 0)} 字的人设）`;
    } catch (error) {
      briefNote.textContent = `读取失败：${error.message || error}`;
    }
  }
  ui.loadPersonaBrief = loadPersonaBrief;
  loadPersonaBrief();
  briefSection._fields.appendChild(briefFull);
  // 「她这个人」相关的设置都收在人设那一节下面：简易人设紧跟主人设
  if (personaSection && personaSection.parentElement === form) {
    personaSection.insertAdjacentElement("afterend", briefSection);
  } else {
    form.appendChild(briefSection);
  }

  /* --- 天气 --- */
  world.weather = world.weather || {};
  const weather = settingsSection(
    "天气",
    "她所在城市的天气：后台每隔几小时静默查一次，查到的结果会当背景写进提示词。",
    "填了城市就按它查，不用模型猜；超过「多旧就不再提」的时间后，提示词里不再带这份天气。" +
      "当前天气也会显示在地图页顶部。",
  );
  weather._fields.appendChild(
    checkboxField(
      "启用天气",
      world.weather.enabled !== false,
      (value) => (world.weather.enabled = value),
      { hint: "关闭后不后台查天气、也不写进提示词；她主动查天气照常可用。" },
    ),
  );
  weather._fields.appendChild(
    inputField(
      "所属城市",
      world.weather.city || "",
      (value) => (world.weather.city = value.trim()),
      {
        hint: "例如「武汉」。留空就让辅助模型按聊天内容推断，容易猜偏，建议填上。",
        placeholder: "例如 武汉",
      },
    ),
  );
  weather._fields.appendChild(
    inputField(
      "每隔几小时查一次",
      num(world.weather.refresh_hours, 2),
      (value) => (world.weather.refresh_hours = Math.max(0, num(value, 2))),
      {
        hint: "默认 2 小时。她主动查过天气后，这个倒计时从头算。填 0 = 不在后台查。",
        type: "number",
        min: 0,
      },
    ),
  );
  weather._fields.appendChild(
    inputField(
      "多旧就不再提",
      num(world.weather.stale_hours, 24),
      (value) => (world.weather.stale_hours = Math.max(0, num(value, 24))),
      {
        hint: "默认 24 小时；超过这个时长的天气不写进提示词，横幅仍显示并标注时间。",
        type: "number",
        min: 0,
      },
    ),
  );
  form.appendChild(weather);

  /* --- 群名片 --- */
  const nickname = settingsSection(
    "群名片同步",
    "把她的状态显示在群名片上（例如「小鲸鱼 | 睡觉中」）。只有部分平台支持。",
    "不支持的平台会自动跳过；私聊不处理。",
  );
  nickname._fields.appendChild(
    checkboxField(
      "启用群名片同步",
      world.nickname_sync.enabled !== false,
      (value) => (world.nickname_sync.enabled = value),
      { hint: "关闭后插件不会改她的名片。" },
    ),
  );
  nickname._fields.appendChild(
    inputField("名片模板", world.nickname_sync.template || "{base} | {status}", (value) => {
      world.nickname_sync.template = value;
    }, { hint: "{base} 是原名，{status} 是状态文案，例如「{base}（{status}）」。" }),
  );
  nickname._fields.appendChild(
    inputField("名片最大长度", num(world.nickname_sync.max_length, 30), (value) => {
      world.nickname_sync.max_length = num(value, 30);
    }, { hint: "超出会被截断，避免超过平台限制。", type: "number" }),
  );
  nickname._fields.appendChild(
    inputField("改名冷却（秒）", num(world.nickname_sync.cooldown_seconds, 60), (value) => {
      world.nickname_sync.cooldown_seconds = num(value, 60);
    }, { hint: "两次改名片之间至少隔多久，防止频繁调用平台接口。", type: "number" }),
  );
  nickname._fields.appendChild(
    inputField(
      "事件进行中显示什么",
      world.nickname_sync.event_text ?? "事件中",
      (value) => (world.nickname_sync.event_text = value),
      {
        hint: "她手上有一件没演完的事时，名片显示这截文字（默认「事件中」）；留空则不特别标注。",
      },
    ),
  );
  nickname._fields.appendChild(
    el(
      "p",
      "muted full",
      "「显示什么文案」现在写在它自己身上：动作编辑页的「执行中名片文案」、地点属性里的「在这里时名片文案」；" +
        "这里只保留开关、模板这些通用规则。",
    ),
  );
  form.appendChild(nickname);

  /* --- 内容安全 --- */
  const safety = settingsSection(
    "内容安全与隐私",
    "命中屏蔽词的消息不会进入世界（也不会进她的提示词）。",
    "用户还可以在群里用 /vw forget me 删除关于自己的记忆。",
  );
  const safetyFull = el("div", "full");
  safetyFull.appendChild(
    textareaField(
      "屏蔽词（每行一个）",
      (world.content_safety.blocked_words || []).join("\n"),
      (value) => {
        world.content_safety.blocked_words = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
      },
      { hint: "整条消息包含任意一个词就跳过处理。", rows: 3 },
    ),
  );
  safety._fields.appendChild(safetyFull);
  const blockFull = el("div", "full");
  blockFull.appendChild(
    textareaField(
      "会话黑名单（每行一个）",
      (world.content_safety.session_blocklist || []).join("\n"),
      (value) => {
        world.content_safety.session_blocklist = value
          .split("\n")
          .map((item) => item.trim())
          .filter(Boolean);
      },
      { hint: "这些会话即使在白名单里也不生效。", rows: 2 },
    ),
  );
  safety._fields.appendChild(blockFull);
  form.appendChild(safety);

  /* --- 高级：原始 JSON --- */
  const advanced = document.createElement("details");
  advanced.className = "raw-json";
  advanced.id = "world-json-editor";
  advanced.appendChild(el("summary", "", "高级：直接编辑 world.json"));
  const rawArea = document.createElement("textarea");
  rawArea.rows = 12;
  rawArea.value = JSON.stringify(world, null, 2);
  const applyButton = el("button", "small primary", "应用这段 JSON");
  applyButton.type = "button";
  applyButton.addEventListener("click", () => {
    try {
      const parsed = JSON.parse(rawArea.value);
      ui.config.world = parsed;
      renderEverything();
      toast("已应用到编辑器，点右上角「保存」后生效。");
    } catch (error) {
      toast(`JSON 解析失败：${error.message}`);
    }
  });
  advanced.appendChild(rawArea);
  advanced.appendChild(applyButton);
  form.appendChild(advanced);

  // 低频但一个都不能少的字段收进「高级设置」，页面第一眼只剩要改的东西
  collapseAdvancedFields(form);
  // 分类标签：只影响显示，不影响存下来的数据结构
  renderSettingsMode();
}

async function savePassword() {
  try {
    await apiPost("auth/password", {
      old_password: $("pwd-old").value,
      new_password: $("pwd-new").value,
    });
    toast("密码已更新");
    $("pwd-old").value = "";
    $("pwd-new").value = "";
  } catch (error) {
    toast(error.message || "修改密码失败");
  }
}

async function restoreDefault() {
  const ok = await confirmDialog({
    title: "恢复默认配置？",
    message: "地图、动作、日程、会话白名单、全局设置都会回到初始状态。记忆（state.db）不会被删除。",
    confirmText: "恢复默认",
  });
  if (!ok) return;
  try {
    await apiPost("restore-default", { scope: "all" });
    toast("已恢复默认配置");
    await loadAll();
  } catch (error) {
    toast(error.message || "恢复失败");
  }
}

