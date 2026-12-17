/* ================================================================== */
/* 登录                                                                */
/* ================================================================== */

async function boot() {
  bindPicker();
  bindDialog();
  bindHistory();
  bindReview();
  bindEval();
  if (!bridge || typeof bridge.apiGet !== "function") {
    $("login").classList.remove("hidden");
    $("login-message").textContent =
      "没有检测到 AstrBot 的插件页面 bridge，请在 AstrBot WebUI 的插件详情页里打开本页面。";
    return;
  }
  if (window.parent === window) {
    // 直接访问页面时拿不到插件页的凭证，接口永远不会响应，这里先给个说法，别留一片空白。
    $("login").classList.remove("hidden");
    $("login-message").textContent =
      "请在 AstrBot WebUI 的插件详情页里打开本页面（插件管理 → 虚拟世界 → SOLIS世界编辑器）。";
    return;
  }
  try {
    await Promise.race([
      bridge.ready(),
      new Promise((resolve) => window.setTimeout(resolve, 5000)),
    ]);
  } catch (error) {
    /* 独立打开页面时 bridge 可能不可用，继续尝试 */
  }
  let status = null;
  try {
    status = await apiGet("auth/status");
  } catch (error) {
    $("login").classList.remove("hidden");
    $("login-message").textContent = `无法连接插件后端：${error.message || error}`;
    return;
  }
  if (!status || !status.password_required) {
    ui.token = "";
    ui.passwordRequired = false;
    await startApp();
    return;
  }
  ui.passwordRequired = true;
  $("login").classList.remove("hidden");
  $("login-button").addEventListener("click", doLogin);
  $("login-password").addEventListener("keydown", (event) => {
    if (event.key === "Enter") doLogin();
  });
}

async function doLogin() {
  $("login-message").textContent = "";
  try {
    const result = await bridge.apiPost("auth/login", {
      password: $("login-password").value,
    });
    ui.token = result.token || "";
    $("login").classList.add("hidden");
    await startApp();
  } catch (error) {
    $("login-message").textContent = error.message || "登录失败";
  }
}

/* ================================================================== */
/* 启动与数据加载                                                       */
/* ================================================================== */

async function startApp() {
  $("app").classList.remove("hidden");
  applyTheme(currentTheme(), false);
  ui.settingsMode = readSettingsMode();
  bindTabs();
  bindButtons();
  bindTopics();
  bindMemes();
  renderHistoryWindows();
  watchPronoun();
  await loadAll();
  // 第一次打开：把她"必须先配的"和"最影响手感的"集中问一遍（关掉也算看过，不反复弹）
  if (!ui.config || !ui.config.world) return;
  if (ui.config.world.wizard_done !== true) {
    openWizard();
  }
}

/* ================================================================== */
/* 主题：深色 / 浅色，选择记在 localStorage（下次刷新还在）              */
/* ================================================================== */

const THEME_KEY = "vw-theme";
const ACTION_VIEW_KEY = "vw-action-view";

function currentTheme() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

/** 切换 / 应用主题。persist=false 用于启动时按缓存回填。 */
function applyTheme(theme, persist = true) {
  const next = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  const button = $("theme-toggle");
  if (button) {
    button.textContent = next === "light" ? "☀️ 浅色" : "🌙 深色";
    button.title =
      next === "light"
        ? "当前为浅色主题，点击切换到深色（会记住选择）"
        : "当前为深色主题，点击切换到浅色（会记住选择）";
  }
  if (persist) {
    try {
      window.localStorage.setItem(THEME_KEY, next);
    } catch (error) {
      /* 隐私模式下写不进缓存，本次仍然生效 */
    }
  }
  // 心情曲线是 canvas 画的，颜色取自 CSS 变量：换主题后按缓存的数据重画一次
  const canvas = $("history-canvas");
  if (canvas && Array.isArray(ui.historyPoints)) {
    drawHistoryChart(canvas, ui.historyPoints);
  }
}

function toggleTheme() {
  applyTheme(currentTheme() === "light" ? "dark" : "light");
}

async function loadAll(options = {}) {
  const revision = ui.editRevision;
  setSaveState("加载中…");
  try {
    const [config, tools, defaults] = await Promise.all([
      apiGet("config"),
      apiGet("tools"),
      apiGet("defaults"),
    ]);
    // 加载期间发生了新编辑，不能用旧回执覆盖草稿。
    if (revision !== ui.editRevision) return;
    ui.config = config;
    ui.tools = tools.tools || [];
    ui.defaults = defaults || { actions: {}, captions: {} };
    // 扩展注册的调试类型跟内置默认文案一起给（同一份 /defaults 载荷）
    applyDebugEvents((ui.defaults || {}).debug_events);
    ui.sessions = (config.sessions && config.sessions.sessions) || [];
    // 配置提醒（config.warnings）不再 toast：读盘时发现的问题每次进站、每次保存都来
    // 一遍，弹窗关不掉还挡视线。改成常驻横幅，见 renderToolWarnings。
    renderEverything();
    ui.agent.executorForm?.syncWorld();
    setSaveState("已加载");
    await refreshMigrations({ prompt: options.promptMigrations !== false });
  } catch (error) {
    setSaveState("加载失败");
    toast(error.message || "加载配置失败");
  }
}

/** 数字/文字给人看：迁移弹窗里的「老值 → 新值」。 */
function formatMigrationValue(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value === "number") return String(Math.round(value * 1e6) / 1e6);
  if (typeof value === "boolean") return value ? "开" : "关";
  return String(value);
}

/**
 * 拉一次待确认的内容迁移（T17），需要时开弹窗。
 *
 * ``prompt=false`` 时只记账不弹窗（保存后、应用后刷新用）：保存会改 ``world_rev``，
 * 但同一批条目不该被问第二次，所以去重按条目 id 的指纹（``ui.migrationPromptShown``）。
 */
async function refreshMigrations({ prompt = true } = {}) {
  let payload = null;
  try {
    payload = await apiGet("migrations");
  } catch (error) {
    return; // 还没有这条路由（旧后端）/ 读盘失败：不该让整个页面加载不起来
  }
  if (!payload || !Array.isArray(payload.items)) return;
  ui.migrations = payload;
  const signature = payload.items
    .map((item) => item.id)
    .sort()
    .join(",");
  const asked = ui.migrationPromptShown === signature;
  ui.migrationPromptShown = signature;
  if (!prompt || !signature || asked) return;
  await promptMigrationDialog(payload.items);
}

/**
 * 「有 N 项旧配置可以升级」：勾中的才落盘，其余原样不动。
 *
 * 三条硬要求：``conflict``（用户自己改过的）与 ``reversible=false``（改的是动作描述这类
 * 文字内容）默认不勾；同一批条目一次启动只问一次；「暂不」= 本次启动不再问。
 * iframe 里没有 allow-modals，所以只能用 ``openCustomDialog``（原生 confirm 会被吞掉）。
 */
