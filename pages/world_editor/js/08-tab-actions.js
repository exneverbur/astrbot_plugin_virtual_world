/* ================================================================== */
/* 动作库（多维筛选 + 卡片/表格开关 + 紧凑整理条 + 三分段属性抽屉）        */
/* ================================================================== */

let actionFiltersBound = false;

/** 由系统内部维护、不在动作库列表展示的动作 ID。 */
const HIDDEN_ACTION_IDS = new Set(["search_web", "read_web_page", "stare"]);

/** 获取全部允许展示的动作（剔除系统隐藏项）。 */
function nonHiddenActions() {
  return actions().filter((action) => !HIDDEN_ACTION_IDS.has(String((action && action.id) || "")));
}

/**
 * 固定参数编辑器：预先锁定工具的参数值，避免缺省时由模型自由推断。
 * 编辑结果仅写入当前动作草稿，最终随抽屉「保存」统一标记未保存。
 */
function fixedParamsEditor(action, toolNames) {
  action.params =
    action.params && typeof action.params === "object" ? action.params : {};
  const wrapper = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "固定参数"));
  title.appendChild(
    tipBox("设置后该参数固定使用指定值，不再交由模型生成（适用于部分声明可选但实际必填的工具参数）。"),
  );
  wrapper.appendChild(title);

  const declared = [];
  (toolNames || []).forEach((name) => {
    const item = ui.tools.find((tool) => tool.name === name);
    if (!item) return;
    Object.keys(normalizeToolSchema(item.parameters).properties || {}).forEach((key) => {
      if (!declared.includes(key)) declared.push(key);
    });
  });

  const rows = Object.entries(action.params).map(([key, spec]) => ({
    key,
    value: spec && typeof spec === "object" ? String(spec.value || "") : String(spec || ""),
    spec: spec && typeof spec === "object" ? { ...spec } : {},
  }));

  const list = el("div", "rows");
  function collect() {
    const next = {};
    rows.forEach((row) => {
      const name = String(row.key || "").trim();
      if (!name) return;
      const spec = { ...row.spec };
      spec.type = spec.type || "string";
      spec.value = String(row.value || "");
      next[name] = spec;
    });
    action.params = next;
  }
  function draw() {
    list.innerHTML = "";
    rows.forEach((row, index) => {
      const line = el("div", "row-item");
      const nameInput = document.createElement("input");
      nameInput.className = "grow";
      nameInput.placeholder = "参数名称，例如 city";
      nameInput.value = row.key || "";
      if (declared.length) {
        const listId = `fp-${index}-${Math.random().toString(36).slice(2, 6)}`;
        const datalist = document.createElement("datalist");
        datalist.id = listId;
        declared.forEach((name) => datalist.appendChild(option(name, name)));
        line.appendChild(datalist);
        nameInput.setAttribute("list", listId);
      }
      nameInput.addEventListener("input", () => {
        row.key = nameInput.value;
        collect();
      });
      line.appendChild(nameInput);

      const valueInput = document.createElement("input");
      valueInput.className = "grow";
      valueInput.placeholder = "固定值，例如 武汉";
      valueInput.value = row.value || "";
      valueInput.addEventListener("input", () => {
        row.value = valueInput.value;
        collect();
      });
      line.appendChild(valueInput);

      const remove = el("button", "icon-btn danger", "🗑");
      remove.type = "button";
      remove.title = "移除此固定参数";
      remove.addEventListener("click", () => {
        rows.splice(index, 1);
        collect();
        draw();
      });
      line.appendChild(remove);
      list.appendChild(line);
    });
    if (!rows.length) list.appendChild(el("p", "muted", "暂无固定参数配置。"));
  }
  draw();
  wrapper.appendChild(list);

  const add = el("button", "small ghost", "+ 添加固定参数");
  add.type = "button";
  add.addEventListener("click", () => {
    rows.push({ key: "", value: "", spec: {} });
    draw();
  });
  wrapper.appendChild(add);
  return wrapper;
}

/** 计算当前草稿是否存在工具或指令缺失告警（用于在分段页签显示提示点）。 */
function actionDraftToolWarning(action) {
  if (!action || action.enabled === false) return "";
  if (action.llm_level === "tool") {
    const currentTools =
      Array.isArray(action.tool_names) && action.tool_names.length
        ? action.tool_names
        : action.tool_name
          ? [action.tool_name]
          : [];
    if (!currentTools.length) return "尚未选择要调用的工具。";
    if (usesGlobalSearch(action) && !effectiveSearchTools().length) {
      return `已选择「${GLOBAL_SEARCH_LABEL}」，但全局联网搜索尚未配置工具。`;
    }
    const missing = currentTools.filter(
      (name) => name !== GLOBAL_SEARCH_TOOL && !ui.tools.some((item) => item.name === name),
    );
    if (missing.length) {
      return `以下工具未在 AstrBot 中注册：${missing.join("、")}。`;
    }
  } else if (action.llm_level === "command" && !(action.trigger_command || "").trim()) {
    return "尚未填写要触发的指令名称。";
  }
  return "";
}

/** 渲染动作抽屉顶部分段页签栏。 */
function renderActionDrawerSegmented(hasToolWarn) {
  const seg = $("action-drawer-seg");
  if (!seg) return;
  seg.innerHTML = "";
  const tabs = [
    { key: "basic", label: "基础与触发", warn: false },
    { key: "tools", label: "工具与指令", warn: hasToolWarn },
    { key: "effects", label: "效果与限制", warn: false },
  ];
  if (!tabs.some((item) => item.key === ui.actionDrawerTab)) {
    ui.actionDrawerTab = "basic";
  }
  tabs.forEach((tab) => {
    const btn = el(
      "button",
      `seg-item${ui.actionDrawerTab === tab.key ? " on" : ""}`,
      "",
    );
    btn.type = "button";
    btn.dataset.seg = tab.key;
    btn.appendChild(el("span", "", tab.label));
    if (tab.warn) {
      const dot = el("span", "seg-dot-warn", "");
      dot.title = "存在待处理的工具或指令配置项";
      btn.appendChild(dot);
    }
    btn.addEventListener("click", () => {
      ui.actionDrawerTab = tab.key;
      renderActionForm();
    });
    seg.appendChild(btn);
  });
}

