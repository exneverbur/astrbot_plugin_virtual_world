/* ================================================================== */
/* 调试                                                                */
/* ================================================================== */

/** 把工具的参数定义归一成 {properties, required}（各家写法不一样，跟后端同一套规则）。 */
function normalizeToolSchema(raw) {
  if (Array.isArray(raw)) {
    const properties = {};
    const required = [];
    raw.forEach((item) => {
      if (!item || typeof item !== "object") return;
      const name = String(item.name || item.key || "").trim();
      if (!name) return;
      properties[name] = { description: String(item.description || "") };
      if (item.required) required.push(name);
    });
    return { properties, required };
  }
  if (!raw || typeof raw !== "object") return { properties: {}, required: [] };
  const reserved = ["type", "properties", "required", "title", "description", "additionalProperties", "$schema"];
  let properties = raw.properties;
  if (!properties || typeof properties !== "object") {
    const guessed = {};
    Object.keys(raw).forEach((key) => {
      if (!reserved.includes(key)) guessed[key] = raw[key];
    });
    properties = guessed;
  }
  const required = Array.isArray(raw.required) ? raw.required.map(String) : [];
  Object.keys(properties).forEach((key) => {
    const spec = properties[key];
    if (spec && typeof spec === "object" && spec.required === true && !required.includes(key)) {
      required.push(key);
    }
  });
  return { properties, required };
}

/** 工具参数里到底声明了哪些必填：空的话要显眼地写出来。 */
function toolRequiredSummary(tool) {
  const schema = normalizeToolSchema(tool.parameters);
  const names = Object.keys(schema.properties || {});
  if (!names.length) return "必填：无（工具没声明任何参数）";
  if (!schema.required.length) {
    return `必填：未声明（工具声明了 ${names.join("、")}，但都没标必填——插件会自动尝试补全，缺了会带报错重试一次）`;
  }
  return `必填：${schema.required.join("、")}`;
}

/* ================================================================== */
/* 预设：成套的世界配置                                                */
/* ================================================================== */

async function loadPresets() {
  const list = $("preset-list");
  if (!list) return;
  list.innerHTML = "";
  try {
    const data = await apiGet("presets");
    ui.presets = data.presets || [];
    ui.activePreset = data.active || "";
    renderPresetList();
  } catch (error) {
    list.appendChild(el("p", "muted", error.message || "读取预设失败"));
  }
}

function renderPresetList() {
  const list = $("preset-list");
  list.innerHTML = "";
  if (!(ui.presets || []).length) {
    list.appendChild(
      el("p", "muted", "还没有预设。改好当前配置后点「把当前配置存成预设」，就能随时切回来。"),
    );
    return;
  }
  ui.presets.forEach((preset) => {
    const item = el("div", "list-item");
    const info = el("div", "grow");
    const head = el("div");
    head.appendChild(el("strong", "", preset.name || preset.id));
    if (preset.id === ui.activePreset) head.appendChild(el("span", "badge", "当前"));
    info.appendChild(head);
    info.appendChild(
      el(
        "div",
        "meta",
        `${preset.id}｜${preset.nodes} 地点 / ${preset.actions} 动作 / ${preset.schedules} 日程 / ${preset.sessions} 会话` +
          (preset.updated_at ? `｜${preset.updated_at}` : ""),
      ),
    );
    if (preset.note) info.appendChild(el("div", "meta", preset.note));
    item.appendChild(info);

    const actions = el("div", "row-item");
    const apply = el("button", "small primary", "应用");
    apply.type = "button";
    apply.title = "切换到这个预设（会清空所有会话的状态，记忆和日志保留）";
    apply.addEventListener("click", () => applyPreset(preset));
    actions.appendChild(apply);

    const rename = el("button", "small", "重命名");
    rename.type = "button";
    rename.addEventListener("click", () => renamePreset(preset));
    actions.appendChild(rename);

    const json = el("button", "small ghost", "JSON");
    json.type = "button";
    json.title = "看 / 改 / 复制这个预设的 JSON（方便导入导出）";
    json.addEventListener("click", () => editPresetJson(preset));
    actions.appendChild(json);

    const remove = el("button", "small danger", "删除");
    remove.type = "button";
    remove.addEventListener("click", () => deletePreset(preset));
    actions.appendChild(remove);
    item.appendChild(actions);
    list.appendChild(item);
  });
}

async function saveCurrentAsPreset() {
  openFormDialog({
    title: "把当前配置存成预设",
    hint: "会把当前的地图 / 动作 / 日程 / 会话白名单打包成一个预设文件。",
    fields: [
      { key: "id", label: "预设 id", value: `preset_${Date.now().toString(36).slice(-4)}`, hint: "文件名，用英文/数字" },
      { key: "name", label: "名字", value: "", hint: "给自己看的名字，例如「家里蹲版」" },
      { key: "note", label: "说明", value: "", hint: "可选" },
    ],
    confirmText: "保存",
    onSubmit: async (values) => {
      try {
        const result = await apiPost("presets/save", values);
        toast(`已保存预设 ${result.id}`);
        await loadPresets();
      } catch (error) {
        toast(error.message || "保存失败");
        return false;
      }
    },
  });
}

/** 用内置默认世界新建一份预设：不覆盖当前配置，应用以后才切过去。 */
async function newDefaultPreset() {
  openFormDialog({
    title: "新建默认预设",
    hint: "把内置的默认世界存成一份新预设；当前配置不动，去列表点「应用」才切过去。",
    fields: [
      {
        key: "id",
        label: "预设 id",
        value: `default_${Date.now().toString(36).slice(-4)}`,
        hint: "文件名，用英文/数字",
      },
      { key: "name", label: "名字", value: "默认世界", hint: "给自己看的名字" },
      { key: "note", label: "说明", value: "", hint: "可选" },
    ],
    confirmText: "新建",
    onSubmit: async (values) => {
      try {
        const result = await apiPost("presets/new-default", values);
        toast(`已新建预设 ${result.id}`);
        await loadPresets();
      } catch (error) {
        toast(error.message || "新建失败");
        return false;
      }
    },
  });
}

async function applyPreset(preset) {
  // 分块应用：想换哪一块就勾哪一块。会话白名单与会话组默认不勾——
  // 切预设本来是想换世界，把会话一起换掉等于顺手清空了她聊天的地方。
  openFormDialog({
    title: `应用预设「${preset.name || preset.id}」`,
    hint: "当前配置会先自动备份一份。只替换勾选的部分，其余保持当前配置。",
    fields: [
      {
        key: "blocks",
        label: "要替换的部分",
        type: "checkboxes",
        value: ["map", "actions", "settings", "persona", "schedules"],
        options: [
          { value: "map", label: "地图（区域 / 地点 / 连线）" },
          { value: "actions", label: "动作（含动作设置与生图动作）" },
          { value: "settings", label: "世界设置（作息 / 情绪 / 画像 / 事件…）" },
          { value: "persona", label: `${pronoun()}（人设）` },
          { value: "schedules", label: "日程" },
          { value: "sessions", label: "会话白名单与会话组（会把现在的换掉）" },
        ],
        hint: "「会话」默认不勾：勾了会连着把会话组一起换掉。",
      },
      {
        key: "clear_state",
        label: "同时清空所有会话状态（位置 / 数值 / 计划 / 群聊留档）",
        type: "checkbox",
        value: false,
        hint: "不勾就是保留原会话的上下文，只按上面勾的部分替换配置。",
      },
    ],
    confirmText: "应用",
    onSubmit: async (values) => {
      const blocks = Array.isArray(values.blocks) ? values.blocks : [];
      if (!blocks.length) {
        toast("至少勾一块要替换的内容");
        return false;
      }
      try {
        const result = await apiPost("presets/apply", {
          id: preset.id,
          blocks,
          clear_state: Boolean(values.clear_state),
        });
        const bits = [`已应用 ${(result.blocks || []).length} 块`];
        if (result.cleared_sessions) bits.push(`清空状态 ${result.cleared_sessions} 个会话`);
        if ((result.repairs || []).length) bits.push(`修状态：${result.repairs.join("；")}`);
        if ((result.warnings || []).length) bits.push(`提醒：${result.warnings.join("；")}`);
        toast(bits.join("；"));
        await loadAll();
        await loadPresets();
      } catch (error) {
        toast(error.message || "应用失败");
        return false;
      }
    },
  });
}