function promptMigrationDialog(items) {
  return new Promise((resolve) => {
    const pending = items.slice();
    const checked = {};
    pending.forEach((item) => {
      checked[item.id] = item.default_on === true;
    });
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    const refreshTitle = () => {
      const title = $("dialog-title");
      if (title) title.textContent = `有 ${pending.length} 项旧配置可以升级`;
    };
    openCustomDialog({
      title: `有 ${items.length} 项旧配置可以升级`,
      confirmText: "全部应用",
      // 共用的取消键写的就是"取消"；这里要的是「暂不（本次启动不再问）」，自己画在底部
      hideCancel: true,
      build(body) {
        body.appendChild(
          el(
            "p",
            "migration-lead",
            "这些是我们改过的默认，不影响你现在的设置，除非你勾选。",
          ),
        );
        const list = el("div", "migration-list");
        body.appendChild(list);
        let lastTitle = "";
        pending.forEach((item) => {
          if (item.title && item.title !== lastTitle) {
            lastTitle = item.title;
            list.appendChild(el("div", "migration-group", item.title));
          }
          const row = el("label", "migration-row");
          const box = document.createElement("input");
          box.type = "checkbox";
          box.className = "migration-box";
          box.checked = checked[item.id] === true;
          box.addEventListener("change", () => {
            checked[item.id] = box.checked;
          });
          row.appendChild(box);
          const text = el("div", "migration-text");
          text.appendChild(el("div", "migration-label", item.label || item.field_path));
          text.appendChild(
            el(
              "div",
              "migration-values",
              `${formatMigrationValue(item.before)} → ${formatMigrationValue(item.after)}`,
            ),
          );
          if (item.note) text.appendChild(el("div", "migration-note", item.note));
          row.appendChild(text);
          const later = el("button", "migration-later", "别再问");
          later.type = "button";
          later.addEventListener("click", async (event) => {
            event.preventDefault();
            try {
              await apiPost("migrations/skip", { ids: [item.id] });
            } catch (error) {
              toast(error.message || "这一项没能记住，下次再问");
              return;
            }
            checked[item.id] = false;
            const index = pending.findIndex((one) => one.id === item.id);
            if (index >= 0) pending.splice(index, 1);
            row.remove();
            refreshTitle();
          });
          row.appendChild(later);
          list.appendChild(row);
        });
        const foot = el("div", "migration-foot");
        foot.appendChild(
          el("span", "migration-foot-note", "只勾你想改的，其余保持你现在的设置。"),
        );
        const skip = el("button", "migration-skip", "暂不（本次启动不再问）");
        skip.type = "button";
        skip.addEventListener("click", () => {
          closeDialog(); // 触发 onDismiss → finish(false)
        });
        foot.appendChild(skip);
        body.appendChild(foot);
      },
      onDismiss: () => finish(false),
      onSubmit: async () => {
        const ids = pending
          .filter((item) => checked[item.id] === true)
          .map((item) => item.id);
        if (!ids.length) {
          toast("一项都没勾，那就先不动");
          return false;
        }
        const result = await apiPost("migrations/apply", { ids });
        const applied = (result && result.applied) || [];
        const failed = (result && result.failed) || [];
        if (failed.length) toast(`有 ${failed.length} 项没能应用：${failed.join("、")}`);
        else toast(`已应用 ${applied.length} 项`);
        // 应用后刷新，但不许立刻又弹一次（剩下的冲突项留着下次启动再问）
        await loadAll({ promptMigrations: false });
        finish(true);
        return true;
      },
    });
  });
}

function renderEverything() {
  if (!ui.selectedZone && zones().length) ui.selectedZone = zones()[0].id;
  renderSessionSelects();
  renderMap();
  renderNodeForm();
  renderActionGrid();
  renderActionForm();
  renderScheduleList();
  renderScheduleForm();
  renderSessionList();
  renderTempConfig();
  renderMemoryFilters();
  renderSettings();
  renderToolWarnings();
  if (typeof renderTopicRulesPane === "function") renderTopicRulesPane();
  if (typeof syncLockscreenConfigFromWorld === "function") syncLockscreenConfigFromWorld();
  if (typeof applyDashboardTheme === "function" && typeof readDashboardTheme === "function") {
    applyDashboardTheme(readDashboardTheme(), false);
  }
  refreshStatus();
  loadTools();
  loadOverview();
  applyPronoun($("app"));
}

function bindTabs() {
  $("tabs").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-tab]");
    if (!button) return;
    showTab(button.dataset.tab);
  });
}

/** 「更多筛选」：把次要筛选条件收起来，默认只留会话 + 关键词。 */

/**
 * 「适应画布」：把当前层的区域 / 地点整体挪到画布中间。
 * 只改坐标、不改缩放，所以拖拽的手感不变；也只在点按钮时跑一次，不会在拖动过程中抖。
 */
function fitMapToCanvas() {
  if (typeof fitMapViewport === "function") return fitMapViewport();
  const canvas = $("canvas");
  if (!canvas) return;
  const level = ui.mapLevel === "zone" ? "zone" : "world";
  const list = level === "zone" ? nodesInZone(ui.selectedZone) : zones();
  if (!(list || []).length) {
    toast(level === "zone" ? "这个区域里还没有地点" : "还没有区域");
    return;
  }
  const boxW = 104; // .node 的宽度
  const boxH = 56;
  const xs = list.map((item) => num(item.x, 0));
  const ys = list.map((item) => num(item.y, 0));
  const minX = Math.min(...xs);
  const minY = Math.min(...ys);
  const maxX = Math.max(...xs);
  const maxY = Math.max(...ys);
  // 目标：内容中心落在"当前可见区域"的中心（要算上滚动位置）
  const dx = Math.round(
    canvas.scrollLeft + (canvas.clientWidth - (maxX - minX + boxW)) / 2 - minX,
  );
  const dy = Math.round(
    canvas.scrollTop + (canvas.clientHeight - (maxY - minY + boxH)) / 2 - minY,
  );
  if (dx === 0 && dy === 0) {
    toast("已经在中间了");
    return;
  }
  list.forEach((item) => {
    item.x = Math.max(0, Math.round(num(item.x, 0) + dx));
    item.y = Math.max(0, Math.round(num(item.y, 0) + dy));
  });
  markDirty();
  renderMap();
  renderNodeForm();
  toast(level === "zone" ? "地点已经挪到中间" : "区域已经挪到中间");
}

function bindSegmented(segId, panes) {
  const seg = $(segId);
  if (!seg) return;
  const buttons = Array.from(seg.querySelectorAll("button[data-seg]"));
  const show = (key) => {
    buttons.forEach((item) => item.classList.toggle("on", item.dataset.seg === key));
    Object.entries(panes).forEach(([name, paneId]) => {
      const pane = $(paneId);
      if (pane) pane.classList.toggle("hidden", name !== key);
    });
  };
  buttons.forEach((item) => {
    item.addEventListener("click", () => show(item.dataset.seg));
  });
}

function bindFilterToggle(buttonId, scopeSelector) {
  const button = $(buttonId);
  const panel = document.querySelector(`${scopeSelector} .filter-extra`);
  if (!button || !panel) return;
  button.addEventListener("click", () => {
    const open = !panel.classList.toggle("hidden");
    button.classList.toggle("on", open);
    button.textContent = open ? "收起筛选 ▴" : "更多筛选 ▾";
  });
}

