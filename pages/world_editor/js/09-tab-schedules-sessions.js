/* ================================================================== */
/* 日程 + 会话与会话组（同屏双栏、三分段编辑、Bento 规则、全书面化文案）    */
/* ================================================================== */

let scheduleSessionControlsBound = false;

const COLD_START_MODES = [
  { key: "awakening", label: "苏醒开场" },
  { key: "silent", label: "静默上线" },
  { key: "custom", label: "自定义开场" },
];

/** 幂等绑定日程搜索/筛选与会话搜索/临时会话刷新事件。 */
function bindScheduleAndSessionControls() {
  if (scheduleSessionControlsBound) return;
  scheduleSessionControlsBound = true;

  if ($("schedule-search")) {
    $("schedule-search").addEventListener("input", renderScheduleList);
    $("schedule-search").addEventListener("search", renderScheduleList);
  }
  const filterHost = $("schedule-filter-status");
  if (filterHost) {
    filterHost.addEventListener("click", (event) => {
      const btn = event.target.closest("button[data-filter]");
      if (!btn) return;
      ui.scheduleStatusFilter = btn.dataset.filter || "all";
      Array.from(filterHost.querySelectorAll("button[data-filter]")).forEach((node) => {
        node.classList.toggle("on", node === btn);
      });
      renderScheduleList();
    });
  }
  if ($("session-search")) {
    $("session-search").addEventListener("input", (event) => {
      ui.sessionSearch = String(event.target.value || "");
      renderSessionList();
    });
    $("session-search").addEventListener("search", (event) => {
      ui.sessionSearch = String(event.target.value || "");
      renderSessionList();
    });
  }
  if ($("group-privacy-btn")) {
    $("group-privacy-btn").addEventListener("click", () => openPrivacyNoticeDialog());
  }
  if ($("temp-session-refresh")) {
    $("temp-session-refresh").addEventListener("click", () => loadTempSessions());
  }
}

/* ================================================================== */
/* 日程                                                                */
/* ================================================================== */

/** 解析日程落点展示文本。 */
function scheduleScopeNames(schedule) {
  const picked = (schedule && schedule.sessions) || [];
  if (!picked.length) return "全部会话独立执行";
  const options = scopeOptions({ withMembers: true });
  const byValue = new Map(options.map((item) => [item.value, item.label]));
  return picked.map((id) => byValue.get(id) || id).join("、");
}

function visibleSchedules() {
  const kw = String(($("schedule-search") || {}).value || "").trim().toLowerCase();
  const statusFilter = ui.scheduleStatusFilter || "all";
  return schedules()
    .filter((schedule) => {
      const enabled = schedule.enabled !== false;
      if (statusFilter === "enabled" && !enabled) return false;
      if (statusFilter === "disabled" && enabled) return false;
      if (!kw) return true;
      const stepNames = (schedule.action_chain || [])
        .map((step) => `${step.type} ${actionLabel(step.type)}`)
        .join(" ");
      const hay = [
        schedule.id,
        schedule.name,
        schedule.note,
        schedule.time,
        stepNames,
        scheduleScopeNames(schedule),
      ]
        .map((v) => String(v || "").toLowerCase())
        .join(" ");
      return hay.includes(kw);
    })
    .slice()
    .sort((a, b) => String(a.time || "00:00").localeCompare(String(b.time || "00:00")));
}

function renderScheduleList() {
  bindScheduleAndSessionControls();
  const list = $("schedule-list");
  if (!list) return;
  list.innerHTML = "";

  const total = schedules().length;
  const rows = visibleSchedules();
  if ($("schedule-count")) {
    $("schedule-count").textContent = `共 ${total} 条日程 · 当前显示 ${rows.length} 条`;
  }

  rows.forEach((schedule) => {
    const item = el("div", `list-item schedule-item-card${schedule.enabled === false ? " off" : ""}`);
    if (schedule.id === ui.selectedSchedule) item.classList.add("selected");

    const info = el("div", "list-main");
    const head = el("div", "schedule-row-head");

    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.className = "vw-switch";
    toggle.checked = schedule.enabled !== false;
    toggle.title = schedule.enabled === false ? "点击启用日程" : "点击停用日程";
    toggle.addEventListener("click", (event) => event.stopPropagation());
    toggle.addEventListener("change", () => {
      schedule.enabled = toggle.checked;
      markDirty("schedules");
      renderScheduleList();
      if (ui.selectedSchedule === schedule.id) renderScheduleForm();
    });
    head.appendChild(toggle);

    const clock = el("span", `schedule-time${schedule.enabled === false ? " off" : ""}`, schedule.time || "08:00");
    head.appendChild(clock);
    head.appendChild(el("span", "schedule-name", schedule.name || schedule.id));
    if (schedule.once) head.appendChild(el("span", "badge", "一次性"));
    if (schedule.smart) head.appendChild(el("span", "badge on", "智能补全"));
    if (schedule.enabled === false) head.appendChild(el("span", "badge off", "已停用"));
    if (schedule.name && schedule.name !== schedule.id) {
      head.appendChild(el("span", "muted schedule-id", schedule.id));
    }
    info.appendChild(head);

    const stepNames = (schedule.action_chain || [])
      .map((step) => actionLabel(step.type) || step.type)
      .join(" → ");
    info.appendChild(
      el(
        "div",
        "meta",
        [
          repeatPreview(schedule),
          stepNames || "未配置动作",
          schedule.auto_travel ? "自动寻路" : "",
          `落点：${scheduleScopeNames(schedule)}`,
        ]
          .filter(Boolean)
          .join(" · "),
      ),
    );
    item.appendChild(info);

    const actions = el("div", "list-actions schedule-row-actions");
    const run = el("button", "icon-btn", "▶");
    run.type = "button";
    run.title = "立即调试执行一次";
    run.addEventListener("click", (event) => {
      event.stopPropagation();
      runScheduleNow(schedule);
    });
    const copy = el("button", "icon-btn", "⧉");
    copy.type = "button";
    copy.title = "复制此日程";
    copy.addEventListener("click", (event) => {
      event.stopPropagation();
      copySchedule(schedule);
    });
    const del = el("button", "icon-btn danger", "🗑");
    del.type = "button";
    del.title = "删除日程";
    del.addEventListener("click", (event) => {
      event.stopPropagation();
      deleteSchedule(schedule);
    });
    actions.appendChild(run);
    actions.appendChild(copy);
    actions.appendChild(del);
    item.appendChild(actions);

    item.addEventListener("click", (event) => {
      if (event.target.closest("button, input")) return;
      ui.selectedSchedule = schedule.id;
      renderScheduleList();
      renderScheduleForm();
    });
    list.appendChild(item);
  });

  if (!rows.length) {
    list.appendChild(
      el("p", "muted", total ? "当前筛选条件下无匹配日程。" : "暂无日程配置，点击左上角「新增日程」创建。"),
    );
  }
}

function copySchedule(source) {
  let id = `${source.id}_copy`;
  let index = 2;
  while (schedules().some((item) => item.id === id)) {
    id = `${source.id}_copy${index++}`;
  }
  const clone = JSON.parse(JSON.stringify(source));
  clone.id = id;
  clone.name = `${source.name || source.id}（副本）`;
  schedules().push(clone);
  ui.selectedSchedule = id;
  markDirty("schedules");
  renderScheduleList();
  renderScheduleForm();
}

async function deleteSchedule(schedule) {
  const ok = await confirmDialog({
    title: "确认删除该日程？",
    message: `将移除日程「${schedule.name || schedule.id}」（${schedule.time || "08:00"}），删除后不可恢复。`,
    confirmText: "确认删除",
    danger: true,
  });
  if (!ok) return;
  ui.config.schedules.schedules = schedules().filter((row) => row !== schedule && row.id !== schedule.id);
  if (ui.selectedSchedule === schedule.id) {
    ui.selectedSchedule = schedules()[0] ? schedules()[0].id : "";
  }
  markDirty("schedules");
  renderScheduleList();
  renderScheduleForm();
}