function renderActionForm() {
  const form = $("action-form");
  if (!form) return;
  form.innerHTML = "";
  const action = ui.actionDraft;
  if (!action) {
    renderActionDrawerSegmented(false);
    form.appendChild(el("p", "muted", "请从左侧选择一条动作进行编辑，或点击「新增动作」。"));
    return;
  }

  action.params = action.params || {};
  action.preconditions = action.preconditions || {};
  action.during = action.during || {};
  action.on_complete = action.on_complete || {};
  action.on_complete.effects = action.on_complete.effects || {};
  action.on_complete.effects_per_minute = action.on_complete.effects_per_minute || {};
  action.quota = action.quota || { day: 0, week: 0, month: 0 };

  const isContinuous = action.category === "continuous";
  const isTool = action.llm_level === "tool";
  const isCommand = action.llm_level === "command";
  const isNodeScoped = action.scope === "node";
  const owner = actionOwnerOf(action);
  const warnText = actionDraftToolWarning(action);

  if ($("action-drawer-sub")) {
    const sub = $("action-drawer-sub");
    const tag = ui.actionDraftIsNew
      ? "新建草稿"
      : owner
        ? `扩展 · ${actionOwnerTitle(owner)}`
        : action.builtin
          ? "内置动作"
          : groupOfAction(action);
    sub.textContent = tag;
    sub.classList.remove("hidden");
  }

  renderActionDrawerSegmented(Boolean(warnText));

  if (owner) {
    form.appendChild(
      el(
        "div",
        "action-ext-notice",
        `该动作由扩展「${actionOwnerTitle(owner)}」注册托管；启停与移除请前往对应扩展页面管理。`,
      ),
    );
  }

  /* ---------------- 页签 1：基础与触发 ---------------- */
  if (ui.actionDrawerTab === "basic") {
    form.appendChild(
      inputField(
        "动作 ID",
        action.id,
        (value) => {
          action.id = value.trim();
        },
        {
          hint: "内部唯一标识，供日程调度与大模型调用引用（建议使用英文标识，例如 sleep、search_web）。",
        },
      ),
    );
    form.appendChild(
      inputField("动作名称", action.name || "", (value) => (action.name = value), {
        hint: "展示给模型的动作中文名称，将出现在可执行动作清单中。",
      }),
    );
    form.appendChild(
      textareaField("动作说明", action.description || "", (value) => (action.description = value), {
        hint: "简要说明该动作的适用情境与效果；表述越清晰，模型调用越准确。",
        onRestore: action.builtin
          ? () => ((ui.defaults.actions || {})[action.id] || {}).description || ""
          : null,
      }),
    );

    const knownGroups = Array.from(
      new Set(actions().map((item) => groupOfAction(item))),
    ).sort();
    form.appendChild(
      comboField("所属分组", action.group || "", knownGroups, (value) => (action.group = value.trim()), {
        hint: "动作库侧栏分类名称（支持直接输入自定义分组名，留空则按用途自动归类）。",
        placeholder: "例如 互动",
      }),
    );

    form.appendChild(
      pillsField(
        "动作类型",
        action.category || "instant",
        CATEGORIES,
        (value) => {
          action.category = value;
          renderActionForm();
        },
        { hint: "决定该动作是瞬时完成还是占用一段持续时间。" },
      ),
    );
    form.appendChild(
      pillsField(
        "执行层级",
        action.llm_level || "template",
        LLM_LEVELS,
        (value) => {
          action.llm_level = value;
          renderActionForm();
        },
        { hint: "指定该动作是否需要调用语言模型或外部工具 / 指令。" },
      ),
    );
    form.appendChild(
      pillsField(
        "生效范围",
        action.scope || "global",
        SCOPE_MODES,
        (value) => {
          action.scope = value;
          renderActionForm();
        },
        { hint: "「全局」表示所有地点均可用；「仅特定地点」则限定仅在指定地点触发（选中时自动寻路前往）。" },
      ),
    );
    if (isNodeScoped) {
      form.appendChild(
        pickerField(
          "限定地点",
          action.allowed_nodes || [],
          nodeItems(),
          (chosen) => {
            action.allowed_nodes = chosen;
            renderActionForm();
          },
          {
            hint: "该动作仅在所选地点集合内允许执行。",
            empty: "点击选择限定地点…",
            renderChips: true,
          },
        ),
      );
    }
    form.appendChild(
      pillsField(
        "作用对象",
        action.target_type || "none",
        TARGET_TYPES,
        (value) => {
          action.target_type = value;
          renderActionForm();
        },
        { hint: "指定动作的指向目标；指向群成员的动作将以情景描述形式输出。" },
      ),
    );
    form.appendChild(
      pillsField(
        "提示词展示格式",
        action.desc_mode === "brief" ? "brief" : "full",
        [
          { key: "full", label: "完整说明", hint: "在提示词清单中附带完整说明文本（默认）。" },
          {
            key: "brief",
            label: "仅展示名称",
            hint: "仅输出「id（名称）」；适用于语义自明的日常动作，可有效节省上下文长度。",
          },
        ],
        (value) => {
          action.desc_mode = value;
          renderActionForm();
        },
        { hint: "工具标记、自定义时长与地点限定标识不受此选项影响。" },
      ),
    );
    form.appendChild(
      pillsField(
        "事件响应可用性",
        action.event_usable || "auto",
        EVENT_USABLE_MODES,
        (value) => {
          action.event_usable = value;
          renderActionForm();
        },
        {
          hint: "触发世界事件时是否允许调用该动作；默认工具型与指令型可用，亦可强制允许或禁用。",
        },
      ),
    );

    if (isContinuous) {
      const durationBox = el("div", "subsection");
      const durationTitle = el("div", "sub-title");
      durationTitle.appendChild(el("span", "", "持续时间与状态"));
      durationTitle.appendChild(
        tipBox("配置持续型动作的耗时模式（固定时长或由模型在区间内自主决策）及执行中状态文案。"),
      );
      durationBox.appendChild(durationTitle);
      durationBox.appendChild(
        pillsField(
          "时长模式",
          action.duration_mode || "fixed",
          DURATION_MODES,
          (value) => {
            action.duration_mode = value;
            renderActionForm();
          },
          {},
        ),
      );
      if ((action.duration_mode || "fixed") === "llm") {
        durationBox.appendChild(
          timeField("最小时长", action.duration_min || 600, (value) => (action.duration_min = value), {
            hint: "模型自主决策时的时长下限。",
          }),
        );
        durationBox.appendChild(
          timeField("最大时长", action.duration_max || 1800, (value) => (action.duration_max = value), {
            hint: "模型自主决策时的时长上限，避免单次动作持续过久。",
          }),
        );
      } else {
        durationBox.appendChild(
          timeField("固定时长", action.duration || 600, (value) => (action.duration = value), {
            hint: "每次执行均采用该固定耗时。",
          }),
        );
      }
      durationBox.appendChild(
        inputField(
          "执行中状态标识",
          action.during.state || "",
          (value) => (action.during.state = value.trim()),
          {
            hint: "执行期间角色状态切换为该标识，可用于状态判断及名片兜底文案（如 sleeping、reading）。",
            placeholder: "例如 sleeping",
          },
        ),
      );
      durationBox.appendChild(
        inputField(
          "执行中名片文案",
          action.nickname_text || "",
          (value) => (action.nickname_text = value.trim()),
          {
            hint: "执行该动作时群名片显示文本（例如「做饭中」）；留空则沿用状态映射规则。",
            placeholder: "例如 做饭中",
          },
        ),
      );
      form.appendChild(durationBox);
    }

    if (action.llm_level === "template") {
      form.appendChild(
        inputField("固定模板文案", action.template || "", (value) => (action.template = value), {
          hint: "不经模型直接输出的情景模板。支持占位符：{bot}=角色自身、{user}=目标对象、{node}=当前地点。",
          placeholder: "例如：（轻轻伸了个懒腰）",
        }),
      );
    }
    return;
  }

  /* ---------------- 页签 2：工具与指令 ---------------- */
  if (ui.actionDrawerTab === "tools") {
    if (!isTool && !isCommand) {
      const emptyBox = el("div", "subsection action-empty-panel");
      emptyBox.appendChild(el("div", "sub-title", "当前执行层级无需绑定工具或指令"));
      emptyBox.appendChild(
        el(
          "p",
          "muted",
          "该动作当前设为「模板输出」或「模型生成」层级。如需调用 AstrBot 外部工具或插件指令，可在下方快速切换层级：",
        ),
      );
      const row = el("div", "row-item");
      const toTool = el("button", "ghost small", "切换为工具调用型");
      toTool.type = "button";
      toTool.addEventListener("click", () => {
        action.llm_level = "tool";
        renderActionForm();
      });
      const toCmd = el("button", "ghost small", "切换为指令触发型");
      toCmd.type = "button";
      toCmd.addEventListener("click", () => {
        action.llm_level = "command";
        renderActionForm();
      });
      row.appendChild(toTool);
      row.appendChild(toCmd);
      emptyBox.appendChild(row);
      form.appendChild(emptyBox);
      return;
    }

    if (isTool) {
      const toolBox = el("div", "subsection");
      const toolTitle = el("div", "sub-title");
      toolTitle.appendChild(el("span", "", "工具调用配置"));
      toolTitle.appendChild(
        tipBox("运行时由辅助模型依据工具定义自动补全参数；若部分参数需固定值，可在下方固定参数表中锁定。"),
      );
      toolBox.appendChild(toolTitle);
      toolBox.appendChild(
        pillsField(
          "调用形态",
          action.tool_flow || "simple",
          TOOL_FLOWS,
          (value) => {
            action.tool_flow = value;
            renderActionForm();
          },
          {
            hint: "直接调用：执行工具后转述结果；联网检索：支持多词检索、证据筛选与补充阅读。",
          },
        ),
      );
      const currentTools =
        Array.isArray(action.tool_names) && action.tool_names.length
          ? action.tool_names.slice()
          : action.tool_name
            ? [action.tool_name]
            : [];
      toolBox.appendChild(
        pickerField(
          "绑定工具列表",
          currentTools,
          toolItems(),
          (chosen) => {
            action.tool_names = chosen;
            action.tool_name = chosen[0] || "";
            renderActionForm();
          },
          {
            hint: "需至少绑定一个 AstrBot 已注册工具；选择多个工具时按下方策略协作。",
            empty: "点击选择工具…",
            renderChips: true,
          },
        ),
      );
      toolBox.appendChild(
        pillsField(
          "多工具策略",
          action.tool_mode || "sequence",
          TOOL_MODES,
          (value) => {
            action.tool_mode = value;
            renderActionForm();
          },
          {
            hint: "按序全调：依次执行并合并结果；依次回退：成功即止；智能择一：由辅助模型挑选。",
          },
        ),
      );

      const paramBox = el("div", "subsection");
      paramBox.appendChild(el("div", "sub-title", "工具参数说明（只读）"));
      if (!currentTools.length) {
        paramBox.appendChild(el("p", "hint", "选择绑定工具后将在此展示其声明参数。"));
      }
      currentTools.forEach((name) => {
        const globalSearch = name === GLOBAL_SEARCH_TOOL;
        const tool = ui.tools.find((item) => item.name === name);
        paramBox.appendChild(
          el("div", "sub-title", globalSearch ? GLOBAL_SEARCH_LABEL : name),
        );
        paramBox.appendChild(
          el(
            "p",
            "hint",
            globalSearch
              ? "检索参数由「全局设置 → 联网搜索」统一管理。"
              : tool
                ? tool.param_text || "该工具无需额外参数。"
                : "未在当前环境中检索到该工具定义。",
          ),
        );
      });
      toolBox.appendChild(paramBox);
      toolBox.appendChild(fixedParamsEditor(action, currentTools));

      if (warnText) {
        toolBox.appendChild(
          el("p", "warn-line", `⚠ ${warnText} 运行时该动作将被跳过并在日志中记录原因。`),
        );
      }
      if ((action.tool_flow || "simple") === "search") {
        toolBox.appendChild(
          el(
            "p",
            "hint",
            "提示：联网检索的搜索引擎、档位与条数请在「全局设置 → 联网搜索」中统一配置。",
          ),
        );
      }
      form.appendChild(toolBox);
    }

    if (isCommand) {
      const commandBox = el("div", "subsection");
      const commandTitle = el("div", "sub-title");
      commandTitle.appendChild(el("span", "", "指令触发配置"));
      commandTitle.appendChild(
        tipBox(
          "执行时将意图交由辅助模型组装为指定插件指令，执行完毕后返回内容用于角色表达。",
        ),
      );
      commandBox.appendChild(commandTitle);
      commandBox.appendChild(
        inputField(
          "目标指令名称",
          action.trigger_command || "",
          (value) => (action.trigger_command = value.trim().replace(/^\//, "")),
          {
            hint: "其他插件注册的指令名（无需前导斜杠 /），例如「天气」。",
            placeholder: "例如 天气",
          },
        ),
      );
      commandBox.appendChild(
        textareaField(
          "参数格式说明",
          action.trigger_hint || "",
          (value) => (action.trigger_hint = value),
          {
            hint: "向辅助模型说明该指令的参数语法与示例（例如「city：查询的城市名」）。",
            rows: 3,
          },
        ),
      );
      if (!(action.trigger_command || "").trim()) {
        commandBox.appendChild(
          el("p", "warn-line", "⚠ 未填写目标指令名称，运行时该动作将被跳过。"),
        );
      }
      form.appendChild(commandBox);
    }
    return;
  }

  /* ---------------- 页签 3：效果与限制 ---------------- */
  form.appendChild(
    effectsEditor(
      "完成时一次性数值影响",
      "动作结束时立即结算的属性变化（例如「心潮 +0.28」）；选择「设定」将直接覆盖当前值。",
      action.on_complete.effects,
      (effects) => {
        action.on_complete.effects = effects;
      },
    ),
  );

  if (isContinuous) {
    form.appendChild(
      effectsEditor(
        "持续期间每分钟数值影响",
        "按实际持续分钟数线性累加（例如每分钟「精力 +0.002」，持续 30 分钟累计 +0.06）。",
        action.on_complete.effects_per_minute,
        (effects) => {
          action.on_complete.effects_per_minute = effects;
        },
        { perMinute: true },
      ),
    );
  }

  const triggerBox = el("div", "subsection");
  const triggerTitle = el("div", "sub-title");
  triggerTitle.appendChild(el("span", "", "完成后衔接行为"));
  triggerTitle.appendChild(
    tipBox(
      "配置动作结束后的后续动作：默认不额外发言；选择「续说」则交由语言模型自然表达；工具型动作同时受全局设置影响。",
    ),
  );
  triggerBox.appendChild(triggerTitle);
  triggerBox.appendChild(
    pillsField(
      "",
      action.on_complete.trigger || "none",
      TRIGGERS,
      (value) => {
        action.on_complete.trigger = value;
        renderActionForm();
      },
      {},
    ),
  );
  if (action.on_complete.trigger === "llm_followup") {
    triggerBox.appendChild(
      textareaField(
        "续说提示词",
        action.on_complete.prompt_hint || "",
        (value) => (action.on_complete.prompt_hint = value),
        { hint: "指导模型如何以第一人称转述执行结果。", rows: 3 },
      ),
    );
  }
  if (action.on_complete.trigger === "schedule") {
    triggerBox.appendChild(
      pickerField(
        "联动执行日程",
        action.on_complete.schedule_id ? [action.on_complete.schedule_id] : [],
        schedules().map((schedule) => ({
          id: schedule.id,
          name: `${schedule.time} ${schedule.id}`,
          desc: (schedule.action_chain || []).map((step) => step.type).join(" → "),
        })),
        (chosen) => {
          action.on_complete.schedule_id = chosen[0] || "";
          renderActionForm();
        },
        { multi: false, hint: "动作完成后立即顺序执行所选日程动作链。", empty: "点击选择日程…" },
      ),
    );
  }
  form.appendChild(triggerBox);

  const slotBox = el("div", "subsection");
  slotBox.appendChild(el("div", "sub-title", "状态槽与频次配额"));
  slotBox.appendChild(
    inputField(
      "写入状态槽键名",
      action.state_slot || "",
      (value) => {
        action.state_slot = value.trim();
        renderActionForm();
      },
      {
        hint: "填写槽位名称（如 outfit）后，执行结果将持久化保存并随上下文注入后续对话；留空表示不写入。",
        placeholder: "outfit",
      },
    ),
  );
  if (action.state_slot) {
    slotBox.appendChild(
      inputField(
        "状态槽显示称呼",
        action.state_label || "",
        (value) => (action.state_label = value.trim()),
        { hint: "在提示词中展示的中文标签（如「今日穿搭」）；留空则沿用键名。", placeholder: "今日穿搭" },
      ),
    );
    slotBox.appendChild(
      inputField(
        "有效时长（分钟）",
        num(action.state_ttl_minutes, 0),
        (value) => (action.state_ttl_minutes = num(value, 0)),
        {
          hint: "超过此时长后自动过期失效；填 0 表示永久有效。",
          type: "number",
          min: "0",
          step: "10",
        },
      ),
    );
    slotBox.appendChild(
      checkboxField(
        "使用辅助模型提炼摘要后写入",
        action.state_summarize === true,
        (value) => (action.state_summarize = value),
        { hint: "返回结果较长时开启，由辅助模型提炼为简明摘要再存入状态槽以节省上下文。" },
      ),
    );
  }

  slotBox.appendChild(
    inputField(
      "亲密交互权重（0~1）",
      action.intimacy === null || action.intimacy === undefined ? "" : action.intimacy,
      (value) => {
        const text = String(value ?? "").trim();
        action.intimacy = text === "" ? null : num(text, 0);
      },
      {
        hint: "衡量该动作的亲密接触程度（0~1），用于结算亲密需求；留空表示自动评估。",
        type: "number",
        min: "0",
        max: "1",
        step: "0.1",
        placeholder:
          action.intimacy_effective > 0
            ? `自动（${action.intimacy_effective}）`
            : "自动判定",
      },
    ),
  );

  const quotaGrid = el("div", "action-quota-grid");
  [
    ["day", "每日上限"],
    ["week", "每周上限"],
    ["month", "每月上限"],
  ].forEach(([key, label]) => {
    quotaGrid.appendChild(
      inputField(
        label,
        num(action.quota[key], 0),
        (value) => (action.quota[key] = num(value, 0)),
        {
          hint: "超出配额后将暂不提供给模型并跳过日程步骤；填 0 表示不限制。",
          type: "number",
          min: "0",
          max: "999",
          step: "1",
        },
      ),
    );
  });
  slotBox.appendChild(quotaGrid);
  form.appendChild(slotBox);

  const advanced = document.createElement("details");
  advanced.className = "raw-json";
  advanced.appendChild(el("summary", "", "前置条件与调度选项"));
  const advancedBody = el("div", "form");
  advancedBody.appendChild(
    pickerField(
      "互斥状态（以下状态期间禁止执行）",
      action.preconditions.not_state || [],
      STATES.map((item) => ({ id: item.key, name: item.label, desc: item.key })),
      (chosen) => {
        action.preconditions.not_state = chosen;
        renderActionForm();
      },
      { hint: "处于所选状态期间不会调度或允许该动作（例如睡眠中不执行外出）。", empty: "不限制" },
    ),
  );
  advancedBody.appendChild(
    inputField(
      "最低精力阈值",
      action.preconditions.min_energy ?? "",
      (value) => {
        action.preconditions.min_energy = value === "" ? null : num(value, 0);
      },
      { hint: "精力低于该阈值时禁止执行（0~1，留空表示不限制）。", type: "number", step: "0.05" },
    ),
  );
  advancedBody.appendChild(
    inputField("调度优先级", num(action.priority, 5), (value) => (action.priority = num(value, 5)), {
      hint: "数值越高越优先；多个日程同刻触发时按此顺序排列。",
      type: "number",
    }),
  );
  advancedBody.appendChild(
    checkboxField(
      "执行消息同步至群聊",
      action.visible !== false,
      (value) => (action.visible = value),
      {
        hint: "关闭则为静默后台动作（如静坐、切换位置）；若为指明目标的单轮发言动作则会正常输出。",
      },
    ),
  );
  advancedBody.appendChild(
    checkboxField(
      "允许对话打断",
      action.interruptible !== false,
      (value) => (action.interruptible = value),
      { hint: "开启时，用户主动发言可中止该持续动作（如唤醒睡眠状态）。" },
    ),
  );
  advanced.appendChild(advancedBody);
  form.appendChild(advanced);
}

/* ---------------- 动作库：分组筛选、卡片网格与表格视图 ---------------- */

const ACTION_GROUPS = {
  builtin: "内置",
  interact: "互动",
  express: "表达",
  life: "生活",
  tool: "工具",
  custom: "自定义 / 其他",
};

function groupOfAction(action) {
  const custom = String(action.group || "").trim();
  if (custom) return custom;
  if (action.builtin) return ACTION_GROUPS.builtin;
  if (action.llm_level === "tool") return ACTION_GROUPS.tool;
  const id = String(action.id || "");
  if (id === "say" || id === "share") return ACTION_GROUPS.express;
  if (["sleep", "nap", "read", "cook", "stare", "stretch"].includes(id)) {
    return ACTION_GROUPS.life;
  }
  if ((action.target_type || "none") !== "none") return ACTION_GROUPS.interact;
  return ACTION_GROUPS.custom;
}

function actionOwnerOf(action) {
  const id = String((action && action.id) || "");
  if (!id) return "";
  const groups = (ui.config && ui.config.extension_actions) || [];
  const hit = groups.find((item) => (item.ids || []).includes(id));
  return hit ? String(hit.name || "") : "";
}

function actionOwnerTitle(name) {
  const groups = (ui.config && ui.config.extension_actions) || [];
  const hit = groups.find((item) => String(item.name || "") === String(name || ""));
  return hit ? String(hit.title || hit.name || "") : String(name || "");
}

function matchesActionFilters(action) {
  const statusFilter = ui.actionStatusFilter || "all";
  if (statusFilter === "enabled" && action.enabled === false) return false;
  if (statusFilter === "disabled" && action.enabled !== false) return false;

  const kindFilter = ui.actionKindFilter || "all";
  if (kindFilter === "instant" && action.category !== "instant") return false;
  if (kindFilter === "continuous" && action.category !== "continuous") return false;
  if (kindFilter === "tool" && action.llm_level !== "tool") return false;
  if (kindFilter === "command" && action.llm_level !== "command") return false;

  return true;
}

function visibleActions() {
  const keyword = String(($("action-search") || {}).value || "").trim().toLowerCase();
  const picked = String(ui.actionGroup || "");
  return nonHiddenActions().filter((action) => {
    const owner = actionOwnerOf(action);
    if (picked.startsWith("ext:")) {
      if (owner !== picked.slice(4)) return false;
    } else if (picked.startsWith("group:")) {
      if (owner || groupOfAction(action) !== picked.slice(6)) return false;
    }
    if (!matchesActionFilters(action)) return false;
    if (!keyword) return true;
    const haystack = [
      action.id,
      action.name,
      action.description,
      actionToolNames(action).join(" "),
      groupOfAction(action),
      actionOwnerTitle(owner),
    ]
      .map((item) => String(item || "").toLowerCase())
      .join(" ");
    return haystack.includes(keyword);
  });
}

/** 幂等绑定状态/类型胶囊筛选及搜索框清空事件。 */
function bindActionFilterControls() {
  if (actionFiltersBound) return;
  actionFiltersBound = true;

  const bindPillGroup = (containerId, stateKey) => {
    const host = $(containerId);
    if (!host) return;
    host.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-filter]");
      if (!btn) return;
      ui[stateKey] = btn.dataset.filter || "all";
      Array.from(host.querySelectorAll("button[data-filter]")).forEach((node) => {
        node.classList.toggle("on", node === btn);
      });
      renderActionGrid();
    });
  };

  bindPillGroup("action-filter-status", "actionStatusFilter");
  bindPillGroup("action-filter-kind", "actionKindFilter");
  if ($("action-search")) {
    $("action-search").addEventListener("search", renderActionGrid);
  }
}

