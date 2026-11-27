/* ================================================================== */
/* 动作库                                                              */
/* ================================================================== */

/**
 * 固定参数：填过的参数不再交给模型猜。
 * 主要用来兜底「schema 把参数写成可选、实现却必须要」的第三方工具（例如查天气的 city）。
 */
function fixedParamsEditor(action, toolNames) {
  action.params =
    action.params && typeof action.params === "object" ? action.params : {};
  const wrapper = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "固定参数"));
  title.appendChild(
    tipBox("填上后该参数固定使用此值，不由模型决定。适合「参数写着可选、实现却必须要」的工具。",
    ),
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
    markDirty();
  }
  function draw() {
    list.innerHTML = "";
    rows.forEach((row, index) => {
      const line = el("div", "row-item");
      const nameInput = document.createElement("input");
      nameInput.className = "grow";
      nameInput.placeholder = "参数名，例如 city";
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
      remove.title = "不要这个固定参数";
      remove.addEventListener("click", () => {
        rows.splice(index, 1);
        collect();
        draw();
      });
      line.appendChild(remove);
      list.appendChild(line);
    });
    if (!rows.length) list.appendChild(el("p", "muted", "（没有固定参数）"));
  }
  draw();
  wrapper.appendChild(list);

  const add = el("button", "small ghost", "+ 添加一条固定参数");
  add.type = "button";
  add.addEventListener("click", () => {
    rows.push({ key: "", value: "", spec: {} });
    draw();
  });
  wrapper.appendChild(add);
  return wrapper;
}