/** 切到某一页：导航高亮 + 顶栏标题 + 该页需要的数据。 */
function showTab(name, button) {
  const target = button || document.querySelector(`#tabs button[data-tab="${name}"]`);
  document.querySelectorAll("#tabs button").forEach((item) => {
    item.classList.toggle("active", item === target);
  });
  document.querySelectorAll(".tab").forEach((section) => {
    section.classList.toggle("active", section.id === `tab-${name}`);
  });
  const title = $("page-title");
  if (title && target) title.textContent = target.textContent.trim();
  if (name === "status") refreshStatus();
  if (name === "agent") refreshAgentPage();
  if (name === "events") loadEvents();
  if (name === "materials") showMaterialPane(ui.materialPane || "topics");
  else if (typeof closeMemeDrawer === "function") closeMemeDrawer();
  if (name === "contacts") loadContacts();
  if (name === "memories") {
    if (typeof showMemoryPane === "function") showMemoryPane(ui.memoryPane || "list", true);
    else loadMemories();
  }
  if (name === "logs") {
    if (typeof showLogPane === "function") showLogPane(ui.logPane || "timeline");
    loadLogs();
  }
  // 临时会话（用户 m00001）：进会话页先取一次，切到那一栏再取一次
  if (name === "sessions") loadTempSessions();
  if (name === "map") loadOverview();
  if (name === "debug") {
    if (typeof refreshDebugPage === "function") refreshDebugPage();
    else loadTools();
  }
  if (name === "presets") loadPresets();
}

