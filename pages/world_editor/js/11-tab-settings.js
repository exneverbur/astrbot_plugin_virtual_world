/* ================================================================== */
/* 全局设置                                                            */
/* ================================================================== */

/** 全局设置的分组：小节标题 → 左侧目录分类。 */
const SETTINGS_TABS = [
  {
    key: "profile",
    icon: "✦",
    label: "角色身份",
    hint: "名字、性别、角色卡、辅助人设摘要",
    sections: ["persona", "persona_brief"],
  },
  {
    key: "state",
    icon: "◈",
    label: "状态与外观",
    hint: "基础能力、状态变化速度、睡眠打断、群名片",
    sections: ["状态变化速度", "她的本事（能力值）", "睡眠与打断", "群名片同步"],
  },
  {
    key: "talk",
    icon: "💬",
    label: "对话与决策",
    hint: "主动意愿、发言预算、节奏分句、语义检索",
    sections: [
      "性格与习惯",
      "孤独感与插话",
      "无人回应时的处理",
      "说话频率与预算",
      "说话节奏",
      "追问",
      "私聊",
      "表达变奏",
      "拐话头",
      "接龙与复读",
      "热冷路径记账",
      "谈资",
      "语义检索（向量索引）",
      "boredom_online",
    ],
  },
  {
    key: "world",
    icon: "🌐",
    label: "世界与生活",
    hint: "世界规则、初始状态、事件、工具、天气、表情包",
    sections: [
      "世界与生活",
      "她的初始状态",
      "事件",
      "作息与夜晚",
      "干涉与线索",
      "工具",
      "天气",
      "表情包",
    ],
  },
  {
    key: "mind",
    icon: "🧠",
    label: "记忆与上下文",
    hint: "长期记忆、知识卡、用户画像、上下文、图片转述",
    sections: [
      "记忆",
      "记忆与知识",
      "memory_budget",
      "知识卡",
      "dream",
      "用户画像",
      "上下文",
      "图片转述",
    ],
  },
  {
    key: "advanced",
    icon: "⚙",
    label: "高级能力",
    hint: "Agent 自主能力、联网搜索、存储与清理",
    sections: ["Agent（自主能力）", "联网搜索", "存储"],
  },
  {
    key: "extensions",
    icon: "🧩",
    label: "扩展管理",
    hint: "已安装的扩展包及其独立配置",
    sections: ["扩展"],
  },
  {
    key: "debug",
    icon: "🛡",
    label: "调试与安全",
    hint: "管理员、调试输出、内容安全与访问密码",
    sections: ["管理员", "调试输出", "内容安全与隐私"],
  },
];

function settingsTabOf(section) {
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
const DASHBOARD_THEME_KEY = "vw-settings-bg-theme";
const DASHBOARD_THEMES = ["aurora", "stargaze", "minimal"];
const CUSTOM_BG_THEME_RE = /^custom:[A-Za-z0-9][A-Za-z0-9._-]{0,79}\.(png|jpg|jpeg|webp|gif)$/i;
const dashboardBgCache = new Map();
let dashboardThemeSeq = 0;
let settingsRedesignControlsBound = false;

const BUILTIN_DASHBOARD_BACKDROPS = [
  { id: "aurora", name: "星象微光", desc: "蓝紫极光与金色星轨光晕", kind: "jpg" },
  { id: "stargaze", name: "星夜窗景", desc: "柔和日系星夜书桌氛围图", kind: "jpg" },
  { id: "minimal", name: "极简纯色", desc: "纯净低对比双色渐变背景", kind: "minimal" },
];

function isValidDashboardTheme(theme) {
  const text = String(theme || "").trim();
  const lower = text.toLowerCase();
  if (DASHBOARD_THEMES.includes(lower)) return true;
  return CUSTOM_BG_THEME_RE.test(text) && !text.includes("..");
}

function normalizeDashboardTheme(theme) {
  const text = String(theme || "").trim();
  const lower = text.toLowerCase();
  if (DASHBOARD_THEMES.includes(lower)) return lower;
  if (CUSTOM_BG_THEME_RE.test(text) && !text.includes("..")) return text;
  return "stargaze";
}

/** 概览 / 详细模式：默认展示配置概览看板，选择记录在本地。 */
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
    /* 隐私模式忽略本地存储错误 */
  }
  renderSettingsMode();
}

function readDashboardTheme() {
  const worldTheme =
    ui.config && ui.config.world && typeof ui.config.world.ui_dashboard_theme === "string"
      ? ui.config.world.ui_dashboard_theme.trim()
      : "";
  if (isValidDashboardTheme(worldTheme)) return normalizeDashboardTheme(worldTheme);
  try {
    const cached = String(window.localStorage.getItem(DASHBOARD_THEME_KEY) || "").trim();
    if (isValidDashboardTheme(cached)) return normalizeDashboardTheme(cached);
  } catch (error) {
    /* ignore */
  }
  return "stargaze";
}

function applyDashboardTheme(theme, persist = false) {
  const next = normalizeDashboardTheme(theme);
  const seq = ++dashboardThemeSeq;
  const canvases = Array.from(document.querySelectorAll("[data-bg-canvas]"));
  if (!canvases.length) {
    const fallback = $("settings-overview-canvas") || $("settings-hero-shell");
    if (fallback) canvases.push(fallback);
  }
  const isCustom = next.startsWith("custom:");

  const applyProp = (urlVal) => {
    canvases.forEach((node) => {
      if (!node || !node.isConnected) return;
      if (urlVal) {
        node.dataset.bgTheme = "custom";
        node.style.setProperty("--hero-custom-bg", `url("${urlVal}")`);
      } else if (isCustom) {
        node.dataset.bgTheme = "custom";
        node.style.removeProperty("--hero-custom-bg");
      } else {
        node.dataset.bgTheme = next;
        node.style.removeProperty("--hero-custom-bg");
      }
    });
  };

  if (canvases.length) {
    if (isCustom) {
      const fname = next.slice(7);
      const cachedUrl = dashboardBgCache.get(fname);
      if (cachedUrl) {
        applyProp(cachedUrl);
      } else {
        applyProp("");
        apiGet("ui-backgrounds/file", { name: fname })
          .then((res) => {
            if (seq !== dashboardThemeSeq) return;
            if (res && res.ok && res.data_url) {
              dashboardBgCache.set(fname, res.data_url);
              applyProp(res.data_url);
            } else {
              applyDashboardTheme("stargaze", persist);
            }
          })
          .catch(() => {
            if (seq !== dashboardThemeSeq) return;
            applyDashboardTheme("stargaze", false);
          });
      }
    } else {
      applyProp("");
    }
  }

  const switcher = $("settings-bg-switcher");
  if (switcher) {
    Array.from(switcher.querySelectorAll("button[data-bg]")).forEach((btn) => {
      btn.classList.toggle("on", !isCustom && btn.dataset.bg === next);
    });
  }
  const galleryBtn = $("settings-bg-gallery-open");
  if (galleryBtn) {
    galleryBtn.classList.toggle("on", isCustom);
  }

  try {
    window.localStorage.setItem(DASHBOARD_THEME_KEY, next);
  } catch (error) {
    /* ignore */
  }

  if (persist) {
    if (!ui.config) ui.config = {};
    if (!ui.config.world) ui.config.world = {};
    if (ui.config.world.ui_dashboard_theme !== next) {
      ui.config.world.ui_dashboard_theme = next;
      const rawJson = document.querySelector("#world-json-editor textarea");
      if (rawJson) rawJson.value = JSON.stringify(ui.config.world, null, 2);
      markDirty("world");
      if (ui.settingsMode !== "advanced") renderSettingsHub();
    }
  }
}

