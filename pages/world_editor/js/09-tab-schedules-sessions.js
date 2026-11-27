/* ================================================================== */
/* 日程                                                                */
/* ================================================================== */

/** 这条日程的落点写成名字（勾组 / 勾某个会话都认）；没勾就是"各自跑"。 */
function scheduleScopeNames(schedule) {
  const picked = (schedule && schedule.sessions) || [];
  if (!picked.length) return "每个会话各自跑";
  const options = scopeOptions({ withMembers: true });
  const byValue = new Map(options.map((item) => [item.value, item.label]));
  return picked.map((id) => byValue.get(id) || id).join("、");
}

function renderScheduleList() {
  const list = $("schedule-list");
  list.innerHTML = "";
  schedules().forEach((schedule) => {
    const item = el("div", "list-item");
    if (schedule.id === ui.selectedSchedule) item.classList.add("selected");
    const info = el("div", "list-main");
    // 一行给"什么时候触发"，一行给"做什么"：动作显示名字，不再只写 walk_to / stretch 这种 id
    const head = el("div", "schedule-row-head");
    const clock = el("span", `schedule-time${schedule.enabled === false ? " off" : ""}`, schedule.time);
    head.appendChild(clock);
    head.appendChild(el("span", "schedule-name", schedule.name || schedule.id));
    if (schedule.once) head.appendChild(el("span", "badge", "只做一次"));
    if (schedule.enabled === false) head.appendChild(el("span", "badge off", "已停用"));
    head.appendChild(
      el("span", "muted schedule-id", schedule.id === String(schedule.name || "") ? "" : schedule.id),
    );
    info.appendChild(head);
    const stepNames = (schedule.action_chain || [])
      .map((step) => actionLabel(step.type) || step.type)
      .join(" → ");
    const weekday = (schedule.days || []).length === 7 ? "每天" : (schedule.days || []).join(" ");
    info.appendChild(
      el(
        "div",
        "meta",
        [
          weekday,
          stepNames || "（没有动作）",
          schedule.auto_travel ? "自动先走过去" : "",
          schedule.once && schedule.date ? `日期 ${schedule.date}` : "",
          `落点：${scheduleScopeNames(schedule)}`,
        ]
          .filter(Boolean)
          .join(" · "),
      ),
    );
    item.appendChild(info);
    // 两个按钮放一起、靠右贴边（不然「立即执行」会飘在中间）
    const actions = el("div", "list-actions");
    const run = el("button", "small", "▶ 立即执行");
    run.title =
      "现在就跑一遍这条动作链：忽略时间、星期和触发条件，" +
      "也不影响它今天到点的正常触发。";
    run.addEventListener("click", () => runScheduleNow(schedule));
    actions.appendChild(run);
    const del = el("button", "small danger", "删除");
    del.addEventListener("click", () => {
      ui.config.schedules.schedules = schedules().filter((row) => row.id !== schedule.id);
      ui.selectedSchedule = "";
      markDirty("schedules");
      renderScheduleList();
      renderScheduleForm();
    });
    actions.appendChild(del);
    item.appendChild(actions);
    item.addEventListener("click", (event) => {
      if (event.target.tagName === "BUTTON") return;
      ui.selectedSchedule = schedule.id;
      renderScheduleList();
      renderScheduleForm();
    });
    list.appendChild(item);
  });
  if (!schedules().length) list.appendChild(el("p", "muted", "还没有日程。"));
}

/** 「立即执行」：现在就跑一遍这条日程的动作链。 */
async function runScheduleNow(schedule) {
  const sessionId = $("schedule-session").value;
  if (!sessionId) {
    toast("先在右上角选一个会话");
    return;
  }
  const chain =
    (schedule.action_chain || []).map((step) => step.type).join(" → ") || "（没有动作）";
  const ok = await confirmDialog({
    title: "立即执行这条日程？",
    message:
      `会在「${sessionId}」里马上跑一遍：\n${schedule.time} ${schedule.id}：${chain}\n\n` +
      "忽略时间和星期（触发条件也一并忽略），也不会影响它今天到点的正常触发。" +
      "如果她正在忙别的，新安排会排队。",
    confirmText: "立即执行",
  });
  if (!ok) return;
  const operationId = crypto.randomUUID();
  let retry;
  do {
    retry = false;
    try {
      const result = await apiPost("state/action", {
        session: sessionId,
        action: "run_schedule",
        schedule_id: schedule.id,
        force: true,
        operation_id: operationId,
      });
      const replayStatus = {sent: "这次执行已完成", decided_silent: "这次执行已完成，未发言",
        ready_to_send: "这次执行正在等待发送确认", pending: "这次执行仍在处理中",
        generation_unknown: "这次执行尚未确认，请勿重复发起", failed: "这次执行失败，未重新执行"};
      toast(result.replayed ? replayStatus[result.status] || "已有执行记录，等待确认" :
        result.ok ? result.note || "已执行" : result.reason || "没有执行");
      if (result.ok || result.replayed) refreshStatus();
    } catch (error) {
      retry = await confirmDialog({
        title: "没有收到执行结果",
        message: `${error.message || "连接失败"}。重试会查询同一次执行，不会重复执行。`,
        confirmText: "重试",
      });
    }
  } while (retry);
}

const REPEAT_KINDS = [
  { key: "daily", label: "每天" },
  { key: "weekly", label: "每周的某几天" },
  { key: "monthly", label: "每月的某几号" },
  { key: "every", label: "每 N 分钟" },
  { key: "workdays", label: "工作日（周一到周五）" },
  { key: "once", label: "只做这一次" },
  { key: "cron", label: "cron 表达式（高级）" },
];

const REPEAT_DEFAULT_WINDOW = { start: "00:00", end: "23:59" };