function renamePreset(preset) {
  openFormDialog({
    title: "重命名预设",
    fields: [
      { key: "name", label: "名字", value: preset.name || preset.id },
      { key: "note", label: "说明", value: preset.note || "" },
    ],
    confirmText: "保存",
    onSubmit: async (values) => {
      try {
        await apiPost("presets/rename", { id: preset.id, ...values });
        await loadPresets();
      } catch (error) {
        toast(error.message || "重命名失败");
        return false;
      }
    },
  });
}

async function deletePreset(preset) {
  const ok = await confirmDialog({
    title: `删除预设「${preset.name || preset.id}」？`,
    message: "只删除这个预设文件，当前正在用的配置不动。",
    confirmText: "删除",
  });
  if (!ok) return;
  try {
    await apiPost("presets/delete", { id: preset.id });
    toast("已删除");
    await loadPresets();
  } catch (error) {
    toast(error.message || "删除失败");
  }
}

/** 预设 JSON 的分区：整段 / 只看地图 / 只看动作…… */
const PRESET_SECTIONS = [
  { value: "all", label: "整段（完整文件）" },
  { value: "map", label: "只看地图（区域 / 地点 / 连线）" },
  { value: "actions", label: "只看动作" },
  { value: "settings", label: "只看世界设置（作息 / 情绪 / 画像 / 事件…）" },
  { value: "schedules", label: "只看日程" },
  { value: "sessions", label: "只看会话白名单" },
];

const PRESET_MAP_KEYS = ["zones", "zone_edges", "nodes", "edges"];
const PRESET_WORLD_SKIP = [...PRESET_MAP_KEYS, "actions"];

/** 按分区切出要显示的那一段。 */
function presetSectionValue(full, section) {
  const world = (full && full.world) || {};
  switch (section) {
    case "map": {
      const out = {};
      PRESET_MAP_KEYS.forEach((key) => {
        out[key] = world[key] ?? [];
      });
      return out;
    }
    case "actions":
      return { actions: world.actions ?? [] };
    case "settings": {
      const out = {};
      Object.keys(world).forEach((key) => {
        if (!PRESET_WORLD_SKIP.includes(key)) out[key] = world[key];
      });
      return out;
    }
    case "schedules":
      return full.schedules ?? {};
    case "sessions":
      return full.sessions ?? {};
    default:
      return full;
  }
}

/** 把某一分区改过的内容并回整份预设。 */
function mergePresetSection(full, section, patch) {
  const merged = JSON.parse(JSON.stringify(full || {}));
  merged.world = merged.world || {};
  if (section === "map" || section === "actions" || section === "settings") {
    Object.keys(patch || {}).forEach((key) => {
      merged.world[key] = patch[key];
    });
    return merged;
  }
  if (section === "schedules") {
    merged.schedules = patch;
    return merged;
  }
  if (section === "sessions") {
    merged.sessions = patch;
    return merged;
  }
  return patch;
}

async function editPresetJson(preset) {
  let full = {};
  try {
    const data = await apiGet("presets/json", { id: preset.id });
    full = data.preset || {};
  } catch (error) {
    toast(error.message || "读取失败");
    return;
  }
  const jsonField = {
    key: "json",
    label: "预设（JSON）",
    type: "textarea",
    value: JSON.stringify(full, null, 2),
    rows: 22,
  };
  openFormDialog({
    title: `预设 JSON：${preset.name || preset.id}`,
    hint:
      "整段可改；也能只挑一个分区看/改，保存时只并回这一段。复制走就是导出，贴进来就是导入。",
    wide: true,
    fields: [
      {
        key: "section",
        label: "查看范围",
        type: "select",
        value: "all",
        options: PRESET_SECTIONS,
        hint: "换一个分区就只显示那一段，改它也只改这一段",
        onChange: ({ control, body }) => {
          const textarea = body.querySelector('[data-dialog-key="json"]');
          if (!textarea) return;
          // 先把当前编辑框里的改动收回 full，再切分区，免得切一下丢改动
          const previous = control.dataset.prevSection || "all";
          try {
            const edited = JSON.parse(textarea.value || "{}");
            full = mergePresetSection(full, previous, edited);
          } catch (error) {
            // 有语法错误就先不收回，切过去看别的，用户回来还能接着改
          }
          const section = control.value || "all";
          control.dataset.prevSection = section;
          textarea.value = JSON.stringify(presetSectionValue(full, section), null, 2);
        },
      },
      jsonField,
    ],
    confirmText: "保存",
    onSubmit: async (values) => {
      const section = String(values.section || "all");
      let patch;
      try {
        patch = JSON.parse(values.json || "{}");
      } catch (error) {
        toast(`JSON 格式不对：${error.message}`);
        return false;
      }
      const payload = section === "all" ? patch : mergePresetSection(full, section, patch);
      try {
        const result = await apiPost("presets/json", {
          id: preset.id,
          payload,
        });
        toast(
          (result.warnings || []).length
            ? `已保存，提醒：${result.warnings.join("；")}`
            : "已保存",
        );
        await loadPresets();
      } catch (error) {
        toast(error.message || "保存失败");
        return false;
      }
    },
  });
}

function importPreset() {
  openFormDialog({
    title: "粘贴 JSON 导入预设",
    hint: "把别人分享的预设 JSON 整段贴进来。id 重复时会被覆盖。",
    wide: true,
    fields: [
      { key: "id", label: "存成什么 id", value: `imported_${Date.now().toString(36).slice(-4)}` },
      { key: "json", label: "预设（JSON）", type: "textarea", value: "", rows: 18 },
    ],
    confirmText: "导入",
    onSubmit: async (values) => {
      try {
        const result = await apiPost("presets/json", {
          id: values.id,
          json: values.json,
        });
        toast(
          (result.warnings || []).length
            ? `已导入，提醒：${result.warnings.join("；")}`
            : "已导入",
        );
        await loadPresets();
      } catch (error) {
        toast(error.message || "导入失败");
        return false;
      }
    },
  });
}

async function loadTools() {
  const list = $("tools-list");
  list.innerHTML = "";
  try {
    const data = await apiGet("tools");
    (data.tools || []).forEach((tool) => {
      const item = el("div", "list-item");
      const info = el("div");
      info.appendChild(el("div", "", tool.name));
      info.appendChild(el("div", "meta", tool.description || ""));
      info.appendChild(el("div", "meta", `参数：${tool.param_text || "（无）"}`));
      // 工具声明的必填和实现要的经常不一致（schema 写可选、代码里必填），
      // 这里把原始 required 摆出来，排查「为什么没传参数」时一眼能看到
      info.appendChild(el("div", "meta", toolRequiredSummary(tool)));
      item.appendChild(info);
      list.appendChild(item);
    });
    if (!(data.tools || []).length) {
      list.appendChild(el("p", "muted", "AstrBot 还没有注册任何工具。"));
    }
  } catch (error) {
    list.appendChild(el("p", "muted", error.message || "加载失败"));
  }
}

/* ==================== 设置向导 ====================
 *
 * 第一次打开编辑器时自动走一遍：把"必须先配的"和"最影响手感的一批"集中问一遍，
 * 省得新用户面对 20 多个小节不知道从哪下手。之后可以在全局设置里随时重开。
 */

/**
 * 第一步：她在哪儿生活。
 *
 * **不要**在这里回调 ``render`` 去重画整步：render 会再调一次这个 build，
 * 两边互相递归，直接把弹窗顶成空白（栈溢出）。
 * 「重新获取」之后只要重画列表本身（下面的 ``draw``），这一步就够了。
 */