/** 立即调试执行指定日程。 */
async function runScheduleNow(schedule) {
  const sessionId = $("schedule-session") ? $("schedule-session").value : "";
  if (!sessionId) {
    toast("请先在右上角选择用于调试执行的会话");
    return;
  }
  const chain =
    (schedule.action_chain || []).map((step) => actionLabel(step.type) || step.type).join(" → ") || "未配置动作";
  const ok = await confirmDialog({
    title: "立即执行此日程？",
    message:
      `将在会话「${sessionId}」中立即触发执行：\n${schedule.time || "08:00"} ${schedule.name || schedule.id}：${chain}\n\n` +
      "本次调试将忽略时间、星期与前置条件限制，且不影响该日程的正常定时触发。",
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
      const replayStatus = {
        sent: "本次执行已完成",
        decided_silent: "本次执行已完成，未产生对外发言",
        ready_to_send: "本次执行正在等待发送确认",
        pending: "本次执行仍在处理中",
        generation_unknown: "本次执行状态待确认，请勿重复发起",
        failed: "本次执行失败，未重复执行",
      };
      toast(
        result.replayed
          ? replayStatus[result.status] || "已存在对应执行记录"
          : result.ok
            ? result.note || "执行已触发"
            : result.reason || "未能触发执行",
      );
      if (result.ok || result.replayed) refreshStatus();
    } catch (error) {
      retry = await confirmDialog({
        title: "未收到执行回执",
        message: `${error.message || "网络请求失败"}。重试仅查询同一次执行状态，不会重复触发。`,
        confirmText: "重试查询",
      });
    }
  } while (retry);
}

const REPEAT_KINDS = [
  { key: "daily", label: "每日" },
  { key: "weekly", label: "每周指定日期" },
  { key: "monthly", label: "每月指定日期" },
  { key: "every", label: "固定间隔（每 N 分钟）" },
  { key: "workdays", label: "工作日（周一至周五）" },
  { key: "once", label: "仅执行一次" },
  { key: "cron", label: "Cron 表达式（高级）" },
];

const REPEAT_DEFAULT_WINDOW = { start: "00:00", end: "23:59" };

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

function repeatPreview(schedule) {
  const repeat = repeatOf(schedule);
  const times = (repeat.at || []).filter((item) => /^\d{2}:\d{2}$/.test(item));
  const clocks = times.length ? times.join("、") : "08:00";
  if (repeat.kind === "cron") return `按 Cron「${repeat.expr || "未填写"}」触发`;
  if (repeat.kind === "once") return `${schedule.date || "下一次到点"} ${clocks}（执行后自动清理）`;
  if (repeat.kind === "every") {
    const window = repeat.window || REPEAT_DEFAULT_WINDOW;
    return `${window.start}-${window.end} 期间每 ${repeat.every_minutes || 60} 分钟`;
  }
  if (repeat.kind === "workdays") return `周一至周五 ${clocks}`;
  if (repeat.kind === "monthly") {
    const days = (repeat.month_days || []).join("、") || "1";
    return `每月 ${days} 日 ${clocks}`;
  }
  if (repeat.kind === "weekly") {
    const picked = new Set(repeat.weekdays || []);
    const label =
      WEEKDAYS.filter((day) => picked.has(day.key))
        .map((day) => day.label)
        .join(" ") || "未选星期";
    return `${label} ${clocks}`;
  }
  return `每日 ${clocks}`;
}