/** 左侧分组筛选栏：「全部」统计全部可见动作数，扩展动作独立成组。 */
function renderActionMenu() {
  const box = $("action-menu");
  if (!box) return;
  box.innerHTML = "";
  const list = nonHiddenActions();
  const originals = list.filter((action) => !actionOwnerOf(action));
  const counts = new Map();
  originals.forEach((action) => {
    const group = groupOfAction(action);
    counts.set(group, (counts.get(group) || 0) + 1);
  });
  box.appendChild(el("div", "menu-title", "内置与自定义"));
  box.appendChild(actionMenuItem("", "全部可见动作", list.length));
  Array.from(counts.keys())
    .sort()
    .forEach((group) =>
      box.appendChild(actionMenuItem(`group:${group}`, group, counts.get(group))),
    );

  const extensions = (ui.config && ui.config.extension_actions) || [];
  const extItems = extensions
    .map((item) => ({
      name: String(item.name || ""),
      title: String(item.title || item.name || ""),
      count: list.filter((action) => actionOwnerOf(action) === String(item.name || "")).length,
    }))
    .filter((item) => item.count > 0);
  if (!extItems.length) return;
  box.appendChild(el("div", "menu-title", "扩展注册"));
  extItems.forEach((item) => {
    box.appendChild(actionMenuItem(`ext:${item.name}`, item.title, item.count));
  });
}