function wizardSessionStep(body) {
  const listBox = el("div", "wizard-list");
  const draw = () => {
    listBox.innerHTML = "";
    if (!ui.sessions.length) {
      listBox.appendChild(
        el(
          "p",
          "muted",
          "还没有会话。先在群里或私聊里对她说「/vw session add」，再点「重新获取」。",
        ),
      );
    }
    ui.sessions.forEach((item) => {
      const row = el("label", "picker-row");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = item.enabled !== false;
      box.addEventListener("change", () => {
        item.enabled = box.checked;
        markDirty();
      });
      row.appendChild(box);
      const name = item.note || (item.type === "private" ? "私聊" : "群聊");
      const main = el("span", "wizard-session-main", name);
      main.title = item.session_id;
      row.appendChild(main);
      row.appendChild(el("span", "muted wizard-session-id", sessionShortName(item.session_id)));
      listBox.appendChild(row);
    });
  };
  draw();
  body.appendChild(listBox);

  const groups = (ui.groups || [])
    .map((group) => {
      const members = (group.sessions || []).length;
      return members ? `${group.name || group.id}（${members} 个会话）` : "";
    })
    .filter(Boolean);
  body.appendChild(
    el(
      "p",
      "muted",
      groups.length
        ? `勾上的才算「她在这儿生活」。会话组（${groups.join("、")}）在「会话」页管理，组内共享状态和记忆。`
        : "勾上的才算「她在这儿生活」；想让几个会话共享状态和记忆，去「会话」页建一个会话组。",
    ),
  );

  const row = el("div", "row");
  const again = el("button", "small ghost", "重新获取");
  again.type = "button";
  again.title = "加完会话后点这里，把最新的白名单拉回来";
  again.addEventListener("click", async () => {
    const restore = busyButton(again, "获取中…");
    try {
      const data = await apiGet("config");
      const sessions = (data.sessions && data.sessions.sessions) || [];
      const groups = (data.sessions && data.sessions.groups) || [];
      ui.sessions = sessions;
      ui.groups = groups;
      // **整份替换**：只更新 ui.sessions 的话，之后点「保存」会把旧白名单写回去，
      // 刚加的那个会话又没了
      ui.config.sessions = data.sessions || { sessions, groups };
      if (typeof renderSessionSelects === "function") renderSessionSelects();
      draw();
      toast(sessions.length ? `拿到 ${sessions.length} 个会话` : "还是空的");
    } catch (error) {
      toast(error.message || "获取失败");
    } finally {
      restore();
    }
  });
  row.appendChild(again);
  body.appendChild(row);
}

function wizardPersonaStep(body) {
  const world = ui.config.world;
  world.persona = world.persona || { mode: "astrbot", text: "" };
  body.appendChild(
    inputField("她的名字", world.bot_name || "", (value) => {
      world.bot_name = value;
      markDirty();
    }, { hint: "互动里的「{bot}」会换成它；留空就用群名片原名。", placeholder: "例如：小鲸鱼" }),
  );
  body.appendChild(
    pillsField("性别", world.gender || "female", GENDERS, (value) => {
      world.gender = value;
      markDirty();
      applyPronoun($("app"));
    }, { hint: "只影响文案里的「她 / 他 / ta」。" }),
  );
  body.appendChild(
    selectField("人设来源", world.persona.mode || "astrbot", [
      { key: "astrbot", label: "跟随 AstrBot（每个会话各自的人格）" },
      { key: "plugin", label: "用下面这一份（所有会话共用）" },
      { key: "append", label: "AstrBot + 下面这一份" },
    ], (value) => {
      world.persona.mode = value;
      markDirty();
    }, { hint: "想让她不随会话漂移，就选「用下面这一份」。" }),
  );
  const area = document.createElement("textarea");
  area.rows = 8;
  area.value = world.persona.text || "";
  area.placeholder = "她是谁、怎么说话、在意什么。留空会沿用 AstrBot 的人格。";
  area.addEventListener("change", () => {
    world.persona.text = area.value;
    markDirty();
  });
  const wrap = el("div", "field");
  wrap.appendChild(fieldHead("角色卡（她是谁）"));
  wrap.appendChild(area);
  const importRow = el("div", "row");
  const importButton = el("button", "small ghost", "从 AstrBot 导入当前人设");
  importButton.type = "button";
  importButton.addEventListener("click", async () => {
    const session = String((ui.sessions[0] || {}).session_id || "");
    const restore = busyButton(importButton, "读取中…");
    try {
      const data = await apiGet("persona-source", { session });
      const text = String(data.text || "");
      if (!text.trim()) {
        toast("AstrBot 这个会话没读到人格，先去 AstrBot 里给它选一份");
        return;
      }
      world.persona.text = text;
      world.persona.mode = "plugin";
      area.value = text;
      markDirty();
      toast(`导入了 ${data.chars || text.length} 字`);
    } catch (error) {
      toast(error.message || "读取失败");
    } finally {
      restore();
    }
  });
  importRow.appendChild(importButton);
  wrap.appendChild(importRow);
  body.appendChild(wrap);
}

/**
 * 一排三档按钮：点一下立刻写入并重绘选中态。
 * （`pillsField` 点了不重绘自己，向导里要看得见选了什么。）
 */
function wizardChoicesField(label, value, choices, onChange, opts = {}) {
  const wrap = el("div", "field");
  const row = el("div", "wizard-choice-row");
  const paint = () => {
    row.innerHTML = "";
    choices.forEach((choice) => {
      const button = el(
        "button",
        `wizard-choice${choice.key === value ? " on" : ""}`,
        choice.label,
      );
      button.type = "button";
      if (choice.hint) button.title = choice.hint;
      button.addEventListener("click", () => {
        if (choice.key === value) return;
        value = choice.key;
        onChange(choice.key);
        paint();
      });
      row.appendChild(button);
    });
  };
  paint();
  wrap.appendChild(fieldHead(label, opts.hint));
  wrap.appendChild(row);
  return wrap;
}

/**
 * 清单里的一行：条目名 + 状态（已配置 / 未配置）+ 一句说明。
 * 未配置时红字，能跳过去的给一个「去配」按钮。
 */
function wizardCheckRow(item) {
  const row = el("div", "wizard-check-row");
  const main = el("div", "wizard-check-main");
  main.appendChild(el("div", "wizard-check-title", item.title));
  main.appendChild(
    el(
      "div",
      item.ok ? "wizard-ok" : "wizard-missing",
      `${item.ok ? "已配置" : "未配置"}：${item.detail}`,
    ),
  );
  if (!item.ok && item.where) main.appendChild(el("div", "hint", item.where));
  row.appendChild(main);
  if (!item.ok && item.jump) {
    const button = el("button", "small ghost", "去配");
    button.type = "button";
    button.addEventListener("click", item.jump);
    row.appendChild(button);
  }
  return row;
}

function wizardTemperamentStep(body) {
  const world = ui.config.world;
  world.ui_knobs = world.ui_knobs || {};
  const presets = KNOB_PRESETS.filter((preset) => preset.id !== "clingy");
  const grid = el("div", "wizard-preset-grid");
  const sliderBox = el("div", "field");
  sliderBox.appendChild(
    fieldHead("细调（可选）", "上面选整体感觉，下面拖具体滑块；两边是同一套字段。"),
  );

  let editor = null;
  // 滑块与预设读写的是同一套字段（`world.ui_knobs` + `applyKnobLevel`）：
  // 拖了滑块，上面的预设高亮跟着变；点了预设，下面的滑块立刻换到那一档。
  const drawSliders = () => {
    if (editor) editor.remove();
    editor = knobEditor(world, drawPresets, { compact: true, showDetails: false });
    sliderBox.appendChild(editor);
  };
  const drawPresets = () => {
    grid.innerHTML = "";
    presets.forEach((preset) => {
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
        drawSliders();
      });
      grid.appendChild(button);
    });
  };
  drawPresets();
  drawSliders();
  body.appendChild(grid);
  body.appendChild(
    el("p", "muted", "先选整体感觉；想细调再拖下面的滑块。只改主动程度、群聊活跃度、黏人和一次说几句。"),
  );
  body.appendChild(sliderBox);
}

/** 模型槽位：指向哪个 Provider、配没配。编辑器改不了（在插件配置里），只做核对。 */
const WIZARD_MODEL_SLOTS = [
  {
    key: "llm",
    field: "llm_provider_id",
    label: "主模型",
    missing: "她不会说话",
  },
  {
    key: "helper",
    field: "helper_provider_id",
    label: "打杂模型",
    missing: "定时整理、事件生成会退化",
  },
  {
    key: "vision",
    field: "vision_provider_id",
    label: "看图模型",
    missing: "群里的图只会显示成 [图片]",
  },
];

/** 槽位现在指向的 Provider 名字；没配时后端给的是「（…）」占位。 */
function wizardSlotValue(key) {
  return String((ui.config.providers || {})[key] || "").trim();
}

function wizardSlotConfigured(key) {
  const value = wizardSlotValue(key);
  return Boolean(value) && !value.startsWith("（") && !value.startsWith("(");
}