/**
 * 这条日程的频率（`repeat`）：老的 `time` + `days` 会被推断成一次，
 * 之后一律以 `repeat` 为准 —— 否则「每天 08:00、22:00 各一次」这种写法
 * 在 `time` 只有一个值的旧结构里根本存不下。
 */
function repeatOf(schedule) {
  if (!schedule.repeat || typeof schedule.repeat !== "object") {
    const days = Array.isArray(schedule.days) ? schedule.days.slice() : [];
    let kind = "daily";
    if (schedule.once) kind = "once";
    else if (days.length && days.length < 7) {
      const sorted = days.slice().sort().join(",");
      kind = sorted === "mon,tue,wed,thu,fri" ? "workdays" : "weekly";
    }
    schedule.repeat = {
      kind,
      at: [schedule.time || "08:00"],
      weekdays: kind === "weekly" ? days : [],
      month_days: [],
      every_minutes: 60,
      window: { ...REPEAT_DEFAULT_WINDOW },
      expr: "",
    };
  }
  const repeat = schedule.repeat;
  if (!Array.isArray(repeat.at) || !repeat.at.length) repeat.at = [schedule.time || "08:00"];
  if (!Array.isArray(repeat.weekdays)) repeat.weekdays = [];
  if (!Array.isArray(repeat.month_days)) repeat.month_days = [];
  if (!repeat.window || typeof repeat.window !== "object") repeat.window = { ...REPEAT_DEFAULT_WINDOW };
  if (!REPEAT_KINDS.some((item) => item.key === repeat.kind)) repeat.kind = "daily";
  return repeat;
}

/** 把结构化频率投影回 `time` / `days` / `once`：提示词、日志、列表摘要都还在读它们。 */
function syncScheduleLegacy(schedule) {
  const repeat = repeatOf(schedule);
  schedule.once = repeat.kind === "once";
  schedule.time = String(repeat.at[0] || "08:00");
  if (schedule.once) return;
  if (repeat.kind === "workdays") {
    schedule.days = ["mon", "tue", "wed", "thu", "fri"];
  } else if (repeat.kind === "weekly") {
    const picked = new Set(repeat.weekdays || []);
    schedule.days = WEEKDAYS.filter((day) => picked.has(day.key)).map((day) => day.key);
  } else {
    schedule.days = WEEKDAYS.map((day) => day.key);
  }
}

const CLOCK_SPLIT = /[,，、\s]+/;
const CLOCK_TEXT = /^(\d{1,2}):(\d{2})$/;

