/* Agent detail and executor settings share the existing editor's authenticated API. */
const agentExecutorNames = { astrbot: "AstrBot 官方 Agent", codex: "Codex", dsh: "DeepSeek Harness" };
let agentTraceRoute = null;

function agentTraceButton(label, onClick, cls = "ghost small") {
  const button = el("button", cls, label);
  button.type = "button";
  button.addEventListener("click", onClick);
  return button;
}

function closeAgentTrace(restoreFocus = true) {
  const route = agentTraceRoute;
  agentTraceRoute = null;
  $("agent-work")?.classList.remove("hidden");
  const detail = $("agent-task-detail");
  detail?.classList.add("hidden");
  detail?.replaceChildren();
  if (restoreFocus) {
    const target = route?.trigger;
    if (target?.isConnected) target.focus();
    else $("agent-work")?.querySelector("button")?.focus();
  }
}

function agentThreads(items) {
  const groups = new Map();
  for (const item of items) {
    const key = `${item.session}:${item.chain_root || item.id}`;
    if (!groups.has(key)) groups.set(key, {...item});
    if (item.id === item.chain_root) groups.get(key).goal = item.goal;
  }
  return [...groups.values()];
}

function agentSelect(title, entries, value) {
  const control = el('select', '');
  control.setAttribute('aria-label', title);
  for (const [id, name] of Object.entries(entries)) {
    const opt = el('option', '', name);
    opt.value = id;
    control.appendChild(opt);
  }
  control.value = value;
  return control;
}

function agentField(title, control) {
  const label = el('label', 'agent-field');
  label.append(el('span', '', title), control);
  return label;
}

function agentHistory(route, items) {
  const rail = el('aside', 'card agent-rail');
  const input = el('input', '');
  input.type = 'search'; input.placeholder = '搜索委托或发起人 ID';
  input.setAttribute('aria-label', input.placeholder);
  const executor = agentSelect('执行器筛选', {'':'全部执行器', ...agentExecutorNames}, '');
  const status = agentSelect('状态筛选', {'':'全部状态', ...Object.fromEntries(items.map(x => [x.status, x.status_label]))}, '');
  const date = el('input', ''); date.type = 'date'; date.setAttribute('aria-label', '按日期筛选');
  const list = el('div', 'agent-thread-list');
  const filters = el('details', '');
  filters.append(el('summary', '', '筛选历史'), executor, status, date);
  rail.append(el('h3', '', '最近委托'), input, filters, list);
  const render = () => {
    list.replaceChildren();
    let day = '';
    for (const item of agentThreads(items)) {
      const at = new Date(item.started_at * 1000);
      if ((executor.value && item.executor_id !== executor.value) || (status.value && item.status !== status.value)
          || (date.value && at.toDateString() !== new Date(date.value + 'T00:00:00').toDateString())
          || !`${item.goal} ${item.initiator}`.toLowerCase().includes(input.value.trim().toLowerCase())) continue;
      const group = at.toLocaleDateString();
      if (group !== day) {
        day = group;
        list.appendChild(el('div','agent-history-day muted',day));
      }
      const row = agentTraceButton('', () => openAgentTrace(item, route.trigger), 'ghost agent-thread');
      row.append(el('strong', '', item.goal), el('small', 'muted', `${at.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'})} · ${agentExecutorNames[item.executor_id] || 'Agent'} · ${item.status_label}`));
      if (item.chain_root === route.root && item.session === route.session) row.setAttribute('aria-current', 'true');
      list.appendChild(row);
    }
    if (!list.children.length) list.appendChild(el('p', 'muted', '没有匹配的委托'));
  };
  [input, executor, status, date].forEach(field => field.addEventListener('input', render));
  render();
  return rail;
}