/** 三行状态灯：主模型 / 打杂 / 看图。未配的红字写清少了什么能力。 */
function wizardRunCheck(body) {
  const box = el("div", "wizard-runcheck");
  WIZARD_MODEL_SLOTS.forEach((slot) => {
    const ok = wizardSlotConfigured(slot.key);
    box.appendChild(
      wizardCheckRow({
        title: `${slot.label} · ${slot.field}`,
        ok,
        detail: ok ? wizardSlotValue(slot.key) : slot.missing,
      }),
    );
  });
  body.appendChild(box);
  body.appendChild(
    el(
      "p",
      "muted",
      "模型在 AstrBot 面板 → 插件 → virtual_world（虚拟世界VW）里选；这里只做核对。",
    ),
  );
}

function wizardMemoryStep(body) {
  const world = ui.config.world;
  world.profile = world.profile || {};
  world.context = world.context || {};
  body.appendChild(
    checkboxField("记住每个人（通讯录）", world.profile.enabled !== false, (value) => {
      world.profile.enabled = value;
      markDirty();
    }, { hint: "关掉就不记画像，也不往提示词里带。" }),
  );
  body.appendChild(
    checkboxField("睡觉时整理记忆与画像", world.profile.consolidate_enabled !== false, (value) => {
      world.profile.consolidate_enabled = value;
      markDirty();
    }, { hint: "睡下 20 分钟后整理一次；关掉就一直攒着。" }),
  );
  body.appendChild(
    selectField("上下文超限处理", world.context.chat_overflow || "compress", [
      { key: "compress", label: "压成摘要（推荐）" },
      { key: "discard", label: "丢掉最早的" },
    ], (value) => {
      world.context.chat_overflow = value;
      markDirty();
    }, { hint: "压成摘要会保留「更早聊过什么」；丢掉就是真的没了。" }),
  );
  // 记多少：三档够用了，别让新用户对着一个 1~10000 的输入框发呆
  world.memory = world.memory || {};
  const limitValue = String(num(world.memory.memory_limit, 1000));
  body.appendChild(
    wizardChoicesField(
      "每个会话最多记几条",
      limitValue === "500" || limitValue === "3000" ? limitValue : "1000",
      [
        { key: "500", label: "500 条" },
        { key: "1000", label: "1000 条（默认）" },
        { key: "3000", label: "3000 条" },
      ],
      (value) => {
        world.memory.memory_limit = num(value, 1000);
        markDirty();
      },
      { hint: "满了会按衰减和重复度淘汰；先记 1000 条一般够用。" },
    ),
  );

  // 用户 m11008：新认识的人先算什么关系（默认「群友」；这是她对人开口的第一态度）
  const bonds = Array.isArray(world.profile.bonds) ? world.profile.bonds : [];
  const bondNames = bonds.map((item) => String((item && item.name) || "")).filter(Boolean);
  const bondSelect = document.createElement("select");
  bondNames.forEach((name) => bondSelect.appendChild(option(name, name)));
  bondSelect.value = String(world.profile.default_bond || bondNames[0] || "");
  const bondField = el("label");
  bondField.appendChild(
    fieldHead(
      "新认识的人先算什么关系",
      "第一次见到一个人时先挂这条；聊久了会自己往上走。默认「群友」，不是「陌生人」。",
    ),
  );
  bondField.appendChild(bondSelect);
  body.appendChild(bondField);
  bondSelect.addEventListener("change", () => {
    world.profile.default_bond = bondSelect.value;
    world.profile.bond_chosen = true;
    markDirty();
  });

  // 用户 m10905：向量模型的选择也放进向导（以前只在「记忆与上下文」里）
  const embedField = el("label");
  embedField.appendChild(
    fieldHead(
      "向量模型（可选）",
      "翻旧事时按语义挑，比只认关键词多一层。宿主里还没建 embedding 供应商就留空。",
    ),
  );
  const embedSelect = document.createElement("select");
  embedField.appendChild(embedSelect);
  body.appendChild(embedField);
  async function loadEmbeddingChoices() {
    try {
      const data = await apiGet("embedding/providers");
      const choices = Array.isArray(data.providers) ? data.providers : [];
      embedSelect.replaceChildren(option("", "不用向量（只按关键词翻）"));
      choices.forEach((item) => {
        const id = String(item.id || "");
        const label = String(item.label || "");
        embedSelect.appendChild(option(id, label && label !== id ? `${label}（${id}）` : id));
      });
      embedSelect.value = String(data.current || "");
      embedSelect.disabled = false;
    } catch (error) {
      embedSelect.replaceChildren(option("", error.message || "读不到供应商列表"));
      embedSelect.disabled = true;
    }
  }
  embedSelect.addEventListener("change", async () => {
    try {
      const result = await apiPost("embedding/provider", { provider_id: embedSelect.value });
      toast(result && result.reason ? result.reason : "选好了，下一轮就按新的向量空间走");
    } catch (error) {
      toast(error.message || "选向量模型失败");
    }
    await loadEmbeddingChoices();
  });
  loadEmbeddingChoices();
}

/**
 * 事件热闹程度：三档，只写三档频率。
 * 不碰 `events.min_gap_minutes`——那是两次事件之间的最小区间（节流），不是热闹度。
 */
const WIZARD_EVENTS_PACE = [
  { key: "quiet", label: "安静", micro: 0.6, small: 0.2, big: 0.015 },
  { key: "normal", label: "正常", micro: 1, small: 0.3, big: 0.028 },
  { key: "lively", label: "热闹", micro: 2, small: 0.6, big: 0.04 },
];

/** 现在最接近哪一档（后端允许任意小数，所以按最接近的一档高亮）。 */
function eventsPaceOf(world) {
  const events = world.events || {};
  let best = "normal";
  let bestGap = Infinity;
  WIZARD_EVENTS_PACE.forEach((pace) => {
    const gap =
      Math.abs(num(events.micro_per_hour, 1) - pace.micro) +
      Math.abs(num(events.small_per_hour, 0.3) - pace.small) * 2 +
      Math.abs(num(events.big_per_hour, 0.028) - pace.big) * 5;
    if (gap < bestGap) {
      bestGap = gap;
      best = pace.key;
    }
  });
  return best;
}

function applyEventsPace(world, key) {
  const pace = WIZARD_EVENTS_PACE.find((item) => item.key === key);
  if (!pace) return;
  world.events = world.events || {};
  world.events.micro_per_hour = pace.micro;
  world.events.small_per_hour = pace.small;
  world.events.big_per_hour = pace.big;
  markDirty();
}

/** 这台电脑能用多少：一次把清理阈值、占用上限和自动清理写全。 */
const WIZARD_STORAGE_SPACE = [
  { key: "lean", label: "节省", min_free: 800, max_data: 200 },
  { key: "normal", label: "标准", min_free: 500, max_data: 300 },
  { key: "loose", label: "宽松", min_free: 200, max_data: 1000 },
];

function storageSpaceOf(world) {
  const storage = world.storage || {};
  const minFree = num(storage.min_free_mb, 500);
  const maxData = num(storage.max_data_mb, 300);
  let best = "normal";
  let bestGap = Infinity;
  WIZARD_STORAGE_SPACE.forEach((space) => {
    const gap =
      Math.abs(minFree - space.min_free) + Math.abs(maxData - space.max_data) / 4;
    if (gap < bestGap) {
      bestGap = gap;
      best = space.key;
    }
  });
  return best;
}

function applyStorageSpace(world, key) {
  const space = WIZARD_STORAGE_SPACE.find((item) => item.key === key);
  if (!space) return;
  world.storage = world.storage || {};
  world.storage.min_free_mb = space.min_free;
  world.storage.max_data_mb = space.max_data;
  world.storage.auto_clean_snapshots = true;
  markDirty();
}

/**
 * 「带总开关的功能，要不要开」这一步（用户 m20：带总开关的都进向导）。
 *
 * 只放**总开关**：清单与 `core/defaults.py` 里所有带 `enabled` 的世界配置段一一对应
 * （`WIZARD_FEATURE_SWITCHES` 是唯一来源，测试会核对它没漏也没多）。每项只有一句人话
 * 说明，子开关留在「全局设置」里——向导不是配置面板，新用户在这里只该回答"要不要"。
 *
 * 「记住每个人」「睡觉时整理」两个总开关属于记忆那一档，已经在上一步（记忆与画像）
 * 问过了，这里不再重复问一遍。
 */