function renderActionForm() {
  const form = $("action-form");
  form.innerHTML = "";
  const action = ui.actionDraft;
  if (!action) {
    form.appendChild(el("p", "muted", "点动作卡片打开编辑。"));
    return;
  }
  action.params = action.params || {};
  action.preconditions = action.preconditions || {};
  action.during = action.during || {};
  action.on_complete = action.on_complete || {};
  action.on_complete.effects = action.on_complete.effects || {};
  action.on_complete.effects_per_minute = action.on_complete.effects_per_minute || {};
  const isContinuous = action.category === "continuous";
  const isTool = action.llm_level === "tool";
  const isCommand = action.llm_level === "command";
  const isNodeScoped = action.scope === "node";

  form.appendChild(
    inputField("动作 ID", action.id, (value) => {
      action.id = value.trim();
    }, { hint: "内部标识，日程和大模型都按它引用动作。建议用英文，例如 sleep、search_web。" }),
  );
  form.appendChild(
    inputField("名称", action.name || "", (value) => (action.name = value), {
      hint: "给她看的中文名，会出现在「你可以执行的动作」列表里。",
    }),
  );
  form.appendChild(
    textareaField("说明", action.description || "", (value) => (action.description = value), {
      hint: "一句话说明这个动作是干什么的。这段文字会直接给大模型看，写得越清楚她越不容易用错。",
      // 内置动作有出厂说明：改乱了可以一键还原（只还原这一栏，不动其它配置）
      onRestore: action.builtin
        ? () => ((ui.defaults.actions || {})[action.id] || {}).description || ""
        : null,
    }),
  );
  const knownGroups = Array.from(
    new Set(actions().map((item) => groupOfAction(item))),
  ).sort();
  form.appendChild(
    comboField("分组", action.group || "", knownGroups, (value) => (action.group = value.trim()), {
      hint:
        "动作库里的归类，名称自定（下拉里是已有分组，也可以直接写新名称）。" +
        "留空就按用途自动归类。",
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
      { hint: "决定这个动作是「立刻完成」还是「占用一段时间」。" },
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
      { hint: "决定这个动作要不要调用大模型，以及要不要调用工具。" },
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
      { hint: "「全局」= 任何地点都能做；「仅特定地点」= 这个动作属于指定地点，她想去就会被带过去再做。" },
    ),
  );
  form.appendChild(
    pillsField(
      "提示词里怎么写它",
      action.desc_mode === "brief" ? "brief" : "full",
      [
        { key: "full", label: "带说明", hint: "在动作清单里写出这条描述（默认）。" },
        {
          key: "brief",
          label: "只写名字",
          hint: "只写「id（名称）」：含义一看就懂的动作（点头、抱抱、亲亲）用这个，可节省提示词。",
        },
      ],
      (value) => {
        action.desc_mode = value;
        renderActionForm();
      },
      { hint: "工具型 / 时长自定 / 只有这个地点才能做：这些标记不受影响。" },
    ),
  );
  form.appendChild(
    pillsField(
      "事件中可调用",
      action.event_usable || "auto",
      EVENT_USABLE_MODES,
      (value) => {
        action.event_usable = value;
        // 药丸的选中态是我们自己画的：不重绘就看不到点了哪一项
        renderActionForm();
      },
      {
        hint: "她遇上事时能否为那件事调用这个动作。默认跟随规则：工具 / 指令型可用；也可强制允许或强制禁止。",
      },
    ),
  );
  action.quota = action.quota || { day: 0, week: 0, month: 0 };
  form.appendChild(
    inputField(
      "亲密程度",
      action.intimacy === null || action.intimacy === undefined ? "" : action.intimacy,
      (value) => {
        const text = String(value ?? "").trim();
        action.intimacy = text === "" ? null : num(text, 0);
      },
      {
        hint: "这一步算多亲密的肢体接触（0~1）：做完按它满足「欲求」。留空 = 自动判断。",
        type: "number",
        min: "0",
        max: "1",
        step: "0.1",
        placeholder:
          action.intimacy_effective > 0
            ? `自动（${action.intimacy_effective}）`
            : "自动（不算）",
      },
    ),
  );
  [
    ["day", "每天最多几次"],
    ["week", "每周最多几次"],
    ["month", "每月最多几次"],
  ].forEach(([key, label]) => {
    form.appendChild(
      inputField(
        label,
        num(action.quota[key], 0),
        (value) => (action.quota[key] = num(value, 0)),
        {
          hint: "超出后该动作不写进提示词，排到也会跳过。0 = 不限制；生图类默认每天 5 次、录视频 2 次。",
          type: "number",
          min: "0",
          max: "999",
          step: "1",
        },
      ),
    );
  });
  // 把结果记进状态槽：别的插件的状态（今日穿搭、背包…）就不会说完就忘
  form.appendChild(
    inputField(
      "结果记进状态槽",
      action.state_slot || "",
      (value) => {
        action.state_slot = value.trim();
        renderActionForm();
      },
      {
        hint: "填一个槽名（例如 outfit）就把这个动作的结果存下来，之后每轮提示词都带着；留空 = 不记。",
        placeholder: "outfit",
      },
    ),
  );
  if (action.state_slot) {
    form.appendChild(
      inputField(
        "状态槽的称呼",
        action.state_label || "",
        (value) => (action.state_label = value.trim()),
        { hint: "提示词里怎么叫它，例如「今日穿搭」。留空就用槽名。", placeholder: "今日穿搭" },
      ),
    );
    form.appendChild(
      inputField(
        "状态槽有效期（分钟）",
        num(action.state_ttl_minutes, 0),
        (value) => (action.state_ttl_minutes = num(value, 0)),
        {
          hint: "过期后不再写进提示词。0 = 不过期；「今日穿搭」这类可以填 720（半天）。",
          type: "number",
          min: "0",
          step: "10",
        },
      ),
    );
    form.appendChild(
      checkboxField(
        "用打杂模型压成一句话再存",
        action.state_summarize === true,
        (value) => (action.state_summarize = value),
        { hint: "返回是一大段时压一下更省上下文；返回本来就短就不用开。" },
      ),
    );
  }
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
          hint: "这个动作只在这些地点可用。",
          empty: "点击选择地点…",
          renderChips: true,
        },
      ),
    );
  }
  form.appendChild(
    pillsField(
      "目标",
      action.target_type || "none",
      TARGET_TYPES,
      (value) => {
        action.target_type = value;
        renderActionForm();
      },
      { hint: "动作指向谁。指向人的动作会以动作描述的形式发到群里。" },
    ),
  );

  if (isContinuous) {
    const durationBox = el("div", "subsection");
    const durationTitle = el("div", "sub-title");
    durationTitle.appendChild(el("span", "", "持续时间"));
    durationTitle.appendChild(
      tipBox("持续动作要占用多久。可以固定，也可以交给大模型在区间内自己决定（例如小睡多久）。"),
    );
    durationBox.appendChild(durationTitle);
    durationBox.appendChild(
      pillsField(
        "时长由谁决定",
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
        timeField("最短", action.duration_min || 600, (value) => (action.duration_min = value), {
          hint: "大模型给的时长不会短于这个值。",
        }),
      );
      durationBox.appendChild(
        timeField("最长", action.duration_max || 1800, (value) => (action.duration_max = value), {
          hint: "大模型给的时长不会超过这个值，防止她「睡一整天」。",
        }),
      );
    } else {
      durationBox.appendChild(
        timeField("固定时长", action.duration || 600, (value) => (action.duration = value), {
          hint: "每次执行都用这个时长。",
        }),
      );
    }
    durationBox.appendChild(
      inputField(
        "执行期间状态标识",
        action.during.state || "",
        (value) => (action.during.state = value.trim()),
        {
          hint:
            "执行期间她的状态会变成这个标识，会影响群名片文案与状态判断（例如 sleeping、reading）。可留空。",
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
          hint: "她做这个动作时群名片显示的文字（例如「做饭中」）。留空则用「状态 → 文案」的兜底映射。",
          placeholder: "例如 做饭中",
        },
      ),
    );
    form.appendChild(durationBox);
  }

  if (action.llm_level === "template") {
    form.appendChild(
      inputField("模板文案", action.template || "", (value) => (action.template = value), {
        hint: "不调大模型时直接发到群里的固定文案。占位符：{bot}=她自己、{user}=目标群友、{node}=当前地点。",
        placeholder: "例如：（伸了个懒腰）",
      }),
    );
  }

  if (isTool) {
    const toolBox = el("div", "subsection");
    const toolTitle = el("div", "sub-title");
    toolTitle.appendChild(el("span", "", "工具设置"));
    toolTitle.appendChild(
      tipBox("参数由工具自己定义。她只需说明想干什么，插件用辅助模型补全，不必手写或配默认值。",
      ),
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
          hint: "直接调用 = 把工具结果交回给她说一句；联网检索 = 多条查询词 → 证据 → 可选读正文 → 不够补查。",
        },
      ),
    );
    const currentTools = Array.isArray(action.tool_names) && action.tool_names.length
      ? action.tool_names.slice()
      : action.tool_name
        ? [action.tool_name]
        : [];
    toolBox.appendChild(
      pickerField(
        "使用的工具",
        currentTools,
        toolItems(),
        (chosen) => {
          action.tool_names = chosen;
          action.tool_name = chosen[0] || "";
          renderActionForm();
        },
        {
          hint: "必须选一个 AstrBot 里已注册的工具，没选则跳过。选多个时按顺序调用、结果合并；参数由辅助模型补全。",
          empty: "点击选择工具…",
          renderChips: true,
        },
      ),
    );
    toolBox.appendChild(
      pillsField(
        "工具用法",
        action.tool_mode || "sequence",
        TOOL_MODES,
        (value) => {
          action.tool_mode = value;
          renderActionForm();
        },
        {
          hint: "多工具的用法：按顺序都调 = 全调并合并；依次尝试 = 只用一个、失败换下一个；智能选择 = 辅助模型挑一个。",
        },
      ),
    );
    const paramBox = el("div", "subsection");
    paramBox.appendChild(el("div", "sub-title", "工具自带参数（只读）"));
    if (!currentTools.length) {
      paramBox.appendChild(el("p", "hint", "（选择工具后显示它的参数）"));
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
            ? "参数由「联网搜索」里的全局配置决定。"
            : tool
              ? tool.param_text || "（这个工具不需要参数）"
              : "（没找到这个工具）",
        ),
      );
    });
    const toolName = currentTools[0] || "";
    const tool = ui.tools.find((item) => item.name === toolName);
    toolBox.appendChild(paramBox);
    toolBox.appendChild(fixedParamsEditor(action, currentTools));

    // 工具型动作最容易踩的坑，直接在表单里点出来
    const missingTools = currentTools.filter(
      (name) => name !== GLOBAL_SEARCH_TOOL && !ui.tools.some((item) => item.name === name),
    );
    if (action.enabled === false) {
      // 动作已停用，运行时不会跑，不用提示它缺工具
    } else if (!currentTools.length) {
      toolBox.appendChild(
        el(
          "p",
          "warn-line",
          "⚠ 这是工具型动作，但还没选工具。没有工具的这一步会被直接跳过（日志里会写明原因）。",
        ),
      );
    } else if (usesGlobalSearch(action) && !effectiveSearchTools().length) {
      toolBox.appendChild(
        el(
          "p",
          "warn-line",
          `⚠ 这个动作写着「${GLOBAL_SEARCH_LABEL}」，但联网搜索里还没配工具，这一步会被跳过。`,
        ),
      );
    } else if (missingTools.length) {
      toolBox.appendChild(
        el(
          "p",
          "warn-line",
          `⚠ AstrBot 里现在没有这些工具：${missingTools.join("、")}。这一步会被跳过，请重新选。`,
        ),
      );
    }

    if ((action.tool_flow || "simple") === "search") {
      // 用户 m10393：联网搜索不再让用户在每个动作上配一遍——工具、档位、条数都搬到
      // 全局设置 → 高级功能 → 联网搜索（一份配置管所有地点）。这里只留一句指路。
      toolBox.appendChild(
        el(
          "p",
          "hint",
          "联网检索的参数统一在 全局设置 → 高级功能 → 联网搜索 里改；动作上不再单独配。",
        ),
      );
    }
    form.appendChild(toolBox);
  }

  if (isCommand) {
    const commandBox = el("div", "subsection");
    const commandTitle = el("div", "sub-title");
    commandTitle.appendChild(el("span", "", "指令设置"));
    commandTitle.appendChild(
      tipBox(
        "她会把「想干什么」交给辅助模型拼成一条指令，再由插件交给对应插件执行，" +
          "然后把那条指令返回的内容交回给她说一句。",
      ),
    );
    commandBox.appendChild(commandTitle);
    commandBox.appendChild(
      inputField(
        "要触发的指令",
        action.trigger_command || "",
        (value) => (action.trigger_command = value.trim().replace(/^\//, "")),
        {
          hint: "别的插件注册的指令名（不用写斜杠），例如 天气、查成分。运行时拼成 /指令 参数 交给它。",
          placeholder: "例如 天气",
        },
      ),
    );
    commandBox.appendChild(
      textareaField(
        "这条指令的参数说明（给模型看）",
        action.trigger_hint || "",
        (value) => (action.trigger_hint = value),
        {
          hint: "写清这条指令要什么参数、怎么给（例如「city：城市名」）。辅助模型只依据这里和她的意图拼参数。",
          rows: 3,
        },
      ),
    );
    if (!(action.trigger_command || "").trim()) {
      commandBox.appendChild(
        el("p", "warn-line", "⚠ 还没填要触发的指令，这个动作运行时会直接跳过。"),
      );
    }
    form.appendChild(commandBox);
  }

  form.appendChild(
    effectsEditor(
      "完成时一次性效果",
      "动作做完立刻生效的数值变化，例如「抱抱 +0.28 心潮」。设值（=）会直接覆盖当前值。",
      action.on_complete.effects,
      (effects) => {
        action.on_complete.effects = effects;
      },
    ),
  );

  if (isContinuous) {
    form.appendChild(
      effectsEditor(
        "每持续 1 分钟的效果",
        "按实际持续时间累加。例如小睡写「精力 增加 0.002」，大模型决定睡 30 分钟就加 0.06，睡 60 分钟就加 0.12。",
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
  triggerTitle.appendChild(el("span", "", "完成后"));
  triggerTitle.appendChild(
    tipBox(
      "动作结束后做什么：默认不额外开口；「接着说一句」让大模型把结果讲成人话。" +
        "工具型动作还受全局「工具结果回话」影响。",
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
        "续说时的提示",
        action.on_complete.prompt_hint || "",
        (value) => (action.on_complete.prompt_hint = value),
        { hint: "告诉大模型怎么处理结果，例如「把搜索结果转成你的见闻，用第一人称」。", rows: 3 },
      ),
    );
  }
  if (action.on_complete.trigger === "schedule") {
    triggerBox.appendChild(
      pickerField(
        "接着执行哪个日程",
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
        { multi: false, hint: "动作完成后立刻执行这个日程里的动作链。", empty: "点击选择日程…" },
      ),
    );
  }
  form.appendChild(triggerBox);

  const advanced = document.createElement("details");
  advanced.className = "raw-json";
  advanced.appendChild(el("summary", "", "高级：前置条件与其它设置"));
  const advancedBody = el("div", "form");
  advancedBody.appendChild(
    pickerField(
      "不允许在这些状态下执行",
      action.preconditions.not_state || [],
      STATES.map((item) => ({ id: item.key, name: item.label, desc: item.key })),
      (chosen) => {
        action.preconditions.not_state = chosen;
        renderActionForm();
      },
      { hint: "例如「睡觉中不要做这个动作」。", empty: "（不限制）" },
    ),
  );
  advancedBody.appendChild(
    inputField(
      "最低精力要求",
      action.preconditions.min_energy ?? "",
      (value) => {
        action.preconditions.min_energy = value === "" ? null : num(value, 0);
      },
      { hint: "精力低于这个值时不允许执行（0~1，留空表示不限制）。", type: "number", step: "0.05" },
    ),
  );
  advancedBody.appendChild(
    inputField("优先级", num(action.priority, 5), (value) => (action.priority = num(value, 5)), {
      hint: "数字越大越优先。日程里同时到点时按这个排序。",
      type: "number",
    }),
  );
  advancedBody.appendChild(
    checkboxField(
      "动作会发到群里",
      action.visible !== false,
      (value) => (action.visible = value),
      {
        hint: "关闭表示静默执行（换位置、发呆等）。「单轮」动作例外：目标为群或群友时，生成的话一定发出去。",
      },
    ),
  );
  advancedBody.appendChild(
    checkboxField(
      "可以被打断",
      action.interruptible !== false,
      (value) => (action.interruptible = value),
      { hint: "开着时用户说话可以打断她正在做的事（例如把她叫醒）。" },
    ),
  );
  advanced.appendChild(advancedBody);
  form.appendChild(advanced);
}

/* ---------------- 动作库：卡片网格 + 右侧编辑抽屉 ---------------- */

const ACTION_GROUPS = {
  builtin: "内置",
  interact: "互动",
  express: "表达",
  life: "生活",
  tool: "工具",
  custom: "自定义 / 其它",
};

/** 动作的分组标签：用户可以自己写 `group`，没写就按用途猜一个。 */
function groupOfAction(action) {
  const custom = String(action.group || "").trim();
  if (custom) return custom;
  // 内置动作单独一组：它们不能被删除，放在一起好管理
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

/** 这个动作是哪个扩展带来的（不是扩展动作就返回空串）。 */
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

/** 由系统自己维护、不给用户在动作库里配的动作（用户 m10393）。 */
const HIDDEN_ACTION_IDS = new Set(["search_web", "read_web_page"]);

function visibleActions() {
  const keyword = String(($("action-search") || {}).value || "").trim().toLowerCase();
  const picked = String(ui.actionGroup || "");
  return actions().filter((action) => {
    if (HIDDEN_ACTION_IDS.has(String(action.id || ""))) return false;
    const owner = actionOwnerOf(action);
    if (picked.startsWith("ext:")) {
      if (owner !== picked.slice(4)) return false;
    } else if (picked.startsWith("group:")) {
      // 原版那一半按分组筛；扩展带来的动作归它自己的那一组
      if (owner || groupOfAction(action) !== picked.slice(6)) return false;
    }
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

/** 左侧分组菜单：上半是原版动作，下半是各扩展带来的动作（没装扩展就没有下半截）。 */
function renderActionMenu() {
  const box = $("action-menu");
  if (!box) return;
  box.innerHTML = "";
  const list = actions().filter((action) => !HIDDEN_ACTION_IDS.has(String(action.id || "")));
  const originals = list.filter((action) => !actionOwnerOf(action));
  const counts = new Map();
  originals.forEach((action) => {
    const group = groupOfAction(action);
    counts.set(group, (counts.get(group) || 0) + 1);
  });
  box.appendChild(el("div", "menu-title", "原版动作"));
  box.appendChild(actionMenuItem("", "全部", originals.length));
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
  box.appendChild(el("div", "menu-title", "扩展动作"));
  extItems.forEach((item) => {
    box.appendChild(actionMenuItem(`ext:${item.name}`, item.title, item.count));
  });
}

function actionMenuItem(key, label, count) {
  const button = el("button", "action-menu-item", "");
  button.type = "button";
  if (String(ui.actionGroup || "") === key) button.classList.add("active");
  button.appendChild(el("span", "grow", label));
  button.appendChild(el("span", "muted", String(count)));
  button.addEventListener("click", () => {
    ui.actionGroup = key;
    renderActionGrid();
  });
  return button;
}

function renderActionGrid() {
  renderActionMenu();
  ensureActionDiscovery();
  const grid = $("action-grid");
  grid.innerHTML = "";
  // 内置动作排最前（引擎专用，先让用户看到）；其余按加入时间倒序，没时间的保持原顺序。
  const list = visibleActions().slice().sort((a, b) => {
    const aBuiltin = a.builtin ? 1 : 0;
    const bBuiltin = b.builtin ? 1 : 0;
    if (aBuiltin !== bBuiltin) return bBuiltin - aBuiltin;
    return num(b.created_at, 0) - num(a.created_at, 0);
  });
  $("action-count").textContent = `共 ${actions().length} 个动作，当前显示 ${list.length} 个`;
  if (!list.length) {
    grid.appendChild(el("p", "muted", actions().length ? "没有匹配的动作。" : "还没有动作。"));
    renderActionTable([]);
    applyActionView();
    return;
  }
  list.forEach((action) => grid.appendChild(actionCard(action)));
  renderActionTable(list);
  applyActionView();
}

/* ---------------- 动作库：表格视图（和卡片看的是同一份数据） ---------------- */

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
    /* 记不住就记不住，不影响用 */
  }
}

/* ---------------- 动作说明整理：只读摘要 + 预览 + 排队 ---------------- */

/**
 * 动作说明整理的入口（挂在动作库顶上）。
 *
 * 三件事都**不改世界配置**：「开始整理」只是把动作排进后台队列，真正的说明由后台慢慢写。
 * 所以这里既不走「保存」，也不弹确认框——把它接进保存流程会让"看一眼摘要"变成一次写盘。
 */
function actionDiscoveryCard() {
  const card = el("div", "card action-discovery");
  card.appendChild(el("h2", "", "动作说明整理"));
  card.appendChild(
    el(
      "p",
      "hint",
      "她每一轮看到的动作清单里，每条只有一句话。这一句话由后台整理生成：" +
        "不占回复时间，也不影响动作本身能不能用。",
    ),
  );
  // 用户 m29086：讲清这个功能是干啥的、为什么要有、什么时候需要点。
  const explain = document.createElement("details");
  explain.dataset.role = "explain";
  const explainHead = document.createElement("summary");
  explainHead.textContent = "这是做什么的？为什么要有？要点吗？";
  explain.appendChild(explainHead);
  explain.appendChild(
    el(
      "p",
      "muted",
      "她做决定时，提示词里会列出「此刻能做的事」。每条动作原本只有一个名字（例如「蹭一蹭」），" +
        "名字看不出「什么时候值得做、做了会怎样」。整理就是让辅助模型对着动作的设定，补出一句像人话的说明" +
        "（比如「靠过去蹭一蹭，撒娇或者求安慰的时候用」），她挑动作时更准。",
    ),
  );
  explain.appendChild(
    el(
      "p",
      "muted",
      "为什么要有：不整理她也照样能做那些动作，只是清单里全是人名一样的短词，容易挑错、容易冷场。" +
        "整理是一次性的后台活，写完就存下来，不会每轮重写。",
    ),
  );
  explain.appendChild(
    el(
      "p",
      "muted",
      "无需手动点击——她自己会整理（睡着时每 5 分钟扫一次、醒着每小时一次，" +
        "只排还缺说明的动作，全都有说明就跳过）。只有两种情况值得手动点：" +
        "① 刚加了一批动作、想马上看到整理好的说明；② 改了动作设定之后想让说明跟着更新" +
        "（这时用「全部重算」）。「现在整理一次」只是替你按下扫描，没缺的就不会白花模型调用。",
    ),
  );
  // 默认折叠（details 自己就是折叠的），别用 hidden 把它藏死——用户 m29086 的第三问
  // 就是"要在页面讲明白这是干啥的"，藏在点不开的地方等于没写。
  card.appendChild(explain);
  const summary = el("p", "muted", "正在读取…");
  summary.dataset.role = "summary";
  card.appendChild(summary);
  // 自动整理的状态一行（用户 m29086：让它自己整理这件事要看得见）
  const autoLine = el("p", "muted auto-tidy");
  autoLine.dataset.role = "auto-tidy";
  card.appendChild(autoLine);
  const toolbar = el("div", "toolbar");
  const previewButton = document.createElement("button");
  previewButton.type = "button";
  previewButton.textContent = "看要整理哪些";
  previewButton.title = "列出还缺说明的动作，以及代码现在能算出来的那句话";
  const tidyButton = document.createElement("button");
  tidyButton.type = "button";
  tidyButton.textContent = "现在整理一次";
  tidyButton.title = "立刻扫一遍：只把还缺说明的动作排进后台队列";
  const rebuildButton = document.createElement("button");
  rebuildButton.type = "button";
  rebuildButton.textContent = "开始整理";
  rebuildButton.title = "把这些动作排进后台队列，由辅助模型慢慢写";
  const refreshButton = document.createElement("button");
  refreshButton.type = "button";
  refreshButton.textContent = "刷新";
  refreshButton.title = "重新读取当前的整理进度";
  // 补缺只排"还没有简述"的；全部重算连已经整理好的也再跑一遍（P0-2：按钮叫什么就做什么）
  const forceButton = document.createElement("button");
  forceButton.type = "button";
  forceButton.textContent = "全部重算";
  forceButton.title = "已经整理好的也重新写一遍（会多花模型调用）";
  toolbar.appendChild(previewButton);
  toolbar.appendChild(tidyButton);
  toolbar.appendChild(rebuildButton);
  toolbar.appendChild(forceButton);
  toolbar.appendChild(refreshButton);
  card.appendChild(toolbar);
  const detail = document.createElement("details");
  detail.dataset.role = "detail";
  const detailHead = document.createElement("summary");
  detailHead.textContent = "明细";
  detail.appendChild(detailHead);
  const rows = el("div", "rows");
  rows.dataset.role = "rows";
  detail.appendChild(rows);
  detail.classList.add("hidden");
  card.appendChild(detail);
  previewButton.addEventListener("click", () => previewActionDiscovery(card));
  tidyButton.addEventListener("click", () => tidyActionDiscovery(card));
  rebuildButton.addEventListener("click", () => rebuildActionDiscovery(card, "fill"));
  forceButton.addEventListener("click", () => rebuildActionDiscovery(card, "force"));
  refreshButton.addEventListener("click", () => loadActionDiscovery(card));
  return card;
}

/** 动作库渲染时确保这张卡片在场；只在第一次真的去读一次进度。 */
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
    return "自动整理没开着：整理要用「打杂 / 睡眠整理」那个模型，" +
      "在「运行与模型」里配好之后她会自己整理（不用点）。";
  }
  const asleep = auto.sleeping === true;
  const every = asleep ? "她睡着，每 5 分钟扫一次" : "她醒着，每小时扫一次";
  const bits = [every];
  const age = num(auto.last_age, -1);
  const note = String(auto.note || "").trim();
  if (age >= 0) bits.push(`上次扫描 ${agoText(age)}`);
  if (note) {
    // 引擎自己会把这一扫的结果说清楚（排了几个 / 剩下的都是扩展动作 / 全都整理过了）。
    // 页面别再按数字猜一遍——猜出来的话和引擎的判断迟早对不上。
    bits.push(note);
  } else if (num(auto.missing, 0) > 0) {
    bits.push(`还缺 ${num(auto.missing, 0)} 个`);
  } else if (age >= 0) {
    bits.push("没有缺说明的动作，扫完就跳过");
  } else {
    bits.push("还没扫过，下一拍就会看一次");
  }
  return bits.join("；");
}

async function loadActionDiscovery(card) {
  if (!card) return;
  actionDiscoverySetSummary(card, "正在读取…");
  try {
    const report = await apiGet("actions/discovery");
    const missing = num(report.missing_count, (report.missing || []).length);
    const total = num(report.total, 0);
    const pending = num((report.queue || {}).pending, 0);
    const parts = [];
    if (!total) {
      parts.push("还没有任何动作");
    } else if (missing > 0) {
      parts.push(`${missing} 个动作还没有简述（共 ${total} 个）`);
    } else {
      parts.push(`全部 ${total} 个动作都有简述了`);
    }
    // P0-2：来源与停用分开说——"配置里 76 个、这里 73 个"的差额就在这一句里
    const sources = report.sources || {};
    const named = [
      ["world", "自己配的"],
      ["builtin", "内置"],
      ["extension", "扩展"],
      ["runtime", "运行时"],
    ]
      .map(([key, label]) => (num(sources[key], 0) ? `${label} ${num(sources[key], 0)}` : ""))
      .filter(Boolean);
    if (named.length) parts.push(`按来源：${named.join(" · ")}`);
    const disabled = num(report.disabled, 0);
    if (disabled > 0) parts.push(`停用 ${disabled} 个不算在内`);
    if (num(report.unsupported_or_readonly, 0) > 0) {
      parts.push(`${num(report.unsupported_or_readonly, 0)} 个是扩展提供的（只读，用派生存储）`);
    }
    if (pending > 0) parts.push(`后台还有 ${pending} 个在排队`);
    // 后端那句 note 与上面这行说的是同一件事（"N 个动作还没有简述"），**不重复说第二遍**
    // —— 只在数字算不出来、或者还有一句别的话（例如全都整理好了）时才用它兜底。
    const note = String(report.note || "").trim();
    const counted = total > 0 && /还没有简述|都有简述/.test(parts[0] || "");
    if (note && !counted) parts.push(note);
    actionDiscoverySetSummary(card, parts.join("；"));
    if ((report.queue || {}).last_error) {
      const parts2 = actionDiscoveryParts(card);
      if (parts2.summary) {
        parts2.summary.textContent += `（上一次整理没成功：${report.queue.last_error}）`;
      }
    }
    const autoLine = card.querySelector('[data-role="auto-tidy"]');
    if (autoLine) autoLine.textContent = `自动整理：${actionDiscoveryAutoText(report)}`;
  } catch (error) {
    actionDiscoverySetSummary(
      card,
      `读不到整理进度：${(error && error.message) || "接口没有响应"}`,
    );
  }
}

function actionDiscoveryPreviewRow(row) {
  const line = el("div", "row-item");
  const head = el("div", "grow");
  head.appendChild(el("strong", "", `${row.name || row.id || "（没有名字）"}（${row.id || ""}）`));
  line.appendChild(head);
  const body = el("div", "grow");
  const before = String(row.before_summary || "").trim();
  body.appendChild(el("div", "", `现在的那句：${before || "（还没有）"}`));
  const after = String(row.after_summary || "").trim();
  body.appendChild(
    el("div", "", `整理后大概会变成：${after || "（要等模型写出来才知道）"}`),
  );
  if (row.reason) body.appendChild(el("div", "muted", `原因：${row.reason}`));
  if (row.needs_expand) {
    body.appendChild(el("div", "muted", "这条的完整说明要展开才能看清，整理后会短一些。"));
  }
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
      if (parts.rows) parts.rows.appendChild(el("p", "muted", "没有需要整理的动作。"));
      if (parts.detail) parts.detail.open = true;
      return;
    }
    rows.forEach((row) => {
      if (parts.rows) parts.rows.appendChild(actionDiscoveryPreviewRow(row));
    });
    if (parts.detail) {
      const head = parts.detail.querySelector("summary");
      if (head) head.textContent = `明细（${rows.length} 条）`;
      parts.detail.open = true;
    }
  } catch (error) {
    if (parts.detail) parts.detail.classList.remove("hidden");
    if (parts.rows) {
      parts.rows.appendChild(
        el("p", "muted", `看不了要整理哪些：${(error && error.message) || "接口没有响应"}`),
      );
    }
  }
}

async function tidyActionDiscovery(card) {
  if (!card) return;
  try {
    const result = await apiPost("actions/discovery/tidy", {});
    if (result && result.ok === false) {
      toast(`扫不动：${result.error || "接口没有响应"}`);
      return;
    }
    const queued = num(result.queued, 0);
    if (queued > 0) {
      toast(`${result.note || `排上 ${queued} 个`}，后台慢慢做`);
    } else if (num(result.missing, 0) > 0) {
      toast(result.note || "缺说明的动作都已经在队列里了");
    } else {
      toast("扫完了：所有动作都有说明，这次一个都没排（也没花模型调用）");
    }
    await loadActionDiscovery(card);
  } catch (error) {
    toast(`扫不动：${(error && error.message) || "接口没有响应"}`);
  }
}

async function rebuildActionDiscovery(card, mode = "fill") {
  if (!card) return;
  try {
    // fill = 补缺（默认）；force = 连已整理好的也重算
    const result = await apiPost("actions/discovery/rebuild", { mode });
    const queued = num(result.queued, 0);
    const label = mode === "force" ? "全部重算：" : "";
    toast(
      queued > 0
        ? `${label}${result.note || `排上 ${queued} 个`}，后台慢慢做`
        : result.note || "没有需要重排的动作",
    );
    await loadActionDiscovery(card);
  } catch (error) {
    toast(`排不进队列：${(error && error.message) || "接口没有响应"}`);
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
    const cell = el("td", "muted", actions().length ? "没有匹配的动作。" : "还没有动作。");
    cell.colSpan = 7;
    row.appendChild(cell);
    body.appendChild(row);
    return;
  }
  list.forEach((action) => {
    const owner = actionOwnerOf(action);
    const row = el("tr");
    if (action.enabled === false) row.classList.add("off");

    // 动作名 + id
    const nameCell = el("td", "cell-name", action.name || action.id);
    nameCell.appendChild(el("small", "", action.id));
    row.appendChild(nameCell);

    // 类别：把卡片上那几个 badge 平铺成两小行
    const kind = el("td");
    kind.appendChild(el("div", "", action.category === "continuous" ? "持续动作" : "瞬间动作"));
    const flags = [
      action.llm_level === "tool" ? "工具型" : "",
      action.builtin ? "内置" : "",
      owner ? "扩展" : "",
    ].filter(Boolean);
    if (flags.length) kind.appendChild(el("small", "muted", flags.join(" · ")));
    row.appendChild(kind);

    // 范围
    row.appendChild(
      el(
        "td",
        "",
        action.scope === "node"
          ? `限定 ${(action.allowed_nodes || []).length} 个地点`
          : owner
            ? `来自 ${actionOwnerTitle(owner)}`
            : "全局",
      ),
    );

    row.appendChild(el("td", "", actionDurationText(action)));

    const toolNames = actionToolNames(action);
    row.appendChild(el("td", toolNames.length ? "" : "muted", toolNames.join("、") || "—"));

    const stateCell = el("td");
    stateCell.appendChild(
      action.enabled === false
        ? el("span", "badge off", "已停用")
        : el("span", "badge on", "启用中"),
    );
    row.appendChild(stateCell);

    // 操作：和卡片右下角是同一组按钮
    const actionsCell = el("td", "col-actions");
    const box = el("div", "row-actions");
    const edit = el("button", "icon-btn", "✎");
    edit.type = "button";
    edit.title = "编辑";
    edit.addEventListener("click", () => openActionDrawer(action.id));
    const copy = el("button", "icon-btn", "⧉");
    copy.type = "button";
    copy.title = "复制这个动作";
    copy.addEventListener("click", () => copyAction(action.id));
    const remove = el("button", "icon-btn danger", "🗑");
    remove.type = "button";
    remove.title = owner
      ? "扩展带来的动作不能删（卸掉扩展就没了）"
      : action.builtin
        ? "内置动作只能停用、不能删除"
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
      if (event.target.closest("button")) return;
      openActionDrawer(action.id);
    });
    body.appendChild(row);
  });
}