function actionMenuItem(key, label, count) {
  const button = el("button", "action-menu-item", "");
  button.type = "button";
  if (String(ui.actionGroup || "") === key) button.classList.add("active");
  button.appendChild(el("span", "grow", label));
  button.appendChild(el("span", "action-menu-count", String(count)));
  button.addEventListener("click", () => {
    ui.actionGroup = key;
    renderActionGrid();
  });
  return button;
}

function renderActionGrid() {
  bindActionFilterControls();
  renderActionMenu();
  ensureActionDiscovery();
  const grid = $("action-grid");
  if (!grid) return;
  grid.innerHTML = "";

  const allVisibleTotal = nonHiddenActions().length;
  const list = visibleActions().slice().sort((a, b) => {
    const aBuiltin = a.builtin ? 1 : 0;
    const bBuiltin = b.builtin ? 1 : 0;
    if (aBuiltin !== bBuiltin) return bBuiltin - aBuiltin;
    return num(b.created_at, 0) - num(a.created_at, 0);
  });
  if ($("action-count")) {
    $("action-count").textContent = `共 ${allVisibleTotal} 个动作 · 当前显示 ${list.length} 个`;
  }
  if (!list.length) {
    grid.appendChild(
      el("p", "muted", allVisibleTotal ? "当前筛选条件下无匹配动作。" : "暂无动作记录。"),
    );
    renderActionTable([]);
    applyActionView();
    return;
  }
  list.forEach((action) => grid.appendChild(actionCard(action)));
  renderActionTable(list);
  applyActionView();
}