function openDashboardBgGalleryModal() {
  openCustomDialog({
    title: "看板背景图库",
    hint: "支持在系统内置背景与自定义上传图片之间一键切换，选中后请点击右上角「保存」写入配置。",
    confirmText: "完成",
    hideCancel: true,
    onSubmit: () => true,
    build: (body) => {
      const wrap = el("div", "bg-gallery-modal");

      // 顶部上传区：支持点击选择与文件拖拽
      const uploadZone = el("div", "bg-upload-zone");
      const fileInput = document.createElement("input");
      fileInput.type = "file";
      fileInput.accept = "image/png,image/jpeg,image/webp,image/gif";
      fileInput.className = "hidden";
      const uploadBtn = el("button", "primary small", "📤 上传自定义背景图片");
      uploadBtn.type = "button";
      const uploadHint = el(
        "span",
        "muted",
        "或直接将 PNG / JPG / WebP / GIF 拖入此处（单张不超过 12 MB）",
      );
      const statusText = el("div", "bg-upload-status muted", "");
      uploadZone.appendChild(fileInput);
      uploadZone.appendChild(uploadBtn);
      uploadZone.appendChild(uploadHint);
      uploadZone.appendChild(statusText);
      wrap.appendChild(uploadZone);

      const builtinHost = el("div", "bg-gallery-section");
      const customHost = el("div", "bg-gallery-section");
      wrap.appendChild(builtinHost);
      wrap.appendChild(customHost);

      let customItems = [];
      let loadingCustom = true;

      const renderGallery = () => {
        const current = readDashboardTheme();

        // 分区 1：系统内置背景
        builtinHost.innerHTML = "";
        builtinHost.appendChild(
          fieldHead("系统内置背景", "内置主题随界面加载，无需额外存储空间。"),
        );
        const builtinGrid = el("div", "bg-gallery-grid");
        BUILTIN_DASHBOARD_BACKDROPS.forEach((item) => {
          const active = current === item.id;
          const card = el("div", `bg-gallery-card${active ? " on" : ""}`);
          const thumb = el("div", `bg-gallery-thumb is-${item.id}`);
          if (active) thumb.appendChild(el("span", "bg-current-badge", "当前使用"));
          card.appendChild(thumb);

          const foot = el("div", "bg-gallery-meta");
          const textWrap = el("div", "bg-gallery-text");
          textWrap.appendChild(el("strong", "", item.name));
          textWrap.appendChild(el("span", "muted", item.desc));
          foot.appendChild(textWrap);
          const pickBtn = el("button", `small${active ? " primary" : " ghost"}`, active ? "使用中" : "选用");
          pickBtn.type = "button";
          pickBtn.addEventListener("click", () => {
            applyDashboardTheme(item.id, true);
            renderGallery();
          });
          foot.appendChild(pickBtn);
          card.appendChild(foot);
          thumb.addEventListener("click", () => {
            applyDashboardTheme(item.id, true);
            renderGallery();
          });
          builtinGrid.appendChild(card);
        });
        builtinHost.appendChild(builtinGrid);

        // 分区 2：用户上传背景
        customHost.innerHTML = "";
        customHost.appendChild(
          fieldHead("我的上传背景", "保存在插件数据目录 ui_backgrounds/，升级插件不会丢失。"),
        );
        if (loadingCustom) {
          customHost.appendChild(el("p", "muted", "正在读取已上传图片列表…"));
          return;
        }
        if (!customItems.length) {
          customHost.appendChild(
            el("p", "muted", "暂未上传自定义背景图片，可通过上方按钮或拖拽本地图片添加。"),
          );
          return;
        }
        const customGrid = el("div", "bg-gallery-grid");
        customItems.forEach((item) => {
          const active = current === item.id;
          const card = el("div", `bg-gallery-card${active ? " on" : ""}`);
          const thumb = el("div", "bg-gallery-thumb is-custom");
          if (item.thumb_url) {
            thumb.style.backgroundImage = `url("${item.thumb_url}")`;
          }
          if (active) thumb.appendChild(el("span", "bg-current-badge", "当前使用"));

          // 两段式内联删除（避免在已打开的 #dialog 中覆盖调用 confirmDialog）
          const delBtn = el("button", "bg-delete-btn", "删除");
          delBtn.type = "button";
          let armed = false;
          let armTimer = 0;
          delBtn.addEventListener("click", async (event) => {
            event.stopPropagation();
            if (!armed) {
              armed = true;
              delBtn.textContent = "确认删除?";
              delBtn.classList.add("armed");
              armTimer = window.setTimeout(() => {
                armed = false;
                if (delBtn.isConnected) {
                  delBtn.textContent = "删除";
                  delBtn.classList.remove("armed");
                }
              }, 3000);
              return;
            }
            window.clearTimeout(armTimer);
            delBtn.disabled = true;
            try {
              await apiPost("ui-backgrounds/delete", { name: item.filename });
              dashboardBgCache.delete(item.filename);
              customItems = customItems.filter((row) => row.filename !== item.filename);
              if (readDashboardTheme() === item.id) {
                applyDashboardTheme("stargaze", true);
              }
              toast(`已删除背景图片「${item.name}」`);
              renderGallery();
            } catch (error) {
              toast(`删除失败：${error && error.message ? error.message : error}`, "danger");
              delBtn.disabled = false;
            }
          });
          thumb.appendChild(delBtn);
          thumb.addEventListener("click", () => {
            applyDashboardTheme(item.id, true);
            renderGallery();
          });
          card.appendChild(thumb);

          const foot = el("div", "bg-gallery-meta");
          const textWrap = el("div", "bg-gallery-text");
          textWrap.appendChild(el("strong", "", item.name || item.filename));
          const kb = Math.max(1, Math.round((Number(item.size_bytes) || 0) / 1024));
          textWrap.appendChild(el("span", "muted", `${kb} KB`));
          foot.appendChild(textWrap);
          const pickBtn = el("button", `small${active ? " primary" : " ghost"}`, active ? "使用中" : "选用");
          pickBtn.type = "button";
          pickBtn.addEventListener("click", () => {
            applyDashboardTheme(item.id, true);
            renderGallery();
          });
          foot.appendChild(pickBtn);
          card.appendChild(foot);
          customGrid.appendChild(card);
        });
        customHost.appendChild(customGrid);
      };

      const refreshCustomList = async () => {
        loadingCustom = true;
        renderGallery();
        try {
          const res = await apiGet("ui-backgrounds");
          customItems = Array.isArray(res && res.items) ? res.items : [];
        } catch (error) {
          customItems = [];
          statusText.textContent = `读取自定义背景列表失败：${error && error.message ? error.message : error}`;
        } finally {
          loadingCustom = false;
          renderGallery();
        }
      };

      const handleUploadFile = (file) => {
        if (!file) return;
        if (file.size > 12 * 1024 * 1024) {
          statusText.textContent = "图片体积超过 12 MB 上限，请压缩后再试。";
          return;
        }
        uploadBtn.disabled = true;
        statusText.textContent = `正在上传「${file.name}」…`;
        const reader = new FileReader();
        reader.onload = async () => {
          try {
            const res = await apiPost("ui-backgrounds/upload", {
              data: String(reader.result || ""),
              name: file.name,
            });
            const uploaded = res && res.item;
            if (uploaded && uploaded.id) {
              if (uploaded.data_url) {
                dashboardBgCache.set(uploaded.filename, uploaded.data_url);
              }
              customItems = [
                uploaded,
                ...customItems.filter((row) => row.filename !== uploaded.filename),
              ];
              applyDashboardTheme(uploaded.id, true);
              statusText.textContent = `已上传并应用「${uploaded.name}」`;
              toast(`背景「${uploaded.name}」上传成功，记得点击右上角「保存」`);
            }
          } catch (error) {
            statusText.textContent = `上传失败：${error && error.message ? error.message : error}`;
          } finally {
            uploadBtn.disabled = false;
            fileInput.value = "";
            renderGallery();
          }
        };
        reader.onerror = () => {
          uploadBtn.disabled = false;
          statusText.textContent = "读取本地图片失败。";
        };
        reader.readAsDataURL(file);
      };

      uploadBtn.addEventListener("click", () => fileInput.click());
      fileInput.addEventListener("change", () => {
        if (fileInput.files && fileInput.files[0]) handleUploadFile(fileInput.files[0]);
      });
      uploadZone.addEventListener("dragover", (event) => {
        event.preventDefault();
        uploadZone.classList.add("drag-over");
      });
      uploadZone.addEventListener("dragleave", (event) => {
        if (event.relatedTarget && uploadZone.contains(event.relatedTarget)) return;
        uploadZone.classList.remove("drag-over");
      });
      uploadZone.addEventListener("drop", (event) => {
        event.preventDefault();
        uploadZone.classList.remove("drag-over");
        const dropped = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
        if (dropped) handleUploadFile(dropped);
      });

      body.appendChild(wrap);
      refreshCustomList();
    },
  });
}

function bindSettingsRedesignControls() {
  if (settingsRedesignControlsBound) return;
  settingsRedesignControlsBound = true;

  if ($("settings-show-advanced")) {
    $("settings-show-advanced").addEventListener("click", () => setSettingsMode("advanced"));
  }
  if ($("settings-back-overview")) {
    $("settings-back-overview").addEventListener("click", () => setSettingsMode("common"));
  }
  const switcher = $("settings-bg-switcher");
  if (switcher) {
    switcher.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-bg]");
      if (!btn) return;
      applyDashboardTheme(btn.dataset.bg || "stargaze", true);
    });
  }
  if ($("settings-bg-gallery-open")) {
    $("settings-bg-gallery-open").addEventListener("click", () => openDashboardBgGalleryModal());
  }
}

function renderSettingsMode() {
  bindSettingsRedesignControls();
  const advanced = ui.settingsMode === "advanced";
  const overview = $("settings-overview-canvas");
  const detailShell = $("settings-detail-shell");
  const showCommonBtn = $("settings-show-common");
  const showAdvBtn = $("settings-show-advanced");
  const hits = $("settings-search-hits");

  if (showCommonBtn) showCommonBtn.classList.toggle("on", !advanced);
  if (showAdvBtn) showAdvBtn.classList.toggle("on", advanced);
  if (overview) overview.classList.toggle("hidden", advanced);
  if (detailShell) detailShell.classList.toggle("hidden", !advanced);
  if (hits && !advanced && (!$("settings-search") || !$("settings-search").value.trim())) {
    hits.classList.add("hidden");
  }

  applyDashboardTheme(readDashboardTheme(), false);
  if (advanced) {
    applySettingsTabs();
  } else {
    renderSettingsHub();
  }
}

/** 点击概览分类卡：进入详细配置并定位到对应分类。 */
function openSettingsTab(tab) {
  ui.settingsTab = tab || SETTINGS_TABS[0].key;
  setSettingsMode("advanced");
  const form = $("settings-form");
  if (form && form.scrollIntoView) {
    form.scrollIntoView({ block: "start", behavior: "smooth" });
  }
}