function bindButtons() {
  $("save").addEventListener("click", saveAll);
  // 记忆库：顶部工具与子页签事件
  if ($("memory-seg")) {
    $("memory-seg").addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-seg]");
      if (btn && typeof showMemoryPane === "function") showMemoryPane(btn.dataset.seg);
    });
  }
  if ($("memory-refresh")) {
    $("memory-refresh").addEventListener("click", () => {
      if (typeof refreshMemoriesPage === "function") refreshMemoriesPage();
      else loadMemories();
    });
  }
  if ($("memory-session")) {
    $("memory-session").addEventListener("change", () => {
      if (typeof refreshMemoriesPage === "function") refreshMemoriesPage();
      else loadMemories();
    });
  }
  if ($("memory-tidy")) {
    $("memory-tidy").addEventListener("click", async () => {
      const button = $("memory-tidy");
      const session = $("memory-session") ? $("memory-session").value || ui.session || "" : ui.session || "";
      if (!session) {
        toast("请先选择会话", "warn");
        return;
      }
      button.disabled = true;
      try {
        const data = await apiPost("memories/tidy", { session });
        toast(data.message || "重复整理已完成", "ok");
        ui.saveState = "clean";
        loadMemories();
      } catch (error) {
        toast(`整理失败：${error.message || error}`, "danger");
      } finally {
        button.disabled = false;
      }
    });
  }
  if ($("memory-type-pills")) {
    $("memory-type-pills").addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-mem-type]");
      if (!btn) return;
      if ($("memory-type")) $("memory-type").value = btn.dataset.memType || "";
      $("memory-type-pills")
        .querySelectorAll("button[data-mem-type]")
        .forEach((b) => b.classList.toggle("active", b === btn));
      loadMemories();
    });
  }
  if ($("memory-tier-pills")) {
    $("memory-tier-pills").addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-mem-tier]");
      if (!btn) return;
      ui.memoryTierFilter = btn.dataset.memTier || "all";
      $("memory-tier-pills")
        .querySelectorAll("button[data-mem-tier]")
        .forEach((b) => b.classList.toggle("active", b === btn));
      ui.memoryShown = 30;
      if (typeof renderMemoryList === "function") renderMemoryList();
    });
  }
  if ($("memory-keyword")) {
    let memSearchTimer = 0;
    $("memory-keyword").addEventListener("input", () => {
      clearTimeout(memSearchTimer);
      memSearchTimer = setTimeout(() => {
        const kw = ($("memory-keyword") && $("memory-keyword").value.trim()) || "";
        ui.memoryShown = 30;
        if (!kw && ui.memoryServerQuery) {
          loadMemories();
          return;
        }
        if (typeof renderMemoryList === "function") renderMemoryList();
      }, 180);
    });
    $("memory-keyword").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        clearTimeout(memSearchTimer);
        loadMemories();
      }
    });
  }
  if ($("memory-node")) $("memory-node").addEventListener("change", loadMemories);
  if ($("memory-scope")) $("memory-scope").addEventListener("change", loadMemories);
  if ($("memory-sort")) {
    $("memory-sort").addEventListener("change", () => {
      ui.memorySort = $("memory-sort").value || "recent";
      ui.memoryShown = 30;
      if (typeof renderMemoryList === "function") renderMemoryList();
    });
  }
  // 日志页：子页签与分类筛选事件
  if ($("log-seg")) {
    $("log-seg").addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-seg]");
      if (btn && typeof showLogPane === "function") showLogPane(btn.dataset.seg);
    });
  }
  if ($("log-cat-pills")) {
    $("log-cat-pills").addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-log-cat], button[data-log-preset]");
      if (!btn) return;
      const all = ["chat", "action", "life", "event", "memory", "warn"];
      if (btn.dataset.logPreset === "important") ui.logCategories = ["chat", "warn"];
      else if (btn.dataset.logPreset === "all") ui.logCategories = all;
      else {
        const selected = new Set(Array.isArray(ui.logCategories) ? ui.logCategories : ["chat", "warn"]);
        const category = btn.dataset.logCat;
        if (selected.has(category)) selected.delete(category);
        else selected.add(category);
        ui.logCategories = all.filter((item) => selected.has(item));
      }
      const selected = new Set(ui.logCategories);
      $("log-cat-pills").querySelectorAll("button[data-log-cat]").forEach((pill) => {
        const active = selected.has(pill.dataset.logCat);
        pill.classList.toggle("active", active);
        pill.setAttribute("aria-pressed", String(active));
      });
      const important = ui.logCategories.length === 2 && selected.has("chat") && selected.has("warn");
      const allSelected = ui.logCategories.length === all.length;
      $("log-cat-pills").querySelectorAll("button[data-log-preset]").forEach((pill) => {
        const active = pill.dataset.logPreset === "important" ? important : allSelected;
        pill.classList.toggle("active", active);
        pill.setAttribute("aria-pressed", String(active));
      });
      if (typeof renderLogList === "function") renderLogList();
    });
  }
  if ($("log-detail-copy")) {
    $("log-detail-copy").addEventListener("click", () => {
      if (!ui.logSelectedRaw) {
        toast("请先在左侧选择一条日志");
        return;
      }
      copyText(ui.logSelectedRaw);
    });
  }
  if ($("log-stream-copy")) {
    $("log-stream-copy").addEventListener("click", () => {
      const text = $("status-logs") ? $("status-logs").textContent || "" : "";
      if (!text.trim()) {
        toast("当前暂无实时事件流内容");
        return;
      }
      copyText(text);
    });
  }
  bindSegmented("session-seg", {
    sessions: "session-pane",
    temp: "temp-pane",
  });
  if ($("theme-toggle")) {
    $("theme-toggle").addEventListener("click", toggleTheme);
  }
  if ($("hero-goto-events")) {
    $("hero-goto-events").addEventListener("click", () => showTab("events"));
  }
  ["map-fit", "map-fit-zone"].forEach((id) => {
    if ($(id)) $(id).addEventListener("click", fitMapToCanvas);
  });
  if ($("session-seg")) {
    // 切到「临时会话」那一栏才去取数据（这一页其余两栏是本地数据，不用请求）
    $("session-seg").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-seg]");
      if (button && button.dataset.seg === "temp") loadTempSessions();
    });
  }
  if ($("debug-seg")) {
    $("debug-seg").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-seg]");
      if (button && typeof showDebugPane === "function") showDebugPane(button.dataset.seg);
    });
  }
  if ($("debug-mode-compare")) {
    $("debug-mode-compare").addEventListener("click", (event) => {
      const opt = event.target.closest(".debug-mode-option[data-mode]");
      if (opt) loadPrompt(opt.dataset.mode);
    });
    $("debug-mode-compare").addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      const opt = event.target.closest(".debug-mode-option[data-mode]");
      if (!opt) return;
      event.preventDefault();
      loadPrompt(opt.dataset.mode);
    });
  }
  if ($("debug-session")) {
    $("debug-session").addEventListener("change", () => {
      if ($("tab-debug").classList.contains("active")) {
        loadPrompt(ui.debugMode || "takeover", { silentNoSession: true });
      }
    });
  }
  if ($("debug-tools-search")) {
    $("debug-tools-search").addEventListener("input", () => {
      if (typeof renderDebugTools === "function") renderDebugTools();
    });
  }
  if ($("debug-tools-refresh")) {
    $("debug-tools-refresh").addEventListener("click", loadTools);
  }
  if ($("debug-expand")) {
    $("debug-expand").addEventListener("click", () => {
      const sections = Array.from(document.querySelectorAll("#debug-output .debug-section"));
      const open = $("debug-expand").dataset.expanded !== "1";
      sections.forEach((item) => {
        if (open) item.setAttribute("open", "open");
        else item.removeAttribute("open");
      });
      applyDebugExpandState();
    });
  }
  if ($("debug-copy")) {
    $("debug-copy").addEventListener("click", () => {
      const text = String(ui.debugPrompt || "");
      if (!text) {
        toast("请先加载接管请求或自主提示词");
        return;
      }
      copyText(text);
    });
  }
  if ($("action-view-cards")) {
    ui.actionView = readActionView();
    $("action-view-cards").addEventListener("click", () => {
      ui.actionView = "cards";
      applyActionView();
    });
    $("action-view-table").addEventListener("click", () => {
      ui.actionView = "table";
      applyActionView();
    });
  }
  if ($("settings-show-common")) {
    $("settings-show-common").addEventListener("click", () => setSettingsMode("common"));
  }
  if ($("wizard-open")) {
    $("wizard-open").addEventListener("click", () => openWizard());
  }
  if ($("handfeel-open")) {
    $("handfeel-open").addEventListener("click", () => openHandfeel());
  }
  if ($("reset-defaults-open")) {
    $("reset-defaults-open").addEventListener("click", () => openResetDefaults());
  }
  if ($("settings-search")) {
    $("settings-search").addEventListener("input", (event) =>
      searchSettings(event.target.value),
    );
  }
  if ($("event-refresh")) {
    $("event-refresh").addEventListener("click", loadEvents);
  }
  if ($("contacts-refresh")) {
    $("contacts-refresh").addEventListener("click", loadContacts);
  }
  if ($("contacts-consolidate")) {
    $("contacts-consolidate").addEventListener("click", async () => {
      const session = $("contacts-session") ? $("contacts-session").value : "";
      if (!session) return;
      toast("正在执行睡眠整理，将调用睡眠整理模型…");
      try {
        const result = await apiPost("profile/consolidate", { session });
        toast(result.note || result.summary || "整理已完成");
        loadContacts();
      } catch (error) {
        toast(error.message || "整理失败");
      }
    });
  }
  if ($("contacts-seg")) {
    $("contacts-seg").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-seg]");
      if (button && typeof showContactsPane === "function") {
        showContactsPane(button.dataset.seg);
      }
    });
  }
  if ($("contacts-search")) {
    $("contacts-search").addEventListener("input", renderContactsList);
  }
  if ($("contacts-sort")) {
    $("contacts-sort").addEventListener("change", () => {
      ui.contactsSort = $("contacts-sort").value || "recent";
      renderContactsList();
    });
  }
  if ($("contacts-filter-pills")) {
    $("contacts-filter-pills").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-filter]");
      if (!button) return;
      ui.contactsFilter = button.dataset.filter || "all";
      $("contacts-filter-pills")
        .querySelectorAll("button[data-filter]")
        .forEach((btn) => btn.classList.toggle("active", btn === button));
      renderContactsList();
    });
  }
  if ($("contacts-clear")) {
    $("contacts-clear").addEventListener("click", async () => {
      const session = $("contacts-session") ? $("contacts-session").value : "";
      if (!session) return;
      const count = (ui.contacts || []).length;
      const sure = await confirmDialog({
        title: "清空通讯录",
        message:
          `将清空当前会话组内全部 ${count} 位联系人的画像、事实记录、关系与好感日志，且不可撤销。` +
          "关系档位配置、会话白名单与历史聊天记录不受影响。",
        confirmText: count ? `清空全部 ${count} 人` : "确认清空",
      });
      if (!sure) return;
      try {
        const result = await apiPost("profile/forget-all", { session });
        ui.contactUser = "";
        toast(
          result.people
            ? `已清空 ${result.people} 位联系人档案`
            : "当前通讯录已为空",
        );
        await loadContacts();
      } catch (error) {
        toast(error.message || "清空失败");
      }
    });
  }
  if ($("contacts-session")) {
    $("contacts-session").addEventListener("change", () => {
      ui.contactUser = "";
      loadContacts();
    });
  }
  if ($("contacts-list")) {
    $("contacts-list").addEventListener("click", (event) => {
      const row = event.target.closest(".contact-row");
      if (!row) return;
      ui.contactUser = row.dataset.user;
      loadContactDetail(ui.contactUser);
    });
  }
  if ($("contacts-detail")) {
    $("contacts-detail").addEventListener("click", (event) => {
      const detailTab = event.target.closest("[data-detail-tab]");
      if (detailTab) {
        ui.contactDetailTab = detailTab.dataset.detailTab || "facts";
        if (ui.contactDetail) renderContactDetail(ui.contactDetail);
        return;
      }
      const factFilter = event.target.closest("[data-fact-filter]");
      if (factFilter) {
        ui.contactFactFilter = factFilter.dataset.factFilter || "all";
        if (ui.contactDetail) renderContactDetail(ui.contactDetail);
        return;
      }
      const node = event.target.closest("[data-act]");
      if (!node) return;
      if (node.tagName === "INPUT" || node.tagName === "SELECT" || node.tagName === "TEXTAREA") {
        return;
      }
      contactAction(node);
    });
    $("contacts-detail").addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      const target = event.target;
      if (!target || !target.dataset) return;
      if (target.dataset.act === "fact-input") {
        event.preventDefault();
        const form = target.closest(".contact-inline-form");
        const btn = form && form.querySelector('[data-act="fact-add"]');
        if (btn) contactAction(btn);
      } else if (target.dataset.act === "grudge-text") {
        event.preventDefault();
        const form = target.closest(".contact-inline-form");
        const btn = form && form.querySelector('[data-act="grudge-add"]');
        if (btn) contactAction(btn);
      }
    });
  }
  if ($("event-seg")) {
    $("event-seg").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-seg]");
      if (button) showEventPane(button.dataset.seg);
    });
  }
  if ($("event-goto-archive")) {
    $("event-goto-archive").addEventListener("click", () => showEventPane("archive"));
  }
  if ($("event-seed-chips")) {
    $("event-seed-chips").addEventListener("click", (event) => {
      const chip = event.target.closest("button[data-seed]");
      if (!chip) return;
      const box = $("event-seed");
      if (box) {
        box.value = chip.dataset.seed || "";
        box.focus();
      }
    });
  }
  if ($("event-seed")) {
    $("event-seed").addEventListener("keydown", (event) => {
      if (event.key === "Enter" && $("event-submit")) {
        event.preventDefault();
        $("event-submit").click();
      }
    });
  }
  if ($("event-history")) {
    $("event-history").addEventListener("click", () => showEventPane("archive"));
  }
  if ($("event-modal-close")) {
    $("event-modal-close").addEventListener("click", closeEventModal);
  }
  if ($("event-modal-done")) {
    $("event-modal-done").addEventListener("click", closeEventModal);
  }
  if ($("event-modal")) {
    // 点遮罩关掉弹窗（和动作抽屉一个手感）
    $("event-modal").addEventListener("click", (event) => {
      if (event.target === $("event-modal")) closeEventModal();
    });
  }
  if ($("event-submit")) {
    $("event-submit").addEventListener("click", async () => {
      const box = $("event-seed");
      const text = box ? box.value.trim() : "";
      if (!text) {
        toast("请先输入要投递的事件内容，例如：出门忘了带伞");
        return;
      }
      const btn = $("event-submit");
      const statusBar = $("event-submit-status");
      const chipsBox = $("event-seed-chips");
      const doneBusy = typeof busyButton === "function" ? busyButton(btn, "编排中…") : () => {};
      if (box) box.disabled = true;
      if (chipsBox) chipsBox.classList.add("is-disabled");
      const startedAt = Date.now();
      const paintProgress = () => {
        if (!statusBar) return;
        const sec = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
        statusBar.innerHTML = "";
        statusBar.appendChild(el("span", "event-submit-dot"));
        statusBar.appendChild(
          el(
            "span",
            "",
            `正在投递事件并等待导演模型编排与角色首轮决策（通常需 15–45 秒）… 已等待 ${sec}s`,
          ),
        );
        statusBar.classList.remove("hidden");
      };
      paintProgress();
      const progressTimer = setInterval(paintProgress, 1000);
      try {
        const data = await apiPost("state/action", {
          action: "event",
          text,
          session: $("status-session") ? $("status-session").value : "",
        });
        const note = (data && data.note) || "";
        const blocked =
          note &&
          (note.includes("没安排上") || note.includes("等它收尾") || note.includes("关着"));
        toast(note || "事件已触发，可在下方查看当前动态", blocked ? "warn" : "ok");
        if (!blocked && box) box.value = "";
        ui.events = (data && data.events) || ui.events;
        renderEventsPanel();
        refreshStatus();
      } catch (error) {
        toast(`投递失败：${error.message || error}`, "danger");
      } finally {
        clearInterval(progressTimer);
        if (statusBar) {
          statusBar.classList.add("hidden");
          statusBar.innerHTML = "";
        }
        if (box) box.disabled = false;
        if (chipsBox) chipsBox.classList.remove("is-disabled");
        doneBusy();
      }
    });
  }

  $("status-refresh").addEventListener("click", refreshStatus);
  if ($("agent-seg")) {
    $("agent-seg").addEventListener("click", (event) => {
      const button = event.target.closest("button[data-seg]");
      if (button) showAgentPane(button.dataset.seg, true);
    });
  }
  if ($("agent-runs-refresh")) {
    $("agent-runs-refresh").addEventListener("click", () => {
      loadAgentRuns();
    });
  }
  if ($("agent-runs-search")) {
    $("agent-runs-search").addEventListener("input", () => {
      ui.agent.searchQuery = $("agent-runs-search").value;
      renderAgentRuns();
    });
  }
  if ($("agent-runs-failed")) {
    $("agent-runs-failed").addEventListener("change", () => {
      ui.agent.onlyFailed = $("agent-runs-failed").checked;
      loadAgentRuns();
    });
  }
  if ($("agent-runs-prev")) {
    $("agent-runs-prev").addEventListener("click", () => {
      loadAgentRunsPage(Math.max(1, (ui.agent.page || 1) - 1));
    });
  }
  if ($("agent-runs-more")) {
    $("agent-runs-more").addEventListener("click", () => {
      loadAgentRunsPage((ui.agent.page || 1) + 1);
    });
  }
  $("status-session").addEventListener("change", () => {
    setScopeSession(scopeSession(), "status-session");
    refreshScopePage();
    refreshStatus();
    // 换了会话，Agent 页那一份快照与工具调用记录也跟着作废
    if ($("tab-agent") && $("tab-agent").classList.contains("active")) refreshAgentPage();
    // 换会话 = 可能换了人格：简易人设跟着刷新一遍
    if (typeof ui.loadPersonaBrief === "function") {
      ui.loadPersonaBrief({ overwrite: true });
    }
    // 谈资是按会话（scope）存的：换会话先丢掉上一个会话的数据，
    // 否则点开谈资会看到别的会话的内容。
    topicForget();
    topicSyncFlag();
    const materialsActive =
      $("tab-materials") && $("tab-materials").classList.contains("active");
    if (materialsActive && typeof refreshMaterialsPage === "function") {
      refreshMaterialsPage();
    } else if (materialsActive && ui.materialPane === "topics") {
      loadTopics();
      loadTopicRecall();
    } else {
      renderTopicsList();
      renderTopicDetail();
      renderTopicRecall();
    }
  });
  $("values-edit").addEventListener("click", () => {
    ui.valuesEdit = !ui.valuesEdit;
    ui.valueDraft = {};
    renderValueRows(((ui.status || {}).values) || {}, ui.status || {});
  });
  $("state-tick").addEventListener("click", () => stateAction("tick"));
  $("state-decide").addEventListener("click", () => stateAction("decide", { force: true }));
  $("state-interrupt").addEventListener("click", () => stateAction("interrupt"));
  $("state-wake").addEventListener("click", () => stateAction("wake"));
  $("state-clear-context").addEventListener("click", clearChatContext);
  $("status-nickname-save").addEventListener("click", saveNickname);
  $("status-nickname-fetch").addEventListener("click", () => nicknameAction("refresh_nickname"));
  // 锁定 / 解锁合成一个按钮：按钮文字跟着当前状态走
  $("status-nickname-toggle").addEventListener("click", () => {
    const locked = Boolean((ui.status || {}).nickname_locked);
    nicknameAction(locked ? "unlock_nickname" : "lock_nickname");
  });
  $("status-nickname-reset").addEventListener("click", () => nicknameAction("reset_nickname"));

  $("map-back").addEventListener("click", backToWorldMap);
  const weatherRefresh = $("map-weather-refresh");
  if (weatherRefresh) weatherRefresh.addEventListener("click", refreshWeatherNow);
  $("zone-add").addEventListener("click", addZone);
  $("zone-delete").addEventListener("click", deleteZone);
  $("zone-edge-add").addEventListener("click", addPortal);
  $("map-json").addEventListener("click", editMapJson);
  $("zone-enter").addEventListener("click", () => {
    if (!ui.selectedZone) {
      toast("先选中一个区域");
      return;
    }
    enterZone(ui.selectedZone);
  });
  $("node-add").addEventListener("click", addNode);
  $("node-delete").addEventListener("click", deleteNode);
  $("edge-add").addEventListener("click", addEdge);
  $("portal-add").addEventListener("click", addPortal);
  $("map-session").addEventListener("change", renderMap);
  $("map-show-all").addEventListener("change", renderMap);
  if (typeof bindMapInteractiveControls === "function") bindMapInteractiveControls();
  $("action-add").addEventListener("click", addAction);
  $("action-search").addEventListener("input", renderActionGrid);
  $("action-json").addEventListener("click", editActionsJson);
  $("action-drawer-close").addEventListener("click", closeActionDrawer);
  $("action-cancel").addEventListener("click", closeActionDrawer);
  // 点遮罩等同「取消」：草稿丢掉，不写回列表
  $("drawer-backdrop").addEventListener("click", closeActionDrawer);
  $("action-save").addEventListener("click", () => {
    if (saveActionDraft()) closeActionDrawer();
  });
  $("schedule-add").addEventListener("click", addSchedule);
  // 「立即执行用哪个会话」也决定落点里能勾哪些：换了就重画表单
  $("schedule-session").addEventListener("change", () => renderScheduleForm());
  $("session-add").addEventListener("click", addSession);
  $("group-add").addEventListener("click", addGroup);
  if (typeof bindScheduleAndSessionControls === "function") {
    bindScheduleAndSessionControls();
  }
  if ($("memory-add")) $("memory-add").addEventListener("click", addMemory);
  if ($("memory-select-all")) {
    $("memory-select-all").addEventListener("click", () =>
      toggleSelectAll("memory-list", "memorySelection"),
    );
  }
  if ($("memory-delete-selected")) {
    $("memory-delete-selected").addEventListener("click", () => deleteSelected("memory"));
  }
  if ($("memory-clear")) {
    $("memory-clear").addEventListener("click", () => clearAll("memory"));
  }

  if ($("log-refresh")) $("log-refresh").addEventListener("click", () => loadLogs());
  if ($("log-select-all")) {
    $("log-select-all").addEventListener("click", () =>
      toggleSelectAll("log-list", "logSelection"),
    );
  }
  if ($("log-delete-selected")) {
    $("log-delete-selected").addEventListener("click", () => deleteSelected("log"));
  }
  if ($("log-clear")) $("log-clear").addEventListener("click", () => clearAll("log"));
  if ($("log-session")) $("log-session").addEventListener("change", () => loadLogs());
  if ($("log-type")) $("log-type").addEventListener("change", () => loadLogs());
  if ($("log-limit")) $("log-limit").addEventListener("change", () => loadLogs());
  if ($("log-keyword")) {
    let logSearchTimer = 0;
    $("log-keyword").addEventListener("input", () => {
      clearTimeout(logSearchTimer);
      logSearchTimer = setTimeout(() => {
        const kw = ($("log-keyword") && $("log-keyword").value.trim()) || "";
        if (!kw && ui.logServerQuery) {
          loadLogs();
          return;
        }
        if (typeof renderLogList === "function") renderLogList();
      }, 180);
    });
    $("log-keyword").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        clearTimeout(logSearchTimer);
        loadLogs();
      }
    });
  }
  if ($("log-export")) {
    $("log-export").addEventListener("click", async () => {
      const session = $("log-session") ? $("log-session").value : "";
      if (!session) return;
      try {
        await bridge.download("logs/export", { session }, "virtual-world-logs.json");
        toast("已开始导出日志");
      } catch (error) {
        toast(error.message || "导出失败");
      }
    });
  }
  $("memory-export").addEventListener("click", () => {
    const session = $("memory-session").value;
    bridge
      .download("memories/export", { session }, "virtual-world-memories.json")
      .then(() => toast("已开始下载记忆"))
      .catch((error) => toast(error.message || "导出失败"));
  });
  $("pwd-save").addEventListener("click", savePassword);
  $("restore-default").addEventListener("click", restoreDefault);
  $("debug-inject").addEventListener("click", () => loadPrompt("takeover"));
  $("preset-save").addEventListener("click", saveCurrentAsPreset);
  $("preset-import").addEventListener("click", importPreset);
  $("preset-new-default").addEventListener("click", newDefaultPreset);
  $("preset-refresh").addEventListener("click", loadPresets);
  $("debug-auto").addEventListener("click", () => loadPrompt("autonomous"));
  $("debug-backup").addEventListener("click", async () => {
    const btn = $("debug-backup");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "正在备份…";
    }
    try {
      const result = await apiPost("backup", {});
      toast(`配置已备份：${result.file}`);
    } catch (error) {
      toast(error.message || "备份失败");
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "备份配置";
      }
    }
  });

  ui.statusTimer = window.setInterval(() => {
    const lockVisible =
      $("vw-lockscreen") && !$("vw-lockscreen").classList.contains("hidden");
    if ($("tab-status").classList.contains("active") || lockVisible) refreshStatus();
  }, 10000);
  ui.logTimer = window.setInterval(() => {
    if ($("log-auto") && $("log-auto").checked && $("tab-logs").classList.contains("active")) {
      loadLogs({ silent: true });
    }
  }, 5000);
  ui.mapTimer = window.setInterval(() => {
    if ($("tab-map").classList.contains("active")) loadOverview();
  }, 10000);
}