/* ---------------- 视图切换（卡片 / 表格） ---------------- */

function readActionView() {
  try {
    return window.localStorage.getItem(ACTION_VIEW_KEY) === "table" ? "table" : "cards";
  } catch (error) {
    return "cards";
  }
}

function applyActionView() {
  const table = ui.actionView === "table";
  const grid = $("action-grid");
  const wrap = $("action-table-wrap");
  if (grid) grid.classList.toggle("hidden", table);
  if (wrap) wrap.classList.toggle("hidden", !table);
  if ($("action-view-cards")) $("action-view-cards").classList.toggle("on", !table);
  if ($("action-view-table")) $("action-view-table").classList.toggle("on", table);
  try {
    window.localStorage.setItem(ACTION_VIEW_KEY, table ? "table" : "cards");
  } catch (error) {
    /* 忽略本地存储写入失败 */
  }
}

/* ---------------- 动作说明自动整理状态栏 ---------------- */

function actionDiscoveryCard() {
  const card = el("div", "card action-discovery action-discovery-strip");
  const head = el("div", "action-discovery-head");

  const meta = el("div", "action-discovery-meta");
  const titleRow = el("div", "action-discovery-title-row");
  titleRow.appendChild(el("strong", "", "动作简述自动整理"));
  const autoLine = el("span", "pill auto-tidy", "状态读取中…");
  autoLine.dataset.role = "auto-tidy";
  titleRow.appendChild(autoLine);
  meta.appendChild(titleRow);

  const summary = el("p", "muted action-discovery-summary", "正在读取整理进度…");
  summary.dataset.role = "summary";
  meta.appendChild(summary);
  head.appendChild(meta);

  const toolbar = el("div", "toolbar action-discovery-actions");
  const previewButton = el("button", "ghost small", "查看待整理");
  previewButton.type = "button";
  previewButton.title = "预览缺失简述的动作及待写入说明";
  const tidyButton = el("button", "ghost small", "补齐缺失");
  tidyButton.type = "button";
  tidyButton.title = "扫描并将缺简述动作排入后台整理队列";
  const forceButton = el("button", "ghost small", "全部重算");
  forceButton.type = "button";
  forceButton.title = "对全部动作重新生成简述";
  const refreshButton = el("button", "ghost small", "刷新");
  refreshButton.type = "button";
  refreshButton.title = "刷新后台整理进度";

  toolbar.appendChild(previewButton);
  toolbar.appendChild(tidyButton);
  toolbar.appendChild(forceButton);
  toolbar.appendChild(refreshButton);
  head.appendChild(toolbar);
  card.appendChild(head);

  const explain = document.createElement("details");
  explain.className = "action-discovery-explain";
  explain.dataset.role = "explain";
  const explainHead = document.createElement("summary");
  explainHead.textContent = "机制说明与触发时机";
  explain.appendChild(explainHead);
  explain.appendChild(
    el(
      "p",
      "muted",
      "提示词中的可执行动作清单需附带一句话简述以便模型精准选用。后台将由辅助模型自动补齐缺失说明，仅作一次持久化，不影响响应耗时。",
    ),
  );
  explain.appendChild(
    el(
      "p",
      "muted",
      "日常无需手动操作（后台周期性扫描缺项并跳过已完成项）；仅在批量新增动作或调整设定需立即更新简述时点击「补齐缺失」或「全部重算」。",
    ),
  );
  card.appendChild(explain);

  const detail = document.createElement("details");
  detail.className = "action-discovery-detail hidden";
  detail.dataset.role = "detail";
  const detailHead = document.createElement("summary");
  detailHead.textContent = "待整理明细";
  detail.appendChild(detailHead);
  const rows = el("div", "rows");
  rows.dataset.role = "rows";
  detail.appendChild(rows);
  card.appendChild(detail);

  previewButton.addEventListener("click", () => previewActionDiscovery(card));
  tidyButton.addEventListener("click", () => tidyActionDiscovery(card));
  forceButton.addEventListener("click", () => rebuildActionDiscovery(card, "force"));
  refreshButton.addEventListener("click", () => loadActionDiscovery(card));
  return card;
}