const WIZARD_FEATURE_SWITCHES = [
  ["topics", "谈资", "把经历攒成可讲的素材，聊天时顺口提起。管理在「素材 → 谈资」。"],
  ["meme", "表情包", "收下群里的表情，之后自己也能发。管理在「素材 → 表情包」。"],
  ["meme_collect", "攒图评审收藏", "平时看到的图先攒着，隔一阵拼成九宫格让她自己挑；关掉就完全不再收图（聊天里点名收也不收）。"],
  ["agent", "自主能力（Agent）", "允许她动手做事：查记录、写文件、发文件、跑代码。默认关。"],
  ["variation", "表达变奏", "关系近、气氛好时，换个说法，不总是同一个腔调。"],
  ["topic_steer", "拐话头", "闲聊时她可能把话拐到自己正在做的事上，并且之后真的接着讲下去。"],
  ["action_selection", "动作选择", "先筛出此刻能做的，再按目的挑一件；关掉后退回固定规则。"],
  ["weather", "天气", "她知道外面天气，聊到出门、下雨时能对上。"],
  ["media", "图片与媒体", "收到的图留一份本机副本并转述；关掉就不缓存、不描述。"],
  ["nickname_sync", "名片同步", "把状态写进群名片，例如「小鲸鱼 | 睡觉中」。只改名片，不改通讯录。"],
  ["follow_up", "追问", "她问完没人接，隔 10 分钟再问一句（默认只追一次）。"],
  ["dream", "做梦", "睡着后可能做梦，醒来偶尔记得。"],
  ["boredom_online", "无聊时自己找点事做", "一个人闲着又觉得无聊，会自己上网找点事做（查东西、翻帖子）；具体做哪件由动作自己声明。"],
  ["search", "联网搜索", "她查东西用一份全局配置（工具、档位、要不要出处），细节在「高级功能 → 联网搜索」。"],
  ["knowledge", "知识卡", "查过的东西记成一张卡（原文摘要 + 出处），之后聊到能拿出来用；不额外调用模型，也不会自己编。"],
  ["events", "随机事件", "她一个人待着的时候会遇上点事（出门、被人拉住说话），频率在全局设置里调。"],
  ["storage", "存储维护", "世界文件太大时自动整理（真空回收、留一份快照），出问题会告诉你。"],
  ["temp_session", "临时会话接管", "她主动私聊出去的人，先由她接管一阵子，到期自动交回默认路由。"],
  ["meme_send_scale", "表情发送缩放", "发出去的表情长边缩到 320（动图保真）并转成 GIF，QQ 里尺寸更舒服。"],
  ["echo_reply", "接龙与复读快通道", "群聊连续文字刷屏或斗图时，带人设与当前状态快速判断跟接、打断或潜水。"],
  ["cold_accounting", "热冷路径异步记账", "热路径只管说话和动作，记忆/好感/话题等事后记账在回复后异步交给打杂模型完成。"],
];

/** 审批档位：新字段留空时按旧布尔开关折算（与引擎 ``owner_approval_mode()`` 同口径）。 */
function ownerApprovalModeOf(world) {
  const mode = String((world.agent && world.agent.owner_approval_mode) || "");
  if (mode === "off" || mode === "risky" || mode === "all") return mode;
  return (world.agent && world.agent.owner_approval_enabled !== false)
    ? "risky"
    : "off";
}

const OWNER_APPROVAL_MODES = [
  { key: "off", label: "不问，直接做" },
  { key: "risky", label: "只问危险的（装插件、改配置、删东西、跑代码）" },
  { key: "all", label: "每件都先问" },
];

/** Agent 的四个放权开关 + 只读详情（都得先打开上面的总开关才生效）。 */
const WIZARD_AGENT_SWITCHES = [
  ["history_lookup_enabled", "查聊天历史与经历", "翻群聊留档、经历账和记忆找线索。"],
  ["artifact_generation_enabled", "生成文件", "把结果写成表格或文档。"],
  ["file_send_enabled", "发送文件", "把生成好的文件发到聊天里。"],
  ["code_execution_enabled", "执行代码", "在这台机器上运行她写的代码。不是沙箱，有真实风险，默认关。"],
  ["inspect_capability_enabled", "查看动作说明", "只读查看动作能做什么、需要什么。"],
  ["ask_user_enabled", "缺信息时问一句", "拿不准就问她/他一句；这类追问不占说话的额度。"],
  ["plugin_forge_risk_accepted", "确认插件工坊的风险", "打开后她会生成代码、写进插件目录；这是高敏感开关，确认再开。"],
  ["plugin_forge_enabled", "允许她写插件", "她能自己写一份插件草稿；装不装由你点。"],
  ["plugin_forge_auto_install", "允许她自己装", "装上会真的跑起来；要先打开上面那条，默认关。"],
];

function wizardFeatureStep(body) {
  const world = ui.config.world;
  const coreKeys = new Set(["topics", "meme", "agent"]);
  const more = document.createElement("details");
  more.className = "wizard-more";
  const moreSummary = document.createElement("summary");
  const moreLabel = el("span", "", "更多功能");
  moreSummary.appendChild(moreLabel);
  more.appendChild(moreSummary);
  const moreBody = el("div", "wizard-more-body");

  WIZARD_FEATURE_SWITCHES.forEach(([key, label, hint]) => {
    world[key] = world[key] || {};
    // 默认值取自世界默认（`agent` 默认关、其余默认开）：向导里没写过就按默认显示
    const fallback = key === "agent" ? false : true;
    const target = coreKeys.has(key) ? body : moreBody;
    let reveal = null; // 只有打开这个总开关才展开的细分项
    const field = checkboxField(
      label,
      world[key].enabled === undefined ? fallback : world[key].enabled === true,
      (value) => {
        world[key].enabled = value;
        markDirty();
        if (key === "agent") drawAgentSub();
        if (reveal) reveal.hidden = value !== true;
      },
      { hint },
    );
    target.appendChild(field);

    if (key === "events") {
      // 事件频率原来只在全局设置里；新用户开着「随机事件」却不知道她多久遇上一件事
      reveal = el("div", "wizard-sub");
      reveal.appendChild(
        wizardChoicesField(
          "事件热闹程度",
          eventsPaceOf(world),
          WIZARD_EVENTS_PACE,
          (value) => applyEventsPace(world, value),
          { hint: "她自己待着时多久遇上一件事；默认「正常」。" },
        ),
      );
      reveal.hidden = world.events.enabled === false;
      target.appendChild(reveal);
      return;
    }

    if (key === "meme") {
      // 收图不在向导里问：它只有「收图与评审」一条路（攒池 -> 评审 -> 才收藏）。
      return;
    }

    if (key === "media") {
      // 用户口径（m01035 D6）：看图有趣就说话不依赖意图路由，所以这里单独问一句
      target.appendChild(
        checkboxField(
          "看到有意思的图会自己接一句",
          world.media.reaction_enabled !== false,
          (value) => {
            world.media.reaction_enabled = value === true;
            markDirty();
          },
          { hint: "群里有人发图、没点她名，她自己看一眼；觉得有意思就接一句。间隔在全局设置里调。" },
        ),
      );
      return;
    }

    if (key !== "agent") return;
    // 自主能力下面几个**具体能力**也在这里问（用户口径：带开关的都进向导）。
    // 只在总开关打开时才展开，避免新用户先看到 5 个没意义的子开关。
    const sub = el("div", "wizard-sub");
    sub.appendChild(
      el("p", "muted", "这几件事可以分别放权；都要先打开上面的「自主能力」。"),
    );
    // 会动这台机器文件的几项：开启前要过一次确认弹窗（用户 2026-10-19），
    // 声明文案与「全局设置 → Agent」共用同一份。
    const wizardPowerKeys = new Set([
      "artifact_generation_enabled",
      "code_execution_enabled",
      "plugin_forge_enabled",
      "plugin_forge_auto_install",
    ]);
    WIZARD_AGENT_SWITCHES.forEach(([name, subLabel, subHint]) => {
      sub.appendChild(
        checkboxField(subLabel, world.agent[name] === true, (value) => {
          world.agent[name] = value === true;
          markDirty();
        }, {
          hint: subHint,
          confirm: wizardPowerKeys.has(name) ? AGENT_FILE_POWER_WARNING : "",
        }),
      );
    });
    sub.appendChild(el("p", "hint", `⚠️ ${AGENT_FILE_POWER_WARNING}`));
    // 审批档位（用户 m01035 决定 D4）：三档，默认「只问危险的」
    sub.appendChild(
      selectField(
        "动系统的事先问主人",
        ownerApprovalModeOf(world),
        OWNER_APPROVAL_MODES,
        (value) => {
          world.agent.owner_approval_mode = value;
          world.agent.owner_approval_enabled = value !== "off";
          markDirty();
        },
        { hint: "不是主人提的麻烦事先私聊问一句；主人自己提的不拦。" },
      ),
    );
    body.appendChild(sub);
    sub.hidden = world.agent.enabled !== true;

    function drawAgentSub() {
      sub.hidden = world.agent.enabled !== true;
    }
  });

  if (moreBody.children.length) {
    moreLabel.textContent = `更多功能（${moreBody.children.length} 项）`;
    more.appendChild(moreBody);
    body.appendChild(more);
  }
  // 电脑空间：别让新用户自己猜 MB，三档一次写完
  body.appendChild(
    wizardChoicesField(
      "这台电脑能给她用多少",
      storageSpaceOf(world),
      WIZARD_STORAGE_SPACE,
      (value) => applyStorageSpace(world, value),
      { hint: "磁盘剩多少开始清理、世界文件最多占多少；默认「正常」。" },
    ),
  );
  body.appendChild(
    el(
      "p",
      "muted",
      "这些随时能在「全局设置」里改；现在选好、点「完成」后统一保存。",
    ),
  );
}