async function saveAll() {
  // 防重复提交：保存中再点一次不排队、不并行（双击 / 回车）
  if (ui.saving) return null;
  // 提交快照 + 编辑版本号：**只清"提交那一刻"的脏标记**，保存期间的新编辑必须留下
  const revision = ui.editRevision || 0;
  // **只提交真正改过的域**（复核报告 P1-2 后半）：改日程不该顺带把世界配置再提交一遍
  // （那会触发动作说明重排、还会把"缺少内置动作"之类的补回提示塞给用户）。
  const dirtyDomains = Array.from(ui.dirtyDomains || []);
  if (!dirtyDomains.length) {
    setSaveState("没有要保存的改动");
    toast("没有要保存的改动");
    return { ok: true, parts: [], warnings: [], editLost: false, skipped: true };
  }
  const payloads = {
    world: JSON.parse(JSON.stringify(ui.config.world || {})),
    schedules: JSON.parse(JSON.stringify(ui.config.schedules || {})),
    sessions: JSON.parse(JSON.stringify(ui.config.sessions || [])),
  };
  ui.saving = true;
  setSaveState("保存中…");
  // 按域提交和回执；先完成执行器校验和风险确认，再写入任何配置。
  const parts = [];
  const warnings = [];
  try {
    const executorForm = ui.agent.executorForm;
    let updatedExecutors;
    if (dirtyDomains.includes("executors")) {
      try {
        if (!executorForm) throw Error("请重新打开执行器设置。");
        payloads.executors = await executorForm.prepare(payloads.world);
      } catch (error) {
        const reason = String(error.message || error);
        const message = `执行器设置：${reason} 本次改动尚未保存。`;
        setSaveState(message);
        toast(message);
        return { ok:false, parts:[{domain:"executors", label:"执行器设置", ok:false, error:reason}], warnings, editLost:false };
      }
      if (!payloads.executors) {
        setSaveState(`已取消保存（${dirtyDomainText()}）`);
        return { ok:false, cancelled:true, parts, warnings, editLost:false };
      }
    }
    const allAttempts = [
      ["world", "世界配置", () => apiPost("config/world", { world: payloads.world })],
      ["executors", "执行器设置", async () => {
        // 执行器权限要按刚保存的世界配置核对主人账号。
        if (parts.some(part => part.domain === "world" && !part.ok))
          throw Error("世界配置未保存，执行器设置未提交");
        updatedExecutors = await apiPost("agent/executors/save", payloads.executors);
        if (!updatedExecutors?.ok) throw Error(updatedExecutors?.reason || "未收到执行器保存回执");
        return updatedExecutors;
      }],
      ["schedules", "日程", () => apiPost("config/schedules", { schedules: payloads.schedules })],
      ["sessions", "会话", () => apiPost("config/sessions", { sessions: payloads.sessions })],
    ];
    const attempts = allAttempts.filter(([domain]) => dirtyDomains.includes(domain));
    let scheduleFilled = [];
    for (const [domain, label, call] of attempts) {
      try {
        const result = await call();
        if (result && result.ok === false) {
          parts.push({ domain, label, ok: false, error: String(result.reason || "被拒绝") });
          continue;
        }
        parts.push({ domain, label, ok: true, warnings: (result && result.warnings) || [] });
        if (result && Array.isArray(result.warnings)) warnings.push(...result.warnings);
        if (domain === "schedules" && result && Array.isArray(result.filled)) {
          scheduleFilled = result.filled;
        }
      } catch (error) {
        parts.push({ domain, label, ok: false, error: String((error && error.message) || error) });
      }
    }
    // 执行器接口即时生效，不需要重载世界。
    let reloadWarnings = [];
    const needsReload = parts.some(item => item.ok && item.domain !== "executors");
    if (needsReload) {
      try {
        const reloadResult = await apiPost("reload", {});
        if (reloadResult?.ok === false) throw Error(reloadResult.reason || "配置重载失败");
        reloadWarnings = (reloadResult && reloadResult.warnings) || [];
      } catch (error) {
        parts.push({
          domain: "reload",
          label: "热加载",
          ok: false,
          error: String((error && error.message) || error),
        });
      }
    }
    const failed = parts.filter((item) => !item.ok);
    if (needsReload) warnings.push(...toolActionWarnings());
    // 成功的域从"脏"里移掉；失败 / 没提交的留着重试
    const savedOk = new Set(
      parts.filter((item) => item.ok && item.domain !== "reload").map((item) => item.domain),
    );
    for (const key of savedOk) {
      if (ui.domainRevisions.get(key) > revision) continue;
      ui.dirtyDomains.delete(key);
      if (key === "world") ui.dirtyTabs.clear();
      if (key === "executors") executorForm.apply(updatedExecutors);
    }
    ui.dirty = ui.dirtyDomains.size > 0;
    renderSettingsTabs();
    const submitted = parts.filter((item) => item.domain !== "reload").map((item) => item.label);
    const summary = failed.length
      ? `保存失败：${failed.map((item) => `${item.label}（${item.error}）`).join("；")}` +
        (parts.some((item) => item.ok)
          ? `；已生效：${parts.filter((item) => item.ok).map((item) => item.label).join("、")}`
          : "")
      : `已保存并生效（${submitted.join("、")}）` + (ui.dirty ? `；仍有未保存的改动（${dirtyDomainText()}）` : "");
    setSaveState(summary);
    // 缩图与动图是"下一张才生效"的：保存成功后单独说一句，别让人以为页面上写着就已经变了
    // 保存失败时保留标记，等真的写进配置再提示一次
    const memeScalePending = !!ui.memeScalePending && !failed.length;
    if (!failed.length) ui.memeScalePending = false;
    toast(
      failed.length || ui.dirty
        ? summary
        : warnings.length
          ? `已保存并生效，提醒：${warnings.join("；")}`
          : scheduleFilled.length
            ? `已保存并生效，同时补全了这些步骤的意图：${scheduleFilled.join("；")}`
            : reloadWarnings.length
              ? `已保存并生效，提醒：${reloadWarnings.join("；")}`
              : memeScalePending
                ? "已保存，下一张表情包生效"
                : "已保存并生效",
    );
    // 只在"提交之后没人再改"时才整体重载：否则会把刚打的新内容冲掉
    if (needsReload && !failed.length && !ui.dirty && (ui.editRevision || 0) === revision) {
      // 保存后不许因为「还有旧配置可升级」再弹一次窗：这一批条目进站时已经问过了
      await loadAll({ promptMigrations: false });
      // 临时会话的规则存在 world 里：保存完顺手把列表一起回显（到期状态/轮数）
      await loadTempSessions();
    }
    return { ok: !failed.length, parts, warnings, editLost: (ui.editRevision || 0) !== revision };
  } finally {
    ui.saving = false;
  }
}