function ensureActionDiscovery() {
  const anchor = $("action-banner");
  if (!anchor || !anchor.parentNode) return null;
  let card = anchor.parentNode.querySelector(".action-discovery");
  if (!card) {
    card = actionDiscoveryCard();
    anchor.insertAdjacentElement("afterend", card);
    loadActionDiscovery(card);
  }
  return card;
}

function actionDiscoveryParts(card) {
  return {
    summary: card.querySelector('[data-role="summary"]'),
    detail: card.querySelector('[data-role="detail"]'),
    rows: card.querySelector('[data-role="rows"]'),
  };
}

function actionDiscoverySetSummary(card, text) {
  const parts = actionDiscoveryParts(card);
  if (parts.summary) parts.summary.textContent = text;
}

function actionDiscoveryAutoText(report) {
  const auto = (report && report.auto_tidy) || {};
  if (auto.enabled === false) {
    return "未启用（请于运行与模型页配置整理模型）";
  }
  const asleep = auto.sleeping === true;
  const every = asleep ? "休眠周期每 5 分钟扫描" : "活跃周期每小时扫描";
  const bits = [every];
  const age = num(auto.last_age, -1);
  const note = String(auto.note || "").trim();
  if (age >= 0) bits.push(`上次扫描 ${agoText(age)}`);
  if (note) {
    bits.push(note);
  } else if (num(auto.missing, 0) > 0) {
    bits.push(`待补齐 ${num(auto.missing, 0)} 项`);
  } else if (age >= 0) {
    bits.push("全部已就绪");
  } else {
    bits.push("等待首次扫描");
  }
  return bits.join(" · ");
}

async function loadActionDiscovery(card) {
  if (!card) return;
  actionDiscoverySetSummary(card, "正在读取整理进度…");
  try {
    const report = await apiGet("actions/discovery");
    const missing = num(report.missing_count, (report.missing || []).length);
    const total = num(report.total, 0);
    const pending = num((report.queue || {}).pending, 0);
    const parts = [];
    if (!total) {
      parts.push("暂无动作配置");
    } else if (missing > 0) {
      parts.push(`待整理 ${missing} 项（总计 ${total} 项）`);
    } else {
      parts.push(`全部 ${total} 项动作简述已就绪`);
    }
    const sources = report.sources || {};
    const named = [
      ["world", "自定义"],
      ["builtin", "内置"],
      ["extension", "扩展"],
      ["runtime", "运行时"],
    ]
      .map(([key, label]) => (num(sources[key], 0) ? `${label} ${num(sources[key], 0)}` : ""))
      .filter(Boolean);
    if (named.length) parts.push(`来源统计：${named.join(" / ")}`);
    const disabled = num(report.disabled, 0);
    if (disabled > 0) parts.push(`含 ${disabled} 项已停用`);
    if (pending > 0) parts.push(`后台排队中 ${pending} 项`);
    const note = String(report.note || "").trim();
    const counted = total > 0 && /待整理|已就绪/.test(parts[0] || "");
    if (note && !counted) parts.push(note);
    if ((report.queue || {}).last_error) {
      parts.push(`最近一次整理异常：${report.queue.last_error}`);
    }
    actionDiscoverySetSummary(card, parts.join("；"));
    const autoLine = card.querySelector('[data-role="auto-tidy"]');
    if (autoLine) autoLine.textContent = `自动整理：${actionDiscoveryAutoText(report)}`;
  } catch (error) {
    actionDiscoverySetSummary(
      card,
      `获取整理进度失败：${(error && error.message) || "接口未响应"}`,
    );
  }
}

function actionDiscoveryPreviewRow(row) {
  const line = el("div", "row-item");
  const head = el("div", "grow");
  head.appendChild(el("strong", "", `${row.name || row.id || "未命名动作"}（${row.id || ""}）`));
  line.appendChild(head);
  const body = el("div", "grow");
  const before = String(row.before_summary || "").trim();
  body.appendChild(el("div", "", `当前简述：${before || "暂无"}`));
  const after = String(row.after_summary || "").trim();
  body.appendChild(
    el("div", "", `预计简述：${after || "待后台模型生成"}`),
  );
  if (row.reason) body.appendChild(el("div", "muted", `说明：${row.reason}`));
  line.appendChild(body);
  return line;
}

async function previewActionDiscovery(card) {
  if (!card) return;
  const parts = actionDiscoveryParts(card);
  if (parts.rows) parts.rows.innerHTML = "";
  try {
    const result = await apiPost("actions/discovery/preview", {});
    const rows = result.rows || [];
    if (parts.detail) parts.detail.classList.remove("hidden");
    if (!rows.length) {
      if (parts.rows) parts.rows.appendChild(el("p", "muted", "暂无待整理动作。"));
      if (parts.detail) parts.detail.open = true;
      return;
    }
    rows.forEach((row) => {
      if (parts.rows) parts.rows.appendChild(actionDiscoveryPreviewRow(row));
    });
    if (parts.detail) {
      const head = parts.detail.querySelector("summary");
      if (head) head.textContent = `待整理明细（${rows.length} 项）`;
      parts.detail.open = true;
    }
  } catch (error) {
    if (parts.detail) parts.detail.classList.remove("hidden");
    if (parts.rows) {
      parts.rows.appendChild(
        el("p", "muted", `预览待整理明细失败：${(error && error.message) || "接口未响应"}`),
      );
    }
  }
}