/** 点击功能开关磁贴：切到详细配置、展开对应小节并高亮定位。 */
function openSettingsSection(tab, sectionKey) {
  ui.settingsTab = tab || settingsTabOf(sectionKey);
  setSettingsMode("advanced");
  const form = $("settings-form");
  if (!form) return;
  const target = Array.from(form.children).find(
    (section) =>
      section.classList.contains("card-section") &&
      (String(section.dataset.sectionKey || "") === String(sectionKey || "") ||
        String(section.dataset.sectionTitle || "") === String(sectionKey || "")),
  );
  if (!target) return;
  target.classList.add("is-open");
  const headBtn = target.querySelector(".section-acc-head");
  if (headBtn) headBtn.setAttribute("aria-expanded", "true");
  let node = target;
  while (node && node !== form) {
    if (node.tagName === "DETAILS") node.open = true;
    node = node.parentElement;
  }
  if (target.scrollIntoView) {
    target.scrollIntoView({ block: "center", behavior: "smooth" });
  }
  target.classList.add("settings-hit-target");
  window.setTimeout(() => target.classList.remove("settings-hit-target"), 2000);
}

/** 看板「性格与互动」快捷调节卡片（预设档位 + 核心 5 维发光滑块）。 */
function buildDashHandfeelCard(world) {
  const presets = typeof KNOB_PRESETS !== "undefined" ? KNOB_PRESETS : [];
  const knobs = typeof KNOBS !== "undefined" ? KNOBS : [];
  const coreIds =
    typeof KNOB_CORE_IDS !== "undefined"
      ? KNOB_CORE_IDS
      : ["chat_freq", "group_lively", "clingy", "verbosity", "life_rich"];

  const card = el("div", "card dash-card dash-handfeel-card");
  const head = el("div", "dash-card-head");
  head.appendChild(el("h3", "", "性格与互动"));
  const summaryBadge = el("span", "badge dash-handfeel-badge");
  const updateSummaryUi = () => {
    const matchedPreset = presets.find(
      (preset) => typeof knobPresetMatches === "function" && knobPresetMatches(world, preset),
    );
    summaryBadge.textContent = matchedPreset ? matchedPreset.label : "自定义";
    summaryBadge.className = `badge${matchedPreset ? " on" : ""} dash-handfeel-badge`;
    const fullText =
      typeof handfeelSummary === "function"
        ? handfeelSummary(world).replace(/^当前：/, "")
        : "标准均衡";
    const heroSub = document.querySelector("#settings-hero-meta .settings-hero-sub");
    if (heroSub) heroSub.textContent = `性格与交互基调：${fullText}`;
  };
  head.appendChild(summaryBadge);
  card.appendChild(head);

  const presetRow = el("div", "dash-preset-strip");
  const presetButtons = [];
  const syncPresetsUi = () => {
    presetButtons.forEach(({ preset, btn }) => {
      const matched = typeof knobPresetMatches === "function" && knobPresetMatches(world, preset);
      btn.classList.toggle("on", Boolean(matched));
    });
  };

  const sliderRows = [];
  const syncSlidersUi = () => {
    sliderRows.forEach(({ knob, range, valEl }) => {
      const lvl = typeof knobLevel === "function" ? knobLevel(world, knob) : 3;
      range.value = String(lvl);
      range.style.setProperty("--pct", `${((lvl - 1) / 4) * 100}%`);
      valEl.textContent =
        typeof knobLevelName === "function" ? knobLevelName(knob, lvl) : `${lvl}/5`;
    });
  };

  presets.forEach((preset) => {
    const btn = el("button", "filter-pill dash-preset-btn", preset.label);
    btn.type = "button";
    btn.title = preset.desc || "";
    btn.addEventListener("click", () => {
      if (typeof applyKnobPreset === "function") {
        applyKnobPreset(world, preset);
      }
      syncSlidersUi();
      syncPresetsUi();
      updateSummaryUi();
      const rawJson = document.querySelector("#world-json-editor textarea");
      if (rawJson) rawJson.value = JSON.stringify(world, null, 2);
      toast(`已应用「${preset.label}」预设`);
    });
    presetButtons.push({ preset, btn });
    presetRow.appendChild(btn);
  });
  card.appendChild(presetRow);

  const sliderList = el("div", "dash-knob-list");
  coreIds.forEach((id) => {
    const knob = knobs.find((item) => item.id === id);
    if (!knob) return;
    const row = el("div", "dash-knob-row");
    const rowHead = el("div", "dash-knob-head");
    const labelWrap = el("span", "dash-knob-label", knob.label || id);
    if (knob.hint) labelWrap.title = knob.hint;
    const lvl = typeof knobLevel === "function" ? knobLevel(world, knob) : 3;
    const valEl = el(
      "span",
      "dash-knob-val",
      typeof knobLevelName === "function" ? knobLevelName(knob, lvl) : `${lvl}/5`,
    );
    rowHead.appendChild(labelWrap);
    rowHead.appendChild(valEl);

    const range = document.createElement("input");
    range.type = "range";
    range.min = "1";
    range.max = "5";
    range.step = "1";
    range.className = "dash-knob-range";
    range.value = String(lvl);
    range.style.setProperty("--pct", `${((lvl - 1) / 4) * 100}%`);
    range.setAttribute("aria-label", knob.label || id);
    range.addEventListener("input", () => {
      const nextLvl = Math.min(5, Math.max(1, Number(range.value) || 3));
      world.ui_knobs = world.ui_knobs || {};
      world.ui_knobs[knob.id] = nextLvl;
      if (typeof applyKnobLevel === "function") {
        applyKnobLevel(world, knob, nextLvl);
      }
      markDirty("world");
      range.style.setProperty("--pct", `${((nextLvl - 1) / 4) * 100}%`);
      valEl.textContent =
        typeof knobLevelName === "function" ? knobLevelName(knob, nextLvl) : `${nextLvl}/5`;
      syncPresetsUi();
      updateSummaryUi();
      const rawJson = document.querySelector("#world-json-editor textarea");
      if (rawJson) rawJson.value = JSON.stringify(world, null, 2);
    });

    row.appendChild(rowHead);
    row.appendChild(range);
    sliderRows.push({ knob, range, valEl });
    sliderList.appendChild(row);
  });
  card.appendChild(sliderList);

  const foot = el("div", "dash-card-foot");
  foot.appendChild(el("span", "muted", "即时生效，点击右上角「保存」写入配置"));
  const moreBtn = el("button", "ghost small", "调整全部 9 项 →");
  moreBtn.type = "button";
  moreBtn.addEventListener("click", () => {
    if (typeof openHandfeel === "function") openHandfeel();
  });
  foot.appendChild(moreBtn);
  card.appendChild(foot);

  syncPresetsUi();
  updateSummaryUi();
  return card;
}