function scheduleRepeatBox(schedule) {
  const repeat = repeatOf(schedule);
  const box = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "触发频率与时间"));
  title.appendChild(tipBox("支持配置每日多时间点、间隔周期或 Cron 表达式；调度精度由世界时钟步长决定。"));
  box.appendChild(title);

  box.appendChild(
    selectField(
      "重复规则",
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
        markDirty("schedules");
        renderScheduleList();
        renderScheduleForm();
      },
      { hint: "「固定间隔」适合周期性巡检；高频率受单日限流保护（每日上限 24 次）。" },
    ),
  );

  if (repeat.kind === "cron") {
    box.appendChild(
      inputField(
        "Cron 表达式",
        repeat.expr || "",
        (value) => {
          repeat.expr = value.trim();
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        {
          hint: "五段式语法（分 时 日 月 周），例如 0 8 * * 1,3,5 表示每周一、三、五 08:00。",
          placeholder: "0 8 * * 1,3,5",
        },
      ),
    );
  } else if (repeat.kind !== "every") {
    box.appendChild(
      inputField(
        "触发时刻",
        (repeat.at || []).join(", "),
        (value) => {
          repeat.at = parseClockList(value);
          syncScheduleLegacy(schedule);
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        {
          hint: "24 小时制 HH:MM，多个时间点以逗号分隔（例如 08:00, 12:30, 22:30）。",
          placeholder: "08:00, 22:30",
        },
      ),
    );
  }

  if (repeat.kind === "weekly") {
    const wrapper = el("div", "field");
    wrapper.appendChild(fieldHead("指定星期", "仅在所选星期触发。"));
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
        markDirty("schedules");
        renderScheduleList();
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
        "每月日期",
        (repeat.month_days || []).join(", "),
        (value) => {
          const days = String(value || "")
            .split(CLOCK_SPLIT)
            .map((item) => Number(item))
            .filter((item) => Number.isInteger(item) && item >= 1 && item <= 31);
          repeat.month_days = Array.from(new Set(days)).sort((a, b) => a - b);
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        {
          hint: "填写 1~31，多个日期用逗号分隔；小月缺日自动跳过。",
          placeholder: "1, 15",
        },
      ),
    );
  }

  if (repeat.kind === "every") {
    const winGrid = el("div", "schedule-window-grid");
    winGrid.appendChild(
      inputField(
        "间隔（分钟）",
        repeat.every_minutes ?? 60,
        (value) => {
          repeat.every_minutes = Math.max(5, Math.min(1440, num(value, 60)));
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        {
          hint: "最小间隔 5 分钟。",
          type: "number",
          min: 5,
          step: 5,
        },
      ),
    );
    winGrid.appendChild(
      inputField(
        "起始时间",
        (repeat.window || REPEAT_DEFAULT_WINDOW).start,
        (value) => {
          repeat.window.start = parseClockList(value)[0];
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        { hint: "生效窗口开始时间，如 08:00。", placeholder: "08:00" },
      ),
    );
    winGrid.appendChild(
      inputField(
        "结束时间",
        (repeat.window || REPEAT_DEFAULT_WINDOW).end,
        (value) => {
          repeat.window.end = parseClockList(value)[0];
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        { hint: "生效窗口结束时间，如 22:30。", placeholder: "22:30" },
      ),
    );
    box.appendChild(winGrid);
  }

  if (repeat.kind === "once") {
    box.appendChild(
      inputField(
        "指定日期",
        schedule.date || "",
        (value) => {
          schedule.date = value.trim();
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        {
          hint: "格式为 YYYY-MM-DD；留空表示下一次到达指定时刻时触发。",
          placeholder: "2026-12-31",
        },
      ),
    );
  }

  const preview = el("p", "muted schedule-repeat-preview", `预计触发：${repeatPreview(schedule)}`);
  box.appendChild(preview);
  refreshRepeatPreview(schedule, preview);
  return box;
}

let repeatPreviewSeq = 0;

function refreshRepeatPreview(schedule, node) {
  const token = ++repeatPreviewSeq;
  const local = repeatPreview(schedule);
  node.textContent = `预计触发：${local}`;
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
        node.textContent = `预计触发：${(result && result.error) || "表达式解析失败"}（本地预览：${local}）`;
        return;
      }
      const exprs = (result.exprs || []).join(" / ");
      const cron = exprs ? `（Cron：${exprs}）` : "";
      const next = result.next_text ? ` · ${result.next_text}` : "";
      node.textContent = `预计触发：${result.when_text || local}${cron}${next}`;
    })
    .catch(() => {
      /* 兼容未开放预览接口的环境 */
    });
}

function renderScheduleEditorSegmented() {
  const seg = $("schedule-editor-seg");
  if (!seg) return;
  seg.innerHTML = "";
  const tabs = [
    { key: "basic", label: "基础与频率" },
    { key: "chain", label: "动作链与落点" },
    { key: "conditions", label: "触发条件与调试" },
  ];
  if (!tabs.some((item) => item.key === ui.scheduleEditorTab)) {
    ui.scheduleEditorTab = "basic";
  }
  tabs.forEach((tab) => {
    const btn = el(
      "button",
      `seg-item${ui.scheduleEditorTab === tab.key ? " on" : ""}`,
      tab.label,
    );
    btn.type = "button";
    btn.dataset.seg = tab.key;
    btn.addEventListener("click", () => {
      ui.scheduleEditorTab = tab.key;
      renderScheduleForm();
    });
    seg.appendChild(btn);
  });
}

function renameSchedule(schedule, newId) {
  const clean = String(newId || "").trim();
  const oldId = String(schedule.id || "");
  if (!clean) {
    toast("日程 ID 不能为空");
    renderScheduleForm();
    return;
  }
  if (clean === oldId) return;
  if (schedules().some((item) => item !== schedule && item.id === clean)) {
    toast(`日程 ID「${clean}」已存在`);
    renderScheduleForm();
    return;
  }
  schedule.id = clean;
  if (ui.selectedSchedule === oldId) ui.selectedSchedule = clean;

  // 同步更新动作库中「完成后触发日程」对该 ID 的引用
  let actionChanged = false;
  actions().forEach((action) => {
    if (action && action.on_complete && action.on_complete.schedule_id === oldId) {
      action.on_complete.schedule_id = clean;
      actionChanged = true;
    }
  });
  if (actionChanged) markDirty("world");
  markDirty("schedules");
  renderScheduleList();
  renderScheduleForm();
}

function renderScheduleForm() {
  const form = $("schedule-form");
  if (!form) return;
  bindDirtyChange(form, "schedules");
  form.innerHTML = "";

  const schedule = schedules().find((item) => item.id === ui.selectedSchedule);
  if ($("schedule-title")) {
    $("schedule-title").textContent = schedule ? schedule.name || schedule.id : "日程属性";
  }
  if ($("schedule-sub")) {
    const sub = $("schedule-sub");
    if (schedule) {
      sub.textContent = schedule.enabled === false ? `已停用 · ${schedule.id}` : schedule.id;
      sub.classList.remove("hidden");
    } else {
      sub.classList.add("hidden");
    }
  }
  if (!schedule) {
    if ($("schedule-editor-seg")) $("schedule-editor-seg").innerHTML = "";
    form.appendChild(el("p", "muted", "请从左侧选择一条日程进行编辑，或点击「新增日程」。"));
    return;
  }

  schedule.conditions = schedule.conditions || {};
  schedule.action_chain = schedule.action_chain || [];
  renderScheduleEditorSegmented();

  if (ui.scheduleEditorTab === "chain") {
    form.appendChild(
      checkboxField(
        "自动寻路至动作限定地点（推荐）",
        schedule.auto_travel === true,
        (value) => {
          schedule.auto_travel = value;
          markDirty("schedules");
          renderScheduleList();
        },
        {
          hint: "开启后，若某一步骤要求特定地点，角色将先自动移动至该地点再执行；关闭则跳过不满足地点的步骤。",
        },
      ),
    );
    form.appendChild(
      checkboxField(
        "智能补充执行意图（消耗一次模型调用）",
        schedule.smart === true,
        (value) => {
          schedule.smart = value;
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        {
          hint: "到达触发时刻时交由模型结合当前上下文补充动作意图，动作步骤与时长配置保持不变。",
        },
      ),
    );

    const scopeFor = $("schedule-session") ? $("schedule-session").value : "";
    form.appendChild(
      pickerField(
        "目标落点（会话 / 会话组）",
        schedule.sessions || [],
        scopeOptions({ withMembers: true, onlyFor: scopeFor }),
        (chosen) => {
          const groupIds = new Set(groups().map((item) => String(item.id)));
          const pickedGroups = chosen.filter((item) => groupIds.has(String(item)));
          schedule.sessions = pickedGroups.length ? pickedGroups : chosen;
          markDirty("schedules");
          renderScheduleList();
          renderScheduleForm();
        },
        {
          hint:
            "会话组与单个会话不可混选：选择会话组时由模型在组内择一作答；留空则对全部启用会话独立执行。",
          empty: "全部会话独立执行",
          exclusiveValues: groups().map((item) => item.id),
        },
      ),
    );

    form.appendChild(
      chainEditor(
        schedule.action_chain,
        (chain) => {
          schedule.action_chain = chain;
          markDirty("schedules");
          renderScheduleList();
        },
        { smart: schedule.smart === true },
      ),
    );
    return;
  }

  if (ui.scheduleEditorTab === "conditions") {
    const conditionBox = el("div", "subsection");
    const conditionTitle = el("div", "sub-title");
    conditionTitle.appendChild(el("span", "", "前置触发条件"));
    conditionTitle.appendChild(
      tipBox("仅当以下条件全部满足时才会触发本次日程；不满足则静默跳过。"),
    );
    conditionBox.appendChild(conditionTitle);
    conditionBox.appendChild(
      pickerField(
        "互斥状态（处于以下状态时不触发）",
        schedule.conditions.not_state || [],
        STATES.map((item) => ({ id: item.key, name: item.label, desc: item.key })),
        (chosen) => {
          schedule.conditions.not_state = chosen;
          markDirty("schedules");
        },
        { hint: "例如勾选「睡眠中」以避免熟睡期间误触发日常日程。", empty: "不限制" },
      ),
    );
    conditionBox.appendChild(
      inputField(
        "最低精力门槛",
        schedule.conditions.min_energy ?? "",
        (value) => {
          schedule.conditions.min_energy = value === "" ? null : num(value, 0);
          markDirty("schedules");
        },
        { hint: "精力低于该值时跳过本次调度（0~1，留空表示不限制）。", type: "number", step: "0.05" },
      ),
    );
    conditionBox.appendChild(
      pickerField(
        "限定触发地点",
        schedule.conditions.node_in || [],
        nodeItems(),
        (chosen) => {
          schedule.conditions.node_in = chosen;
          markDirty("schedules");
        },
        { hint: "仅角色当前位于所选地点之一时触发；留空表示不限制地点。", empty: "不限制" },
      ),
    );
    form.appendChild(conditionBox);

    const runBox = el("div", "schedule-debug-box");
    const runMeta = el("div");
    runMeta.appendChild(el("strong", "", "手动调试执行"));
    runMeta.appendChild(
      el(
        "p",
        "muted",
        "将忽略触发时刻与前置条件，在右上角所选调试会话中立即试跑本动作链（消息会实际发出）。",
      ),
    );
    const runButton = el("button", "ghost", "▶ 立即执行此日程");
    runButton.type = "button";
    runButton.addEventListener("click", () => runScheduleNow(schedule));
    runBox.appendChild(runMeta);
    runBox.appendChild(runButton);
    form.appendChild(runBox);
    return;
  }

  // 默认页签：基础与频率
  form.appendChild(
    inputField("日程 ID", schedule.id, (value) => renameSchedule(schedule, value), {
      hint: "内部唯一标识，用于动作库完成回调引用；改名将自动同步关联动作。",
    }),
  );
  form.appendChild(
    inputField(
      "日程名称",
      schedule.name || "",
      (value) => {
        schedule.name = value.trim();
        markDirty("schedules");
        renderScheduleList();
      },
      {
        hint: "用于列表展示的中文标题（留空则显示日程 ID）。",
        placeholder: "例如 夜间准备入睡",
      },
    ),
  );
  form.appendChild(
    inputField(
      "情境说明",
      schedule.note || "",
      (value) => {
        schedule.note = value.trim();
        markDirty("schedules");
      },
      {
        hint: "到点时随动作链一并注入角色上下文，说明执行背景与原因。",
        placeholder: "例如：结束一天活动，回卧室洗漱休息",
      },
    ),
  );
  form.appendChild(
    checkboxField("启用该日程", schedule.enabled !== false, (value) => {
      schedule.enabled = value;
      markDirty("schedules");
      renderScheduleList();
      renderScheduleForm();
    }),
  );
  form.appendChild(scheduleRepeatBox(schedule));
}

function addSchedule() {
  const id = `schedule_${Date.now().toString(36).slice(-4)}`;
  schedules().push({
    id,
    name: "新建日程",
    enabled: true,
    time: "08:00",
    days: WEEKDAYS.map((day) => day.key),
    action_chain: [{ type: actions()[0]?.id || "say", messages: [] }],
    conditions: {},
    priority: 5,
    auto_travel: true,
  });
  ui.selectedSchedule = id;
  ui.scheduleEditorTab = "basic";
  markDirty("schedules");
  renderScheduleList();
  renderScheduleForm();
}

/* ================================================================== */
/* 会话与会话组（角色本体嵌套会话 + 自由拖拽 + 弹窗编辑 + KPI + 临时会话）   */
/* ================================================================== */

let draggingSessionId = "";

function sessionDisplayName(sessionId) {
  const s = (ui.sessions || []).find((item) => item.session_id === sessionId);
  const note = s && String(s.note || "").trim();
  return note ? `${note}（${sessionId}）` : sessionId;
}

function sessionCompactName(sessionId) {
  const s = (ui.sessions || []).find((item) => item.session_id === sessionId);
  const note = s && String(s.note || "").trim();
  if (note) return note;
  if (typeof sessionShortName === "function") return sessionShortName(sessionId);
  return String(sessionId || "");
}

function groupOfSession(sessionId) {
  const wanted = String(sessionId || "");
  if (!wanted) return null;
  return groups().find((group) => Array.isArray(group.sessions) && group.sessions.includes(wanted)) || null;
}

/** 为新会话自动分配专属会话组（会话组=角色本体，每个新会话自带一个本体）。 */
function createAutoGroupForSession(session) {
  if (!session || !session.session_id) return null;
  const existing = groupOfSession(session.session_id);
  if (existing) return existing;
  const allGroups = groups();
  const usedIds = new Set(allGroups.map((g) => String(g.id || "")));
  const cleanNote = String(session.note || "").trim();
  if (!allGroups.length && !usedIds.has("default")) {
    const created = {
      id: "default",
      name: cleanNote || "默认会话组",
      main_session: session.session_id,
      sessions: [session.session_id],
    };
    allGroups.push(created);
    return created;
  }
  const rawTail = String(session.session_id || "").split(":").pop() || "";
  const tail = rawTail.replace(/[^a-zA-Z0-9_-]/g, "") || String(allGroups.length + 1);
  const baseId = `group_${tail}`;
  let candidate = baseId;
  let suffix = 2;
  while (usedIds.has(candidate)) {
    candidate = `${baseId}_${suffix++}`;
  }
  const created = {
    id: candidate,
    name: cleanNote || `会话组 · ${tail}`,
    main_session: session.session_id,
    sessions: [session.session_id],
  };
  allGroups.push(created);
  return created;
}

/** 原子同步单个会话的互斥归属：确保该会话最多仅存在于 1 个会话组中，原组空置时保留。 */
function applySessionGroupMembership(sessionId, targetGroupId) {
  const sid = String(sessionId || "");
  if (!sid) return;
  const allGroups = groups();
  allGroups.forEach((group) => {
    if (!Array.isArray(group.sessions)) group.sessions = [];
    if (group.sessions.includes(sid)) {
      group.sessions = group.sessions.filter((id) => id !== sid);
      if (group.main_session === sid) {
        group.main_session = group.sessions[0] || "";
      }
    }
  });
  const nextGroup = targetGroupId
    ? allGroups.find((group) => group.id === targetGroupId) || null
    : null;
  if (nextGroup) {
    if (!Array.isArray(nextGroup.sessions)) nextGroup.sessions = [];
    if (!nextGroup.sessions.includes(sid)) nextGroup.sessions.push(sid);
    if (!nextGroup.main_session || !nextGroup.sessions.includes(nextGroup.main_session)) {
      nextGroup.main_session = nextGroup.sessions[0] || sid;
    }
    ui.selectedGroup = nextGroup.id;
  }
}

/** 原子同步整组成员列表：先将待加入成员从其他组迁出，再更新目标组。 */
function applyGroupMembership(group, nextName, nextMembers, nextMain) {
  if (!group) return;
  const cleanMembers = Array.from(
    new Set((nextMembers || []).map((id) => String(id || "")).filter(Boolean)),
  );
  const memberSet = new Set(cleanMembers);

  groups().forEach((other) => {
    if (other === group) return;
    if (!Array.isArray(other.sessions)) other.sessions = [];
    const remaining = other.sessions.filter((id) => !memberSet.has(id));
    if (remaining.length !== other.sessions.length) {
      other.sessions = remaining;
      if (!remaining.includes(other.main_session)) {
        other.main_session = remaining[0] || "";
      }
    }
  });

  const trimmedName = String(nextName || "").trim();
  if (trimmedName) group.name = trimmedName;
  group.sessions = cleanMembers;
  group.main_session = cleanMembers.includes(nextMain) ? nextMain : (cleanMembers[0] || "");
}

function renderSessionKpi() {
  const host = $("session-kpi-grid");
  if (!host) return;
  host.innerHTML = "";

  const allSessions = ui.sessions || [];
  const totalSessions = allSessions.length;
  const enabledSessions = allSessions.filter((s) => s.enabled !== false).length;
  const allGroups = groups();
  const groupCount = allGroups.length;
  const activeGroupCount = allGroups.filter((g) => (g.sessions || []).length > 0).length;
  const emptyGroupCount = groupCount - activeGroupCount;
  const activeTemp = (ui.tempSessions || []).filter((t) => !t.archived && t.state === "active").length;
  const tempCfg = tempSessionConfig();
  const tempOn = tempCfg.enabled !== false;

  const addCard = (label, value, sub) => {
    const card = el("div", "memory-kpi");
    card.appendChild(el("div", "memory-kpi-label", label));
    card.appendChild(el("div", "memory-kpi-val", value));
    card.appendChild(el("div", "memory-kpi-sub", sub));
    host.appendChild(card);
  };

  addCard("角色本体（会话组）", `${groupCount} 个`, `挂载中 ${activeGroupCount} 个 · 空组保留 ${emptyGroupCount} 个`);
  addCard("接入会话（白名单）", `${enabledSessions} / ${totalSessions}`, "已启用 / 总接入数");
  addCard("活跃临时会话", `${activeTemp} 个`, `累计记录 ${(ui.tempSessions || []).length} 条`);
  addCard("临时私聊接管", tempOn ? "已启用" : "已关闭", tempOn ? `每轮上限 ${tempCfg.max_rounds || 10} 轮` : "仅接收白名单消息");
}

async function handleSessionDrop(sessionId, targetGroupId) {
  const sid = String(sessionId || "");
  if (!sid || !targetGroupId) return;
  const prevGroup = groupOfSession(sid);
  const targetGroup = groups().find((g) => g.id === targetGroupId) || null;
  if (!targetGroup || (prevGroup && prevGroup.id === targetGroup.id)) return;

  const existingOthers = (targetGroup.sessions || []).filter((id) => id !== sid);
  if (existingOthers.length >= 1) {
    const agreed = await confirmGroupPrivacyNotice(
      "移入共享会话组前请阅读隐私须知",
      "确认移入",
    );
    if (!agreed) return;
  }

  applySessionGroupMembership(sid, targetGroup.id);
  markDirty("sessions");
  renderSessionBoard();
  renderSessionSelects();
  toast(`已将「${sessionCompactName(sid)}」移入「${targetGroup.name || targetGroup.id}」`);
}

function buildDraggableSessionRow(session, group, nodeLabelMap) {
  const enabled = session.enabled !== false;
  const row = el("div", `list-item session-drag-row${enabled ? "" : " off"}`);
  row.draggable = true;
  row.dataset.sessionId = session.session_id;

  row.addEventListener("dragstart", (event) => {
    if (event.target && event.target.closest("button, input, select, textarea")) {
      event.preventDefault();
      return;
    }
    draggingSessionId = session.session_id;
    row.classList.add("dragging");
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", session.session_id);
    }
  });
  row.addEventListener("dragend", () => {
    draggingSessionId = "";
    row.classList.remove("dragging");
    document.querySelectorAll(".group-container-card.drag-over").forEach((node) => {
      node.classList.remove("drag-over");
    });
  });

  const mainWrap = el("div", "session-row-main");
  const handle = el("span", "drag-handle", "⠿");
  handle.title = "按住拖拽移入其他会话组";
  mainWrap.appendChild(handle);

  const toggle = document.createElement("input");
  toggle.type = "checkbox";
  toggle.className = "vw-switch";
  toggle.checked = enabled;
  toggle.title = enabled ? "已启用，点击停用" : "已停用，点击启用";
  toggle.addEventListener("change", () => {
    session.enabled = toggle.checked;
    markDirty("sessions");
    renderSessionBoard();
    renderSessionSelects();
  });
  mainWrap.appendChild(toggle);

  const body = el("div", "session-row-body");
  const topRow = el("div", "session-row-top");
  const nameEl = el("span", "session-row-name", sessionCompactName(session.session_id));
  nameEl.title = session.session_id;
  topRow.appendChild(nameEl);
  topRow.appendChild(el("span", "badge", session.type === "private" ? "私聊" : "群聊"));
  topRow.appendChild(el("span", "badge", session.platform || "未知平台"));
  if (group && group.main_session === session.session_id) {
    topRow.appendChild(el("span", "badge on", "代表"));
  }
  body.appendChild(topRow);

  const modeKey = session.cold_start_mode || "awakening";
  const modeObj = COLD_START_MODES.find((m) => m.key === modeKey) || COLD_START_MODES[0];
  const curNode = session.cold_start_node || nodes()[0]?.id || "bedroom";
  const curNodeLabel = nodeLabelMap.get(curNode) || curNode;
  const metaParts = [session.session_id];
  const position = (ui.overview || []).find((entry) => entry.session_id === session.session_id);
  if (position) {
    const stateLabel = stateLabelOf(position.state, position);
    metaParts.push(`当前：${position.node_name || position.node_id} · ${stateLabel} · 心情 ${position.mood}`);
  }
  metaParts.push(`冷启动：${modeObj.label}（${curNodeLabel}）`);
  const metaLine = el("div", "session-row-meta meta", metaParts.join(" · "));
  metaLine.title = metaParts.join(" · ");
  body.appendChild(metaLine);

  mainWrap.appendChild(body);
  row.appendChild(mainWrap);

  const actionsWrap = el("div", "list-actions");
  const editBtn = el("button", "small", "编辑");
  editBtn.type = "button";
  editBtn.addEventListener("click", () => openSessionEditModal(session));
  actionsWrap.appendChild(editBtn);

  const delBtn = el("button", "icon-btn danger", "🗑");
  delBtn.type = "button";
  delBtn.title = "从白名单移除该会话（会话组本体保留）";
  delBtn.addEventListener("click", () => deleteSessionItem(session));
  actionsWrap.appendChild(delBtn);
  row.appendChild(actionsWrap);

  return row;
}

function renderSessionBoard() {
  bindScheduleAndSessionControls();
  const groupHost = $("group-list");
  const ungroupedHost = $("session-list");
  if (!groupHost) return;
  bindDirtyChange($("session-pane"), "sessions");

  groupHost.innerHTML = "";
  if (ungroupedHost) {
    ungroupedHost.innerHTML = "";
    ungroupedHost.classList.add("hidden");
  }

  const allGroups = groups();
  const allSessions = ui.sessions || [];
  const enabledTotal = allSessions.filter((s) => s.enabled !== false).length;
  if ($("session-group-count")) {
    $("session-group-count").textContent = `${allGroups.length} 组`;
  }
  if ($("session-whitelist-count")) {
    $("session-whitelist-count").textContent = `${enabledTotal} / ${allSessions.length} 个会话`;
  }

  const kw = String(ui.sessionSearch || "").trim().toLowerCase();
  const sessionMap = new Map(allSessions.map((s) => [s.session_id, s]));
  const nodeLabelMap = new Map(nodes().map((n) => [n.id, n.name || n.id]));

  const matchesSession = (session) => {
    if (!kw) return true;
    return [session.session_id, session.note, session.platform]
      .map((v) => String(v || "").toLowerCase())
      .join(" ")
      .includes(kw);
  };

  let visibleGroupCount = 0;
  allGroups.forEach((group) => {
    const memberIds = Array.isArray(group.sessions) ? group.sessions : [];
    const memberSessions = memberIds.map((id) => sessionMap.get(id)).filter(Boolean);
    const groupText = `${group.name || ""} ${group.id || ""}`.toLowerCase();
    const groupMatches = !kw || groupText.includes(kw);
    const visibleMembers = groupMatches
      ? memberSessions
      : memberSessions.filter(matchesSession);
    if (kw && !groupMatches && !visibleMembers.length) return;
    visibleGroupCount += 1;

    const card = el("div", "group-container-card");
    card.dataset.groupId = group.id;

    card.addEventListener("dragover", (event) => {
      const dragged = draggingSessionId;
      if (dragged && Array.isArray(group.sessions) && group.sessions.includes(dragged)) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      card.classList.add("drag-over");
    });
    card.addEventListener("dragleave", (event) => {
      if (event.relatedTarget && card.contains(event.relatedTarget)) return;
      card.classList.remove("drag-over");
    });
    card.addEventListener("drop", (event) => {
      event.preventDefault();
      card.classList.remove("drag-over");
      const sid = (event.dataTransfer && event.dataTransfer.getData("text/plain")) || draggingSessionId;
      if (sid) handleSessionDrop(sid, group.id);
    });

    const head = el("div", "group-container-head");
    const titleWrap = el("div", "group-row-top");
    titleWrap.appendChild(el("strong", "", `🔗 ${group.name || group.id}`));
    titleWrap.appendChild(
      el(
        "span",
        `badge${memberSessions.length ? " on" : ""}`,
        memberSessions.length ? `${memberSessions.length} 个会话` : "空本体 · 待挂载",
      ),
    );
    const mainPos = group.main_session
      ? (ui.overview || []).find((entry) => entry.session_id === group.main_session)
      : null;
    if (mainPos) {
      titleWrap.appendChild(
        el(
          "span",
          "meta",
          `当前：${mainPos.node_name || mainPos.node_id} · ${stateLabelOf(mainPos.state, mainPos)}`,
        ),
      );
    }
    head.appendChild(titleWrap);

    const actionsWrap = el("div", "list-actions");
    const editBtn = el("button", "small", "编辑");
    editBtn.type = "button";
    editBtn.addEventListener("click", () => openGroupEditModal(group));
    actionsWrap.appendChild(editBtn);

    const delBtn = el("button", "small danger", "删除");
    delBtn.type = "button";
    delBtn.addEventListener("click", () => deleteGroupItem(group));
    actionsWrap.appendChild(delBtn);
    head.appendChild(actionsWrap);
    card.appendChild(head);

    const dropzone = el("div", "group-sessions-dropzone");
    if (!memberSessions.length) {
      dropzone.appendChild(
        el("div", "group-empty-drop", "空会话组（本体已保留）· 将任意会话拖拽至此区域即可挂载"),
      );
    } else if (!visibleMembers.length) {
      dropzone.appendChild(el("p", "muted", "当前筛选词下该组无匹配会话。"));
    } else {
      visibleMembers.forEach((session) => {
        dropzone.appendChild(buildDraggableSessionRow(session, group, nodeLabelMap));
      });
    }
    card.appendChild(dropzone);
    groupHost.appendChild(card);
  });

  if (!visibleGroupCount) {
    groupHost.appendChild(
      el(
        "p",
        "muted",
        allGroups.length
          ? "当前筛选条件下无匹配的会话组或会话。"
          : "暂无会话组。上方添加新会话将自动创建专属会话组，也可点击右上角「+ 新增会话组」。",
      ),
    );
  }

  // 遗留未归属会话兜底展示：支持拖拽迁入上方会话组或一键各自建组
  const allUngrouped = allSessions.filter((s) => !groupOfSession(s.session_id));
  const visibleUngrouped = kw ? allUngrouped.filter(matchesSession) : allUngrouped;
  if (ungroupedHost && visibleUngrouped.length) {
    ungroupedHost.classList.remove("hidden");
    const bucket = el("div", "group-container-card ungrouped-bucket");
    const head = el("div", "group-container-head");
    const titleWrap = el("div", "group-row-top");
    titleWrap.appendChild(el("strong", "", "未归属会话（历史数据）"));
    titleWrap.appendChild(el("span", "badge", `${visibleUngrouped.length} 个`));
    head.appendChild(titleWrap);

    const batchBtn = el("button", "small primary", "+ 一键各自建组");
    batchBtn.type = "button";
    batchBtn.addEventListener("click", () => {
      allUngrouped.forEach((s) => createAutoGroupForSession(s));
      markDirty("sessions");
      renderSessionBoard();
      renderSessionSelects();
      toast(`已为 ${allUngrouped.length} 个历史会话创建专属会话组`);
    });
    head.appendChild(batchBtn);
    bucket.appendChild(head);

    const zone = el("div", "group-sessions-dropzone");
    visibleUngrouped.forEach((session) => {
      zone.appendChild(buildDraggableSessionRow(session, null, nodeLabelMap));
    });
    bucket.appendChild(zone);
    ungroupedHost.appendChild(bucket);
  }

  renderSessionKpi();
}

function renderSessionList() {
  renderSessionBoard();
}

function openSessionEditModal(session) {
  if (!session) return;
  const prevGroup = groupOfSession(session.session_id);
  const nodeChoices = nodes().map((n) => ({
    key: n.id,
    label: `${n.name || n.id}（${n.id}）`,
  }));
  const defaultNode = (nodeChoices[0] && nodeChoices[0].key) || "bedroom";
  const draft = {
    enabled: session.enabled !== false,
    note: session.note || "",
    targetGroupId: prevGroup ? prevGroup.id : "",
    cold_start_mode: session.cold_start_mode || "awakening",
    cold_start_node: session.cold_start_node || defaultNode,
    cold_start_prompt: session.cold_start_prompt || "",
    privacyAck: false,
  };

  const needsPrivacyAck = () => {
    if (!draft.targetGroupId) return false;
    const target = groups().find((g) => g.id === draft.targetGroupId);
    if (!target) return false;
    if (prevGroup && prevGroup.id === target.id) return false;
    return (target.sessions || []).some((id) => id !== session.session_id);
  };

  openCustomDialog({
    title: "编辑白名单会话",
    hint: `${session.type === "private" ? "私聊" : "群聊"} · ${session.session_id}`,
    confirmText: "保存修改",
    build: (body) => {
      const form = el("div", "session-modal-form");

      const enableRow = el("label", "picker-row");
      const enableBox = document.createElement("input");
      enableBox.type = "checkbox";
      enableBox.checked = draft.enabled;
      enableBox.addEventListener("change", () => {
        draft.enabled = enableBox.checked;
      });
      enableRow.appendChild(enableBox);
      enableRow.appendChild(el("span", "", "启用该会话（关闭后暂停接入虚拟世界）"));
      form.appendChild(enableRow);

      form.appendChild(
        inputField(
          "备注称呼",
          draft.note,
          (value) => {
            draft.note = value;
          },
          {
            hint: "作为角色识别该会话的称呼；留空时默认使用群名或号码。",
            placeholder: "例如：核心交流群 / 好友私聊",
          },
        ),
      );

      const groupField = el("div", "field");
      groupField.appendChild(
        fieldHead(
          "所属会话组（单选）",
          "每个会话最多归属 1 个会话组；切换分组将自动离开原会话组。",
        ),
      );
      const groupSelect = document.createElement("select");
      groupSelect.className = "session-group-select";
      groupSelect.appendChild(option("", "移出所属会话组（未归属）"));
      groups().forEach((g) => {
        groupSelect.appendChild(option(g.id, `${g.name || g.id}（${(g.sessions || []).length} 个成员）`));
      });
      groupSelect.value = draft.targetGroupId;
      groupField.appendChild(groupSelect);
      form.appendChild(groupField);

      const privacyBox = el("div", "privacy-inline-box hidden");
      privacyBox.appendChild(privacyNoticeBody());
      const ackRow = el("label", "picker-row privacy-ack");
      const ackBox = document.createElement("input");
      ackBox.type = "checkbox";
      ackRow.appendChild(ackBox);
      ackRow.appendChild(el("span", "", "我已阅读并理解上述跨对话隐私边界"));
      privacyBox.appendChild(ackRow);
      form.appendChild(privacyBox);

      const syncPrivacy = () => {
        const required = needsPrivacyAck();
        privacyBox.classList.toggle("hidden", !required);
        if (!required) {
          draft.privacyAck = false;
          ackBox.checked = false;
        }
        const okBtn = $("dialog-ok");
        if (okBtn) okBtn.disabled = required && !draft.privacyAck;
        const err = $("dialog-error");
        if (err && (!required || draft.privacyAck)) err.textContent = "";
      };

      groupSelect.addEventListener("change", () => {
        draft.targetGroupId = groupSelect.value;
        draft.privacyAck = false;
        ackBox.checked = false;
        syncPrivacy();
      });
      ackBox.addEventListener("change", () => {
        draft.privacyAck = ackBox.checked;
        syncPrivacy();
      });

      const coldWrap = el("div", "field");
      coldWrap.appendChild(fieldHead("冷启动设置", "角色在该会话首次苏醒或上线时的开场方式与初始位置。"));
      const coldGrid = el("div", "session-coldstart-grid");

      const modeLabel = el("label");
      modeLabel.appendChild(el("span", "", "冷启动模式"));
      const modeSelect = document.createElement("select");
      COLD_START_MODES.forEach((m) => modeSelect.appendChild(option(m.key, m.label)));
      modeSelect.value = draft.cold_start_mode;
      modeLabel.appendChild(modeSelect);
      coldGrid.appendChild(modeLabel);

      const nodeLabelEl = el("label");
      nodeLabelEl.appendChild(el("span", "", "冷启动出生点"));
      const nodeSelect = document.createElement("select");
      (nodeChoices.length ? nodeChoices : [{ key: "bedroom", label: "bedroom" }]).forEach((n) =>
        nodeSelect.appendChild(option(n.key, n.label)),
      );
      if (!nodeChoices.some((n) => n.key === draft.cold_start_node)) {
        nodeSelect.appendChild(option(draft.cold_start_node, draft.cold_start_node));
      }
      nodeSelect.value = draft.cold_start_node;
      nodeSelect.addEventListener("change", () => {
        draft.cold_start_node = nodeSelect.value;
      });
      nodeLabelEl.appendChild(nodeSelect);
      coldGrid.appendChild(nodeLabelEl);
      coldWrap.appendChild(coldGrid);

      const customWrap = el("div", "session-coldstart-custom");
      const customInput = document.createElement("input");
      customInput.type = "text";
      customInput.placeholder = "自定义开场情景提示（可选）";
      customInput.value = draft.cold_start_prompt;
      customInput.addEventListener("input", () => {
        draft.cold_start_prompt = customInput.value;
      });
      customWrap.appendChild(customInput);
      customWrap.classList.toggle("hidden", draft.cold_start_mode !== "custom");
      modeSelect.addEventListener("change", () => {
        draft.cold_start_mode = modeSelect.value;
        customWrap.classList.toggle("hidden", draft.cold_start_mode !== "custom");
      });
      coldWrap.appendChild(customWrap);
      form.appendChild(coldWrap);

      body.appendChild(form);
      syncPrivacy();
    },
    onSubmit: () => {
      if (needsPrivacyAck() && !draft.privacyAck) {
        const err = $("dialog-error");
        if (err) err.textContent = "请先勾选确认跨对话隐私边界声明。";
        return false;
      }
      session.enabled = draft.enabled;
      session.note = draft.note.trim();
      session.cold_start_mode = draft.cold_start_mode;
      session.cold_start_node = draft.cold_start_node;
      session.cold_start_prompt = draft.cold_start_mode === "custom" ? draft.cold_start_prompt.trim() : "";
      applySessionGroupMembership(session.session_id, draft.targetGroupId);
      ui.config.sessions.sessions = ui.sessions;
      markDirty("sessions");
      renderSessionList();
      renderSessionSelects();
      return true;
    },
    onDismiss: () => {
      if ($("dialog-ok")) $("dialog-ok").disabled = false;
    },
  });
}

async function deleteSessionItem(session) {
  const ok = await confirmDialog({
    title: "确认移除白名单会话？",
    message: `将移除会话「${sessionDisplayName(session.session_id)}」，所属会话组本体将继续保留（不会删除角色数据）。`,
    confirmText: "确认移除",
    danger: true,
  });
  if (!ok) return;
  const targetId = session.session_id;
  ui.sessions = ui.sessions.filter((row) => row.session_id !== targetId);
  ui.config.sessions.sessions = ui.sessions;

  // 清理所属会话组中的该成员引用；即使组内成员清空，仍保留会话组本体
  groups().forEach((group) => {
    if (Array.isArray(group.sessions) && group.sessions.includes(targetId)) {
      group.sessions = group.sessions.filter((id) => id !== targetId);
      if (group.main_session === targetId) {
        group.main_session = group.sessions[0] || "";
      }
    }
  });

  markDirty("sessions");
  renderSessionBoard();
  renderSessionSelects();
}

/* ---------------- 临时会话与规则 ---------------- */

function tempSourceText(source) {
  return source === "group_temp" ? "群临时会话" : "好友私聊";
}

function tempStateText(state) {
  if (state === "active") return "活跃中";
  if (state === "expired") return "已到期（待末轮收尾）";
  if (state === "released") return "已解除接管（恢复宿主默认路由）";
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
      el("p", "muted", `读取临时会话列表失败：${error && error.message ? error.message : error}`),
    );
    return;
  }
  renderTempSessionList();
  renderSessionKpi();
}