// A deliberately small Markdown subset. Never interpret HTML, links or remote images from an executor.
function agentText(text) {
  const box = el('div', 'agent-rich');
  String(text || '').split('```').forEach((part, i) => {
    if (i % 2) {
      const code = el('pre', 'agent-code');
      for (const word of part.split(/(\b(?:const|def|let|function|return|class|if|else|import|from|true|false|null|async|await)\b)/g)) {
        code.appendChild(el('span', /^(const|def|let|function|return|class|if|else|import|from|true|false|null|async|await)$/.test(word) ? 'agent-keyword' : '', word));
      }
      box.appendChild(code);
    } else {
      for (const line of part.split('\n')) {
        const para = el(/^#{1,4} /.test(line) ? 'strong' : 'div', '');
        line.replace(/^#{1,4} /, '').split(/(\*\*[^*]+\*\*|`[^`]+`)/g).forEach((bit, n) => {
          if (n % 2) para.appendChild(el(bit[0] === '`' ? 'code' : 'strong', '', bit.slice(bit[0] === '`' ? 1 : 2, bit[0] === '`' ? -1 : -2)));
          else para.append(bit);
        });
        box.appendChild(para);
      }
    }
  });
  return box;
}

// A returned text bundle is a reply, not proof that its files were saved or accepted.
function agentBundle(body) {
  let value;
  try { value = JSON.parse(body); } catch { return null; }
  const files = Array.isArray(value) ? value : [value];
  if (!files.length || files.length > 8 || !files.every(f => f && typeof f.name === 'string' &&
      typeof f.content === 'string' && Object.keys(f).length === 2)) return null;
  const box = el('div','agent-rich');
  box.appendChild(el('strong','',`返回的文件正文 · ${files.length} 份`));
  for (const file of files) {
    const entry = el('details','agent-file-line');
    entry.append(el('summary','',file.name), el('pre','agent-code',file.content));
    box.appendChild(entry);
  }
  return box;
}

function agentBubble(message, task) {
  const prompt = message.kind === 'prompt';
  const label = prompt ? ui.config.world.bot_name || "她" : agentExecutorNames[task.executor_id] || 'Agent';
  const bubble = el('article', `agent-trace-message ${prompt ? 'is-solis' : 'is-agent'}`);
  const by = el('div', 'agent-by');
  const avatar = el('span', 'agent-avatar');
  fillHeroAvatar(avatar, prompt ? String(task.self_id || '') : '', label);
  by.append(avatar, el('strong','', label), el('small','muted',agentTraceTime(message.at)),
    agentTraceButton('复制', () => copyPlainText(message.body)));
  bubble.appendChild(by);
  if (prompt) bubble.appendChild(agentText(message.step > 1 && task.executor_id === 'astrbot' ? message.body : task.goal));
  const bundle = !prompt && task.executor_id === 'codex' && agentBundle(message.body);
  if (bundle) bubble.appendChild(bundle);
  if (prompt || bundle || message.body.length > 900) {
    if (!prompt && !bundle) bubble.appendChild(el('div', 'agent-rich', message.body.slice(0, 280) + '…'));
    const more = el('details', '');
    more.dataset.key = `${task.id}-${message.seq}`;
    more.append(el('summary', '', prompt ? '查看实际提示词' : bundle ? '查看原始回复' : '展开完整回复'),
      prompt || bundle ? el('pre', '', message.body) : agentText(message.body));
    bubble.appendChild(more);
  } else bubble.appendChild(agentText(message.body));
  if (message.truncated) bubble.appendChild(el('small', 'muted', '记录已截断'));
  return bubble;
}

const agentReviewLabels = {reviewed:'验收通过',delegated:'已要求返工',clarify:'已追问',reject:'验收未通过',notice:'状态通知',invalid:'成品无效',unconfirmed:'尚未确认'};
const agentDeliveryLabels = {reviewing:'验收中',delegated:'已追派',pending_delivery:'等待投递',fallback_pending:'等待状态通知',
  accepted:'接口已接受',partial:'部分投出',unknown:'投递结果未知',blocked:'未发送',retrying:'正在补发',failed:'未投出'};
const agentAttachmentLabels = {not_sent:'未发送',accepted:'接口已接受',unconfirmed:'投递未确认',not_requested:'未要求发送'};