/**
 * 「谁说了算」：主人（单值）与管理员（数组）。
 *
 * 单独一步的原因：这两个 id 决定审批问谁、告警发给谁，留空就等于没人管；
 * 混在「功能开关」十几项里，新用户会直接跳过。
 */
function wizardOwnerStep(body) {
  const world = ui.config.world;
  world.agent = world.agent || {};
  body.appendChild(
    el(
      "p",
      "muted",
      "这两项只决定「审批和告警发给谁」；都可以留空，但留空就没人收。",
    ),
  );
  body.appendChild(
    inputField(
      "主人是谁（账号 id）",
      String((world.agent && world.agent.owner_user_id) || ""),
      (value) => {
        world.agent.owner_user_id = String(value || "").trim();
        markDirty();
      },
      { hint: "要问谁、谁说了算。留空＝视为没有主人（所有需要主人权限的功能关闭）。" },
    ),
  );
  body.appendChild(el("p", "hint", "主人留空时，审批与告警不会发给任何人。"));
  world.admin_ids = Array.isArray(world.admin_ids) ? world.admin_ids : [];
  body.appendChild(
    textareaField(
      "管理员（逗号或换行分隔）",
      world.admin_ids.join("\n"),
      (value) => {
        // 逗号、换行、顿号都当分隔符：用户不会只按一种写
        world.admin_ids = String(value || "")
          .split(/[\s,，、;；]+/)
          .map((item) => item.trim())
          .filter(Boolean);
        markDirty();
      },
      { rows: 3, hint: "这些账号能用管理指令；AstrBot 管理员始终可用。" },
    ),
  );
}

/**
 * 收尾清单：不写"完成"，逐条说还差什么、点哪儿去补。
 *
 * 只认已经落盘的配置（`ui.config`）和手上真有的数据（会话列表、模型槽位），
 * 不做"应该配过了"的猜测——猜错比不提醒更糟。
 */
function wizardChecklistStep(body, close) {
  const world = ui.config.world || {};
  const go = (fn) => () => {
    close();
    fn();
  };
  const owner = String((world.agent && world.agent.owner_user_id) || "").trim();
  const sessions = (Array.isArray(ui.sessions) ? ui.sessions : []).filter(
    (item) => item && item.enabled !== false,
  );
  const media = world.media || {};
  const storage = world.storage || {};
  const visionOk = wizardSlotConfigured("vision");
  const mediaOk = media.enabled !== false && visionOk;
  const storageOk =
    num(storage.min_free_mb, 0) > 0 && num(storage.max_data_mb, 0) > 0;
  const items = [
    {
      title: "她要在哪些会话里生活",
      ok: sessions.length > 0,
      detail: sessions.length
        ? `${sessions.length} 个会话`
        : "一个都没选，她不会在任何群或私聊里说话",
      jump: go(() => showTab("sessions")),
    },
    {
      title: "谁说了算（主人）",
      ok: Boolean(owner),
      detail: owner || "没有主人，审批与告警不会发给任何人",
      jump: go(() => {
        showTab("settings");
        openSettingsTab("advanced");
      }),
    },
    {
      title: "图片转述",
      ok: mediaOk,
      detail: mediaOk
        ? "开着，群里的图会转述成文字"
        : media.enabled === false
          ? "「图片与媒体」关着，群里的图她看不到"
          : "看图模型没配，群里的图只会显示成 [图片]",
      where: mediaOk
        ? ""
        : "开关在「设置 → 记忆与上下文 → 图片转述」；模型在 AstrBot 面板 → 插件 → virtual_world 里选",
      jump:
        media.enabled === false
          ? go(() => {
              showTab("settings");
              openSettingsTab("mind");
            })
          : null,
    },
    {
      title: "存储阈值",
      ok: storageOk,
      detail: storageOk
        ? `剩 ${num(storage.min_free_mb, 500)} MB 就清理，最多占 ${num(storage.max_data_mb, 300)} MB`
        : "阈值没填，满了不会自动清理",
      jump: go(() => {
        showTab("settings");
        openSettingsTab("advanced");
      }),
    },
  ];
  const missing =
    items.filter((item) => !item.ok).length +
    WIZARD_MODEL_SLOTS.filter((slot) => !wizardSlotConfigured(slot.key)).length;
  body.appendChild(
    el(
      "p",
      missing ? "wizard-missing" : "wizard-ok",
      missing
        ? `还差 ${missing} 项才能痛快跑起来；点「去配」直接跳过去。`
        : "都配好了，现在就能跑。",
    ),
  );
  body.appendChild(el("div", "wizard-check-head", "模型槽位"));
  wizardRunCheck(body);
  body.appendChild(el("div", "wizard-check-head", "其他"));
  const list = el("div", "wizard-check-list");
  items.forEach((item) => list.appendChild(wizardCheckRow(item)));
  body.appendChild(list);
  body.appendChild(
    el(
      "p",
      "muted",
      "点「完成」保存这一遍改动；没配的部分之后随时能在「设置」里补。",
    ),
  );
}

function wizardGenerateStep(body) {
  const world = ui.config.world;
  body.appendChild(
    el(
      "p",
      "muted",
      "可选：生成一段给辅助模型用的人设摘要，再攒几句口吻样例。跳过也能正常用。",
    ),
  );
  // ① 简易人设：给辅助模型用的摘要，事件、整理都靠它
  const briefArea = document.createElement("textarea");
  briefArea.rows = 4;
  briefArea.placeholder = "还没有生成，点下面的按钮从主人设生成一段";
  briefArea.value =
    ($("persona-brief-text") && $("persona-brief-text").value) || "";
  const briefWrap = el("div", "field");
  briefWrap.appendChild(fieldHead("简易人设（给辅助模型）"));
  briefWrap.appendChild(briefArea);
  const briefRow = el("div", "row");
  const briefButton = el("button", "small primary", "从主人设生成");
  briefButton.type = "button";
  briefButton.addEventListener("click", async () => {
    const session = String((ui.sessions[0] || {}).session_id || "");
    if (!session) {
      toast("先去第一步加一个会话，她才知道用哪份人设");
      return;
    }
    const restore = busyButton(briefButton, "生成中…");
    try {
      // 带上编辑器里这份角色卡（可能是刚在向导上一步写的、还没保存）：
      // 不带的话后端读的是配置里那份旧的，生成的摘要跟眼前的人设对不上
      const data = await apiPost("persona-brief", {
        session,
        generate: true,
        persona: (world.persona && world.persona.text) || "",
      });
      const state = (data && data.persona_brief) || {};
      briefArea.value = state.brief || "";
      const mirror = $("persona-brief-text");
      if (mirror) mirror.value = briefArea.value;
      toast("生成好了（保存到这个人格）");
    } catch (error) {
      toast(`生成失败：${error.message || error}`);
    } finally {
      restore();
    }
  });
  const briefSave = el("button", "small ghost", "保存到这个人格");
  briefSave.type = "button";
  briefSave.title = "按人格缓存：换人格之后要重新生成一次";
  briefSave.addEventListener("click", async () => {
    const session = String((ui.sessions[0] || {}).session_id || "");
    if (!session) return;
    try {
      await apiPost("persona-brief", { session, brief: briefArea.value });
      const mirror = $("persona-brief-text");
      if (mirror) mirror.value = briefArea.value;
      toast("已保存");
    } catch (error) {
      toast(error.message || "保存失败");
    }
  });
  briefRow.appendChild(briefButton);
  briefRow.appendChild(briefSave);
  briefWrap.appendChild(briefRow);
  body.appendChild(briefWrap);

  // ② 声音样例：让她学着"自己说过的话"说话
  const sampleWrap = el("div", "field");
  sampleWrap.appendChild(fieldHead("口吻样例"));
  sampleWrap.appendChild(
    el(
      "p",
      "muted",
      "按场景生成几句，先放进候选池；挑中的才会写进提示词。",
    ),
  );
  const sampleRow = el("div", "row");
  const sampleButton = el("button", "small primary", "生成候选…");
  sampleButton.type = "button";
  sampleButton.addEventListener("click", () => {
    if (typeof ui.generateVoiceSamples === "function") ui.generateVoiceSamples();
  });
  sampleRow.appendChild(sampleButton);
  sampleWrap.appendChild(sampleRow);
  body.appendChild(sampleWrap);
}