function renderTempSessionList() {
  const list = $("temp-session-list");
  if (!list) return;
  const items = Array.isArray(ui.tempSessions) ? ui.tempSessions : [];
  if ($("temp-session-count")) {
    $("temp-session-count").textContent = `${items.length} 条`;
  }
  list.innerHTML = "";
  if (!items.length) {
    list.appendChild(
      el("p", "muted", "暂无临时会话记录；当角色主动私聊非白名单联系人后将在此展示。"),
    );
    return;
  }
  const buckets = [
    ["active", "活跃中", items.filter((item) => !item.archived && item.state === "active")],
    ["ended", "已结束", items.filter((item) => !item.archived && item.state !== "active")],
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
          `${tempSourceText(row.source)} · 创建于 ${tempTimeText(row.created_at)} · ${
            Number(row.rounds) || 0
          } 轮 · ${tempStateText(row.state)}`,
        ),
      );
      const summary = String(row.summary || "").trim();
      if (summary) {
        info.appendChild(el("div", "meta", `会话摘要：${summary}`));
      }
      item.appendChild(info);

      const toggle = el("button", "small", row.archived ? "恢复" : "归档");
      toggle.type = "button";
      toggle.addEventListener("click", async () => {
        toggle.disabled = true;
        try {
          await apiPost("temp_sessions/archive", {
            umo: row.umo,
            archived: !row.archived,
          });
          await loadTempSessions();
        } catch (error) {
          toast(`更新归档状态失败：${error && error.message ? error.message : error}`, "danger");
        } finally {
          toggle.disabled = false;
        }
      });

      const box = el("div", "list-actions");
      box.appendChild(toggle);
      if (row.state !== "released") {
        const release = el("button", "small", "解除接管");
        release.type = "button";
        release.title = "停止由虚拟世界接管该联系人私聊，恢复宿主默认路由";
        release.addEventListener("click", async () => {
          const sure = await confirmDialog({
            title: "确认解除接管？",
            message: `解除对 ${row.umo} 的接管后，对方后续消息将交由 AstrBot 默认路由处理。`,
            confirmText: "解除接管",
          });
          if (!sure) return;
          release.disabled = true;
          try {
            await apiPost("temp_sessions/release", { umo: row.umo });
            toast("已解除对该联系人的临时私聊接管");
            await loadTempSessions();
          } catch (error) {
            toast(`解除接管失败：${error && error.message ? error.message : error}`, "danger");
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

function tempSessionConfig() {
  if (!ui.config.world) ui.config.world = {};
  if (!ui.config.world.temp_session) ui.config.world.temp_session = {};
  return ui.config.world.temp_session;
}

function tempLevelChoices() {
  const profile = (ui.config.world && ui.config.world.profile) || {};
  const levels = Array.isArray(profile.levels) ? profile.levels : [];
  return levels.map((level, index) => [
    String(index),
    String((level && level.name) || `第 ${index + 1} 档`),
  ]);
}

function tempConfigInput(node, field) {
  const input = node.querySelector("input, select");
  if (input) {
    input.id = `temp-config-${field.replace(/_/g, "-")}`;
    input.name = `temp_session.${field}`;
  }
  return node;
}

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
    "配置主动发起非白名单私聊时的生命周期、熟人豁免门槛与群临时会话接管策略。",
    "",
    "temp_session",
  );
  section.id = "temp-config-card";
  const fields = section._fields;
  fields.classList.add("temp-rules-grid");
  const rows = [];

  const enabled = checkboxField(
    "自动接管临时会话",
    cfg.enabled !== false,
    (value) => {
      cfg.enabled = !!value;
      markDirty("world");
      renderSessionKpi();
    },
  );
  rows.push(
    tempConfigRow(
      tempConfigInput(enabled, "enabled"),
      "关闭后，角色向未加入白名单用户发送消息时不再自动建立临时接管（已有记录保留）。",
    ),
  );

  const group = checkboxField(
    "接管群临时会话",
    cfg.group_temp !== false,
    (value) => {
      cfg.group_temp = !!value;
      markDirty("world");
    },
  );
  rows.push(
    tempConfigRow(
      tempConfigInput(group, "group_temp"),
      "从群聊发起的私聊同样纳入临时会话接管；关闭则仅接管好友私聊。",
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
          toast(`${label}须为 ${min}~${max} 之间的整数，已恢复原值`, "danger");
          if (input) input.value = String(cfg[field] ?? "");
          return;
        }
        cfg[field] = next;
        markDirty("world");
        renderSessionKpi();
      },
      { type: "number", min, max, step: 1 },
    );
    input = node.querySelector("input");
    return tempConfigRow(tempConfigInput(node, field), hint);
  };

  rows.push(
    numberRow(
      "ttl_minutes",
      "有效期（分钟）",
      1,
      1440,
      "超时后标记为「已到期」；对方再次发言时完成末轮收尾后结束。",
    ),
  );
  rows.push(
    numberRow(
      "max_rounds",
      "单次最大轮数",
      1,
      200,
      "用户发言与角色回复合计计为 1 轮，达到上限后自动结束。",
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
      "启用后，达到熟人门槛的联系人不受有效期限制，保持长期上下文连续性。",
    ),
  );

  const choices = tempLevelChoices();
  const current = Number(cfg.familiar_level);
  const levelValue = String(Number.isInteger(current) ? current : 0);
  const level = selectField(
    "熟人认定门槛",
    levelValue,
    choices.length ? choices : [[levelValue, "暂未读取到关系等级"]],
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
      "达到或高于该关系等级即视为熟人，不参与临时会话到期清理。",
    ),
  );

  rows.forEach((row) => fields.appendChild(row));
  host.appendChild(section);
}