/** 这条动作属于哪个用途（后端算好的那份；离线时退回它自己写的 use_purpose）。 */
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
  // 扩展带来的动作由扩展自己在它的设置里管：这里不给删、也不给停用，
  // 不然"停用了"下次加载又冒出来，用户会以为开关坏了。
  const owner = actionOwnerOf(action);

  const head = el("div", "card-head");
  const toggle = document.createElement("input");
  toggle.type = "checkbox";
  toggle.checked = action.enabled !== false;
  toggle.title = owner
    ? "扩展带来的动作：开关在扩展自己的那一页"
    : "停用后等于她根本没有这个动作";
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
  if (action.category === "continuous") head.appendChild(el("span", "badge", "持续"));
  if (action.llm_level === "tool") head.appendChild(el("span", "badge", "工具"));
  if (action.builtin) head.appendChild(el("span", "badge", "内置"));
  if (owner) head.appendChild(el("span", "badge", "扩展"));
  // 用途小牌（P0-5）：和提示词里的分组是同一个分类器算出来的，两边看到的一致
  const purpose = actionPurposeOf(action);
  if (purpose) head.appendChild(el("span", "badge purpose", purpose.label));
  card.appendChild(head);

  const meta = el("div", "card-meta");
  meta.appendChild(el("span", "", groupOfAction(action)));
  if (owner) meta.appendChild(el("span", "", `来自扩展：${actionOwnerTitle(owner)}`));
  meta.appendChild(
    el(
      "span",
      "",
      action.scope === "node"
        ? `限定 ${(action.allowed_nodes || []).length} 个地点`
        : "全局",
    ),
  );
  const toolNames = actionToolNames(action);
  if (toolNames.length) meta.appendChild(el("span", "", `工具：${toolNames.join("、")}`));
  if (action.enabled === false) meta.appendChild(el("span", "badge", "已停用"));
  card.appendChild(meta);
  card.appendChild(el("div", "card-desc", action.description || describeAction(action)));

  const tools = el("div", "card-actions");
  const copy = el("button", "icon-btn", "⧉");
  copy.type = "button";
  copy.title = "复制这个动作";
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
    ? "扩展带来的动作不能删（卸掉扩展就没了）"
    : action.builtin
      ? "内置动作只能停用、不能删除（关掉左上角的开关即可）"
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
  card.appendChild(tools);

  card.addEventListener("click", () => openActionDrawer(action.id));
  return card;
}