function agentInspector(rounds) {
  const box = el('section', 'card agent-inspector');
  const {task, review, delivery = {}, quality = {}} = rounds.at(-1);
  const add = (key, value) => {
    if (!value) return;
    const row = el('div','agent-inspect-row');
    row.append(el('small','muted',key), el('div','',value));
    box.appendChild(row);
  };
  box.appendChild(el('h3','','本次委托'));
  add('发起人', task.autonomous ? '自主发起' : task.initiator || '未记录');
  add('执行器', agentExecutorNames[task.executor_id] || task.executor_id);
  add('授权上限', task.executor_id === 'astrbot' ? 'AstrBot 工具设置' : agentPermissionNames[task.permission] || '历史配置');
  add('任务来源', task.session);
  box.appendChild(el('h3','','最新进展'));
  add('执行', `第 ${task.round} 轮 · ${task.status_label}`);
  add('验收', agentReviewLabels[review] || '暂无结论');
  add('文字汇报', agentDeliveryLabels[delivery.report_status] || '暂无回执');
  add('附件', agentAttachmentLabels[delivery.attachment_status] || '暂无回执');
  add('人工核查', ({confirmed:'已收到',handled:'已另行处理'})[delivery.manual_result]);
  for (const issue of quality.issues || []) add('待解决',issue);
  const files = rounds.flatMap(d => (d.artifacts || []).map(file => [d.task.round, file]));
  if (files.length) box.appendChild(el('h3','',`各轮产物 · ${files.length}`));
  for (const [round,file] of files) add(`第 ${round} 轮 · ${file.sent ? '已发送' : '已保存'}`,file.name);
  return box;
}

function agentRound(route, data) {
  const task = data.task;
  const round = el('section', 'agent-trace-messages');
  const event = text => el('div', 'agent-milestone', text);
  round.appendChild(event(`第 ${task.round} 轮 · 执行${task.status_label}`));
  const detail = el('details', 'agent-round-info');
  detail.dataset.key = task.id;
  detail.append(el('summary', '', '任务详情与运行动态'), el('div', 'muted', [task.initiator || (task.autonomous ? '自主发起' : '来源未记录'),
    task.session, task.id, agentExecutorNames[task.executor_id], agentPermissionNames[task.permission] || '宿主或历史配置', agentDurationText(task.duration_ms)].join(' · ')));
  const records = [...data.history, ...task.step_log].sort((a,b) => (a.at || a.started_at) - (b.at || b.started_at));
  for (const entry of records) {
    const line = el('div', 'agent-trace-event');
    line.append(el('strong', '', [entry.tool || entry.kind, entry.status_label || entry.status].join(' · ')),
      el('time', 'muted', agentTraceTime(entry.at || entry.started_at)));
    if (entry.summary) line.appendChild(el('div','',entry.summary));
    detail.appendChild(line);
  }
  if (task.error) detail.appendChild(el('p','muted',task.error));
  round.appendChild(detail);
  const log = el('div', 'agent-trace-message-page');
  const page = part => {
    const older = agentTraceButton('加载更早的正文', async () => {
      older.disabled = true;
      try {
        const res = await route.get(task.id, part.next);
        if (route === agentTraceRoute) { older.remove(); page(res); }
      } catch (error) { older.disabled = false; toast(error.message); }
    });
    for (const msg of part.text) log.prepend(agentBubble(msg, task));
    if (part.next) log.prepend(older);
  };
  page(data);
  if (!data.text.length) log.appendChild(event('本轮暂无可见正文'));
  round.appendChild(log);
  for (const file of data.artifacts || []) round.appendChild(el('div', 'agent-file-line',
    `▤  ${file.name} · ${file.size_bytes} B · ${file.sent ? '已发送' : '已保存'}`));
  const q = data.quality || {};
  if (data.review) round.appendChild(event(agentReviewLabels[data.review] || data.review));
  if (q.fix || q.evidence) {
    const note = el('details', 'agent-round-info'); note.dataset.key = task.id + '-review';
    note.append(el('summary', '', q.fix ? '返工要求' : '验收依据'),agentText(q.fix || q.evidence));
    round.appendChild(note);
  }
  return round;
}