/* ---------------- 会话组与隐私须知 ---------------- */

function groups() {
  if (!ui.config.sessions) ui.config.sessions = { sessions: [], groups: [] };
  if (!Array.isArray(ui.config.sessions.groups)) ui.config.sessions.groups = [];
  return ui.config.sessions.groups;
}

function renderGroupList() {
  renderSessionBoard();
}

async function deleteGroupItem(group) {
  const memberCount = Array.isArray(group.sessions) ? group.sessions.length : 0;
  const msg = memberCount
    ? `将删除会话组「${group.name || group.id}」，原挂载的 ${memberCount} 个会话将移至「未归属会话」区域（不会从白名单移除）。`
    : `将移除空会话组「${group.name || group.id}」，后续可随时重新新增。`;
  const ok = await confirmDialog({
    title: "确认删除该会话组？",
    message: msg,
    confirmText: "确认删除",
    danger: true,
  });
  if (!ok) return;
  ui.config.sessions.groups = groups().filter((row) => row.id !== group.id);
  if (ui.selectedGroup === group.id) ui.selectedGroup = "";
  markDirty("sessions");
  renderSessionBoard();
  renderSessionSelects();
}

function openGroupEditModal(group) {
  const isCreate = !group;
  const initialMembers = new Set(group && Array.isArray(group.sessions) ? group.sessions : []);
  const draft = {
    name: group ? (group.name || "") : "新建会话组",
    members: group && Array.isArray(group.sessions) ? [...group.sessions] : [],
    main_session: group ? (group.main_session || "") : "",
    privacyAck: false,
  };
  const ensureMain = () => {
    if (!draft.members.includes(draft.main_session)) {
      draft.main_session = draft.members[0] || "";
    }
  };
  ensureMain();

  const hasNewSharedMember = () =>
    draft.members.length >= 2 && draft.members.some((id) => !initialMembers.has(id));
  const needsPrivacyAck = () => isCreate || hasNewSharedMember();

  openCustomDialog({
    title: isCreate ? "新增会话组" : "编辑会话组",
    hint: "同一会话组内的群聊与私聊共享同一个角色个体与记忆；每个会话最多归属 1 个会话组。",
    confirmText: isCreate ? "创建会话组" : "保存会话组",
    build: (body) => {
      const form = el("div", "group-modal-form");

      form.appendChild(
        inputField(
          "会话组名称",
          draft.name,
          (value) => {
            draft.name = value;
            const err = $("dialog-error");
            if (err && value.trim()) err.textContent = "";
          },
          {
            hint: "用于区分当前角色组，同时将在提示词来源标注及地图定位中展示。",
            placeholder: "例如：默认会话组",
          },
        ),
      );

      const membersSection = el("div", "field");
      const assignSection = el("div", "field");
      const assignPanel = el("div", "group-assign-panel");
      assignSection.appendChild(assignPanel);

      const privacyBox = el("div", "privacy-inline-box hidden");
      privacyBox.appendChild(privacyNoticeBody());
      const ackRow = el("label", "picker-row privacy-ack");
      const ackBox = document.createElement("input");
      ackBox.type = "checkbox";
      ackRow.appendChild(ackBox);
      ackRow.appendChild(el("span", "", "我已阅读并理解上述跨对话隐私边界"));
      privacyBox.appendChild(ackRow);

      form.appendChild(membersSection);
      form.appendChild(assignSection);
      form.appendChild(privacyBox);
      form.appendChild(
        el(
          "div",
          "meta",
          "提示：组内各成员的状态、位置与日程均存储于「代表会话」名下；移出后的成员将恢复独立运行。",
        ),
      );

      const syncPrivacy = () => {
        const required = needsPrivacyAck();
        privacyBox.classList.toggle("hidden", !required);
        if (!required) {
          draft.privacyAck = false;
          ackBox.checked = false;
        }
        const okBtn = $("dialog-ok");
        if (okBtn) okBtn.disabled = required && !draft.privacyAck;
        const err = $("dialog-error");
        if (err && (!required || draft.privacyAck)) err.textContent = "";
      };

      const rerenderEditorContent = () => {
        ensureMain();
        membersSection.innerHTML = "";
        membersSection.appendChild(
          fieldHead(
            `当前组内成员（${draft.members.length}）`,
            "组内成员共享同一份状态与记忆档案；至少保留 1 名代表会话用于持久化数据。",
          ),
        );

        if (!draft.members.length) {
          membersSection.appendChild(
            el("p", "muted", "暂无成员，可从下方列表加入或迁入白名单会话。"),
          );
        } else {
          const memberList = el("div", "group-member-list");
          draft.members.forEach((id) => {
            const isMain = id === draft.main_session;
            const sessionObj = (ui.sessions || []).find((s) => s.session_id === id);
            const typeText = sessionObj && sessionObj.type === "private" ? "私聊" : "群聊";
            const shortId = typeof sessionShortName === "function" ? sessionShortName(id) : id;
            const prevOwner = groupOfSession(id);
            const migrateNote =
              prevOwner && (!group || prevOwner.id !== group.id)
                ? ` · 将从「${prevOwner.name || prevOwner.id}」迁出`
                : "";

            const row = el("div", `group-member-row${isMain ? " is-main" : ""}`);
            const info = el("div", "group-member-info");
            info.appendChild(el("span", "group-member-name", sessionCompactName(id)));
            info.appendChild(
              el("span", "group-member-id", `${typeText} · ${shortId}${migrateNote}`),
            );
            row.appendChild(info);

            const actionsWrap = el("div", "group-member-actions");
            if (isMain) {
              actionsWrap.appendChild(el("span", "badge on", "代表"));
            } else {
              const setMainBtn = el("button", "small ghost", "设为代表");
              setMainBtn.type = "button";
              setMainBtn.addEventListener("click", () => {
                draft.main_session = id;
                rerenderEditorContent();
              });
              actionsWrap.appendChild(setMainBtn);
            }
            const removeBtn = el("button", "small ghost danger", "移出");
            removeBtn.type = "button";
            removeBtn.addEventListener("click", () => {
              draft.members = draft.members.filter((item) => item !== id);
              rerenderEditorContent();
            });
            actionsWrap.appendChild(removeBtn);
            row.appendChild(actionsWrap);
            memberList.appendChild(row);
          });
          membersSection.appendChild(memberList);
        }

        assignPanel.innerHTML = "";
        const memberSet = new Set(draft.members);
        const allSessions = ui.sessions || [];
        const unassigned = allSessions.filter(
          (s) => !memberSet.has(s.session_id) && !groupOfSession(s.session_id),
        );
        const inOthers = allSessions.filter((s) => {
          if (memberSet.has(s.session_id)) return false;
          const owner = groupOfSession(s.session_id);
          return owner && (!group || owner.id !== group.id);
        });

        const buildAssignRow = (session, ownerGroup) => {
          const row = el("div", "group-assign-row");
          const info = el("div", "group-assign-info");
          const typeText = session.type === "private" ? "私聊" : "群聊";
          info.appendChild(el("span", "group-assign-name", sessionCompactName(session.session_id)));
          info.appendChild(
            el(
              "span",
              "group-assign-meta",
              ownerGroup
                ? `${typeText} · 属于「${ownerGroup.name || ownerGroup.id}」`
                : `${typeText} · ${typeof sessionShortName === "function" ? sessionShortName(session.session_id) : session.session_id}`,
            ),
          );
          row.appendChild(info);

          const btn = el(
            "button",
            `small${ownerGroup ? " ghost" : " primary"}`,
            ownerGroup ? "迁入本组" : "+ 加入本组",
          );
          btn.type = "button";
          btn.addEventListener("click", () => {
            if (!memberSet.has(session.session_id)) {
              draft.members.push(session.session_id);
              if (!draft.main_session) draft.main_session = session.session_id;
              rerenderEditorContent();
            }
          });
          row.appendChild(btn);
          return row;
        };

        const freeSection = el("div", "group-assign-section");
        freeSection.appendChild(
          fieldHead("可加入（当前未分组）", "加入后将与本组其他成员共享同一角色个体与记忆。"),
        );
        if (!unassigned.length) {
          freeSection.appendChild(el("p", "muted", "暂无可加入的未分组白名单会话。"));
        } else {
          unassigned.forEach((session) => freeSection.appendChild(buildAssignRow(session, null)));
        }
        assignPanel.appendChild(freeSection);

        if (inOthers.length) {
          const otherSection = el("div", "group-assign-section");
          otherSection.appendChild(
            fieldHead(
              "已归属其他会话组（仅支持迁移）",
              "单个会话只能存在一个会话组中；迁入本组将自动离开原会话组。",
            ),
          );
          inOthers.forEach((session) => {
            otherSection.appendChild(buildAssignRow(session, groupOfSession(session.session_id)));
          });
          assignPanel.appendChild(otherSection);
        }

        syncPrivacy();
      };

      ackBox.addEventListener("change", () => {
        draft.privacyAck = ackBox.checked;
        syncPrivacy();
      });

      body.appendChild(form);
      rerenderEditorContent();
    },
    onSubmit: () => {
      if (!draft.name.trim()) {
        const err = $("dialog-error");
        if (err) err.textContent = "请填写会话组名称。";
        return false;
      }
      if (needsPrivacyAck() && !draft.privacyAck) {
        const err = $("dialog-error");
        if (err) err.textContent = "请先勾选确认跨对话隐私边界声明。";
        return false;
      }
      let target = group;
      if (!target) {
        const id = `group_${Date.now().toString(36).slice(-4)}`;
        target = { id, name: draft.name.trim(), sessions: [], main_session: "" };
        groups().push(target);
      }
      applyGroupMembership(target, draft.name, draft.members, draft.main_session);
      ui.selectedGroup = target.id;
      markDirty("sessions");
      renderSessionList();
      renderSessionSelects();
      return true;
    },
    onDismiss: () => {
      if ($("dialog-ok")) $("dialog-ok").disabled = false;
    },
  });
}