/**
 * 由系统维护的工具型动作（``HIDDEN_ACTION_IDS``）不进「还没选工具」这类提醒。
 *
 * 这两个动作在动作库里是**藏起来**的（见 ``visibleActions``），工具统一在
 * 「设置 → 高级功能 → 联网搜索」里配，引擎优先读全局的 ``world.search``、只有全局为空
 * 才回退到动作上残留的字段（``core/engine.py`` 的 ``search_option``）。
 * 所以对用户说「这些工具型动作还没选工具：用手机看网页」既没法照做、又已经过时了。
 */
function isManagedToolAction(action) {
  return !!action && HIDDEN_ACTION_IDS.has(String(action.id || ""));
}

/** 工具型动作必须选工具；没选的在这里统一提醒（仍然允许保存，运行时会跳过并写日志）。 */
function toolActionWarnings() {
  // 停用的动作运行时会被直接跳过，别再拿它来烦用户
  const live = actions().filter(
    (action) => action.enabled !== false && !isManagedToolAction(action),
  );
  const missing = live
    .filter(
      (action) =>
        action.llm_level === "tool" &&
        !actionToolNames(action).length &&
        !usesGlobalSearch(action),
    )
    .map((action) => action.name || action.id);
  const follows = live.filter(
    (action) => action.llm_level === "tool" && usesGlobalSearch(action),
  );
  const noCommand = live
    .filter((action) => action.llm_level === "command" && !String(action.trigger_command || "").trim())
    .map((action) => action.name || action.id);
  const warnings = [];
  if (missing.length) warnings.push(`这些工具型动作还没选工具，会被跳过：${missing.join("、")}`);
  if (follows.length && !effectiveSearchTools().length) {
    warnings.push(
      `这些动作写着「${GLOBAL_SEARCH_LABEL}」，但联网搜索里还没配工具，会被跳过：` +
        follows.map((action) => action.name || action.id).join("、"),
    );
  }
  if (noCommand.length) {
    warnings.push(`这些指令型动作还没填要触发的指令，会被跳过：${noCommand.join("、")}`);
  }
  return warnings.concat(missingToolActionWarnings());
}