function settingsSectionStatusLabel(titleOrKey, world) {
  const w = world || (ui.config && ui.config.world) || {};
  const key = String(titleOrKey || "");
  if (key === "persona") {
    const pMode = { astrbot: "跟随 AstrBot", plugin: "独立人设", append: "双份叠加" }[
      (w.persona || {}).mode || "astrbot"
    ];
    return { text: `${w.bot_name || "未命名"} · ${pMode || "跟随"}`, tone: "info" };
  }
  if (key === "她的本事（能力值）") {
    return w.abilities && w.abilities.enabled !== false
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "睡眠与打断") {
    const night = w.night || {};
    return {
      text: `${String(night.start_hour ?? 23).padStart(2, "0")}:00–${String(night.end_hour ?? 7).padStart(2, "0")}:00`,
      tone: "info",
    };
  }
  if (key === "群名片同步") {
    return w.nickname_sync && w.nickname_sync.enabled === true
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "表达变奏") {
    return w.variation && w.variation.enabled === true
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "拐话头") {
    return w.topic_steer && w.topic_steer.enabled === true
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "boredom_online" || key === "无聊了会自己找点事做") {
    return w.boredom_online && w.boredom_online.enabled !== false
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "Agent（自主能力）") {
    return w.agent && w.agent.enabled
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "联网搜索") {
    const toolsCount = ((w.search && w.search.tool_names) || []).length;
    const on = (!w.search || w.search.enabled !== false) && toolsCount > 0;
    return on
      ? { text: `已启用（${toolsCount} 工具）`, tone: "on" }
      : { text: w.search && w.search.enabled === false ? "已关闭" : "待选工具", tone: "off" };
  }
  if (key === "天气") {
    const city = String((w.weather && w.weather.city) || "").trim();
    const on = (!w.weather || w.weather.enabled !== false) && Boolean(city);
    return on
      ? { text: city, tone: "on" }
      : { text: !city ? "未填城市" : "已关闭", tone: "off" };
  }
  if (key === "表情包") {
    return !w.meme || w.meme.enabled !== false
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "记忆与知识" || key === "记忆") {
    return !w.memory || w.memory.dialogue_summary !== false
      ? { text: "自动总结开", tone: "on" }
      : { text: "自动总结关", tone: "off" };
  }
  if (key === "用户画像") {
    return !w.profile || w.profile.enabled !== false
      ? { text: "已启用", tone: "on" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "图片转述") {
    return !w.media || w.media.reaction_enabled !== false
      ? { text: "主动接话开", tone: "on" }
      : { text: "主动接话关", tone: "off" };
  }
  if (key === "调试输出") {
    const active = Object.keys(w.echo_modes || {}).length;
    return active > 0
      ? { text: `${active} 项已开（群可见）`, tone: "warn" }
      : { text: "已关闭", tone: "off" };
  }
  if (key === "内容安全与隐私") {
    const cnt = [
      ...((w.content_safety || {}).blocked_words || []),
      ...((w.content_safety || {}).message_blocklist || []),
      ...((w.content_safety || {}).session_blocklist || []),
    ].length;
    return cnt > 0 ? { text: `${cnt} 条规则`, tone: "on" } : { text: "未配置", tone: "off" };
  }
  return null;
}

function sectionStatusBadge(key, world) {
  const info = settingsSectionStatusLabel(key, world);
  if (!info) return null;
  return el("span", `section-status-pill tone-${info.tone || "info"}`, info.text);
}

function renderSettingsHub() {
  const box = $("settings-hub");
  if (!box) return;
  const world = ui.config.world || {};
  const gender = (GENDERS.find((item) => item.key === world.gender) || {}).label || "未设置";
  const personaMode =
    { astrbot: "跟随 AstrBot", plugin: "独立人设", append: "AstrBot + 插件" }[
      (world.persona || {}).mode || "astrbot"
    ] || "跟随 AstrBot";
  const model = (ui.config.providers || {}).llm || "跟随插件默认";
  const helperModel = (ui.config.providers || {}).helper || "跟随插件默认";
  const safety = [
    ...((world.content_safety || {}).blocked_words || []),
    ...((world.content_safety || {}).message_blocklist || []),
    ...((world.content_safety || {}).session_blocklist || []),
  ].length;
  const handfeelText =
    typeof handfeelSummary === "function"
      ? handfeelSummary(world).replace(/^当前：/, "")
      : "标准均衡";

  // 1. 更新 Hero 身份名片区（只更新动态文本容器，不动静态按钮组）
  const heroMeta = $("settings-hero-meta");
  if (heroMeta) {
    heroMeta.innerHTML = "";
    const eyebrow = el("div", "settings-hero-eyebrow");
    eyebrow.appendChild(el("span", "hero-world-pill", `🌐 ${world.name || "小世界"}`));
    eyebrow.appendChild(el("span", "hero-tz-pill", world.timezone || "Asia/Shanghai"));
    if (ui.dirtyTabs && ui.dirtyTabs.size > 0) {
      eyebrow.appendChild(el("span", "hero-dirty-pill", "● 有未保存的全局修改"));
    }
    heroMeta.appendChild(eyebrow);

    const titleRow = el("div", "settings-hero-title-row");
    titleRow.appendChild(
      el("h2", "settings-hero-name", world.bot_name || `${pronoun()}（未命名角色）`),
    );
    titleRow.appendChild(el("span", "badge", gender));
    titleRow.appendChild(el("span", "badge on", personaMode));
    heroMeta.appendChild(titleRow);

    heroMeta.appendChild(
      el("p", "settings-hero-sub", `性格与交互基调：${handfeelText}`),
    );
  }

  // 2. 构建核心可视化仪表区（性格互动手感 + 开关矩阵 + 预算健康）
  box.innerHTML = "";
  const bento = el("div", "settings-bento-grid");

  // 卡 1：性格与互动（快捷预设 + 5 个常用发光滑块）
  bento.appendChild(buildDashHandfeelCard(world));

  // 卡 2：核心功能开关矩阵（10 项呼吸灯磁贴）
  const capCard = el("div", "card dash-card dash-cap-card");
  const searchTools = (world.search && world.search.tool_names) || [];
  const echoActiveCount = Object.keys(world.echo_modes || {}).length;
  const weatherCity = String((world.weather && world.weather.city) || "").trim();
  const capItems = [
    {
      label: "Agent 自主能力",
      on: Boolean(world.agent && world.agent.enabled),
      sub: world.agent && world.agent.enabled ? "已开启" : "已关闭",
      tab: "advanced",
      section: "Agent（自主能力）",
    },
    {
      label: "联网搜索",
      on: (!world.search || world.search.enabled !== false) && searchTools.length > 0,
      sub:
        world.search && world.search.enabled === false
          ? "已关闭"
          : searchTools.length
            ? `${searchTools.length} 个工具`
            : "待选工具",
      tab: "advanced",
      section: "联网搜索",
    },
    {
      label: "天气感知",
      on: (!world.weather || world.weather.enabled !== false) && Boolean(weatherCity),
      sub:
        world.weather && world.weather.enabled === false
          ? "已关闭"
          : weatherCity || "未填城市",
      tab: "world",
      section: "天气",
    },
    {
      label: "对话自动总结",
      on: !world.memory || world.memory.dialogue_summary !== false,
      sub: !world.memory || world.memory.dialogue_summary !== false ? "已开启" : "已关闭",
      tab: "mind",
      section: "记忆与知识",
    },
    {
      label: "表情包系统",
      on: !world.meme || world.meme.enabled !== false,
      sub: !world.meme || world.meme.enabled !== false ? "已开启" : "已关闭",
      tab: "world",
      section: "表情包",
    },
    {
      label: "用户画像",
      on: !world.profile || world.profile.enabled !== false,
      sub: !world.profile || world.profile.enabled !== false ? "已开启" : "已关闭",
      tab: "mind",
      section: "用户画像",
    },
    {
      label: "看图主动接话",
      on: !world.media || world.media.reaction_enabled !== false,
      sub: !world.media || world.media.reaction_enabled !== false ? "已开启" : "已关闭",
      tab: "mind",
      section: "图片转述",
    },
    {
      label: "群名片同步",
      on: Boolean(world.nickname_sync && world.nickname_sync.enabled === true),
      sub: world.nickname_sync && world.nickname_sync.enabled === true ? "已开启" : "已关闭",
      tab: "state",
      section: "群名片同步",
    },
    {
      label: "表达变奏",
      on: Boolean(world.variation && world.variation.enabled === true),
      sub: world.variation && world.variation.enabled === true ? "已开启" : "已关闭",
      tab: "talk",
      section: "表达变奏",
    },
    {
      label: "调试输出",
      on: echoActiveCount > 0,
      warn: echoActiveCount > 0,
      sub: echoActiveCount > 0 ? `已开 ${echoActiveCount} 项（群可见）` : "已关闭",
      tab: "debug",
      section: "调试输出",
    },
  ];
  const enabledCaps = capItems.filter((item) => item.on && !item.warn).length;
  const capHead = el("div", "dash-card-head");
  capHead.appendChild(el("h3", "", "核心功能开关矩阵"));
  capHead.appendChild(el("span", "badge on", `${enabledCaps} / 9 项已启用`));
  capCard.appendChild(capHead);

  const capGrid = el("div", "cap-matrix");
  capItems.forEach((item) => {
    const tile = el(
      "button",
      `cap-tile${item.warn ? " is-warn" : item.on ? " is-on" : ""}`,
    );
    tile.type = "button";
    tile.title = `点击直达「${item.label}」配置`;
    const top = el("div", "cap-tile-top");
    top.appendChild(
      el("span", `cap-dot ${item.warn ? "warn" : item.on ? "on" : "off"}`, ""),
    );
    top.appendChild(el("span", "cap-tile-name", item.label));
    tile.appendChild(top);
    tile.appendChild(el("span", "cap-tile-sub", item.sub));
    tile.addEventListener("click", () => openSettingsSection(item.tab, item.section));
    capGrid.appendChild(tile);
  });
  capCard.appendChild(capGrid);
  bento.appendChild(capCard);

  // 卡 3：运行预算与系统健康
  const budgetCard = el("div", "card dash-card dash-budget-card");
  const budgetHead = el("div", "dash-card-head");
  budgetHead.appendChild(el("h3", "", "运行预算与系统健康"));
  budgetHead.appendChild(
    el("span", "badge", `${(ui.tools || []).length} 个可用工具`),
  );
  budgetCard.appendChild(budgetHead);

  const limits = world.limits || {};
  const ctx = world.context || {};
  const mem = world.memory || {};
  const autoCap = num(limits.max_autonomous_per_hour, 12);
  const replyCap = num(limits.max_replies_per_hour, 200);
  const chatMax = num(ctx.chat_history_max, 200);
  const chatLines = num(ctx.chat_lines, 30);
  const memLimit = positiveNum(mem.memory_limit, 1000);
  const dreamOn = !world.dream || world.dream.enabled !== false;

  const meters = el("div", "budget-list");
  const addMeter = (label, valueText, pct) => {
    const row = el("div", "budget-meter-row");
    const rowTop = el("div", "budget-meter-top");
    rowTop.appendChild(el("span", "", label));
    rowTop.appendChild(el("strong", "", valueText));
    row.appendChild(rowTop);
    const track = el("div", "budget-meter-track");
    const fill = el("div", "budget-meter-fill");
    fill.style.width = `${Math.max(8, Math.min(100, pct))}%`;
    track.appendChild(fill);
    row.appendChild(track);
    meters.appendChild(row);
  };
  addMeter("主动 / 被动上限", `${autoCap} / ${replyCap} 次·时`, Math.min(100, (replyCap / 200) * 100));
  addMeter("上下文注入 / 留档", `${chatLines} / ${chatMax} 条`, Math.min(100, (chatLines / Math.max(1, chatMax)) * 100));
  addMeter("长期记忆容量", `${memLimit} 条 · 梦境${dreamOn ? "开" : "关"}`, Math.min(100, (memLimit / 2000) * 100));
  budgetCard.appendChild(meters);

  const healthMeta = el("div", "budget-health-meta");
  [
    ["主 / 辅模型", `${model} / ${helperModel}`],
    ["内容安全", safety ? `${safety} 条屏蔽规则` : "未配置拦截词", safety === 0],
    ["后台鉴权", ui.passwordRequired ? "独立访问密码" : "复用 AstrBot 鉴权"],
  ].forEach(([k, v, warn]) => {
    const item = el("div", "budget-health-item");
    item.appendChild(el("span", "muted", k));
    item.appendChild(el("span", warn ? "tone-warn-text" : "", v));
    healthMeta.appendChild(item);
  });
  budgetCard.appendChild(healthMeta);

  const budgetFoot = el("div", "dash-card-foot");
  const jumpTalk = el("button", "ghost small", "调整频率与预算 →");
  jumpTalk.type = "button";
  jumpTalk.addEventListener("click", () => openSettingsSection("talk", "说话频率与预算"));
  const jumpSafety = el("button", "ghost small", "安全与密码 →");
  jumpSafety.type = "button";
  jumpSafety.addEventListener("click", () => openSettingsTab("debug"));
  budgetFoot.appendChild(jumpTalk);
  budgetFoot.appendChild(jumpSafety);
  budgetCard.appendChild(budgetFoot);
  bento.appendChild(budgetCard);

  box.appendChild(bento);

  // 3. 8 大配置域导航卡
  const catHead = el("div", "dash-cat-head");
  catHead.appendChild(el("h2", "", "配置分类导航"));
  catHead.appendChild(
    el("p", "muted", "按模块进入「详细配置」，每类下均支持折叠收拢与单节直达。"),
  );
  box.appendChild(catHead);

  const tabSummaries = {
    profile: [
      ["称呼", world.bot_name || "未设置"],
      ["人设来源", personaMode],
    ],
    state: [
      ["睡眠打断", world.sleep && world.sleep.interrupt_enabled !== false ? "允许叫醒" : "熟睡免打扰"],
      ["群名片同步", world.nickname_sync && world.nickname_sync.enabled ? "已开启" : "已关闭"],
    ],
    talk: [
      ["自主行动", `${autoCap} 次/小时`],
      ["话题转向", world.topic_steer && world.topic_steer.enabled ? "已开启" : "已关闭"],
    ],
    world: [
      ["夜晚时段", `${String((world.night || {}).start_hour ?? 23).padStart(2, "0")}:00–${String((world.night || {}).end_hour ?? 7).padStart(2, "0")}:00`],
      ["天气城市", weatherCity || "未设置"],
    ],
    mind: [
      ["记忆上限", `${memLimit} 条`],
      ["用户画像", !world.profile || world.profile.enabled !== false ? "已开启" : "已关闭"],
    ],
    advanced: [
      ["Agent", world.agent && world.agent.enabled ? "已开启" : "已关闭"],
      ["搜索工具", searchTools.length ? `${searchTools.length} 个` : "未配置"],
    ],
    extensions: [
      ["扩展配置", "动态加载已装扩展"],
      ["数据隔离", "独立保存不污染 world"],
    ],
    debug: [
      ["调试输出", echoActiveCount ? `${echoActiveCount} 项开启` : "全部关闭"],
      ["内容安全", safety ? `${safety} 条规则` : "未配置"],
    ],
  };

  const catGrid = el("div", "dash-categories-grid");
  SETTINGS_TABS.forEach((tab) => {
    const card = el("div", "card dash-cat-card");
    const headRow = el("div", "dash-cat-top");
    const titleWrap = el("div", "dash-cat-title");
    titleWrap.appendChild(el("span", "dash-cat-icon", tab.icon || "▸"));
    titleWrap.appendChild(el("h3", "", tab.label));
    if (ui.dirtyTabs && ui.dirtyTabs.has(tab.key)) {
      titleWrap.appendChild(el("i", "dirty-dot", ""));
    }
    headRow.appendChild(titleWrap);
    headRow.appendChild(el("span", "badge", `${tab.sections.length} 节`));
    card.appendChild(headRow);

    card.appendChild(el("p", "muted dash-cat-hint", tab.hint));

    const kv = el("div", "dash-cat-values");
    (tabSummaries[tab.key] || []).forEach(([k, v]) => {
      kv.appendChild(el("span", "", k));
      kv.appendChild(el("span", "", v));
    });
    card.appendChild(kv);

    const foot = el("div", "dash-cat-foot");
    const btn = el("button", "ghost small", "进入编辑 →");
    btn.type = "button";
    btn.addEventListener("click", () => openSettingsTab(tab.key));
    foot.appendChild(btn);
    card.appendChild(foot);
    catGrid.appendChild(card);
  });
  box.appendChild(catGrid);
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
    const iconEl = el("span", "settings-tab-icon", tab.icon || "•");
    button.appendChild(iconEl);
    button.appendChild(el("span", "settings-tab-label", tab.label));
    if (ui.dirtyTabs && ui.dirtyTabs.has(tab.key)) {
      button.appendChild(el("i", "dirty-dot", ""));
    }
    button.addEventListener("click", () => {
      ui.settingsTab = tab.key;
      applySettingsTabs();
    });
    box.appendChild(button);
  });
}