async function tidyActionDiscovery(card) {
  if (!card) return;
  try {
    const result = await apiPost("actions/discovery/tidy", {});
    if (result && result.ok === false) {
      toast(`触发整理失败：${result.error || "接口未响应"}`);
      return;
    }
    const queued = num(result.queued, 0);
    if (queued > 0) {
      toast(`${result.note || `已入队 ${queued} 项`}，将在后台陆续处理`);
    } else if (num(result.missing, 0) > 0) {
      toast(result.note || "缺失简述的动作均已在处理队列中");
    } else {
      toast("扫描完成：全部动作已有简述，本次未消耗模型额度");
    }
    await loadActionDiscovery(card);
  } catch (error) {
    toast(`触发整理失败：${(error && error.message) || "接口未响应"}`);
  }
}

async function rebuildActionDiscovery(card, mode = "fill") {
  if (!card) return;
  try {
    const result = await apiPost("actions/discovery/rebuild", { mode });
    const queued = num(result.queued, 0);
    const label = mode === "force" ? "全部重算：" : "";
    toast(
      queued > 0
        ? `${label}${result.note || `已入队 ${queued} 项`}，将在后台处理`
        : result.note || "当前无需重新排队",
    );
    await loadActionDiscovery(card);
  } catch (error) {
    toast(`提交重算请求失败：${(error && error.message) || "接口未响应"}`);
  }
}

function actionDurationText(action) {
  const seconds = num(action.duration, 0) || num(action.duration_max, 0);
  if (action.category !== "continuous") return "—";
  if (!seconds) return "由模型决定";
  if (seconds % 3600 === 0) return `${seconds / 3600} 小时`;
  if (seconds % 60 === 0) return `${seconds / 60} 分钟`;
  return `${seconds} 秒`;
}

function renderActionTable(list) {
  const body = $("action-table-body");
  if (!body) return;
  body.innerHTML = "";
  if (!list.length) {
    const row = el("tr");
    const cell = el("td", "muted", nonHiddenActions().length ? "当前筛选条件下无匹配动作。" : "暂无动作记录。");
    cell.colSpan = 7;
    row.appendChild(cell);
    body.appendChild(row);
    return;
  }
  list.forEach((action) => {
    const owner = actionOwnerOf(action);
    const row = el("tr");
    if (action.enabled === false) row.classList.add("off");

    const nameCell = el("td", "cell-name", action.name || action.id);
    nameCell.appendChild(el("small", "", action.id));
    row.appendChild(nameCell);

    const kind = el("td");
    kind.appendChild(el("div", "", action.category === "continuous" ? "持续动作" : "瞬间动作"));
    const flags = [
      action.llm_level === "tool" ? "工具型" : action.llm_level === "command" ? "指令型" : "",
      action.builtin ? "内置" : "",
      owner ? "扩展" : "",
    ].filter(Boolean);
    if (flags.length) kind.appendChild(el("small", "muted", flags.join(" · ")));
    row.appendChild(kind);

    row.appendChild(
      el(
        "td",
        "",
        action.scope === "node"
          ? `限定 ${(action.allowed_nodes || []).length} 处地点`
          : owner
            ? actionOwnerTitle(owner)
            : "全局",
      ),
    );

    row.appendChild(el("td", "", actionDurationText(action)));

    const toolNames = actionToolNames(action);
    row.appendChild(el("td", toolNames.length ? "" : "muted", toolNames.join("、") || "—"));

    // 状态列：直接提供拨动开关（扩展动作不可局部停用）
    const stateCell = el("td");
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.className = "action-table-toggle";
    toggle.checked = action.enabled !== false;
    toggle.title = owner
      ? "扩展托管动作请在对应扩展页面启停"
      : action.enabled === false
        ? "当前已停用，点击启用"
        : "当前启用中，点击停用";
    if (owner) {
      toggle.disabled = true;
      toggle.classList.add("disabled");
    }
    toggle.addEventListener("click", (event) => event.stopPropagation());
    toggle.addEventListener("change", () => {
      action.enabled = toggle.checked;
      markDirty();
      renderActionGrid();
    });
    stateCell.appendChild(toggle);
    row.appendChild(stateCell);

    const actionsCell = el("td", "col-actions");
    const box = el("div", "row-actions");
    const edit = el("button", "icon-btn", "✎");
    edit.type = "button";
    edit.title = "编辑";
    edit.addEventListener("click", () => openActionDrawer(action.id));
    const copy = el("button", "icon-btn", "⧉");
    copy.type = "button";
    copy.title = "复制副本";
    copy.addEventListener("click", () => copyAction(action.id));
    const remove = el("button", "icon-btn danger", "🗑");
    remove.type = "button";
    remove.title = owner
      ? "扩展注册的动作无法在此删除"
      : action.builtin
        ? "内置动作不支持删除，请通过开关停用"
        : "删除";
    if (action.builtin || owner) {
      remove.disabled = true;
      remove.classList.add("disabled");
    }
    remove.addEventListener("click", () => deleteAction(action.id));
    box.appendChild(edit);
    box.appendChild(copy);
    box.appendChild(remove);
    actionsCell.appendChild(box);
    row.appendChild(actionsCell);

    row.addEventListener("click", (event) => {
      if (event.target.closest("button, input")) return;
      openActionDrawer(action.id);
    });
    body.appendChild(row);
  });
}

function actionPurposeOf(action) {
  const id = String((action && action.id) || "");
  const map = (ui.status && ui.status.action_purposes) || {};
  const hit = map[id];
  if (hit && hit.label) return hit;
  const own = String((action && action.use_purpose) || "").trim();
  return own ? { purpose: own, label: own, recognized: false } : null;
}

function actionCard(action) {
  const card = el("div", "action-card");
  if (action.enabled === false) card.classList.add("off");
  const owner = actionOwnerOf(action);

  const head = el("div", "card-head");
  const toggle = document.createElement("input");
  toggle.type = "checkbox";
  toggle.checked = action.enabled !== false;
  toggle.title = owner
    ? "扩展托管动作请在对应扩展页面启停"
    : "停用后该动作不再出现在模型可选清单中";
  if (owner) {
    toggle.disabled = true;
    toggle.classList.add("disabled");
  }
  toggle.addEventListener("click", (event) => event.stopPropagation());
  toggle.addEventListener("change", () => {
    action.enabled = toggle.checked;
    markDirty();
    renderActionGrid();
  });
  head.appendChild(toggle);
  head.appendChild(el("span", "card-name", action.name || action.id));

  // 头部只保留最多 2 枚高信息量标签，确保动作名称不被挤压
  if (owner) head.appendChild(el("span", "badge", "扩展"));
  else if (action.builtin) head.appendChild(el("span", "badge", "内置"));

  if (action.llm_level === "tool") head.appendChild(el("span", "badge on", "工具"));
  else if (action.llm_level === "command") head.appendChild(el("span", "badge on", "指令"));
  else if (action.category === "continuous") head.appendChild(el("span", "badge", "持续"));
  card.appendChild(head);

  card.appendChild(el("div", "card-desc", action.description || describeAction(action)));

  const foot = el("div", "card-foot");
  const meta = el("div", "card-meta");
  const purpose = actionPurposeOf(action);
  const scopeText =
    action.scope === "node"
      ? `限定 ${(action.allowed_nodes || []).length} 地`
      : "全局";
  const toolNames = actionToolNames(action);
  const parts = [
    groupOfAction(action),
    purpose ? purpose.label : "",
    scopeText,
    action.category === "continuous" ? actionDurationText(action) : "",
    toolNames.length ? toolNames.join("、") : "",
    owner ? actionOwnerTitle(owner) : "",
  ].filter(Boolean);
  meta.textContent = parts.join(" · ");
  foot.appendChild(meta);

  const tools = el("div", "card-actions");
  const copy = el("button", "icon-btn", "⧉");
  copy.type = "button";
  copy.title = "复制副本";
  copy.addEventListener("click", (event) => {
    event.stopPropagation();
    copyAction(action.id);
  });
  const edit = el("button", "icon-btn", "✎");
  edit.type = "button";
  edit.title = "编辑";
  edit.addEventListener("click", (event) => {
    event.stopPropagation();
    openActionDrawer(action.id);
  });
  const remove = el("button", "icon-btn danger", "🗑");
  remove.type = "button";
  remove.title = owner
    ? "扩展注册的动作无法在此删除"
    : action.builtin
      ? "内置动作不支持删除，请通过开关停用"
      : "删除";
  if (action.builtin || owner) {
    remove.disabled = true;
    remove.classList.add("disabled");
  }
  remove.addEventListener("click", (event) => {
    event.stopPropagation();
    deleteAction(action.id);
  });
  tools.appendChild(copy);
  tools.appendChild(edit);
  tools.appendChild(remove);
  foot.appendChild(tools);
  card.appendChild(foot);

  card.addEventListener("click", () => openActionDrawer(action.id));
  return card;
}