function openAgentTrace(item, trigger) {
  const host = $('agent-task-detail');
  const scope = $('status-session')?.value;
  if (!host || !scope) return;
  const route = {scope, session:item.session, trigger, root:item.chain_root || item.id};
  agentTraceRoute = route;
  $('agent-work').classList.add('hidden'); host.classList.remove('hidden');
  const bar = el('div', 'agent-trace-toolbar');
  const back = agentTraceButton('← 返回工作中心', () => closeAgentTrace());
  const refresh = agentTraceButton('刷新记录', () => route.refresh(false));
  const status = el('span','muted','读取中…');
  const toggle = agentTraceButton('任务详情', () => {
    const visible = grid.classList.toggle('show-inspector');
    toggle.setAttribute('aria-expanded', String(visible));
    toggle.textContent = visible ? '收起详情' : '任务详情';
  });
  toggle.setAttribute('aria-expanded','false');
  toggle.disabled = true;
  bar.append(back, refresh, toggle, status);
  const grid = el('div', 'agent-chat-grid');
  const feed = el('article', 'card agent-feed');
  grid.appendChild(feed); host.replaceChildren(bar, grid); back.focus();
  route.get = async (id, before = 0, chain = 0) => {
    const data = await apiGet('agent/tasks/detail', {scope, session:item.session, task_id:id, before, chain});
    if (!data?.ok) throw new Error(data?.reason || '读取失败');
    return data;
  };
  route.refresh = async auto => {
    if (route.loading) return;
    route.loading = refresh.disabled = true;
    try {
      const data = await route.get(item.id, 0, 1);
      const ids = data.chain?.length ? data.chain : [item.id];
      const rounds = [];
      for (const id of ids) {
        if (route !== agentTraceRoute) return;
        rounds.push(id === item.id ? data : await route.get(id));
      }
      if (route !== agentTraceRoute || $('status-session').value !== scope) return;
      if (!auto) grid.querySelector('aside')?.remove();
      if (!grid.querySelector('aside')) grid.prepend(agentHistory(route, data.recent || []));
      const last = rounds.at(-1);
      const age = Date.now() / 1000 - last.task.finished_at;
      const pending = ['reviewing','pending_delivery','fallback_pending','retrying'].includes(last.delivery?.report_status);
      route.live = !last.task.done || pending || (age < 300 && (!last.review || last.review === 'delegated'));
      status.textContent = `${rounds.length} 轮 · ${agentReviewLabels[last.review] || last.task.status_label}${route.live ? ' · 自动刷新' : ''}`;
      const signature = JSON.stringify(rounds.map(d => [d.task.id,d.task.status,d.review,d.quality,d.delivery,d.text[0]?.seq,d.history.length,d.task.step_log,d.artifacts]));
      if (auto && signature === route.signature) return;
      route.signature = signature;
      grid.querySelector('.agent-inspector')?.remove();
      grid.appendChild(agentInspector(rounds));
      toggle.disabled = false;
      const opened = new Set(Array.from(feed.querySelectorAll('details[open]'), n => n.dataset.key));
      feed.replaceChildren(el('h3', '', rounds[0].task.goal), ...rounds.map(d => agentRound(route,d)));
      feed.querySelectorAll('details').forEach(n => { n.open = opened.has(n.dataset.key); });
    } catch (error) {
      if (agentTraceRoute === route) status.textContent = error.message || '读取失败';
    } finally {route.loading = refresh.disabled = false;}
  };
  route.refresh(false);
}

function agentTraceTime(stamp) {
  return Number(stamp) > 0 ? new Date(Number(stamp) * 1000).toLocaleString() : '';
}

const agentPermissionNames = {'read-only':'只读', 'workspace-write':'标准工作区（推荐）', 'danger-full-access':'完全访问'};


let agentExecutorRequest = 0;
const agentExecutorProbeStates = new Map();
async function loadAgentExecutors() {
  const host = $("agent-executor-settings");
  if (!host) return;
  const generation = ++agentExecutorRequest;
  host.replaceChildren(el("p", "muted", "正在读取执行器设置…"));
  try {
    const data = await apiGet("agent/executors");
    if (generation !== agentExecutorRequest) return;
    if (!data?.ok) throw new Error(data?.reason || "无法读取执行器设置。");
    renderAgentExecutors(host, data);
  } catch (error) {
    if (generation === agentExecutorRequest) host.replaceChildren(el("p", "alert", String(error.message || error)),
      agentTraceButton("重试", loadAgentExecutors));
  }
}