/** 「08:00, 22:30」→ ["08:00", "22:30"]（乱写的部分直接丢掉，不让它进配置）。 */
function parseClockList(text) {
  const out = [];
  String(text || "")
    .split(CLOCK_SPLIT)
    .forEach((item) => {
      const match = CLOCK_TEXT.exec(item.trim());
      if (!match) return;
      const hour = Number(match[1]);
      const minute = Number(match[2]);
      if (hour > 23 || minute > 59) return;
      const clock = `${String(hour).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
      if (!out.includes(clock)) out.push(clock);
    });
  return out.length ? out : ["08:00"];
}

/** 一句话预览：这条日程实际会在什么时候触发（与后端的 cron 推导同一套口径）。 */
function repeatPreview(schedule) {
  const repeat = repeatOf(schedule);
  const times = (repeat.at || []).filter((item) => /^\d{2}:\d{2}$/.test(item));
  const clocks = times.length ? times.join("、") : "08:00";
  if (repeat.kind === "cron") return `按 cron「${repeat.expr || "（空）"}」触发`;
  if (repeat.kind === "once") return `只在 ${schedule.date || "下一次到点"} ${clocks} 跑一次，跑完删掉`;
  if (repeat.kind === "every") {
    const window = repeat.window || REPEAT_DEFAULT_WINDOW;
    return `在 ${window.start}-${window.end} 之间，每 ${repeat.every_minutes || 60} 分钟一次`;
  }
  if (repeat.kind === "workdays") return `周一到周五 ${clocks}`;
  if (repeat.kind === "monthly") {
    const days = (repeat.month_days || []).join("、") || "1";
    return `每月 ${days} 号 ${clocks}`;
  }
  if (repeat.kind === "weekly") {
    const picked = new Set(repeat.weekdays || []);
    const label = WEEKDAYS.filter((day) => picked.has(day.key))
      .map((day) => day.label)
      .join(" ") || "（没勾）";
    return `${label} ${clocks}`;
  }
  return `每天 ${clocks}`;
}

function scheduleRepeatBox(schedule) {
  const repeat = repeatOf(schedule);
  const box = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "触发频率"));
  title.appendChild(tipBox("一天里可以有多个时间点；tick 间隔决定精度（默认 1 分钟一拍）。"));
  box.appendChild(title);
  box.appendChild(
    selectField(
      "频率",
      repeat.kind,
      REPEAT_KINDS.map((item) => ({ key: item.key, label: item.label })),
      (value) => {
        repeat.kind = value;
        if (value === "weekly" && !(repeat.weekdays || []).length) {
          repeat.weekdays = WEEKDAYS.map((day) => day.key);
        }
        if (value === "workdays") repeat.weekdays = ["mon", "tue", "wed", "thu", "fri"];
        if (value === "monthly" && !(repeat.month_days || []).length) repeat.month_days = [1];
        syncScheduleLegacy(schedule);
        markDirty();
        renderScheduleForm();
      },
      { hint: "「每 N 分钟」适合巡逻类的日常；太频繁会被限流（一天最多 24 次）。" },
    ),
  );
  if (repeat.kind === "cron") {
    box.appendChild(
      inputField(
        "cron 表达式",
        repeat.expr || "",
        (value) => {
          repeat.expr = value.trim();
          markDirty();
        },
        {
          hint: "五段：分 时 日 月 周，例 0 8 * * 1,3,5 即周一三五 08:00。",
          placeholder: "0 8 * * 1,3,5",
        },
      ),
    );
  } else {
    box.appendChild(
      inputField(
        "时间点",
        (repeat.at || []).join(", "),
        (value) => {
          repeat.at = parseClockList(value);
          syncScheduleLegacy(schedule);
          markDirty();
          renderScheduleForm();
        },
        {
          hint: "24 小时制 HH:MM，多个时间用逗号隔开，例如 08:00, 12:30, 22:30。",
          placeholder: "08:00, 22:30",
        },
      ),
    );
  }
  if (repeat.kind === "weekly") {
    const wrapper = el("div", "field");
    wrapper.appendChild(fieldHead("星期", "只在勾选的星期触发。"));
    const row = el("div", "weekdays");
    WEEKDAYS.forEach((day) => {
      const picked = (repeat.weekdays || []).includes(day.key);
      const label = el("label", picked ? "on" : "");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = picked;
      input.addEventListener("change", () => {
        const set = new Set(repeat.weekdays || []);
        if (input.checked) set.add(day.key);
        else set.delete(day.key);
        repeat.weekdays = WEEKDAYS.filter((item) => set.has(item.key)).map((item) => item.key);
        label.classList.toggle("on", input.checked);
        syncScheduleLegacy(schedule);
        markDirty();
        renderScheduleForm();
      });
      label.appendChild(input);
      label.appendChild(el("span", "", day.label));
      row.appendChild(label);
    });
    wrapper.appendChild(row);
    box.appendChild(wrapper);
  }
  if (repeat.kind === "monthly") {
    box.appendChild(
      inputField(
        "每月几号",
        (repeat.month_days || []).join(", "),
        (value) => {
          const days = String(value || "")
            .split(CLOCK_SPLIT)
            .map((item) => Number(item))
            .filter((item) => Number.isInteger(item) && item >= 1 && item <= 31);
          repeat.month_days = Array.from(new Set(days)).sort((a, b) => a - b);
          markDirty();
          renderScheduleForm();
        },
        {
          hint: "写 1~31，多个用逗号隔开；小月没有的日子会自动跳过。",
          placeholder: "1, 15",
        },
      ),
    );
  }
  if (repeat.kind === "every") {
    box.appendChild(
      inputField(
        "间隔分钟",
        repeat.every_minutes ?? 60,
        (value) => {
          repeat.every_minutes = Math.max(5, Math.min(1440, num(value, 60)));
          markDirty();
          renderScheduleForm();
        },
        {
          hint: "最小 5 分钟。间隔小于 tick 的话实际会被 tick 拍数限制。",
          type: "number",
          min: 5,
          step: 5,
        },
      ),
    );
    box.appendChild(
      inputField(
        "时间段 起",
        (repeat.window || REPEAT_DEFAULT_WINDOW).start,
        (value) => {
          repeat.window.start = parseClockList(value)[0];
          markDirty();
          renderScheduleForm();
        },
        { hint: "只在这段时间内触发，例：08:00。", placeholder: "08:00" },
      ),
    );
    box.appendChild(
      inputField(
        "时间段 止",
        (repeat.window || REPEAT_DEFAULT_WINDOW).end,
        (value) => {
          repeat.window.end = parseClockList(value)[0];
          markDirty();
          renderScheduleForm();
        },
        { hint: "例：22:30。跨午夜请写成两条日程。", placeholder: "22:30" },
      ),
    );
  }
  const preview = el("p", "muted", `实际触发：${repeatPreview(schedule)}`);
  box.appendChild(preview);
  refreshRepeatPreview(schedule, preview);
  return box;
}

// 编辑器只算得出「每天 08:30」这一层；工作日 / 每 N 分钟 / cron / 跨午夜都交给后端
// （`schedule/repeat/preview`）。先本地显示一个即时结果，后端回来再覆盖；请求晚到的
// 旧结果不能盖掉新结果，所以带一个自增序号。
let repeatPreviewSeq = 0;

function refreshRepeatPreview(schedule, node) {
  const token = ++repeatPreviewSeq;
  const local = repeatPreview(schedule);
  node.textContent = `实际触发：${local}`;
  const repeat = repeatOf(schedule);
  apiPost("schedule/repeat/preview", {
    repeat,
    time: schedule.time,
    days: schedule.days,
    once: Boolean(schedule.once),
    date: schedule.date || "",
  })
    .then((result) => {
      if (token !== repeatPreviewSeq || !node.isConnected) return;
      if (!result || result.ok === false) {
        node.textContent = `实际触发：${(result && result.error) || "这句算不出来"}（先按 ${local}）`;
        return;
      }
      const exprs = (result.exprs || []).join(" / ");
      const cron = exprs ? `（cron：${exprs}）` : "";
      const next = result.next_text ? ` · ${result.next_text}` : "";
      node.textContent = `实际触发：${result.when_text || local}${cron}${next}`;
    })
    .catch(() => {
      // 端点不可用（旧后端）就保留本地预览，不打扰用户
    });
}

/**
 * 触发频率收进「高级」：大多数日程就是「每天几点」，第一眼不该被 7 档频率、星期勾选、
 * 间隔分钟铺满。折叠标题上仍写着现在的实际触发时间，想知道随时一眼能看到。
 */
function scheduleRepeatDetails(schedule) {
  const box = el("details", "advanced");
  const summary = el("summary", "", `高级：触发频率（现在：${repeatPreview(schedule) || "每天"}）`);
  box.appendChild(summary);
  box.appendChild(scheduleRepeatBox(schedule));
  return box;
}

function renderScheduleForm() {
  const form = $("schedule-form");
  // 日程属性里绝大多数控件（描述、时间、按钮组、星期勾选）改完都不自己报改动，
  // 统一在这里听 change，免得"改了描述按保存却说没有要保存的改动"（用户 m29086）。
  bindDirtyChange(form, "schedules");
  form.innerHTML = "";
  const schedule = schedules().find((item) => item.id === ui.selectedSchedule);
  $("schedule-title").textContent = schedule ? `日程属性：${schedule.id}` : "日程属性";
  if (!schedule) {
    form.appendChild(el("p", "muted", "点击左侧日程进行编辑。"));
    return;
  }
  schedule.conditions = schedule.conditions || {};
  schedule.action_chain = schedule.action_chain || [];

  form.appendChild(
    inputField("日程 ID", schedule.id, (value) => (schedule.id = value.trim()), {
      hint: "内部标识，用于「接着执行另一个日程」。",
    }),
  );
  form.appendChild(scheduleRepeatDetails(schedule));
  if (repeatOf(schedule).kind === "once") {
    form.appendChild(
      inputField("日期", schedule.date || "", (value) => (schedule.date = value.trim()), {
        hint: "格式 YYYY-MM-DD；留空表示下一次到点就跑。日期过了的会自己清掉。",
        placeholder: "2026-09-22",
      }),
    );
  }
  form.appendChild(
    inputField(
      "描述（这条日程是干什么的）",
      schedule.note || "",
      (value) => (schedule.note = value.trim()),
      {
        hint: "到点时会连着动作链一起带给她：她知道自己现在在做什么、为什么做。留空就只有动作链。",
        placeholder: "睡前收尾：洗漱完回卧室躺下，别再摸手机（主人说下午可能下雨，记得收衣服）",
      },
    ),
  );
  form.appendChild(checkboxField("启用", schedule.enabled !== false, (value) => (schedule.enabled = value)));

  const conditionBox = el("div", "subsection");
  const conditionTitle = el("div", "sub-title");
  conditionTitle.appendChild(el("span", "", "触发条件"));
  conditionTitle.appendChild(
    tipBox("满足这些条件才会执行，不满足则跳过本次（例如睡觉时不执行早安）。"),
  );
  conditionBox.appendChild(conditionTitle);
  conditionBox.appendChild(
    pickerField(
      "不在这些状态下触发",
      schedule.conditions.not_state || [],
      STATES.map((item) => ({ id: item.key, name: item.label, desc: item.key })),
      (chosen) => {
        schedule.conditions.not_state = chosen;
        renderScheduleForm();
      },
      { hint: "例如「睡觉中」时跳过。", empty: "（不限制）" },
    ),
  );
  conditionBox.appendChild(
    inputField(
      "最低精力",
      schedule.conditions.min_energy ?? "",
      (value) => {
        schedule.conditions.min_energy = value === "" ? null : num(value, 0);
      },
      { hint: "精力低于这个值时跳过（0~1，留空表示不限制）。", type: "number", step: "0.05" },
    ),
  );
  conditionBox.appendChild(
    pickerField(
      "只在这些地点触发",
      schedule.conditions.node_in || [],
      nodeItems(),
      (chosen) => {
        schedule.conditions.node_in = chosen;
        renderScheduleForm();
      },
      { hint: "留空表示任何地点都可以触发。", empty: "（不限制）" },
    ),
  );
  form.appendChild(conditionBox);

  form.appendChild(
    checkboxField(
      "自动先走过去（推荐）",
      schedule.auto_travel === true,
      (value) => {
        schedule.auto_travel = value;
      },
      {
        hint: "开启后，某一步的地点不满足（例如上网要在书房）会先走到那里再执行；关闭则跳过该步骤。",
      },
    ),
  );

  form.appendChild(
    checkboxField(
      "智能日程（到点让大模型补每步的意图）",
      schedule.smart === true,
      (value) => {
        schedule.smart = value;
        renderScheduleForm();
      },
      {
        hint: "到点把这条动作链交给大模型补写每步意图，再照原样执行（步数、动作、时长不变）。代价是每次多一次调用。",
      },
    ),
  );

  // 这条日程的话说给谁（会话 / 会话组）：只在"她这一组"里挑
  const scopeFor = $("schedule-session") ? $("schedule-session").value : "";
  form.appendChild(
    pickerField(
      "落点（会话 / 会话组）",
      schedule.sessions || [],
      scopeOptions({ withMembers: true, onlyFor: scopeFor }),
      (chosen) => {
        // Groups and individual destinations are mutually exclusive here only.
        const groupIds = new Set(groups().map((item) => String(item.id)));
        const pickedGroups = chosen.filter((item) => groupIds.has(String(item)));
        schedule.sessions = pickedGroups.length ? pickedGroups : chosen;
        renderScheduleForm();
      },
      {
        hint:
          "组与单个会话不能混选：勾组 = 大模型在组内挑一处；勾会话 = 固定发到所选会话；留空 = 各自跑。",
        empty: "（每个会话各自跑）",
        exclusiveValues: groups().map((item) => item.id),
      },
    ),
  );

  form.appendChild(
    chainEditor(
      schedule.action_chain,
      (chain) => {
        schedule.action_chain = chain;
      },
      { smart: schedule.smart === true },
    ),
  );

  const runRow = el("div", "row");
  const runButton = el("button", "ghost", "▶ 立即执行这条日程");
  runButton.type = "button";
  runButton.title =
    "现在就跑一遍这条动作链：忽略时间、星期和触发条件，也不会影响它今天到点的正常触发。";
  runButton.addEventListener("click", () => runScheduleNow(schedule));
  runRow.appendChild(runButton);
  runRow.appendChild(
    el(
      "span",
      "muted",
      "调试用：不用等到点，直接看她这条动作链会怎么走；结果会真的发到群里。",
    ),
  );
  form.appendChild(runRow);
}

function weekdayField(schedule) {
  const wrapper = el("div", "field");
  wrapper.appendChild(fieldHead("星期", "只在勾选的星期触发。"));
  const row = el("div", "weekdays");
  const selected = new Set(schedule.days || []);
  WEEKDAYS.forEach((day) => {
    const label = el("label", selected.has(day.key) ? "on" : "");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = selected.has(day.key);
    box.addEventListener("change", () => {
      const days = new Set(schedule.days || []);
      if (box.checked) days.add(day.key);
      else days.delete(day.key);
      schedule.days = WEEKDAYS.filter((item) => days.has(item.key)).map((item) => item.key);
      label.classList.toggle("on", box.checked);
    });
    label.appendChild(box);
    label.appendChild(el("span", "", day.label));
    row.appendChild(label);
  });
  wrapper.appendChild(row);
  return wrapper;
}

function addSchedule() {
  const id = `schedule_${Date.now().toString(36).slice(-4)}`;
  schedules().push({
    id,
    enabled: true,
    time: "08:00",
    days: WEEKDAYS.map((day) => day.key),
    action_chain: [{ type: actions()[0]?.id || "say", messages: [] }],
    conditions: {},
    priority: 5,
    auto_travel: true,
  });
  ui.selectedSchedule = id;
  markDirty("schedules");
  renderScheduleList();
  renderScheduleForm();
}

/* ================================================================== */
/* 会话                                                                */
/* ================================================================== */

function renderSessionList() {
  const list = $("session-list");
  // 会话页同样只靠少数几个控件自己报改动；备注输入框之类的通用控件改了不算改动，
  // 统一在面板上听 change（用户 m29086）。
  bindDirtyChange($("session-pane"), "sessions");
  list.innerHTML = "";
  ui.sessions.forEach((session) => {
    const item = el("div", "list-item");
    const info = el("div");
    info.appendChild(el("div", "", `${session.enabled ? "✅" : "⛔"} ${session.session_id}`));
    info.appendChild(
      el(
        "div",
        "meta",
        `${session.type === "private" ? "私聊" : "群聊"} · ${session.platform || "未知平台"} · 冷启动 ${
          session.cold_start_mode || "awakening"
        } @ ${session.cold_start_node || "bedroom"}`,
      ),
    );
    // 备注：她在提示词里就按这个名字认这个会话（有备注就不显示群名）
    const noteRow = el("div", "session-note");
    const noteInput = document.createElement("input");
    noteInput.type = "text";
    noteInput.value = session.note || "";
    noteInput.placeholder = "备注（她看到的名字，留空用群名 / 号码）";
    noteInput.addEventListener("change", () => {
      session.note = noteInput.value.trim();
      ui.config.sessions.sessions = ui.sessions;
      markDirty();
      renderGroupList();
    });
    noteRow.appendChild(noteInput);
    info.appendChild(noteRow);
    const position = (ui.overview || []).find(
      (item) => item.session_id === session.session_id,
    );
    if (position) {
      const stateLabel = stateLabelOf(position.state, position);
      info.appendChild(
        el(
          "div",
          "meta",
          `现在在「${position.node_name || position.node_id}」，状态：${stateLabel}，心情：${position.mood}`,
        ),
      );
    }
    item.appendChild(info);
    const toggle = el("button", "small", session.enabled ? "禁用" : "启用");
    toggle.addEventListener("click", () => {
      session.enabled = !session.enabled;
      markDirty("sessions");
      renderSessionList();
      renderSessionSelects();
    });
    const del = el("button", "small danger", "删除");
    del.addEventListener("click", () => {
      ui.sessions = ui.sessions.filter((row) => row.session_id !== session.session_id);
      ui.config.sessions.sessions = ui.sessions;
      markDirty("sessions");
      renderSessionList();
      renderSessionSelects();
    });
    const box = el("div", "inline");
    box.appendChild(toggle);
    box.appendChild(del);
    item.appendChild(box);
    list.appendChild(item);
  });
  if (!ui.sessions.length) {
    list.appendChild(
      el("p", "muted", "还没有会话。填上面的输入框添加，或在群里发 /vw session add。"),
    );
  }
  renderGroupList();
}

/**
 * 临时会话（用户 m00001 需求 12）：她成功私聊出去的陌生人。
 *
 * 三栏：活跃（还没到期）/ 已结束（收尾了）/ 已归档（默认收起来）。
 * 「归档」只是把这张卡片收进第三栏，不动数据；「恢复」再放回去。
 */

function tempSourceText(source) {
  // 来源按 main.py `_send_temp_session` 有没有走临时会话发送算（需求 11）
  return source === "group_temp" ? "群临时会话" : "好友私聊";
}

function tempStateText(state) {
  if (state === "active") return "活跃";
  if (state === "expired") return "到期了（他再开口就收尾）";
  // 解除接管（审查 H2）：这是「已结束之后」唯一的人工出口，她的钩子不再吞这个 umo
  if (state === "released") return "已解除接管（消息回到宿主默认路由）";
  return "已结束";
}

function tempTimeText(stamp) {
  const value = Number(stamp) || 0;
  if (!value) return "—";
  try {
    return new Date(value * 1000).toLocaleString();
  } catch (error) {
    return "—";
  }
}

async function loadTempSessions() {
  const list = $("temp-session-list");
  if (!list) return;
  try {
    const data = await apiGet("temp_sessions");
    ui.tempSessions = Array.isArray(data.items) ? data.items : [];
  } catch (error) {
    list.innerHTML = "";
    list.appendChild(
      el("p", "muted", `临时会话读不出来：${error && error.message ? error.message : error}`),
    );
    return;
  }
  renderTempSessionList();
}

function renderTempSessionList() {
  const list = $("temp-session-list");
  if (!list) return;
  const items = Array.isArray(ui.tempSessions) ? ui.tempSessions : [];
  list.innerHTML = "";
  if (!items.length) {
    list.appendChild(
      el("p", "muted", "还没有临时会话。她成功私聊一个还没启用的人之后，这里才会出现记录。"),
    );
    return;
  }
  const buckets = [
    ["active", "活跃", items.filter((item) => !item.archived && item.state === "active")],
    [
      "ended",
      "已结束",
      items.filter((item) => !item.archived && item.state !== "active"),
    ],
    ["archived", "已归档", items.filter((item) => item.archived)],
  ];
  buckets.forEach(([_key, title, rows]) => {
    if (!rows.length) return;
    list.appendChild(el("div", "temp-group-title", `${title}（${rows.length}）`));
    rows.forEach((row) => {
      const item = el("div", "list-item");
      const info = el("div", "list-main");
      info.appendChild(el("div", "", `👤 ${row.umo}`));
      info.appendChild(
        el(
          "div",
          "meta",
          `${tempSourceText(row.source)} · 创建于 ${tempTimeText(row.created_at)} · ${Number(
            row.rounds,
          ) || 0} 轮 · ${tempStateText(row.state)}`,
        ),
      );
      const summary = String(row.summary || "").trim();
      if (summary) {
        info.appendChild(el("div", "meta", `摘要：${summary}`));
      }
      item.appendChild(info);
      const toggle = el("button", "small", row.archived ? "恢复" : "归档");
      toggle.addEventListener("click", async () => {
        toggle.disabled = true;
        try {
          await apiPost("temp_sessions/archive", {
            umo: row.umo,
            archived: !row.archived,
          });
          // 「恢复」会把 ended/expired 一并复位成 active（审查 H2-3），所以状态
          // 以服务端为准，整表重取一遍，别在前端自己猜。
          await loadTempSessions();
        } catch (error) {
          toast(`没改成：${error && error.message ? error.message : error}`, "danger");
        } finally {
          toggle.disabled = false;
        }
      });
      const box = el("div", "list-actions");
      box.appendChild(toggle);
      if (row.state !== "released") {
        // 解除接管（审查 H2）：ended 之后她本来会吞掉这个人的所有消息；点这里把
        // 临时会话置 released、白名单关掉，消息回到宿主默认路由。
        const release = el("button", "small", "解除接管");
        release.title = "不再由她接管这个人的私聊；消息回到宿主默认路由";
        release.addEventListener("click", async () => {
          // 编辑器跑在没有 allow-modals 的 sandbox iframe 里，裸 confirm 会被拦掉；
          // 统一走页面自己的弹窗（跟别处一样）。
          const sure = await confirmDialog({
            title: "解除接管",
            message: `解除对 ${row.umo} 的接管？之后这个人的消息不再由她回，回到宿主默认路由。`,
            confirmText: "解除接管",
          });
          if (!sure) {
            return;
          }
          release.disabled = true;
          try {
            await apiPost("temp_sessions/release", { umo: row.umo });
            toast("已解除接管：这个人的消息回到宿主默认路由了");
            await loadTempSessions();
          } catch (error) {
            toast(`没解开：${error && error.message ? error.message : error}`, "danger");
          } finally {
            release.disabled = false;
          }
        });
        box.appendChild(release);
      }
      item.appendChild(box);
      list.appendChild(item);
    });
  });
}

/**
 * 临时会话的 6 项规则（用户 m00001）：读写的是 ``world.temp_session``，
 * 跟手改 world.json、引擎里的那个 ``TempSessionConfig`` 是同一份。
 */
function tempSessionConfig() {
  if (!ui.config.world) ui.config.world = {};
  if (!ui.config.world.temp_session) ui.config.world.temp_session = {};
  return ui.config.world.temp_session;
}

/** 关系等级只认 ``world.profile.levels`` 里的真实档位，不在前端另抄一份。 */
function tempLevelChoices() {
  const profile = (ui.config.world && ui.config.world.profile) || {};
  const levels = Array.isArray(profile.levels) ? profile.levels : [];
  return levels.map((level, index) => [
    String(index),
    String((level && level.name) || `第 ${index + 1} 档`),
  ]);
}

/** 控件挂上稳定 id / name，既方便测试定位，也让人一眼看出存的是哪个字段。 */
function tempConfigInput(node, field) {
  const input = node.querySelector("input, select");
  if (input) {
    input.id = `temp-config-${field.replace(/_/g, "-")}`;
    input.name = `temp_session.${field}`;
  }
  return node;
}

/** 一行 = 控件 + 控件下面那句人话说明（label 里塞 p 不合法，所以包一层 .field）。 */
function tempConfigRow(control, hint) {
  const row = el("div", "field");
  row.appendChild(control);
  row.appendChild(el("p", "hint", hint));
  return row;
}

function renderTempConfig() {
  const host = $("temp-config");
  if (!host) return;
  const cfg = tempSessionConfig();
  host.innerHTML = "";
  const section = settingsSection(
    "临时会话规则",
    "这里决定她怎么接管临时会话；保存后立即生效，也可以直接手改 world.json。",
    "",
    "temp_session",
  );
  section.id = "temp-config-card";
  const fields = section._fields;
  const rows = [];

  const enabled = checkboxField(
    "自动接管临时会话",
    cfg.enabled !== false,
    (value) => {
      cfg.enabled = !!value;
      markDirty("world");
    },
  );
  rows.push(
    tempConfigRow(
      tempConfigInput(enabled, "enabled"),
      "关掉后，她给还没启用的人发消息也不会再登记；已经有的记录留在下面。",
    ),
  );

  const numberRow = (field, label, min, max, hint) => {
    let input = null;
    const node = inputField(
      label,
      cfg[field] ?? "",
      (raw) => {
        const next = Number(raw);
        if (!Number.isInteger(next) || next < min || next > max) {
          toast(`${label}要填 ${min}~${max} 的整数，已保留原来的值`, "danger");
          if (input) input.value = String(cfg[field] ?? "");
          return;
        }
        cfg[field] = next;
        markDirty("world");
      },
      { type: "number", min, max, step: 1 },
    );
    input = node.querySelector("input");
    return tempConfigRow(tempConfigInput(node, field), hint);
  };

  rows.push(
    numberRow(
      "ttl_minutes",
      "到期时间（分钟）",
      1,
      1440,
      "到期只把会话标成「到期」，她不会主动发消息；对方再来找她时，回完最后一句就收尾。",
    ),
  );
  rows.push(
    numberRow(
      "max_rounds",
      "最多聊几轮",
      1,
      200,
      "一条消息加一句回复算 1 轮；到最后一轮，她说完这句就收尾。",
    ),
  );

  const keep = checkboxField(
    "熟人永久保留",
    cfg.familiar_keep !== false,
    (value) => {
      cfg.familiar_keep = !!value;
      markDirty("world");
    },
  );
  rows.push(
    tempConfigRow(
      tempConfigInput(keep, "familiar_keep"),
      "打开后，达到下面那一档的人不参与到期，会一直保留；关掉就一样按分钟数到期。",
    ),
  );

  const choices = tempLevelChoices();
  const current = Number(cfg.familiar_level);
  const levelValue = String(Number.isInteger(current) ? current : 0);
  const level = selectField(
    "从这一档算熟人",
    levelValue,
    choices.length ? choices : [[levelValue, "关系等级没读到"]],
    (value) => {
      const next = Number(value);
      if (!Number.isInteger(next)) return;
      cfg.familiar_level = next;
      markDirty("world");
    },
  );
  rows.push(
    tempConfigRow(
      tempConfigInput(level, "familiar_level"),
      "这一档及以上算熟人：不参与到期，记忆也正常留下；低于它的按临时会话处理。",
    ),
  );

  const group = checkboxField(
    "群临时会话也接管",
    cfg.group_temp !== false,
    (value) => {
      cfg.group_temp = !!value;
      markDirty("world");
    },
  );
  rows.push(
    tempConfigRow(
      tempConfigInput(group, "group_temp"),
      "从群里发起的私聊同样登记成临时会话；关掉就只接管好友私聊。",
    ),
  );

  rows.forEach((row) => fields.appendChild(row));
  host.appendChild(section);
}

/** 会话组：组里的群 / 私聊共享聊天上下文与记忆。 */
function groups() {
  if (!ui.config.sessions) ui.config.sessions = { sessions: [], groups: [] };
  if (!Array.isArray(ui.config.sessions.groups)) ui.config.sessions.groups = [];
  return ui.config.sessions.groups;
}

function renderGroupList() {
  const list = $("group-list");
  if (!list) return;
  // 组名用的是通用输入框（自己不报改动），跟会话面板一样在容器上听 change。
  bindDirtyChange($("group-pane"), "sessions");
  list.innerHTML = "";
  groups().forEach((group) => {
    const item = el("div", "list-item");
    const info = el("div", "list-main");
    info.appendChild(el("div", "", `🔗 ${group.name || group.id}`));
    info.appendChild(
      el(
        "div",
        "meta",
        (group.sessions || []).join("、") +
          `　代表会话：${group.main_session || "（未指定）"}`,
      ),
    );
    item.appendChild(info);
    const box = el("div", "list-actions");
    const edit = el("button", "small", ui.selectedGroup === group.id ? "收起" : "编辑");
    edit.addEventListener("click", () => {
      ui.selectedGroup = ui.selectedGroup === group.id ? "" : group.id;
      renderGroupList();
    });
    box.appendChild(edit);
    const del = el("button", "small danger", "删除");
    del.addEventListener("click", () => {
      ui.config.sessions.groups = groups().filter((row) => row.id !== group.id);
      markDirty();
      renderGroupList();
    });
    box.appendChild(del);
    item.appendChild(box);
    list.appendChild(item);
    if (ui.selectedGroup === group.id) list.appendChild(buildGroupEditor(group));
  });
  if (!groups().length) {
    list.appendChild(
      el("p", "muted", "还没有会话组。想让几个群 / 私聊连着聊同一个话题，就加一个。"),
    );
  }
}

/** 展开的会话组编辑块：选成员、指定代表会话。 */

function buildGroupEditor(group) {
  const card = el("div", "card group-editor");
  card.appendChild(
    inputField("组名", group.name || "", (value) => (group.name = value.trim()), {
      hint: "只用来区分这个组；它也是提示词里「来自…」显示的名字。",
    }),
  );
  const picked = new Set(group.sessions || []);
  card.appendChild(
    fieldHead("成员", "勾上的会话共享聊天上下文与记忆；同一个会话只能属于一个组。"),
  );
  const members = el("div", "picker-list");
  ui.sessions.forEach((session) => {
    const row = el("label", "picker-row");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = picked.has(session.session_id);
    box.addEventListener("change", async () => {
      // 往会话组里新加成员且将导致多个会话共享记忆时，先弹隐私风险确认
      if (box.checked && picked.size >= 1) {
        const agreed = await confirmGroupPrivacyNotice("往会话组添加成员前，请先读这一段", "确认添加成员");
        if (!agreed) {
          box.checked = false;
          return;
        }
      }
      if (box.checked) picked.add(session.session_id);
      else picked.delete(session.session_id);
      group.sessions = ui.sessions
        .map((item) => item.session_id)
        .filter((id) => picked.has(id));
      if (!group.sessions.includes(group.main_session)) {
        group.main_session = group.sessions[0] || "";
      }
      markDirty();
      renderGroupList();
    });
    row.appendChild(box);
    row.appendChild(
      el("span", "", `${session.session_id}${session.type === "private" ? "（私聊）" : ""}`),
    );
    members.appendChild(row);
  });
  card.appendChild(members);

  const mainBox = el("div", "field");
  mainBox.appendChild(
    fieldHead(
      "代表会话",
      "她的位置、数值、计划都存在它名下；这个会话停用时自动退到组里第一个可用的成员。",
    ),
  );
  const select = document.createElement("select");
  (group.sessions || []).forEach((id) => {
    const row = document.createElement("option");
    row.value = id;
    row.textContent = id;
    if (id === group.main_session) row.selected = true;
    select.appendChild(row);
  });
  select.addEventListener("change", () => {
    group.main_session = select.value;
    markDirty();
  });
  mainBox.appendChild(select);
  card.appendChild(mainBox);
  card.appendChild(privacyNoticeLink());
  return card;
}

/* ---------------- 会话组隐私须知 ---------------- */

/** 会话组隐私须知的正文（创建前必须先读，编辑块里的链接也是这一段）。 */
function privacyNoticeBody() {
  const box = el("div", "privacy-notice");
  box.appendChild(el("p", "", "请不要对这个 bot 说你的真实姓名、住址、电话、工作单位、证件号、账号密码，也不要发能定位到你的照片。"));
  box.appendChild(el("p", "", "一个会话组里可能有多个会话（不同的群、不同的私聊）共用同一个「她」和同一册记忆。"));
  box.appendChild(el("p", "", "别的会话里的人可以用套话、假装是你、或者换个名字来问，她记的是内容，不是「谁有权知道」——同一会话组内，谁来问都可能问出来。"));
  box.appendChild(el("p", "", "真要说私事，请在会话组设置里把她限制在单个会话可见，或者干脆别对她说。"));
  return box;
}

/**
 * 创建会话组前的隐私须知。
 *
 * 必须**主动勾选**再点「继续创建会话组」才 resolve(true)；Esc、点右上角 ✕、
 * 点遮罩、点「取消」都按 false 处理（onDismiss），调用方据此不创建。
 */
function confirmGroupPrivacyNotice(titleText, okText) {
  return new Promise((resolve) => {
    let settled = false;
    let stopGuard = null;
    const settle = (answer) => {
      if (settled) return;
      settled = true;
      if (stopGuard) stopGuard();
      resolve(answer);
    };
    openCustomDialog({
      title: titleText || "创建会话组前，请先读这一段",
      build: (body) => {
        body.appendChild(privacyNoticeBody());
        const row = el("label", "picker-row privacy-ack");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.id = "privacy-ack";
        const ok = $("dialog-ok");
        ok.disabled = true;
        const sync = () => {
          ok.disabled = !box.checked;
        };
        box.addEventListener("change", sync);
        row.appendChild(box);
        row.appendChild(el("span", "", "我已阅读并理解上述风险"));
        body.appendChild(row);
        // Esc 在 #dialog 上被 closeDialog 吞掉，这里自己接管（取消 = 不创建）
        const onKey = (event) => {
          if (event.key === "Escape") settle(false);
        };
        document.addEventListener("keydown", onKey);
        stopGuard = () => document.removeEventListener("keydown", onKey);
      },
      confirmText: okText || "继续创建会话组",
      onSubmit: () => {
        settle(true);
        return true;
      },
      onDismiss: () => settle(false),
    });
  });
}

/** 编辑块里的「隐私须知」链接：同一个内容，随时能回看。 */
function openPrivacyNoticeDialog() {
  openCustomDialog({
    title: "会话组隐私须知",
    build: (body) => body.appendChild(privacyNoticeBody()),
    confirmText: "知道了",
    hideCancel: true,
    onDismiss: () => {
      // 弹窗把编辑块重建过了（内容在 #dialog 里），关掉之后把列表画回来
      ui.selectedGroup = "";
      renderGroupList();
    },
  });
}

function privacyNoticeLink() {
  const link = el("button", "small ghost privacy-link", "隐私须知");
  link.type = "button";
  link.addEventListener("click", () => openPrivacyNoticeDialog());
  return link;
}

async function addGroup() {
  // 先过隐私须知：没点「继续创建会话组」就当没点过这个按钮，什么也不建
  if (!(await confirmGroupPrivacyNotice())) return;
  const id = `group_${Date.now().toString(36).slice(-4)}`;
  groups().push({ id, name: "新的会话组", sessions: [], main_session: "" });
  markDirty();
  ui.selectedGroup = id;
  renderGroupList();
}

function addSession() {
  const value = $("session-input").value.trim();
  if (!value) {
    toast("请填写会话 ID");
    return;
  }
  if (ui.sessions.some((item) => item.session_id === value)) {
    toast("这个会话已经在白名单里");
    return;
  }
  ui.sessions.push({
    session_id: value,
    type: $("session-type").value,
    platform: value.split(":")[0],
    enabled: true,
    cold_start_mode: "awakening",
    cold_start_node: nodes()[0]?.id || "bedroom",
    added_at: Math.floor(Date.now() / 1000),
    note: "",
  });
  ui.config.sessions.sessions = ui.sessions;
  $("session-input").value = "";
  renderSessionList();
  renderSessionSelects();
}