function openActionDrawer(actionId) {
  const action = actions().find((item) => item.id === actionId);
  if (!action) return;
  ui.selectedAction = actionId;
  ui.actionDraftId = actionId;
  ui.actionDraftIsNew = false;
  ui.actionDrawerTab = "basic";
  ui.actionDraft = JSON.parse(JSON.stringify(action));
  $("action-title").textContent = `动作属性：${action.name || action.id}`;
  $("action-drawer").classList.remove("hidden");
  $("drawer-backdrop").classList.remove("hidden");
  renderActionForm();
}

function closeActionDrawer() {
  $("action-drawer").classList.add("hidden");
  $("drawer-backdrop").classList.add("hidden");
  ui.actionDraft = null;
  ui.actionDraftId = "";
  ui.actionDraftIsNew = false;
}

function saveActionDraft() {
  if (!ui.actionDraft) return false;
  const draft = ui.actionDraft;
  draft.id = String(draft.id || "").trim();
  if (!draft.id) {
    toast("动作 ID 不能为空");
    return false;
  }
  const list = actions();
  const isNew = Boolean(ui.actionDraftIsNew);
  const oldId = String(ui.actionDraftId || "");
  const index = isNew ? -1 : list.findIndex((item) => item.id === oldId);
  const duplicated = list.some((item, idx) => item.id === draft.id && idx !== index);
  if (duplicated) {
    toast(`动作 ID「${draft.id}」已存在，请更换标识`);
    return false;
  }
  if (index < 0) {
    list.push(draft);
  } else {
    list[index] = draft;
    if (oldId && oldId !== draft.id) {
      let scheduleUpdated = false;
      schedules().forEach((schedule) => {
        (schedule.action_chain || []).forEach((step) => {
          if (step.type === oldId) {
            step.type = draft.id;
            scheduleUpdated = true;
          }
        });
      });
      if (scheduleUpdated) markDirty("schedules");
    }
  }
  markDirty("world");
  closeActionDrawer();
  renderActionGrid();
  renderMap();
  return true;
}

function copyAction(actionId) {
  const source = actions().find((item) => item.id === actionId);
  if (!source) return;
  let id = `${source.id}_copy`;
  let index = 2;
  while (actions().some((item) => item.id === id)) {
    id = `${source.id}_copy${index++}`;
  }
  const clone = JSON.parse(JSON.stringify(source));
  clone.id = id;
  clone.name = `${source.name || source.id}（副本）`;
  clone.builtin = false;
  clone.created_at = Date.now();
  actions().push(clone);
  markDirty();
  renderActionGrid();
  openActionDrawer(id);
}

async function deleteAction(actionId) {
  const action = actions().find((item) => item.id === actionId);
  if (!action) return;
  if (actionOwnerOf(action)) {
    toast("扩展注册的动作无法在此删除，请前往扩展管理页面操作");
    return;
  }
  if (action.builtin) {
    toast("内置动作不支持删除，请通过卡片或表格中的开关停用");
    return;
  }
  const ok = await confirmDialog({
    title: "确认删除该动作？",
    message:
      `将从动作库中移除「${action.name || action.id}」。` +
      "若仅需临时禁用，关闭状态开关即可，无需删除。",
    confirmText: "确认删除",
    danger: true,
  });
  if (!ok) return;
  ui.config.world.actions = actions().filter((item) => item.id !== actionId);
  if (ui.selectedAction === actionId) ui.selectedAction = "";
  markDirty();
  renderActionGrid();
  renderMap();
}

async function editActionsJson() {
  const json = JSON.stringify(actions(), null, 2);
  openFormDialog({
    title: "编辑动作 JSON",
    hint: "整体替换动作配置列表（需为数组格式，且每条动作均具备唯一 id）。",
    wide: true,
    fields: [{ key: "json", label: "动作列表（JSON 数组）", type: "textarea", value: json, rows: 18 }],
    onSubmit: (values) => {
      let parsed = null;
      try {
        parsed = JSON.parse(values.json || "[]");
      } catch (error) {
        toast(`JSON 格式无效：${error.message}`);
        return false;
      }
      if (!Array.isArray(parsed)) {
        toast("最外层必须为 JSON 数组");
        return false;
      }
      const ids = new Set();
      for (const item of parsed) {
        if (!item || typeof item !== "object" || !String(item.id || "").trim()) {
          toast("每条动作条目均必须包含有效的 id");
          return false;
        }
        const id = String(item.id).trim();
        if (ids.has(id)) {
          toast(`动作 id 重复：${id}`);
          return false;
        }
        ids.add(id);
      }
      ui.config.world.actions = parsed;
      markDirty();
      renderActionGrid();
      renderMap();
      toast(`已更新 ${parsed.length} 项动作配置，请点击右上角「保存」生效`);
      return true;
    },
  });
}

/** 新建动作仅开启草稿抽屉，点击「保存」时才正式写入列表（避免点取消残留空动作）。 */
function addAction() {
  const id = `action_${Date.now().toString(36).slice(-4)}`;
  ui.selectedAction = "";
  ui.actionDraftId = "";
  ui.actionDraftIsNew = true;
  ui.actionDrawerTab = "basic";
  ui.actionDraft = {
    id,
    name: "新动作",
    description: "",
    category: "instant",
    llm_level: "template",
    scope: "global",
    target_type: "none",
    visible: false,
    interruptible: true,
    enabled: true,
    created_at: Date.now(),
    duration_mode: "fixed",
    duration: 600,
    duration_min: 600,
    duration_max: 1800,
    template: "",
    params: {},
    preconditions: {},
    quota: { day: 0, week: 0, month: 0 },
    on_complete: { trigger: "none", effects: {}, effects_per_minute: {} },
    during: {},
  };
  $("action-title").textContent = "新建动作";
  $("action-drawer").classList.remove("hidden");
  $("drawer-backdrop").classList.remove("hidden");
  renderActionForm();
}