function openWizard() {
  const steps = [
    {
      title: "接入会话",
      hint: "选择她要在哪些群或私聊里生活；没选的会话不会生效。",
      build: (body) => wizardSessionStep(body),
    },
    {
      title: "她是谁",
      hint: "名字、性别和角色卡；留空会沿用 AstrBot 的人格。",
      optional: true,
      build: (body) => wizardPersonaStep(body),
    },
    {
      title: "她的性格",
      hint: "先选整体感觉；不对再拖下面的滑块细调。",
      build: (body) => wizardTemperamentStep(body),
    },
    {
      title: "记忆",
      hint: "默认记住每个人，并在她睡下后整理；可以关掉。",
      build: (body) => wizardMemoryStep(body),
    },
    {
      title: "谁说了算",
      hint: "主人收审批与告警，管理员能用管理指令；都可以留空。",
      build: (body) => wizardOwnerStep(body),
    },
    {
      title: "功能开关",
      hint: "只决定开不开；具体细节都在「全局设置」里。",
      build: (body) => wizardFeatureStep(body),
    },
    {
      title: "口吻样例（可选）",
      hint: "生成几句她说话的样子；跳过也能正常用。",
      optional: true,
      build: (body) => wizardGenerateStep(body),
    },
    {
      title: "还差这几步才能跑起来",
      hint: "逐条核对；没配的点「去配」直接跳过去。",
      build: (body, render, close) => wizardChecklistStep(body, close),
    },
  ];
  let index = 0;

  const backdrop = el("div", "wizard-backdrop");
  const card = el("div", "wizard-card");
  const head = el("div", "wizard-head");
  const title = el("div", "wizard-title", "");
  const stepNote = el("div", "muted wizard-step", "");
  head.appendChild(title);
  head.appendChild(stepNote);
  card.appendChild(head);
  const hintBox = el("p", "muted wizard-hint", "");
  card.appendChild(hintBox);
  const progress = el("div", "wizard-progress");
  const progressFill = el("i");
  progress.appendChild(progressFill);
  card.appendChild(progress);
  const body = el("div", "wizard-body");
  card.appendChild(body);
  const foot = el("div", "wizard-foot");
  const back = el("button", "small ghost", "上一步");
  back.type = "button";
  const skip = el("button", "small ghost", "跳过此步");
  skip.type = "button";
  const next = el("button", "small primary", "下一步");
  next.type = "button";
  const done = el("button", "small ghost", "稍后设置");
  done.type = "button";
  foot.appendChild(done);
  foot.appendChild(skip);
  foot.appendChild(back);
  foot.appendChild(next);
  card.appendChild(foot);
  card.appendChild(
    el(
      "p",
      "muted wizard-foot-note",
      "以后可在「设置 → 新手设置」里重新打开向导。",
    ),
  );
  backdrop.appendChild(card);
  document.body.appendChild(backdrop);

  function close() {
    backdrop.remove();
  }

  function render() {
    const step = steps[index];
    title.textContent = step.title;
    stepNote.textContent = `${index + 1} / ${steps.length}`;
    hintBox.textContent = step.hint || "";
    progressFill.style.width = `${((index + 1) / steps.length) * 100}%`;
    body.innerHTML = "";
    step.build(body, render, close);
    back.disabled = index === 0;
    skip.style.display = step.optional && index < steps.length - 1 ? "" : "none";
    next.textContent = index === steps.length - 1 ? "完成" : "下一步";
  }

  async function finish() {
    ui.config.world.wizard_done = true;
    markDirty();
    toast("向导走完了，这就保存…");
    // 先看保存结果再说"可以开始用了"：保存失败还报成功，是这个向导最伤信任的一处
    const saved = await saveAll();
    if (saved && saved.ok) {
      close();
      toast("已保存，可以开始用了");
      return;
    }
    // 失败不关窗：草稿留着，让用户能改完重试（点右上角「保存」也行）
    toast("没有保存成功：改动还在，点「完成」或右上角「保存」重试");
  }

  back.addEventListener("click", () => {
    if (index > 0) {
      index -= 1;
      render();
    }
  });
  skip.addEventListener("click", () => {
    if (index < steps.length - 1) {
      index += 1;
      render();
    } else {
      finish();
    }
  });
  next.addEventListener("click", () => {
    if (index < steps.length - 1) {
      index += 1;
      render();
    } else {
      finish();
    }
  });
  // 「稍后设置」也标记已看过：不然每次打开都弹
  done.addEventListener("click", () => {
    ui.config.world.wizard_done = true;
    markDirty();
    close();
    toast("向导先关了；在「设置 → 新手设置」里可以重新打开");
  });
  render();
}

/**
 * 一条记忆的完整字段。
 *
 * 重点是把**整理前后的样子**摆在一起：整理过的那条正文是"要点"，原文留在 ``context`` 里。
 * 之前列表只渲染 content，整理过的和没整理过的长得一模一样，看起来就像"整理没生效"。
 */
function openMemoryDetail(memory) {
  const rows = [
    ["整理状态", memory.tier === "gist" ? "已整理成要点" : "原文（还没整理）"],
    ["内容", String(memory.content || "")],
  ];
  if (String(memory.context || "").trim()) {
    rows.push(["整理前的原文", String(memory.context)]);
  }
  rows.push(
    ["类型 / 作用域", `${memory.type || ""} · ${memory.scope || ""}`],
    ["地点", memory.node_id || "无"],
    ["相关的人", (memory.related_users || []).join("、") || "无"],
    ["参与者", (memory.participants || []).join("、") || "无"],
    ["情绪 / 权重", `${memory.emotion || "无"} · ${Number(memory.weight || 0).toFixed(2)}`],
    ["来源", memory.source || "runtime"],
    ["写入时间", memoryStamp(memory.created_at)],
    ["整理时间", memory.folded_at ? memoryStamp(memory.folded_at) : "没整理过"],
    [
      "召回 / 回访",
      `召回 ${Number(memory.recall_count || 0)} 次` +
        (memory.next_review_at
          ? `；下次回访 ${memoryStamp(memory.next_review_at)}`
          : "；没有排回访"),
    ],
    ["钉住", memory.pinned ? "是（不会被顶掉）" : "否"],
  );
  openCustomDialog({
    title: "这条记忆",
    hint: "整理过的记忆只保留要点，原文收在「整理前的原文」里——忘的是细节，不是那件事。",
    confirmText: "关闭",
    build: (body) => {
      rows.forEach(([label, text]) => {
        const field = el("div", "field");
        field.appendChild(el("div", "field-head", label));
        field.appendChild(el("div", "sample-item-text", String(text || "（空）")));
        body.appendChild(field);
      });
    },
    onSubmit: () => true,
  });
}

async function loadPrompt(mode) {
  const session = $("debug-session").value;
  if (!session) {
    toast("先选择会话");
    return;
  }
  try {
    const data = await apiGet("prompt", { session, mode });
    renderDebugOutput(data, mode);
  } catch (error) {
    toast(error.message || "读取失败");
  }
}

/**
 * 预览输出：把一次几千字的提示词拆成"可折叠的段落"。
 * 一屏只看一段，剩下的折起来；原来那段纯文本一点没丢，只是好翻了。
 */