function openActionDrawer(actionId) {
  const action = actions().find((item) => item.id === actionId);
  if (!action) return;
  ui.selectedAction = actionId;
  ui.actionDraftId = actionId;
  // 编辑的是一份草稿：点「取消」就丢掉，点「保存」才写回列表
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
  const index = list.findIndex((item) => item.id === ui.actionDraftId);
  const duplicated = list.some((item) => item.id === draft.id && item !== list[index]);
  if (duplicated) {
    toast(`已经有一个叫 ${draft.id} 的动作了，换个 ID`);
    return false;
  }
  if (index < 0) {
    list.push(draft);
  } else {
    list[index] = draft;
  }
  markDirty();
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
  // 复制出来的是她自己的动作：把「内置」标记摘掉，否则副本会被当成内置动作（删不掉）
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
  if (action.builtin) {
    toast("内置动作不能删除，用卡片左上角的开关停用就行");
    return;
  }
  const ok = await confirmDialog({
    title: "删除这个动作？",
    message:
      `「${action.name || action.id}」会被从动作库里删掉。` +
      "如果只是暂时不想让她做，用卡片左上角的开关停用即可。",
    confirmText: "删除",
  });
  if (!ok) return;
  ui.config.world.actions = actions().filter((item) => item.id !== actionId);
  if (ui.selectedAction === actionId) ui.selectedAction = "";
  markDirty();
  renderActionGrid();
  renderMap();
}