function renderAgentExecutors(host, data) {
  const hero = el("div", "agent-trace-hero");
  hero.append(el("div", "agent-trace-kicker", "SOLIS / 执行设置"), el("h2", "", "执行器设置"));
  const cards = el("div", "agent-executor-cards");
  const enabled = new Map();
  const modelSettings = new Map();
  const select = el("select", "");
  select.setAttribute("aria-label", "默认执行器");

  for (const item of data.items) {
    const card = el("article", "card agent-trace-card agent-executor-card");
    const isHost = item.id === "astrbot";
    const control = el("div", "agent-executor-card-head");
    control.append(el("h3", "", item.name));
    let probeLabel = isHost ? (item.available ? "可用" : "不可用") :
      agentExecutorProbeStates.get(item.id)?.label ||
      (!item.detected ? "CLI 未检测到" : (item.enabled ? "待测试" : "已检测到，未启用"));
    const probeTone = isHost ? (item.available ? "ok" : "warn") :
      agentExecutorProbeStates.get(item.id)?.tone ||
      (!item.detected ? "warn" : (item.enabled ? "muted" : "muted"));
    const status = el("span", `agent-status-pill ${probeTone}`, probeLabel);
    control.append(status);
    card.append(control);

    const option = el("option", "", item.name);
    option.value = item.id;
    option.disabled = !isHost && !item.enabled;
    select.appendChild(option);

    if (isHost) {
      card.appendChild(el("p", "muted", "使用 AstrBot 已配置的 Agent。"));
    } else {
      card.appendChild(el("p", "muted", item.detected && !item.enabled
        ? "已检测到本机 CLI；启用后才能用于 SOLIS 后台任务。"
        : "用于执行 SOLIS 后台任务。"));
      const configured = (data.models && data.models[item.id]) || {};
      const model = el("input", "");
      model.value = configured.provider && item.id === "dsh" ? `${configured.provider}/${configured.model || ""}` : (configured.model || "" );
      model.placeholder = item.id === "dsh" ? "留空默认；也可填写 provider/model" : "留空则使用客户端默认模型";
      model.setAttribute("aria-label", `${item.name}执行模型`);
      const modelField = agentField("执行模型", model);
      const effort = el("select", "");
      [["", "客户端默认"], ["minimal", "最低"], ["low", "低"], ["medium", "中"], ["high", "高"], ["xhigh", "极高"]]
        .forEach(([value, label]) => effort.appendChild(new Option(label, value)));
      effort.value = configured.reasoning_effort || "";
      effort.hidden = item.id !== "codex";
      const effortField = agentField("推理强度", effort);
      card.append(modelField, effortField);
      modelSettings.set(item.id, { model, effort });
      const feedback = el("p", "muted agent-executor-feedback",
        agentExecutorProbeStates.get(item.id)?.message ||
        (item.detected ? (item.enabled ? "连接状态尚未验证。" : "本机 CLI 已检测到，但当前未列入可用执行器。")
          : "未找到可用 CLI，请检查 AstrBot 进程的运行环境。"));
      card.appendChild(el("small", "muted", "测试将发送简短校验请求，可能产生模型用量；不会读取任务文件。"));
      feedback.setAttribute("aria-live", "polite");
      const probe = agentTraceButton("测试模型连接", async () => {
        probe.disabled = true;
        feedback.textContent = "正在验证模型响应…";
        status.className = "agent-status-pill muted";
        status.textContent = "测试中";
        try {
          const res = await apiPost("agent/executors/test", { id: item.id });
          if (res?.ok) {
            const latency = Number.isFinite(Number(res.latency_ms)) ? ` · ${Math.round(res.latency_ms / 100) / 10} 秒` : "";
            const state = { label: "连接正常", tone: "ok", message: `模型响应有效 · v${res.version}${latency}` };
            agentExecutorProbeStates.set(item.id, state);
            status.className = "agent-status-pill ok";
            status.textContent = state.label;
            feedback.textContent = state.message;
          } else {
            const state = { label: "连接失败", tone: "warn", message: res?.reason || "未取得有效模型响应。" };
            agentExecutorProbeStates.set(item.id, state);
            status.className = "agent-status-pill warn";
            status.textContent = state.label;
            feedback.textContent = state.message;
          }
        } catch (error) {
          const state = { label: "连接失败", tone: "warn", message: String(error.message || error) };
          agentExecutorProbeStates.set(item.id, state);
          status.className = "agent-status-pill warn";
          status.textContent = state.label;
          feedback.textContent = state.message;
        } finally { probe.disabled = false; }
      });
      const connect = el("div", "agent-executor-connect-row");
      connect.append(probe, feedback);
      card.append(connect);

      const enabledInput = { value: !!item.enabled };
      const toggle = uiSwitchControl(item.enabled, (value) => {
        enabledInput.value = value;
        option.disabled = !value;
        if (!value && select.value === item.id) select.value = "astrbot";
      });
      enabled.set(item.id, enabledInput);
      const enableRow = el("div", "agent-executor-enable");
      enableRow.append(el("span", "", "允许用于任务"), toggle);
      card.append(enableRow);
    }
    cards.appendChild(card);
  }

  select.value = enabled.get(data.default)?.value ? data.default : "astrbot";
  const world = ui.config.world;
  const agent = world.agent;
  const policy = data.policy;
  const prefs = el("article", "card agent-trace-card");
  const area = el("div", "agent-policy-fields");
  const owner = el("input", ""); owner.value = agent.owner_user_id || ""; owner.placeholder = "平台账号 ID";
  const switches = el("div", "agent-trace-toolbar");
  let master = !!agent.enabled, send = !!agent.file_send_enabled;
  switches.append(el("strong", "", "启用后台任务"), uiSwitchControl(master, value => master = value),
    el("span", "", "允许发送任务产物"), uiSwitchControl(send, value => send = value));
  const access = agentSelect("可委托对象", {owner:"仅主人",allow:"主人和白名单",deny:"黑名单以外的用户",all:"所有用户"}, policy.access);
  const approval = agentSelect("审批要求", {all:"所有任务均需审批",risky:"高风险任务需审批",off:"无需审批"}, ownerApprovalModeOf(world));
  const permission = agentSelect("本地执行权限", agentPermissionNames, policy.permission);
  const ids = el("textarea", ""); ids.rows = 2; ids.placeholder = "账号 ID 或 平台/ID，每行一个"; ids.value = policy.ids.join("\n");
  const list = el("div", "agent-policy-list");
  const contacts = agentSelect("添加通讯录成员", {"":"选择成员…"}, "");
  contacts.onchange = () => { if (contacts.value) ids.value += (ids.value ? "\n" : "") + contacts.value; contacts.value = ""; };
  const showList = async () => {
    list.hidden = !["allow", "deny"].includes(access.value);
    if (!list.hidden && contacts.options.length === 1) {
      try {
        const res = await apiGet("profile/people", { session: $("status-session")?.value || "" });
        for (const person of res.people || []) contacts.add(new Option(`${person.name || ""} · ${person.user_id}`, person.user_id));
      } catch { contacts.options[0].textContent = "通讯录暂不可用，可填写账号 ID"; }
    }
  };
  list.append(agentField("账号名单（主人始终允许）", ids), contacts,
    el("small", "muted", "仅填写账号 ID 时适用于所有平台；多平台账号可填写 平台/ID。"));
  access.onchange = showList;
  showList();
  area.append(agentField("主人账号", owner), agentField("默认执行器", select), agentField("可委托对象", access),
    agentField("审批要求", approval), agentField("本地执行权限", permission));
  const routing = el("textarea", "");
  routing.value = data.routing_prompt || "";
  routing.rows = 4;
  routing.maxLength = 4000;
  routing.placeholder = "例如：代码实现优先使用 Codex；资料整理和轻量脚本优先使用 DeepSeek Harness。这里只提供偏好，最终由她结合任务判断。";
  const routingField = agentField("执行器分配提示", routing);
  routingField.append(el("small", "muted", "这是给她的语义参考，不是按关键词强制匹配；未填写时沿用默认执行器。"));
  const warning = el("p", "muted");
  const risk = "完全访问允许本地执行器以宿主账号权限在工作区外读写文件、运行命令，可能造成数据泄露或损失。仅主人任务可获得该权限，其他任务最高为标准工作区。";
  function updateRisk() {
    const full = permission.value === "danger-full-access";
    warning.className = full ? "alert agent-risk" : "muted";
    const grant = policy.full_scope;
    const bound = grant ? ` 当前授权范围：${grant.platform} / ${grant.owner}。` : "";
    warning.textContent = full ? risk + bound + " 保存时会绑定当前会话与主人账号。" :
      permission.value === "read-only" ? "只读权限：本地执行器仅返回结果，不写入任务文件。" :
        "标准工作区权限：任务在独立目录中处理文件。";
  }
  permission.onchange = updateRisk;
  updateRisk();
  prefs.append(switches, area, list, routingField, warning,
    el("p", "muted agent-executor-note", "每轮实际提示词与可见回复自动记录，可能包含私人资料。仅管理员可查看；保留 7 天，每个任务最多 200 条。"));

  const actions = el("div", "agent-trace-toolbar");
  const result = el("p", "muted", "");
  result.setAttribute("role", "status");
  const save = agentTraceButton("保存设置", async () => {
    save.disabled = true;
    let worldSaved = false;
    try {
      const full = permission.value === "danger-full-access";
      const active = Array.from(enabled, ([id, state]) => state.value ? id : null).filter(Boolean);
      if ((active.length || access.value === "owner") && !owner.value.trim()) throw Error("请填写主人账号。");
      const confirm_session = $("status-session")?.value || "";
      const confirm_owner = owner.value.trim();
      if (full && (!confirm_owner || !confirm_session.includes(":"))) throw Error("请先选择主人所在会话并填写主人账号。");
      if (full && !await confirmDialog({ title: "启用完全访问？", message: `${risk} 本次绑定：${confirm_session.split(":")[0]} / ${confirm_owner}。`, confirmText: "确认完全访问", danger: true })) return;
      const models = {};
      for (const [id, fields] of modelSettings) {
        models[id] = { model: fields.model.value.trim(), reasoning_effort: fields.effort.value };
      }
      const payload = { enabled: active, default: select.value, confirm_full: full, confirm_session, confirm_owner,
        models, routing_prompt: routing.value.trim(),
        policy: { access: access.value, ids: ids.value.split(/[\s,，]+/).filter(Boolean), permission: permission.value } };
      if (payload.policy.ids.length > 500 || payload.policy.ids.some(id => Array.from(id).length > 128))
        throw Error("账号名单最多 500 项，每项不超过 128 个字符。");
      const fields = { enabled: master, owner_user_id: owner.value.trim(), owner_approval_mode: approval.value,
        owner_approval_enabled: approval.value !== "off", file_send_enabled: send };
      if (Object.entries(fields).some(([key, value]) => agent[key] !== value)) {
        if (ui.dirty || ui.saving) throw Error("请先保存编辑器中其他未保存的改动。");
        Object.assign(agent, fields); markDirty("world");
        const saved = await saveAll();
        if (!saved.ok || saved.editLost) throw Error("设置未完全保存，请刷新后核对。");
        worldSaved = true;
      }
      const updated = await apiPost("agent/executors/save", payload);
      if (!updated?.ok) throw new Error(updated?.reason || "保存失败。");
      ++agentExecutorRequest;
      renderAgentExecutors(host, updated);
      const status = host.querySelector('[role="status"]');
      if (status) status.textContent = "设置已保存，新任务将使用此配置。";
    } catch (error) {
      result.textContent = (worldSaved ? "世界设置已保存；执行器设置未确认，请刷新核对。" : "") + String(error.message || error);
      toast(result.textContent);
    } finally { save.disabled = false; }
  });
  const purge = agentTraceButton("清除历史提示词与回复", async () => {
    if (!await confirmDialog({ title: "清除执行记录", confirmText: "清除记录", danger: true,
      message: "将清除全部任务的提示词与回复，不影响任务状态或产物。" })) return;
    purge.disabled = true;
    try {
      const reply = await apiPost("agent/tasks/text/purge", { confirm: true });
      if (!reply?.ok) throw new Error(reply?.reason || "清除失败。");
      result.textContent = "执行记录已清除。";
    } catch (error) { result.textContent = String(error.message || error); }
    finally { purge.disabled = false; }
  });
  actions.append(save, purge);
  prefs.append(actions, result);
  host.replaceChildren(hero, cards, prefs);
}