/**
 * 工具型动作里，配的工具在 AstrBot 里一个都不存在的那些。
 *
 * 「找不到工具」只会体现在运行时的跳过日志里，用户不点开日志根本不知道，
 * 所以在状态页和动作页都挂一条横幅直接说出来。
 */
function missingToolActions() {
  const installed = new Set((ui.tools || []).map((item) => item.name));
  const installedList = Array.from(installed);
  // 只配了一个工具的动作允许按前缀对上（官方搜索工具叫 web_search_tavily 这类）
  const usable = (names) => {
    if (!names.length) return false;
    if (names.some((name) => installed.has(name))) return true;
    if (names.length > 1) return false;
    const wanted = String(names[0]).toLowerCase();
    return wanted.length >= 5 && installedList.some((name) => name.toLowerCase().startsWith(wanted));
  };
  return actions()
    .filter((action) => action.enabled !== false)
    .filter((action) => action.llm_level === "tool")
    // 系统维护的那两个动作在动作库里根本不存在，让人「去动作里换工具」是无解的；
    // 它们的工具在「联网搜索」里配，那边自己会标出没装上的工具
    .filter((action) => !isManagedToolAction(action))
    // 写着「跟随全局联网搜索」的动作不在这一条里报：全局为空时上面那条提醒更准确
    .filter((action) => !usesGlobalSearch(action))
    .map((action) => {
      const names = actionToolNames(action);
      const fallbacks = Array.isArray(action.tool_fallbacks)
        ? action.tool_fallbacks.filter(Boolean)
        : [];
      const all = Array.from(new Set(names.concat(fallbacks)));
      if (!all.length) return null; // 一个工具都没选：上面那条提醒负责
      if (usable(names) || fallbacks.some((name) => usable([name]))) return null;
      return { name: action.name || action.id, tools: all };
    })
    .filter(Boolean);
}