/* ---------------- 会话组隐私须知 ---------------- */

function privacyNoticeBody() {
  const box = el("div", "privacy-notice");
  box.appendChild(el("p", "", "请勿向角色透露您的真实姓名、住址、电话、工作单位、证件号、账号密码或可定位个人隐私的图片。"));
  box.appendChild(el("p", "", "同一会话组内的所有群聊与私聊共享同一个角色主体及完整记忆档案。"));
  box.appendChild(el("p", "", "记忆按内容存储，不区分来源对话的权限边界——同一会话组内任意成员均可能触发并召回已有记忆。"));
  box.appendChild(el("p", "", "若需保持绝对私密，请将该对话移出会话组，保持为独立运行会话。"));
  return box;
}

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
      title: titleText || "创建会话组前请阅读隐私须知",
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
        row.appendChild(el("span", "", "我已阅读并理解上述隐私边界"));
        body.appendChild(row);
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

function openPrivacyNoticeDialog() {
  openCustomDialog({
    title: "会话组隐私须知",
    build: (body) => body.appendChild(privacyNoticeBody()),
    confirmText: "已阅",
    hideCancel: true,
    onDismiss: () => {
      renderGroupList();
    },
  });
}

function privacyNoticeLink() {
  const link = el("button", "small ghost privacy-link", "查看隐私须知");
  link.type = "button";
  link.addEventListener("click", () => openPrivacyNoticeDialog());
  return link;
}

async function addGroup() {
  openGroupEditModal(null);
}

function addSession() {
  const value = $("session-input") ? $("session-input").value.trim() : "";
  if (!value) {
    toast("请填写会话 ID");
    return;
  }
  if (ui.sessions.some((item) => item.session_id === value)) {
    toast("该会话已在白名单中");
    return;
  }
  const createdSession = {
    session_id: value,
    type: $("session-type") ? $("session-type").value : "group",
    platform: value.split(":")[0] || "unknown",
    enabled: true,
    cold_start_mode: "awakening",
    cold_start_node: nodes()[0]?.id || "bedroom",
    added_at: Math.floor(Date.now() / 1000),
    note: "",
  };
  ui.sessions.push(createdSession);
  const autoGroup = createAutoGroupForSession(createdSession);
  if (autoGroup) ui.selectedGroup = autoGroup.id;
  ui.config.sessions.sessions = ui.sessions;
  if ($("session-input")) $("session-input").value = "";
  markDirty("sessions");
  renderSessionBoard();
  renderSessionSelects();
  toast(
    autoGroup
      ? `已添加会话并自动创建「${autoGroup.name}」，请点击右上角「保存」生效`
      : "已添加至白名单，请点击右上角「保存」生效",
  );
}