function renderDebugOutput(data, mode) {
  const box = $("debug-output");
  if (!box) return;
  const prompt = String(data.prompt || "");
  const slots = data.state_slots || [];
  const samples = data.voice_samples || [];
  ui.debugPrompt = prompt;
  box.innerHTML = "";

  const summary = $("debug-summary");
  if (summary) {
    const label = mode === "autonomous" ? "自主提示词（模拟预览）" : "接管请求（上一轮实际发出的）";
    summary.textContent = `${label} · ${Number(data.chars || prompt.length)} 字符`;
  }

  // ⓪ 真实请求账：**模拟预览**和**实跑**分开说，别把预览当成实跑（P0-1 / DBG02）
  const calls = Array.isArray(data.calls) ? data.calls : [];
  const callBox = el("div", "debug-block");
  const callTitle = el(
    "div",
    "debug-block-title",
    `最近的模型请求（${calls.length ? `${calls.length} 条` : "还没有记录"}）`,
  );
  callBox.appendChild(callTitle);
  if (calls.length) {
    const list = el("div", "debug-kv");
    calls.slice(0, 8).forEach((call) => {
      const bits = [
        String(call.kind_label || call.kind || "未知类型"),
        String(call.stage || ""),
        `${String(call.session_id || "").split(":").slice(-1)[0] || "（无会话）"}`,
        `配置 rev ${call.config_revision ?? "?"}`,
        call.provider ? `Provider ${call.provider}` : "Provider 未知",
        call.ok === false ? `失败：${call.error || "原因不明"}` : `${call.reply_chars || 0} 字符回复`,
      ].filter(Boolean);
      list.appendChild(el("span", "debug-kv-key", String(call.request_id || "")));
      const value = el("span", "debug-kv-val", bits.join("｜"));
      // 进去了 / 没进去的块：每一条都要有理由
      const included = (call.included || []).join("、");
      const excluded = (call.excluded || [])
        .map((item) => `${item.block}（${item.reason}）`)
        .join("、");
      if (included) value.appendChild(el("div", "muted", `进去了：${included}`));
      if (excluded) value.appendChild(el("div", "muted", `没进去：${excluded}`));
      list.appendChild(value);
    });
    callBox.appendChild(list);
  } else {
    callBox.appendChild(
      el("p", "muted", "她还没发出过请求；上面那份只是按当前配置拼出来的模拟预览。"),
    );
  }
  const revision = Number(data.config_revision || 0);
  callBox.appendChild(
    el(
      "p",
      "muted",
      `当前配置 version ${revision}；预览不调用模型、不发消息、不动额度。`,
    ),
  );
  box.appendChild(callBox);

  // ①- 收图失败流水（2026-10-20）：她"看不见图"的时候，这里能看出是哪一步掉的
  const mediaFails = Array.isArray(data.media_cache) ? data.media_cache : [];
  if (mediaFails.length) {
    const mediaBox = el("div", "debug-block");
    mediaBox.appendChild(
      el("div", "debug-block-title", `没取到的图（最近 ${mediaFails.length} 张）`),
    );
    const list = el("div", "debug-kv");
    mediaFails
      .slice()
      .reverse()
      .forEach((item) => {
        const reason = String(item.reason || "");
        const label =
          {
            download_failed: "地址失效 / 取不回来",
            over_round_limit: "超了这一轮上限",
            timed_out: "等超时了",
            store_failed: "入库失败",
            disabled: "本地资产库关着",
            empty_source: "地址是空的",
          }[reason] || reason || "原因不明";
        const when = item.at ? new Date(Number(item.at)).toLocaleTimeString() : "";
        list.appendChild(el("span", "debug-kv-key", `${when} ${label}`));
        const src = String(item.source || "");
        const tail = src.length > 60 ? `…${src.slice(-58)}` : src;
        list.appendChild(
          el("span", "debug-kv-val", `${tail}${item.detail ? `（${item.detail}）` : ""}`),
        );
      });
    mediaBox.appendChild(list);
    mediaBox.appendChild(
      el(
        "p",
        "muted",
        "重启就清空；放宽「一轮最多收几张图」能减少超限这一种。",
      ),
    );
    box.appendChild(mediaBox);
  }

  // ① 状态槽：槽里有东西却没进提示词，只可能是过期了
  const slotBox = el("div", "debug-block");
  slotBox.appendChild(
    el("div", "debug-block-title", `状态槽（${slots.length ? `${slots.length} 个` : "没有"}）`),
  );
  if (slots.length) {
    const list = el("div", "debug-kv");
    slots.forEach((item) => {
      const label = String(item.label || item.slot || "");
      const text = String(item.text || "").trim() || "（空）";
      list.appendChild(el("span", "debug-kv-key", label));
      list.appendChild(
        el("span", `debug-kv-val${item.expired ? " expired" : ""}`, item.expired ? `${text}（已过期，不会写进提示词）` : text),
      );
    });
    slotBox.appendChild(list);
  } else {
    slotBox.appendChild(el("p", "muted", "（没有状态槽）"));
  }
  box.appendChild(slotBox);

  // ② 声音样例：它就排在第 2 段，长提示词里靠肉眼翻太费劲
  const sampleBox = el("div", "debug-block");
  sampleBox.appendChild(
    el("div", "debug-block-title", `声音样例（本轮抽到 ${samples.length} 条）`),
  );
  if (samples.length) {
    samples.forEach((item) => {
      const row = el("div", "debug-sample");
      row.appendChild(el("span", "pill", item.scene_label || "不限"));
      row.appendChild(el("span", "", String(item.text || "")));
      if (item.move) row.appendChild(el("span", "muted", `（${item.move}）`));
      sampleBox.appendChild(row);
    });
  } else {
    sampleBox.appendChild(
      el("p", "muted", "（没有已采用的样例，这一段整段不会出现在提示词里）"),
    );
  }
  box.appendChild(sampleBox);

  // ③ 全文：按 Markdown 标题切段，和服务端那份「分段索引」对得上
  const blocks = splitPromptBlocks(prompt);
  const index = el("div", "debug-index");
  index.appendChild(el("div", "debug-block-title", `提示词全文（${blocks.length} 段）`));
  const chips = el("div", "debug-index-chips");
  blocks.forEach((block, i) => {
    const jump = el("button", "chip debug-jump", `${block.title} · ${block.text.length}`);
    jump.type = "button";
    jump.addEventListener("click", () => {
      const target = box.querySelector(`[data-block="${i}"]`);
      if (!target) return;
      target.setAttribute("open", "open");
      target.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    chips.appendChild(jump);
  });
  index.appendChild(chips);
  box.appendChild(index);

  blocks.forEach((block, i) => {
    const detail = el("details", "debug-section");
    detail.dataset.block = String(i);
    // 第一段默认展开，剩下折起来：一屏就能看清结构
    if (i === 0) detail.setAttribute("open", "open");
    const head = el("summary");
    head.appendChild(el("span", "debug-section-title", block.title));
    head.appendChild(el("span", "muted", `${block.text.length} 字符`));
    detail.appendChild(head);
    detail.appendChild(el("pre", "pre debug-section-body", block.text));
    box.appendChild(detail);
  });
  applyDebugExpandState();
}

/** 按 `# 标题` 把提示词切成块（和服务端 prompt_section_index 的规则一致）。 */
function splitPromptBlocks(text) {
  const blocks = [];
  let title = "（开头）";
  let buffer = [];
  const flush = () => {
    const body = buffer.join("\n").trim();
    if (body || blocks.length === 0) blocks.push({ title, text: body });
    buffer = [];
  };
  String(text || "")
    .split(/\r?\n/)
    .forEach((line) => {
      const stripped = line.trim();
      let heading = "";
      if (stripped.startsWith("# ==========") && stripped.includes("：")) {
        heading = stripped.replace(/^[#=\s]+/, "").replace(/[=\s]+$/, "");
      } else if (stripped.startsWith("# ") && !stripped.startsWith("# ====")) {
        heading = stripped.slice(2).trim();
      }
      if (heading) {
        flush();
        title = heading.replace(/[：:]\s*$/, "");
        return;
      }
      buffer.push(line);
    });
  flush();
  return blocks.filter((item) => item.text || item.title !== "（开头）");
}

/** 「全部展开 / 收起」按钮：展开时所有段落 open。 */
function applyDebugExpandState() {
  const button = $("debug-expand");
  if (!button) return;
  const sections = Array.from(document.querySelectorAll("#debug-output .debug-section"));
  const allOpen = sections.length > 0 && sections.every((item) => item.hasAttribute("open"));
  button.textContent = allOpen ? "全部收起" : "全部展开";
  button.dataset.expanded = allOpen ? "1" : "";
}