/** 动作库的 JSON 直接编辑：批量改 / 跨实例搬运用。 */
async function editActionsJson() {
  const json = JSON.stringify(actions(), null, 2);
  openFormDialog({
    title: "动作 JSON",
    hint: "整段替换动作列表。保存时会做一遍校验：必须是数组、每个动作要有唯一的 id。",
    wide: true,
    fields: [{ key: "json", label: "动作（JSON 数组）", type: "textarea", value: json, rows: 18 }],
    onSubmit: (values) => {
      let parsed = null;
      try {
        parsed = JSON.parse(values.json || "[]");
      } catch (error) {
        toast(`JSON 格式不对：${error.message}`);
        return false;
      }
      if (!Array.isArray(parsed)) {
        toast("最外层必须是一个数组");
        return false;
      }
      const ids = new Set();
      for (const item of parsed) {
        if (!item || typeof item !== "object" || !String(item.id || "").trim()) {
          toast("每个动作都必须有 id");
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
      toast(`已替换为 ${parsed.length} 个动作，点右上角「保存」后生效。`);
      return true;
    },
  });
}

function addAction() {
  const id = `action_${Date.now().toString(36).slice(-4)}`;
  actions().push({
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
    on_complete: { trigger: "none", effects: {}, effects_per_minute: {} },
    during: {},
  });
  markDirty();
  renderActionGrid();
  openActionDrawer(id);
}