/** 按当前选中分类展示所属折叠卡片，渲染右侧锚点头与「全部展开/收起」。 */
function applySettingsTabs() {
  const form = $("settings-form");
  if (!form) return;
  const current = ui.settingsTab || SETTINGS_TABS[0].key;
  const tabMeta = SETTINGS_TABS.find((t) => t.key === current) || SETTINGS_TABS[0];
  const visibleSections = [];

  Array.from(form.children).forEach((section) => {
    if (!section.classList.contains("card-section")) return;
    const match = settingsTabOf(section) === current;
    section.classList.toggle("hidden", !match);
    if (match) visibleSections.push(section);
  });

  // 每个分类首次进入时默认展开前 2 个核心小节，保持可扫描性
  if (visibleSections.length && !visibleSections.some((sec) => sec.dataset.accTouched === "1")) {
    visibleSections.forEach((sec, idx) => {
      const open = idx < 2 || visibleSections.length <= 2;
      sec.classList.toggle("is-open", open);
      const head = sec.querySelector(".section-acc-head");
      if (head) head.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  // 右侧工作区头部：分类名称 + 说明 + 小节锚点胶囊 + 一键全部展开/收起
  const detailHead = $("settings-detail-head");
  if (detailHead) {
    detailHead.innerHTML = "";
    const topRow = el("div", "settings-detail-head-top");
    const info = el("div", "settings-detail-title");
    info.appendChild(el("h2", "", `${tabMeta.icon || ""} ${tabMeta.label}`.trim()));
    info.appendChild(el("p", "muted", tabMeta.hint));
    topRow.appendChild(info);

    if (visibleSections.length > 1) {
      const toggleAll = el("button", "ghost small", "");
      toggleAll.type = "button";
      const allOpen = visibleSections.every((s) => s.classList.contains("is-open"));
      toggleAll.textContent = allOpen ? "全部收起" : "全部展开";
      toggleAll.addEventListener("click", () => {
        const nextOpen = !visibleSections.every((s) => s.classList.contains("is-open"));
        visibleSections.forEach((sec) => {
          sec.dataset.accTouched = "1";
          sec.classList.toggle("is-open", nextOpen);
          const h = sec.querySelector(".section-acc-head");
          if (h) h.setAttribute("aria-expanded", nextOpen ? "true" : "false");
        });
        toggleAll.textContent = nextOpen ? "全部收起" : "全部展开";
      });
      topRow.appendChild(toggleAll);
    }
    detailHead.appendChild(topRow);

    if (visibleSections.length > 1) {
      const pills = el("div", "settings-section-pills");
      visibleSections.forEach((sec) => {
        const title = String(sec.dataset.sectionTitle || sec.dataset.sectionKey || "");
        const key = String(sec.dataset.sectionKey || title);
        const pill = el("button", "filter-pill", title);
        pill.type = "button";
        pill.addEventListener("click", () => openSettingsSection(current, key));
        pills.appendChild(pill);
      });
      detailHead.appendChild(pills);
    }
  }

  const passwordCard = $("settings-password-card");
  if (passwordCard) {
    passwordCard.classList.toggle(
      "hidden",
      ui.settingsMode !== "advanced" || current !== "debug",
    );
  }
  const rawEditor = $("world-json-editor");
  if (rawEditor) rawEditor.classList.toggle("hidden", current !== "debug");
  if (current === "extensions") {
    const extensions = form.querySelector('[data-section-key="扩展"]');
    if (extensions && typeof extensions._loadExtensions === "function") {
      extensions._loadExtensions();
    }
  }
  renderSettingsTabs();
}

/** 设置搜索：按小节标题、字段名、字段说明检索，点击结果进入详细配置并展开定位。 */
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
    const key = String(section.dataset.sectionKey || title);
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
    const fieldNode = fieldHit
      ? Array.from(section.querySelectorAll(".field-head")).find(
          (head) => String(head.textContent || "").trim() === fieldHit,
        )
      : null;
    hits.push({
      tab,
      key,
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
    box.appendChild(el("span", "muted", "未找到匹配的设置项"));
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
      setSettingsMode("advanced");
      const form = $("settings-form");
      const target = Array.from(form.children).find(
        (section) => String(section.dataset.sectionKey || section.dataset.sectionTitle || "") === hit.key,
      );
      if (target) {
        target.dataset.accTouched = "1";
        target.classList.add("is-open");
        const headBtn = target.querySelector(".section-acc-head");
        if (headBtn) headBtn.setAttribute("aria-expanded", "true");
      }
      const focusNode = (hit.node && hit.node.isConnected ? hit.node : target) || target;
      if (focusNode) {
        let node = focusNode;
        while (node && node !== form) {
          if (node.tagName === "DETAILS") node.open = true;
          node = node.parentElement;
        }
        if (focusNode.scrollIntoView) {
          focusNode.scrollIntoView({ block: "center", behavior: "smooth" });
        }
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
  const section = el("div", "card-section is-collapsible is-open");
  const sectionKey = key || title;
  section.dataset.sectionKey = sectionKey;
  section.dataset.sectionTitle = title;

  const headBtn = document.createElement("button");
  headBtn.type = "button";
  headBtn.className = "section-acc-head";
  headBtn.setAttribute("aria-expanded", "true");

  const left = el("div", "section-acc-title");
  left.appendChild(el("h3", "", title));
  const tip = tipBox(tipText);
  if (tip) {
    tip.addEventListener("click", (event) => event.stopPropagation());
    left.appendChild(tip);
  }
  headBtn.appendChild(left);

  const right = el("div", "section-acc-right");
  const statusBadge = sectionStatusBadge(sectionKey, ui.config && ui.config.world);
  if (statusBadge) right.appendChild(statusBadge);
  right.appendChild(el("span", "section-acc-caret", "▾"));
  headBtn.appendChild(right);

  headBtn.addEventListener("click", () => {
    section.dataset.accTouched = "1";
    const open = !section.classList.contains("is-open");
    section.classList.toggle("is-open", open);
    headBtn.setAttribute("aria-expanded", open ? "true" : "false");
  });

  section.appendChild(headBtn);

  const body = el("div", "section-acc-body");
  if (note) body.appendChild(el("p", "section-note", note));
  const fields = el("div", "fields");
  body.appendChild(fields);
  section.appendChild(body);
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
    const fields =
      section.querySelector(".section-acc-body > .fields") ||
      section.querySelector(":scope > .fields");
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

/* --- 知识卡已迁移至「记忆库 → 知识卡」 --- */

/* --- 表情包（方案 A：全局设置只留总开关与摘要，细项收归「素材 → 表情包规则」） --- */

function memeSettingsCard(world) {
  world.meme = world.meme || {};
  const meme = world.meme;
  const collect = world.meme_collect || {};
  const section = settingsSection(
    "表情包",
    "控制表情包收发总开关；配额、缩放、自动攒图评审与记录清理已移至左侧「素材 → 表情包规则」。",
    "关闭总开关后聊天内不再发送表情包；已收藏图片与使用记录均保留。",
  );
  const bar = el("div", "agent-cfg-bar");
  bar.style.gridColumn = "1 / -1";
  const left = el("div", "agent-tool-topbar-left");
  left.appendChild(el("span", "ui-tool-label", "启用表情包功能"));
  left.appendChild(
    uiSwitchControl(meme.enabled !== false, (value) => {
      meme.enabled = !!value;
      markDirty();
      if (typeof memeMasterField === "function") memeMasterField();
      if (typeof memeMasterBox === "function") memeMasterBox();
    }),
  );
  left.appendChild(
    el(
      "span",
      "agent-count-pill",
      `每轮最多 ${positiveNum(meme.max_send_per_reply, 1)} 张 · 每日 ${positiveNum(meme.max_send_per_day, 100)} 张 · 自动攒图 ${
        collect.enabled !== false ? "开" : "关"
      }`,
    ),
  );
  bar.appendChild(left);

  const jump = el("button", "agent-link-btn", "前往素材页配置表情包与规则 →");
  jump.type = "button";
  jump.addEventListener("click", () => {
    showTab("materials");
    if (typeof showMaterialPane === "function") showMaterialPane("meme-rules");
  });
  bar.appendChild(jump);
  section._fields.appendChild(bar);
  return section;
}

/* --- 通用工具卡片 / 开关 UI 套件 + Agent 共享目录（顶层作用域，供设置页与 Agent 页共用） --- */
const UI_TOOL_ICONS = {
  terminal: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>',
  code: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
  file_text: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>',
  file_plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="12" y1="18" x2="12" y2="12"/><line x1="9" y1="15" x2="15" y2="15"/></svg>',
  file_code: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><path d="m10 13-2 2 2 2"/><path d="m14 17 2-2-2-2"/></svg>',
  edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>',
  search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>',
  history: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/></svg>',
  book: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>',
  map: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polygon points="3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21"/><line x1="9" y1="3" x2="9" y2="18"/><line x1="15" y1="6" x2="15" y2="21"/></svg>',
  sparkles: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg>',
  send: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/></svg>',
  upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
  download: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
  globe: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>',
  wrench: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76Z"/></svg>',
  package: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m16.5 9.4-9-5.19"/><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.29 7 12 12 20.71 7"/><line x1="12" y1="22" x2="12" y2="12"/></svg>',
  plug: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z"/></svg>',
  sliders: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/><line x1="18" y1="16" x2="22" y2="16"/></svg>',
};

function uiToolSvgIcon(iconKey) {
  const wrap = el("span", "ui-tool-icon");
  wrap.innerHTML = UI_TOOL_ICONS[iconKey] || UI_TOOL_ICONS.plug;
  return wrap;
}

/** 右侧胶囊开关：支持异步 confirmDialog 风险确认（点取消时自动回退关闭）。 */
function uiSwitchControl(checked, onChange, opts = {}) {
  const label = document.createElement("label");
  label.className = `ui-switch${opts.disabled ? " is-disabled" : ""}`;
  if (opts.title) label.title = opts.title;

  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = !!checked;
  input.disabled = !!opts.disabled;

  const track = document.createElement("span");
  track.className = "ui-switch-track";
  const knob = document.createElement("span");
  knob.className = "ui-switch-knob";
  track.appendChild(knob);

  input.addEventListener("change", async () => {
    const next = !!input.checked;
    if (next && opts.confirm) {
      const ok = await confirmDialog({
        title: opts.confirmTitle || "确定要开启这项高风险能力吗？",
        message: opts.confirm,
        confirmText: "我明白风险，开启",
        danger: true,
      });
      if (!ok) {
        input.checked = false;
        return;
      }
    }
    if (typeof onChange === "function") {
      await onChange(next, input);
    }
  });

  label.appendChild(input);
  label.appendChild(track);
  return label;
}

/** 通用工具 / 能力卡片（左图标 + 中文名 (id) + 一行可见说明 + 右开关）。 */
function uiToolCard(opts = {}) {
  const card = el("div", "ui-tool-card");
  const main = el("div", "ui-tool-card-main");
  const head = el("div", "ui-tool-card-head");

  head.appendChild(uiToolSvgIcon(opts.icon || "plug"));
  head.appendChild(el("span", "ui-tool-label", opts.label || opts.code || ""));
  if (opts.code && opts.code !== opts.label) {
    head.appendChild(el("span", "ui-tool-id", `(${opts.code})`));
  }
  if (opts.badge) {
    const toneClass =
      opts.badgeTone === "warn"
        ? " ui-tool-badge-warn"
        : opts.badgeTone === "accent"
          ? " ui-tool-badge-accent"
          : "";
    head.appendChild(el("span", `ui-tool-badge${toneClass}`, opts.badge));
  }
  main.appendChild(head);

  if (opts.desc) {
    const desc = el("p", "ui-tool-card-desc", opts.desc);
    if (opts.fullDesc || opts.desc) {
      desc.title = opts.fullDesc || opts.desc;
    }
    main.appendChild(desc);
  }

  card.appendChild(main);
  card.appendChild(
    uiSwitchControl(opts.checked, opts.onChange, {
      confirm: opts.confirm,
      confirmTitle: opts.confirmTitle,
      disabled: opts.disabled,
    }),
  );
  return card;
}

const FALLBACK_SOLIS_TOOL_CATALOG = [
  { name: "vw_history_lookup", label: "聊天记录检索", desc: "翻查当前会话或群聊历史留档，回顾之前聊过的内容。", group: "solis", tier: "read", source: "Solis 内置", icon: "history", risk: "normal" },
  { name: "vw_experience_lookup", label: "经历账本查询", desc: "翻查自己最近做过的任务、动作经历与成败记录。", group: "solis", tier: "read", source: "Solis 内置", icon: "book", risk: "normal" },
  { name: "vw_world_inspect", label: "查看世界结构", desc: "只读查看当前世界的区域、场景地点、路线与动作清单。", group: "solis", tier: "read", source: "Solis 内置", icon: "map", risk: "normal" },
  { name: "vw_world_edit", label: "编辑世界内容", desc: "增改删或回滚世界场景、路线与自定义动作（写前自动备份）。", group: "solis", tier: "artifact", source: "Solis 内置", icon: "edit", risk: "normal" },
  { name: "vw_official_skill_manage", label: "官方技能管理", desc: "查看、新增、修改或启停 AstrBot 官方 SKILL.md 技能文档。", group: "solis", tier: "artifact", source: "Solis 内置", icon: "sparkles", risk: "normal" },
  { name: "vw_write_artifact", label: "任务产物写入", desc: "将报告、攻略等成品写入当前任务产物目录并登记台账。", group: "solis", tier: "artifact", source: "Solis 内置", icon: "file_plus", risk: "normal" },
  { name: "vw_send_artifact", label: "产物文件发送", desc: "将当前任务已生成并登记台账的产物文件发送给用户或群聊。", group: "solis", tier: "send", source: "Solis 内置", icon: "send", risk: "normal" },
  { name: "vw_plugin_read", label: "查看插件草稿", desc: "读取插件工坊 drafts/ 里已有的草稿列表与源码文件。", group: "solis", tier: "read", source: "Solis 内置", icon: "file_code", risk: "normal" },
  { name: "vw_plugin_draft", label: "编写插件草稿", desc: "生成或修改 Solis 扩展 / AstrBot 插件草稿（仅写草稿，不装入宿主）。", group: "solis", tier: "artifact", source: "Solis 内置", icon: "wrench", risk: "high" },
  { name: "vw_plugin_install", label: "自动安装插件", desc: "将校验通过的插件草稿直接装入 AstrBot 并热加载生效。", group: "solis", tier: "artifact", source: "Solis 内置", icon: "package", risk: "high" },
];

const HOST_TOOL_CLIENT_META = {
  astrbot_execute_shell: { label: "命令执行", desc: "在宿主沙盒中执行 Shell 命令（bash、脚本、工具链等）。", icon: "terminal", risk: "high", tier: "code" },
  astrbot_shell_session: { label: "交互终端", desc: "开启并操作持久化交互式终端会话。", icon: "terminal", risk: "high", tier: "code" },
  astrbot_execute_python: { label: "Python 执行", desc: "在宿主沙盒环境中运行 Python 代码并返回输出。", icon: "code", risk: "high", tier: "code" },
  astrbot_execute_ipython: { label: "IPython 执行", desc: "在持久化 IPython 内核中分步执行脚本与分析。", icon: "code", risk: "high", tier: "code" },
  astrbot_execute_browser: { label: "浏览器操作", desc: "控制宿主无头浏览器访问网页、点击与提取页面状态。", icon: "globe", risk: "high", tier: "code" },
  astrbot_execute_browser_batch: { label: "批量浏览器操作", desc: "按脚本批量执行一组网页打开、点击与提取操作。", icon: "globe", risk: "high", tier: "code" },
  astrbot_run_browser_skill: { label: "浏览器技能", desc: "调用宿主预置的浏览器自动化技能流程。", icon: "globe", risk: "high", tier: "code" },
  astrbot_file_read_tool: { label: "文件读取", desc: "按路径与行号读取沙盒内文件内容，用于查看日志或代码。", icon: "file_text", risk: "normal", tier: "read" },
  astrbot_file_write_tool: { label: "文件写入", desc: "在沙盒工作区创建或覆盖文件，用于写入脚本与配置文件。", icon: "file_plus", risk: "high", tier: "artifact" },
  astrbot_file_edit_tool: { label: "文件编辑", desc: "对沙盒内文件做精确文本替换（比整文件覆盖更安全）。", icon: "edit", risk: "high", tier: "artifact" },
  astrbot_grep_tool: { label: "内容检索", desc: "按关键词或正则在沙盒文件中搜索匹配行与文件路径。", icon: "search", risk: "normal", tier: "read" },
  astrbot_get_execution_history: { label: "执行历史", desc: "查看宿主工具最近的代码或命令执行记录。", icon: "history", risk: "normal", tier: "read" },
  astrbot_upload_file: { label: "文件上传", desc: "把沙盒工作区里的文件上传并发送给当前会话。", icon: "upload", risk: "normal", tier: "send" },
  astrbot_download_file: { label: "文件下载", desc: "将执行过程中生成的文件生成或获取可下载文件地址。", icon: "download", risk: "normal", tier: "send" },
  send_message_to_user: { label: "主动发消息", desc: "在后台任务执行期间直接向当前会话或用户发送一条消息。", icon: "send", risk: "normal", tier: "send" },
};

function agentComputeToolEnabled(agent, item, opts = {}) {
  const a = agent && typeof agent === "object" ? agent : {};
  const overrides = a.tool_overrides && typeof a.tool_overrides === "object" ? a.tool_overrides : {};
  const name = String((item && item.name) || "").trim();
  const group = String((item && item.group) || "external");
  const ignoreConnectorGate = opts.ignoreConnectorGate === true;
  if (group === "external" && !ignoreConnectorGate && a.external_tools_enabled === false) {
    return false;
  }
  if (Object.prototype.hasOwnProperty.call(overrides, name) && typeof overrides[name] === "boolean") {
    if ((name === "vw_plugin_draft" || name === "vw_plugin_install") && overrides[name]) {
      return a.plugin_forge_risk_accepted !== false;
    }
    return overrides[name];
  }
  // 没显式覆盖时，按旧档位开关折算默认值（保证老配置无缝迁移）
  if (name === "vw_world_inspect") {
    return a.history_lookup_enabled === true || (a.world_edit_enabled !== false && a.artifact_generation_enabled === true);
  }
  if (name === "vw_world_edit" || name === "vw_official_skill_manage") {
    return a.world_edit_enabled !== false && a.artifact_generation_enabled === true;
  }
  if (name === "vw_plugin_read") {
    return !!(a.plugin_forge_risk_accepted && a.plugin_forge_enabled);
  }
  if (name === "vw_plugin_draft") {
    return !!(a.plugin_forge_risk_accepted && a.plugin_forge_enabled);
  }
  if (name === "vw_plugin_install") {
    return !!(a.plugin_forge_risk_accepted && a.plugin_forge_enabled && a.plugin_forge_auto_install);
  }
  if (group === "external" && typeof (item && item.default_enabled) === "boolean") {
    return item.default_enabled;
  }
  const tier = String((item && item.tier) || "");
  if (tier === "read") return a.history_lookup_enabled === true;
  if (tier === "artifact") return a.artifact_generation_enabled === true;
  if (tier === "send") return a.file_send_enabled === true;
  if (tier === "code") return a.code_execution_enabled === true;
  return false;
}

function agentSetSingleToolEnabled(agent, item, value) {
  if (!agent || !item || !item.name) return;
  if (!agent.tool_overrides || typeof agent.tool_overrides !== "object") {
    agent.tool_overrides = {};
  }
  const on = value === true;
  agent.tool_overrides[item.name] = on;
  if ((item.name === "vw_plugin_draft" || item.name === "vw_plugin_install") && on) {
    agent.plugin_forge_risk_accepted = true;
  }
  markDirty();
}

function agentEffectiveCatalog(agentInfo) {
  const info = agentInfo && typeof agentInfo === "object" ? agentInfo : {};
  const tools = info.tools && typeof info.tools === "object" ? info.tools : {};
  if (Array.isArray(tools.catalog) && tools.catalog.length) {
    return tools.catalog;
  }
  // 回退：/state 尚未返回 catalog 时，用内置清单 + /tools 拼出基础预览
  const list = [...FALLBACK_SOLIS_TOOL_CATALOG];
  (Array.isArray(ui.tools) ? ui.tools : []).forEach((tool) => {
    const name = String((tool && tool.name) || "").trim();
    if (!name || FALLBACK_SOLIS_TOOL_CATALOG.some((item) => item.name === name)) return;
    const hostMeta = HOST_TOOL_CLIENT_META[name];
    if (hostMeta) {
      list.push({
        name,
        label: hostMeta.label,
        desc: hostMeta.desc,
        full_desc: String(tool.description || hostMeta.desc),
        group: "host",
        tier: hostMeta.tier,
        source: "宿主内置",
        icon: hostMeta.icon,
        risk: hostMeta.risk,
      });
    } else {
      const low = name.toLowerCase();
      const isSearch = low.includes("web_search") || low.includes("web_fetch") || low.startsWith("tavily") || low.startsWith("firecrawl");
      const isKb = low.startsWith("astr_kb_search");
      list.push({
        name,
        label: name,
        desc: String(tool.description || "宿主或扩展提供的工具").split("\n")[0].slice(0, 84),
        full_desc: String(tool.description || ""),
        group: "external",
        tier: (isSearch || isKb) ? "read" : "external",
        default_enabled: isSearch || isKb ? undefined : false,
        source: isKb ? "知识库" : isSearch ? "联网搜索" : tool.source === "official" ? "宿主内置" : "插件",
        icon: isSearch ? "search" : "plug",
        risk: "normal",
      });
    }
  });
  return list;
}

function agentEnabledSummary(worldData, agentInfo) {
  const agent = (worldData && worldData.agent) || {};
  const catalog = agentEffectiveCatalog(agentInfo);
  let enabledCount = 0;
  let solisEnabled = 0;
  let hostEnabled = 0;
  let externalEnabled = 0;
  catalog.forEach((item) => {
    const on = agentComputeToolEnabled(agent, item);
    if (!on) return;
    enabledCount += 1;
    if (item.group === "solis") solisEnabled += 1;
    else if (item.group === "host") hostEnabled += 1;
    else externalEnabled += 1;
  });
  return {
    enabledCount,
    totalCount: catalog.length,
    solisEnabled,
    hostEnabled,
    externalEnabled,
  };
}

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
  agent.tool_overrides = {};
  agent.external_tools_enabled = true;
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

  /* --- 谈资（方案 A：全局设置只留总开关与摘要，细项收归「素材 → 谈资规则」） --- */
  world.topics = world.topics || {};
  const topics = settingsSection(
    "谈资",
    "控制对话谈资沉淀与分享总开关；占位时长、召回上限与主动提及权重已移至左侧「素材 → 谈资规则」。",
    "关闭后将停止从经历与对话中新增谈资记录，也不会在回复中主动检索谈资。",
  );
  const topicBar = el("div", "agent-cfg-bar");
  topicBar.style.gridColumn = "1 / -1";
  const topicLeft = el("div", "agent-tool-topbar-left");
  topicLeft.appendChild(el("span", "ui-tool-label", "启用谈资沉淀与分享"));
  topicLeft.appendChild(
    uiSwitchControl(world.topics.enabled !== false, (value) => {
      world.topics.enabled = !!value;
      markDirty();
      if (typeof renderTopicRulesPane === "function" && ui.materialPane === "topic-rules") {
        renderTopicRulesPane();
      }
      if (typeof topicSyncFlag === "function") topicSyncFlag();
    }),
  );
  const topicEffective = topicSettings(world);
  topicLeft.appendChild(
    el(
      "span",
      "agent-count-pill",
      `召回上限 ${topicEffective.values.recall_limit} · 主动提及 ${topicEffective.values.proactive_limit} 条`,
    ),
  );
  topicBar.appendChild(topicLeft);

  const topicJump = el("button", "agent-link-btn", "前往素材页配置谈资规则 →");
  topicJump.type = "button";
  topicJump.addEventListener("click", () => {
    showTab("materials");
    if (typeof showMaterialPane === "function") showMaterialPane("topic-rules");
  });
  topicBar.appendChild(topicJump);
  topics._fields.appendChild(topicBar);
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

  /* --- Agent（自主能力）：方案 A — 全局设置留总开关 + 主人审批/上限 + 跳转 Agent 页配工具 --- */
  /* B-AGENT-BEGIN */
  world.agent = world.agent || {};
  const agentCard = settingsSection(
    "Agent（自主能力）",
    "控制 Agent 总开关、主人审批门槛与频率上限；具体单工具权限卡片在「Agent」页集中配置。",
    "「开启 Agent 功能」为总开关；单工具开关与外部插件/MCP 接入已移至左侧「Agent」页，改动后点右上角「保存」生效。",
  );
  agentCard._fields.appendChild(
    el("p", "hint agent-cfg-intro", "Agent 使用的模型在 AstrBot 插件配置里选；工具与能力细项已收归左侧「Agent」页，改动后点右上角「保存」生效。"),
  );

  const summary = agentEnabledSummary(world, (ui.status && ui.status.agent) || ui.lastAgentInfo);
  const topBar = el("div", "agent-cfg-bar");
  const topLeft = el("div", "agent-tool-topbar-left");
  topLeft.appendChild(el("span", "ui-tool-label", "开启 Agent 功能"));
  topLeft.appendChild(
    uiSwitchControl(!!world.agent.enabled, (value) => {
      world.agent.enabled = !!value;
      markDirty();
      groupsWrap.classList.toggle("is-disabled", !world.agent.enabled);
    }),
  );
  topLeft.appendChild(
    el(
      "span",
      "agent-count-pill",
      `当前已启用 ${summary.enabledCount} / ${summary.totalCount} 个工具`,
    ),
  );
  topBar.appendChild(topLeft);

  const jumpBtn = el("button", "agent-link-btn", "前往 Agent 页配置工具 →");
  jumpBtn.type = "button";
  jumpBtn.addEventListener("click", () => {
    showTab("agent");
    if (typeof showAgentPane === "function") showAgentPane("tools");
  });
  topBar.appendChild(jumpBtn);
  agentCard._fields.appendChild(topBar);

  const groupsWrap = el(
    "div",
    world.agent.enabled ? "agent-cfg-groups" : "agent-cfg-groups is-disabled",
  );

  // 主人审批与频率控制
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
  govRow.appendChild(
    inputField(
      "每个会话每小时任务上限",
      String(world.agent.tasks_per_hour ?? 5),
      (value) => {
        const limit = Number(value);
        if (String(value).trim() && Number.isInteger(limit) && limit >= 0 && limit <= 200) {
          world.agent.tasks_per_hour = limit;
          markDirty();
        }
      },
      {
        type: "number",
        min: 0,
        max: 200,
        step: 1,
        hint: "同一会话在最近 1 小时内最多能开启的后台 Agent 任务数。默认 5，0 = 不允许开启。",
      },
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

  /* --- 记忆与知识（方案 A：全局设置只留总开关与概览，细项、知识卡与做梦收归「记忆库 → 记忆规则 / 知识卡」） --- */
  world.memory = world.memory || {};
  world.dream = world.dream || {};
  const memorySection = settingsSection(
    "记忆与知识",
    "控制对话自动总结总开关；作用域、冲突策略、容量上限、知识卡管理与睡眠梦境已移至左侧「记忆库」。",
    "关闭对话总结后聊天内容不再自动归纳进长期记忆；所有细项参数可在记忆库页签统一配置。",
  );
  const memBar = el("div", "agent-cfg-bar");
  memBar.style.gridColumn = "1 / -1";
  const memLeft = el("div", "agent-tool-topbar-left");
  memLeft.appendChild(el("span", "ui-tool-label", "启用对话自动总结"));
  const memScopeObj =
    typeof SCOPE_MODES_MEMORY !== "undefined"
      ? SCOPE_MODES_MEMORY.find((s) => s.key === (world.memory_scope_mode || "group_persona"))
      : null;
  const memScopeText = memScopeObj ? memScopeObj.label : world.memory_scope_mode || "group_persona";
  memLeft.appendChild(
    uiSwitchControl(world.memory.dialogue_summary !== false, (value) => {
      world.memory.dialogue_summary = !!value;
      markDirty();
      if (typeof renderMemoryRulesPanel === "function" && ui.memoryPane === "rules") {
        renderMemoryRulesPanel();
      }
    }),
  );
  memLeft.appendChild(
    el(
      "span",
      "agent-count-pill",
      `${memScopeText} · 上限 ${positiveNum(world.memory.memory_limit, 1000)} 条 · 梦境 ${
        world.dream.enabled !== false ? "开" : "关"
      }`,
    ),
  );
  memBar.appendChild(memLeft);

  const memJump = el("button", "agent-link-btn", "前往记忆库配置规则与知识卡 →");
  memJump.type = "button";
  memJump.addEventListener("click", () => {
    showTab("memories");
    if (typeof showMemoryPane === "function") showMemoryPane("rules");
  });
  memBar.appendChild(memJump);
  memorySection._fields.appendChild(memBar);
  form.appendChild(memorySection);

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

  /* --- 事件（方案 A：全局设置只留总开关与概览，细项与题材权重收归「事件 → 题材与规则」） --- */
  world.events = world.events || {};
  const eventSection = settingsSection(
    "事件",
    "控制随机事件系统总开关；发生频率、播报程度与题材权重已移至左侧「事件 → 题材与规则」。",
    "关掉总开关后她只按动作和日程生活，不会再有随机事件；详细参数可在事件页调整，改完点右上角「保存」生效。",
  );
  const evtBar = el("div", "agent-cfg-bar");
  const evtLeft = el("div", "agent-tool-topbar-left");
  evtLeft.appendChild(el("span", "ui-tool-label", "启用事件系统"));
  evtLeft.appendChild(
    uiSwitchControl(world.events.enabled !== false, (value) => {
      world.events.enabled = !!value;
      markDirty();
      if (typeof renderEventRulesPanel === "function") renderEventRulesPanel();
    }),
  );
  const evtMatched =
    typeof EVENT_GENRE_STYLE_PRESETS !== "undefined" &&
    typeof genreStyleMatches === "function"
      ? EVENT_GENRE_STYLE_PRESETS.find((p) => genreStyleMatches(world.events.genres, p))
      : null;
  const evtGenreCount = Array.isArray(world.events.genres) ? world.events.genres.length : 0;
  evtLeft.appendChild(
    el(
      "span",
      "agent-count-pill",
      evtMatched ? `风格：${evtMatched.label}（${evtGenreCount} 题材）` : `自定义权重（${evtGenreCount} 题材）`,
    ),
  );
  evtBar.appendChild(evtLeft);

  const evtJump = el("button", "agent-link-btn", "前往事件页配置题材与规则 →");
  evtJump.type = "button";
  evtJump.addEventListener("click", () => {
    showTab("events");
    if (typeof showEventPane === "function") showEventPane("rules");
  });
  evtBar.appendChild(evtJump);
  eventSection._fields.appendChild(evtBar);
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

  /* --- 用户画像（方案 A：全局设置只留总开关与概览，细项与关系表收归「通讯录 → 画像规则」） --- */
  world.profile = world.profile || {};
  const profileSection = settingsSection(
    "用户画像",
    "控制用户画像系统总开关；睡眠整理、想念、主动询问、负面记录、关系表与亲密度分级已移至左侧「通讯录 → 画像规则」。",
    "关闭总开关后将不再记录联系人画像、关系与好感度；所有详细规则可在通讯录页签中统一配置，修改后点击右上角「保存」生效。",
  );
  const profileBar = el("div", "agent-cfg-bar");
  profileBar.style.gridColumn = "1 / -1";
  const profileLeft = el("div", "agent-tool-topbar-left");
  profileLeft.appendChild(el("span", "ui-tool-label", "启用用户画像"));
  const bondCount = Array.isArray(world.profile.bonds) ? world.profile.bonds.length : 0;
  const levelCount = Array.isArray(world.profile.levels) ? world.profile.levels.length : 0;
  const sleepLabel = world.profile.consolidate_enabled === false ? "关闭" : "启用";
  profileLeft.appendChild(
    uiSwitchControl(world.profile.enabled !== false, (value) => {
      world.profile.enabled = !!value;
      markDirty();
      if (typeof renderContactsRulesPanel === "function") renderContactsRulesPanel();
    }),
  );
  profileLeft.appendChild(
    el(
      "span",
      "agent-count-pill",
      `睡眠整理：${sleepLabel} · 关系 ${bondCount} 种 · 分级 ${levelCount} 档`,
    ),
  );
  profileBar.appendChild(profileLeft);

  const profileJump = el("button", "agent-link-btn", "前往通讯录配置画像规则 →");
  profileJump.type = "button";
  profileJump.addEventListener("click", () => {
    showTab("contacts");
    if (typeof showContactsPane === "function") showContactsPane("rules");
  });
  profileBar.appendChild(profileJump);
  profileSection._fields.appendChild(profileBar);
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