function missingToolActionWarnings() {
  const missing = missingToolActions();
  if (!missing.length) return [];
  const detail = missing
    .map((item) => `${item.name}（${item.tools.join(" / ")}）`)
    .join("；");
  return [
    `有 ${missing.length} 个工具型动作对应的工具在 AstrBot 里不存在，点了会被跳过：${detail}`,
  ];
}

/**
 * 状态页 / 动作页 / 调试页的横幅：工具缺失 + 读配置时的提醒。
 *
 * 两样都是常驻的：读盘时的提醒（``config.warnings``）以前是一进站就 toast 一次、
 * 保存完再来一次，关不掉也看不完；现在跟「工具不存在」并排摆在横幅里，改好就消失。
 */
function renderToolWarnings() {
  const blocks = [];
  const missing = missingToolActions();
  if (missing.length) {
    blocks.push({
      title: `有 ${missing.length} 个工具型动作对应的工具不存在，执行时会被跳过`,
      detail: missing
        .map((item) => `${item.name} → ${item.tools.join(" / ")}`)
        .join("　·　"),
      foot: "在动作里把工具换成 AstrBot 里已经装好的那个（搜索、天气这类内置动作也带备选，装任意一个搜索工具就能用）。",
    });
  }
  const warnings = (ui.config && ui.config.warnings) || [];
  if (warnings.length) {
    blocks.push({
      title: `配置提醒（${warnings.length}）`,
      detail: warnings.join("　·　"),
      foot: "这些是读配置时发现的问题，改好对应那项就会消失。",
    });
  }
  const targets = [
    $("status-banner"),
    $("action-banner"),
    $("debug-banner"),
  ].filter(Boolean);
  targets.forEach((box) => {
    box.innerHTML = "";
    if (!blocks.length) {
      box.classList.add("hidden");
      return;
    }
    box.classList.remove("hidden");
    blocks.forEach((block) => {
      box.appendChild(el("span", "banner-icon", "⚠"));
      const body = el("div", "banner-body");
      body.appendChild(el("div", "banner-title", block.title));
      body.appendChild(el("div", "banner-detail", block.detail));
      body.appendChild(el("div", "banner-hint", block.foot));
      box.appendChild(body);
    });
  });
}

/** 一个动作挂了哪些工具（新写法 tool_names 优先，兼容老的 tool_name）。 */
function actionToolNames(action) {
  const list = Array.isArray(action.tool_names) ? action.tool_names.filter(Boolean) : [];
  if (list.length) return list;
  return action.tool_name ? [action.tool_name] : [];
}

/**
 * 「用全局联网搜索」的假工具名（跟 `core/models.py` 的 ``GLOBAL_SEARCH_TOOL`` 一致）。
 *
 * 自己新建一个"联网搜索"动作时，工具名其实该跟着「设置 → 高级功能 → 联网搜索」走；
 * 以前那种"必须在这儿选一个具体工具"的要求既重复又会在全局换工具时失效。
 */
const GLOBAL_SEARCH_TOOL = "@global_search";
const GLOBAL_SEARCH_LABEL = "联网搜索（跟随全局设置）";

function usesGlobalSearch(action) {
  return actionToolNames(action).includes(GLOBAL_SEARCH_TOOL);
}

/**
 * 联网搜索**实际**会用到的工具：全局 ``world.search.tool_names`` 优先，
 * 全局为空才回退到 ``search_web`` 动作上残留的老字段（跟引擎的 ``search_option`` 一致）。
 *
 * 空数组 = 这项能力真的不可用（她查不了网上的东西）。
 */
function effectiveSearchTools(world = (ui.config && ui.config.world) || {}) {
  const search = world.search || {};
  const names = Array.isArray(search.tool_names) ? search.tool_names.filter(Boolean) : [];
  if (names.length) return names;
  const action = actions().find((item) => String(item.id || "") === "search_web");
  return action ? actionToolNames(action) : [];
}

