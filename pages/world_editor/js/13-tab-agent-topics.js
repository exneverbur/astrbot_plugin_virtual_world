/* ================================================================== */
/* Agent 页（B0/WP8c 的观测段搬到这里，只读）                            */
/* ================================================================== */
/* WP8C-AGENT-BEGIN */
/* 后端这一轮在 /state 快照里新加了 `agent` 段（core/engine.py 的 agent_section()）。
 * 这一段是**只读观测**：老实例、或者回调抛异常时后端只留默认骨架，整段可能缺席、
 * 也可能少几个键，所以下面一律按缺省处理，绝不让这一页因为读不到字段而崩掉。
 * 这一页只陈列事实：没有开关、没有说明、没有跳转（开关都在全局设置里）。
 */

/** 「插件草稿」那块面板本身（装完/删完原地重读用）。 */
let agentDraftsPane = null;
/** provider.source 的机器名 → 人话（她说的话由哪个模型生成）。 */
const AGENT_SOURCE_LABELS = {
  agent: "已配置",
  llm: "跟插件模型",
  session: "跟会话模型",
  none: "没配",
};

/** 名单类字段：最多列 10 条，多的写成"还有 N 条"（跟状态页人多时的处理一致）。 */
function agentListText(value) {
  const list = (Array.isArray(value) ? value : [])
    .map((item) => String(item == null ? "" : item).trim())
    .filter(Boolean);
  if (!list.length) return "";
  const shown = list.slice(0, 10).join("、");
  return list.length > 10 ? `${shown}…（还有 ${list.length - 10} 条）` : shown;
}

/** 状态条上的第一格：开没开 + **能不能真办事**（缺几项前提）。 */
function agentStatusText(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  if (info.enabled !== true) return "Agent 功能：未开启";
  const ready = info.ready && typeof info.ready === "object" ? info.ready : null;
  if (!ready) return "Agent 功能：已开启";
  const blockers = Array.isArray(ready.blockers) ? ready.blockers.length : 0;
  return blockers ? `Agent 功能：已开启（还差 ${blockers} 项）` : "Agent 功能：已开启 · 就绪";
}

/** 「开工条件」卡：一条前提一行，缺的那条直接把"怎么改"写在后面。 */
function agentReadyRows(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const ready = info.ready && typeof info.ready === "object" ? info.ready : null;
  const checks = ready && Array.isArray(ready.checks) ? ready.checks : [];
  return checks
    .map((item) => {
      const row = item && typeof item === "object" ? item : {};
      const title = String(row.title || row.code || "").trim();
      if (!title) return null;
      const detail = String(row.detail || "").trim();
      const fix = String(row.fix || "").trim();
      if (row.ok === true) return [title, `✅ 满足${detail ? `：${detail}` : ""}`];
      return [title, `⚠ ${detail || "还没满足"}${fix ? `｜${fix}` : ""}`];
    })
    .filter(Boolean);
}

/** 状态条上的第二格：她这一轮说话实际用的是哪个模型。 */
function agentModelText(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const provider = info.provider && typeof info.provider === "object" ? info.provider : {};
  const source = String(provider.source || "none");
  const name = String(provider.resolved || provider.configured || "").trim();
  const label = AGENT_SOURCE_LABELS[source] || source;
  const head = name ? `${label} · ${name}` : label;
  // P0-4：配置里写什么是一回事，"最近一次真的用了哪个"是另一回事——有就补在后面。
  // 回退也要明说：不能让用户以为"选了 Agent 模型"就一定生效了。
  const used = provider.used && typeof provider.used === "object" ? provider.used : null;
  const bits = [head];
  if (used && (used.provider || used.model)) {
    const actual = String(used.model || used.provider || "").trim();
    const how = String(used.source || "") === "agent" ? "配的" : "跟主模型";
    bits.push(`最近一次实际用：${actual || "不知道"}（${how}）`);
  }
  const reason = String(provider.fallback_reason || "").trim();
  if (reason) bits.push(reason);
  return bits.join(" · ");
}

/** 一张只读卡片：标题 + [标签, 文本] 行；一行都没有就写一句空态。

``detail`` 是"名单类"的次要信息：默认收起在「查看全部」里，展开后限高滚动，
别让四十个工具名或一长串任务把这一页铺成一片。
*/
function agentCard(title, rows, emptyText, detail, note = "") {
  const card = el("div", "card agent-card");
  card.appendChild(el("h2", "", title));
  const body = el("div", "agent-kv");
  if (!rows.length) {
    body.appendChild(el("p", "muted", emptyText || "没有可显示的项"));
  }
  rows.forEach(([label, text]) => {
    body.appendChild(el("span", "agent-kv-key", label));
    body.appendChild(el("span", "agent-kv-val", text));
  });
  card.appendChild(body);
  let lines = [];
  let label = "";
  let inlineNames = false;
  if (Array.isArray(detail)) {
    lines = detail
      .map((item) => String(item == null ? "" : item).trim())
      .filter(Boolean);
    label = `看全部 ${lines.length} 个名字`;
    inlineNames = true;
  } else if (detail && Array.isArray(detail.lines)) {
    lines = detail.lines
      .map((item) => String(item == null ? "" : item).trim())
      .filter(Boolean);
    label = detail.label || `查看全部 ${lines.length} 项`;
  }
  if (lines.length) {
    const more = el("details", "agent-card-more");
    more.appendChild(el("summary", "", label));
    let text = null;
    if (inlineNames) {
      text = el("div", "agent-card-more-text muted", lines.join("、"));
    } else {
      text = el("div", "agent-card-more-text");
      lines.forEach((line) => text.appendChild(el("div", "agent-card-more-line", line)));
    }
    if (note) text.appendChild(el("p", "agent-card-note", note));
    more.appendChild(text);
    card.appendChild(more);
  }
  return card;
}

/** 工具来源：宿主给的是 ``{工具名: 来源}``，这里翻成「来源 数量」几个字。 */
function agentToolSourceText(raw) {
  const map = raw && typeof raw === "object" ? raw : {};
  const counts = {};
  Object.keys(map).forEach((key) => {
    const source = String(map[key] || "").trim() || "未知";
    counts[source] = (counts[source] || 0) + 1;
  });
  const keys = Object.keys(counts).sort();
  return keys.map((key) => `${key} ${counts[key]}`).join(" · ");
}

/** ②③④⑤⑦ 五块只读事实；字段一律按缺省容错。 */
/** 四个子开关全关时的一句话（说明"宿主里有工具、她一个都不能用"的原因）。 */function agentSwitchOffText(switches) {
  const flags = switches && typeof switches === "object" ? switches : {};
  const names = [
    ["agent_history_lookup_enabled", "查聊天历史与经历"],
    ["agent_artifact_generation_enabled", "生成文件"],
    ["agent_file_send_enabled", "发送文件"],
    ["agent_code_execution_enabled", "执行代码"],
  ];
  const off = names.filter(([key]) => flags[key] !== true).map(([, label]) => label);
  if (!off.length) return "";
  return `开关关着：${off.join("、")}（在「全局设置 → Agent」里开）`;
}

/** Agent 的只读详情：工具名单 / 任务与产物 / 最近错误都收在卡片里的 details。 */

function agentFactCards(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const obj = (value) => (value && typeof value === "object" ? value : {});
  const budgets = obj(info.budgets);
  const tools = obj(info.tools);
  const isolation = obj(info.isolation);
  const index = obj(info.index);
  const cards = [];

  // ⓪ 开工条件：缺哪条前提就写哪条，省得人去猜「是不是要在 AstrBot 里开 Agent」。
  const ready = obj(info.ready);
  const readyRows = agentReadyRows(info);
  const readyNote = String(ready.note || "").trim();
  if (readyNote) readyRows.push(["AstrBot 那边要开什么", readyNote]);
  if (readyRows.length) {
    const card = agentCard(
      ready.ok === true ? "开工条件（都满足了）" : "开工条件（还差几项）",
      readyRows,
      "",
    );
    // 这卡是整段话里最该先读的：占满一行，别被挤成两三个字一行
    card.classList.add("agent-card-wide");
    cards.push(card);
  }

  // ① 运行参数
  cards.push(
    agentCard("运行参数", [
      ["整件事最多", `${num(budgets.query_total_seconds, 2)} 秒`],
      ["一次调用最多", `${num(budgets.request_timeout_seconds, 0.8)} 秒`],
      ["索引批量上限", `${num(budgets.index_batch_seconds, 30)} 秒`],
      ["最多几步", String(num(info.max_steps, 32))],
    ]),
  );

  // ② 工具：卡片只放数量与来源，几十个名字进折叠块（限高滚动）
  const toolRows = [["已允许", `${num(tools.allowed_count, 0)} 个`]];
  const allowedText = agentListText(tools.allowed);
  if (allowedText) toolRows.push(["允许清单", allowedText]);
  const available = (Array.isArray(tools.available) ? tools.available : [])
    .map((item) => String(item == null ? "" : item).trim())
    .filter(Boolean);
  if (available.length) toolRows.push(["宿主里可用", `${available.length} 个`]);
  const sourceText = agentToolSourceText(tools.sources);
  if (sourceText) toolRows.push(["按来源", sourceText]);
  // P0-6：旧「通用工具名单」的对账——孤儿工具必须点名，否则迁移时会悄悄丢
  const legacy = obj(tools.legacy);
  if (!legacy.error && num((legacy.counts || {}).total, 0) > 0) {
    const orphans = Array.isArray(legacy.orphans) ? legacy.orphans : [];
    const total = num((legacy.counts || {}).total, 0);
    toolRows.push([
      "旧通用名单",
      orphans.length
        ? `${total} 个，其中 ${orphans.length} 个没有动作认领：${orphans.join("、")}`
        : `${total} 个，都已有动作认领`,
    ]);
  }
  if (!num(tools.allowed_count, 0) && available.length) {
    toolRows.push(["状态", "一个都没放出来"]);
  }
  cards.push(
    agentCard(
      "工具",
      toolRows,
      "还没有可用工具",
      available,
      !num(tools.allowed_count, 0) && available.length
        ? agentSwitchOffText(info.switches) || "四个子开关都关着。"
        : "",
    ),
  );

  // ③ 隔离与记忆范围
  cards.push(
    agentCard("隔离与记忆范围", [
      ["记忆范围", String(isolation.memory_scope_mode || "").trim() || "没设置"],
      ["空人设时的范围", String(isolation.empty_persona_scope || "").trim() || "group"],
    ]),
  );

  // ④ 语义索引：卡片保持 3 行；错误进弹窗，别把卡片撑成三倍高
  const indexRows = [
    ["向量模型", index.embedding_configured === true ? "已配置" : "没配"],
    ["向量空间", String(index.space_fingerprint || "").trim() || "未装配"],
    ["已索引 / 待处理", `${num(index.indexed, 0)} / ${num(index.pending, 0)}`],
  ];
  // 维度：0 表示还没装配好。来路写清楚——是宿主自报的，还是供应商配置里填的
  // （用户 m26700：宿主供应商不一定实现 get_dim，但配置里填的维度是可信的）
  const indexDim = Number(index.dim || 0);
  if (indexDim > 0) {
    const source = String(index.dim_source || "");
    const where =
      source === "provider_config" ? "供应商里填的" : source === "get_dim" ? "供应商自报" : "";
    indexRows.splice(2, 0, ["维度", where ? `${indexDim} 维（${where}）` : `${indexDim} 维`]);
  }
  const indexProblem = String(index.problem || "").trim();
  const lastError = String(index.last_error || "").trim();
  if (indexProblem) indexRows.push(["为什么没开", "有，展开看"]);
  if (lastError) indexRows.push(["最近一次错误", "有，展开看"]);
  const indexCard = agentCard("语义索引", indexRows);
  if (indexProblem) {
    const problemMore = el("details", "agent-card-more");
    problemMore.appendChild(el("summary", "", "为什么没开"));
    const problemText = el("div", "agent-card-more-text");
    problemText.appendChild(el("div", "agent-card-more-line", indexProblem));
    problemMore.appendChild(problemText);
    indexCard.appendChild(problemMore);
  }
  if (lastError) {
    const indexMore = el("details", "agent-card-more");
    indexMore.appendChild(el("summary", "", "查看最近错误"));
    const indexText = el("div", "agent-card-more-text");
    indexText.appendChild(el("div", "agent-card-more-line", lastError));
    indexMore.appendChild(indexText);
    indexCard.appendChild(indexMore);
  }
  cards.push(indexCard);

  return cards;
}

/** 「任务与产物」这一页：任务一卡、产物一卡，各自把条目逐行列出来（用户 m45903）。 */
function agentWorkCards(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const obj = (value) => (value && typeof value === "object" ? value : {});
  const cards = [];
  [
    ["任务", obj(info.tasks), agentTaskLine, "还没有任务", "一次让她动手办的事（写插件、查资料、出文件）。"],
    ["产物", obj(info.artifacts), agentArtifactLine, "还没有产物", "她办完事留下的文件：发出去的、没发出去的都在这里。"],
  ].forEach(([title, section, render, emptyText, note]) => {
    const card = el("div", "card agent-card agent-card-wide");
    card.appendChild(el("h2", "", title));
    card.appendChild(el("p", "section-note", note));
    if (title === "任务" && info.busy === true) {
      // 用户 m10183：她手上压着一件要动手的事时，页面要说清"正在跑"，以及
      // "你已经叫停/改口、她还没走到检查点"这两种中间态。
      const control = obj(info.control);
      const tail = control.cancel
        ? "（你已经叫停，它下一步就会停）"
        : control.amend
          ? `（你已经改口：${String(control.amend).slice(0, 30)}）`
          : "（这会儿发「算了」或「改成…」会交到它手上）";
      card.appendChild(el("p", "hint", `正在跑：她手上还有一件事没做完${tail}`));
    }
    const box = el("div", "agent-list");
    const sectionNote = String((section && section.note) || "").trim();
    const items = Array.isArray(section.items) ? section.items : [];
    if (!section || section.supported !== true) {
      box.appendChild(el("p", "muted", sectionNote || emptyText));
    } else if (sectionNote) {
      // 读失败 ≠ 没记录
      box.appendChild(el("p", "muted", `读不出来：${sectionNote}`));
    } else if (!items.length) {
      box.appendChild(el("p", "muted", emptyText));
    } else {
      const list = el("div", "agent-list-rows");
      items.forEach((item) => list.appendChild(el("div", "agent-list-row", render(item))));
      box.appendChild(list);
      if (items.length >= 20) {
        box.appendChild(el("p", "muted", `只列了最近 ${items.length} 条。`));
      }
    }
    card.appendChild(box);
    cards.push(card);
  });
  return cards;
}

/** 一条任务的一行摘要：目标 / 状态 / 步数 / 用时（失败原因跟在后面）。 */
function agentTaskLine(task) {
  const item = task && typeof task === "object" ? task : {};
  const bits = [String(item.goal || "").trim() || String(item.id || "未命名任务")];
  bits.push(String(item.status_label || item.status || "未记录"));
  const steps = Number(item.steps || 0);
  if (steps > 0) bits.push(`${Number(item.ok_steps || 0)}/${steps} 步`);
  const ms = Number(item.duration_ms || 0);
  if (ms > 0) bits.push(`${Math.round(ms / 1000)} 秒`);
  const tail = String(item.error || item.note || "").trim();
  return bits.join("｜") + (tail ? `｜${tail.slice(0, 40)}` : "");
}

/** 一条产物的一行摘要：文件名 / 类型 / 大小 / 发没发出去。 */
function agentArtifactLine(artifact) {
  const item = artifact && typeof artifact === "object" ? artifact : {};
  const bits = [String(item.name || item.id || "未命名文件")];
  const mime = String(item.mime || "").trim();
  if (mime) bits.push(mime);
  const size = Number(item.size_bytes || 0);
  if (size > 0) bits.push(formatBytes(size));
  bits.push(item.sent === true ? "已发出" : "还没发出");
  return bits.join("｜");
}

/** 「学习状态」标签：她现在学到了什么、上次整理干了什么、为什么还是 0。 */
function agentLearningPanel(learning) {
  const data = learning && typeof learning === "object" ? learning : {};
  const counts = data.counts && typeof data.counts === "object" ? data.counts : {};
  const skills = data.skill_counts && typeof data.skill_counts === "object" ? data.skill_counts : {};
  const tidy = data.last_tidy && typeof data.last_tidy === "object" ? data.last_tidy : {};
  const card = agentCard(
    "学习状态",
    [
      ["能用的经验", `${counts.active || 0} 条（说话时按情境挑相关的几条）`],
      ["候选经验", `${counts.candidate || 0} 条（证据够了会自动发布）`],
      ["过时的", `${counts.deprecated || 0} 条（依赖变了，不再教她）`],
      ["撤销的", `${counts.revoked || 0} 条（你或她明确否掉）`],
      ["流程", `${skills.active || 0} 条可用 · ${skills.candidate || 0} 条候选`],
      ["上次整理", tidy.note ? String(tidy.note) : "还没整理过"],
    ],
    "",
    null,
    String(data.note || "")
  );
  // 光有"几条几条"看不出她到底学到了什么（用户 m45903）：把每条经验摆出来
  const recent = Array.isArray(data.recent) ? data.recent : [];
  const box = el("div", "agent-learning-list");
  if (!recent.length) {
    box.appendChild(
      el("p", "muted", "还没有记下来的经验。经验只从她真的做成的 Agent 任务里提炼（日常闲聊不进这份账）。")
    );
  } else {
    recent.forEach((raw) => {
      const item = raw && typeof raw === "object" ? raw : {};
      const row = el("div", "agent-learning-item");
      const head = el("div", "agent-skill-head");
      head.appendChild(el("strong", "", String(item.situation || "（没记情境）")));
      head.appendChild(el("span", "tag", String(item.status_label || item.status || "")));
      const confidence = num(item.confidence, 0);
      if (confidence > 0) head.appendChild(el("span", "badge", `把握 ${confidence}`));
      const evidence = num(item.evidence, 0);
      if (evidence > 0) head.appendChild(el("span", "badge", `证据 ${evidence} 条`));
      row.appendChild(head);
      const method = String(item.method || "").trim();
      if (method) row.appendChild(el("p", "agent-learning-method", method));
      const stamp = num(item.updated_at, 0);
      if (stamp > 0) row.appendChild(el("p", "muted", `更新于 ${formatStamp(stamp)}`));
      box.appendChild(row);
    });
    if (num(counts.active, 0) + num(counts.candidate, 0) > recent.length) {
      box.appendChild(el("p", "muted", `只列了最近 ${recent.length} 条。`));
    }
  }
  card.appendChild(box);
  const foot = el("div", "agent-actions");
  const button = el("button", "btn small", "现在整理一遍");
  button.addEventListener("click", () => tidyKnowledgeNow(button));
  foot.appendChild(button);
  card.appendChild(foot);
  return card;
}

async function tidyKnowledgeNow(button) {
  if (!button || button.disabled) return;
  button.disabled = true;
  try {
    const result = await apiPost("knowledge/tidy", {});
    const note = result && result.note ? String(result.note) : "整理完了";
    toast(note);
    await loadAgentLearning();
  } catch (error) {
    toast(`整理失败：${error && error.message ? error.message : error}`);
  } finally {
    button.disabled = false;
  }
}

/** 「技能」卡片：内置 + 提炼出来的流程；内置也能展开看步骤（用户 m5221）。 */
function agentSkillsPanel(rows) {
  const list = Array.isArray(rows) ? rows : [];
  const card = el("div", "card agent-card agent-card-wide");
  const top = el("div", "agent-skill-top");
  top.appendChild(el("h2", "", `技能（${list.length} 条）`));
  const formHost = el("div", "agent-skill-form-host");
  const add = el("button", "btn small", "新增一条流程");
  add.addEventListener("click", () => agentSkillForm(formHost));
  top.appendChild(add);
  // 用户 m12067：内置流程落成插件数据目录里的 skills/*.md，能直接改
  const folder = el("button", "btn small ghost", "skill 文件夹");
  folder.addEventListener("click", async () => {
    try {
      const result = await apiPost("skills/folder", {});
      if (result && result.ok) toast(`打开：${result.path || ""}`);
      else toast(`打不开：${(result && result.reason) || "不知道原因"}`);
    } catch (error) {
      toast(`打不开：${error && error.message ? error.message : error}`);
    }
  });
  top.appendChild(folder);
  card.appendChild(top);
  card.appendChild(
    el(
      "p",
      "muted",
      "这里展示的是 Solis 世界对话与任务流程技能（内置短流程不重复塞进 AstrBot 官方列表）；她实操新学会的技能会自动同步到 AstrBot 官方 Skills（vw_learned_*），而 solis-extension-dev 是随插件自带的官方扩展开发规范。",
    ),
  );
  card.appendChild(formHost);
  if (!list.length) {
    card.appendChild(el("p", "muted", "还没有流程：她先把一件事做成，经验攒够之后才会固化。"));
    return card;
  }
  const box = el("div", "agent-skill-list");
  list.forEach((raw) => {
    const item = raw && typeof raw === "object" ? raw : {};
    const official = String(item.source || "") === "official";
    const row = el("div", "agent-skill");
    const head = el("div", "agent-skill-head");
    head.appendChild(el("strong", "", String(item.title || item.skill_id || "未命名流程")));
    head.appendChild(el("span", "tag", agentSkillStatusText(item.status)));
    head.appendChild(
      el("span", "badge", official ? "内置" : String(item.source_label || "自己加的"))
    );
    const missing = Array.isArray(item.missing) ? item.missing.filter(Boolean) : [];
    if (missing.length) head.appendChild(el("span", "badge off", `缺 ${missing.join("、")}`));
    row.appendChild(head);
    const triggers = Array.isArray(item.when_to_use)
      ? item.when_to_use.filter(Boolean)
      : Array.isArray(item.triggers)
        ? item.triggers.filter(Boolean)
        : [];
    if (triggers.length) {
      row.appendChild(el("p", "muted", `什么时候用：${triggers.join("、")}`));
    }
    const steps = Array.isArray(item.steps) ? item.steps.filter(Boolean) : [];
    const summary = String(item.summary || "").trim();
    if (summary) row.appendChild(el("p", "muted", summary));
    // 用户 m9693：步骤/说明/示例/坑太多，展开会把列表撑爆——统一放详情弹窗
    if (official && String(item.file || "").trim()) {
      const edit = el("button", "btn small ghost", "改");
      edit.addEventListener("click", () => editSkillFile(String(item.file), edit));
      head.appendChild(edit);
    }
    const detail = el("button", "btn small ghost", steps.length ? `详情（${steps.length} 步）` : "详情");
    detail.addEventListener("click", () => openSkillDetail(item));
    head.appendChild(detail);
    if (!steps.length && String(item.note || "").trim()) {
      row.appendChild(el("p", "muted", String(item.note)));
    }
    const caps = Array.isArray(item.capabilities) ? item.capabilities.filter(Boolean) : [];
    if (caps.length) {
      row.appendChild(el("p", "muted", `要用到：${caps.join("、")}`));
    }
    if (!official) {
      const actions = el("div", "agent-actions");
      if (String(item.status || "") !== "active") {
        const on = el("button", "btn small", "发布");
        on.addEventListener("click", () => setSkillStatus(item, "promote", on));
        actions.appendChild(on);
      }
      if (String(item.status || "") !== "revoked") {
        const off = el("button", "btn small danger", "撤销");
        off.addEventListener("click", () => setSkillStatus(item, "revoke", off));
        actions.appendChild(off);
      }
      const del = el("button", "btn small danger", "删掉");
      del.addEventListener("click", () => deleteSkill(item, del));
      actions.appendChild(del);
      row.appendChild(actions);
    }
    box.appendChild(row);
  });
  card.appendChild(box);
  return card;
}

/** 手动新增流程的表单（填完存成「自己加的」，直接可用）。 */
function openSkillDetail(item) {
  const skill = item && typeof item === "object" ? item : {};
  const lines = [];
  const push = (label, value) => {
    const text = String(value || "").trim();
    if (text) lines.push(`${label}：${text}`);
  };
  push("说明", skill.summary);
  const triggers = Array.isArray(skill.when_to_use)
    ? skill.when_to_use.filter(Boolean)
    : Array.isArray(skill.triggers)
      ? skill.triggers.filter(Boolean)
      : [];
  if (triggers.length) push("什么时候用", triggers.join("、"));
  push("什么时候别用", skill.when_not);
  const steps = Array.isArray(skill.steps) ? skill.steps.filter(Boolean) : [];
  if (steps.length) {
    lines.push("步骤：");
    steps.forEach((step, index) => {
      const text = String((step && step.text) || step || "").trim();
      const action = String((step && step.action) || "").trim();
      if (text) lines.push(`  ${index + 1}. ${text}${action ? `（${action}）` : ""}`);
    });
  }
  push("做完检查", skill.verify);
  const caps = Array.isArray(skill.capabilities) ? skill.capabilities.filter(Boolean) : [];
  const missing = Array.isArray(skill.missing) ? skill.missing.filter(Boolean) : [];
  if (caps.length) {
    push("要用到", missing.length ? `${caps.join("、")}（现在缺：${missing.join("、")}）` : caps.join("、"));
  }
  push("备注", skill.note);
  confirmDialog({
    title: String(skill.title || "这条流程"),
    message: lines.join("\n"),
    confirmText: "知道了",
    danger: false,
  });
}

async function editSkillFile(file, button) {
  if (button) button.disabled = true;
  try {
    const data = await apiGet("skills/files", {});
    const found = (Array.isArray(data && data.files) ? data.files : []).find(
      (row) => String(row.file || "") === file
    );
    if (!found) {
      toast("没找到这一份文件，刷新一下再试");
      return;
    }
    openFormDialog({
      title: `改「${found.title || file}」`,
      hint: "改完保存，下一轮就按新的走。「## 步骤」这一节不能删。",
      wide: true,
      fields: [{ key: "text", label: `内容（${file}）`, type: "textarea", rows: 22 }],
      values: { text: String(found.text || "") },
      confirmText: "保存",
      onSubmit: async (values) => {
        const result = await apiPost("skills/files/save", {
          file,
          text: String(values.text || ""),
        });
        if (result && result.ok) {
          toast(`改好了：${result.skill || file}`);
          loadAgentLearning();
          return true;
        }
        toast(`没保存：${(result && result.reason) || "不知道原因"}`);
        return false;
      },
    });
  } catch (error) {
    toast(`读不出来：${error && error.message ? error.message : error}`);
  } finally {
    if (button) button.disabled = false;
  }
}

function agentSkillForm(slot) {
  if (!slot) return;
  if (slot.childElementCount) {
    slot.innerHTML = "";
    return;
  }
  const box = el("div", "agent-skill-form");
  const title = el("input", "input");
  title.placeholder = "标题（例如「查账单之前先确认时间」）";
  const triggers = el("input", "input");
  triggers.placeholder = "什么时候用（逗号分开，例如：查账单, 对不上）";
  const steps = el("textarea", "input");
  steps.rows = 4;
  steps.placeholder = "一步一步怎么写，一行一步";
  const caps = el("input", "input");
  caps.placeholder = "要用到的工具（可选，逗号分开，例如：deepseek_web_search）";
  const summary = el("input", "input");
  summary.placeholder = "一句话说明（可选，例如：发之前先对一遍数字）";
  const whenNot = el("input", "input");
  whenNot.placeholder = "什么时候别用（可选）";
  const examples = el("textarea", "input");
  examples.rows = 3;
  examples.placeholder = "示例（可选，一行一个）";
  const pitfalls = el("textarea", "input");
  pitfalls.rows = 3;
  pitfalls.placeholder = "常见坑（可选，一行一个）";
  const verify = el("input", "input");
  verify.placeholder = "怎么算做成（可选，例如：文件对方能打开）";
  [title, triggers, summary, whenNot, steps, caps, examples, pitfalls, verify].forEach((field) =>
    box.appendChild(field)
  );
  const actions = el("div", "agent-actions");
  const save = el("button", "btn small", "存下这条流程");
  save.addEventListener("click", () =>
    saveSkill(
      {
        title: title.value,
        triggers: triggers.value,
        steps: steps.value,
        capabilities: caps.value,
        summary: summary.value,
        when_not: whenNot.value,
        examples: examples.value,
        pitfalls: pitfalls.value,
        verify: verify.value,
      },
      save
    )
  );
  const cancel = el("button", "btn small ghost", "取消");
  cancel.addEventListener("click", () => {
    slot.innerHTML = "";
  });
  actions.appendChild(save);
  actions.appendChild(cancel);
  box.appendChild(actions);
  slot.appendChild(box);
}

async function saveSkill(payload, button) {
  if (!button || button.disabled) return;
  if (!String(payload.title || "").trim() || !String(payload.steps || "").trim()) {
    toast("标题和至少一步都要写");
    return;
  }
  button.disabled = true;
  try {
    await apiPost("skills/create", payload);
    toast("记下了：这条流程现在就能用");
    await loadAgentLearning();
  } catch (error) {
    toast(`没存下：${error && error.message ? error.message : error}`);
  } finally {
    button.disabled = false;
  }
}

async function deleteSkill(skill, button) {
  if (!button || button.disabled) return;
  const item = skill && typeof skill === "object" ? skill : {};
  const ok = await confirmDialog({
    title: "删掉这条流程？",
    message: `「${String(item.title || item.skill_id || "")}」删掉之后她就用不上了。`,
    confirmText: "删掉",
    danger: true,
  });
  if (!ok) return;
  button.disabled = true;
  try {
    await apiPost("skills/delete", { skill_id: item.skill_id });
    toast("已删掉");
    await loadAgentLearning();
  } catch (error) {
    toast(`没删成：${error && error.message ? error.message : error}`);
  } finally {
    button.disabled = false;
  }
}

function agentSkillStatusText(status) {
  const key = String(status || "");
  if (key === "active") return "可用";
  if (key === "candidate") return "候选";
  if (key === "revoked") return "已撤销";
  return key || "未记录";
}

async function setSkillStatus(skill, action, button) {
  if (!button || button.disabled) return;
  const item = skill && typeof skill === "object" ? skill : {};
  button.disabled = true;
  try {
    await apiPost("skills/status", { skill_id: item.skill_id, action });
    toast(action === "revoke" ? "已撤销这条流程" : "已发布这条流程");
    await loadAgentLearning();
  } catch (error) {
    toast(`没改成：${error && error.message ? error.message : error}`);
  } finally {
    button.disabled = false;
  }
}

/**
 * 页签里那一块的内容：只有真的切过去（或刷新）才去拉。
 *
 * 首次渲染不该顺手打三个请求——`renderAgentPage` 每刷新一次状态都会跑，
 * 而「看着的页签」永远是其中一页（用户 m45903 要的是翻页/切换，不是三份并发）。
 */
function agentPaneLoader(name) {
  if (name === "learning") return loadAgentLearning();
  if (name === "drafts") {
    const host = $("agent-drafts");
    if (host && !host.children.length) host.appendChild(agentDraftsPanel().card);
    return loadAgentDrafts();
  }
  if (name === "runs") return loadAgentRuns();
  return null;
}

/** 切 Agent 页的四个页签（用户 m45903）：任务与产物 / 学习 / 插件草稿 / 工具调用。 */
function showAgentPane(name, reload = false) {
  const keys = ["work", "learning", "drafts", "runs"];
  const key = keys.includes(name) ? name : "work";
  ui.agent.pane = key;
  const seg = $("agent-seg");
  // 冒烟测试里的 DOM 桩只有最小实现，没有 querySelectorAll；页面本身有，别让少一个节点就崩。
  if (seg && typeof seg.querySelectorAll === "function") {
    Array.from(seg.querySelectorAll("button[data-seg]")).forEach((button) => {
      button.classList.toggle("on", button.dataset.seg === key);
    });
  }
  keys.forEach((item) => {
    const pane = $(`agent-pane-${item}`);
    if (pane) pane.classList.toggle("hidden", item !== key);
  });
  if (reload) {
    const job = agentPaneLoader(key);
    if (job && typeof job.catch === "function") job.catch(() => {});
  }
  return key;
}

/** 学习页：经验逐条列 + 技能清单（用户 m45903 把两个小标签并成一页，别再让人点空按钮）。 */
async function loadAgentLearning() {
  const body = $("agent-learning");
  if (!body) return;
  body.innerHTML = "";
  body.appendChild(el("p", "muted", "读取中…"));
  try {
    // 列表走 /skills（内置带 file，才渲染得出「改 md」）；读不到就退回 learning 那份
    const [data, skillsData] = await Promise.all([
      apiGet("learning"),
      apiGet("skills").catch(() => null),
    ]);
    const skills =
      skillsData && Array.isArray(skillsData.skills)
        ? skillsData.skills
        : data && data.skills;
    body.innerHTML = "";
    body.appendChild(agentLearningPanel(data));
    body.appendChild(agentSkillsPanel(skills));
  } catch (error) {
    body.innerHTML = "";
    body.appendChild(el("p", "muted", `读不到学习状态：${error && error.message ? error.message : error}`));
  }
}

/**
 * Agent 页开关清单（用户 m8694）：和「全局设置 → Agent（自主能力）」那一节是同一批
 * 世界配置，只是标签更口语、不带说明。两处**必须**覆盖同一组键 ——
 * 以前这一页少了 `inspect_capability_enabled` / `ask_user_enabled`，同一件事在
 * 设置页能开、在 Agent 页看不到（用户 m00001 第 8 条）。测试按这张表逐键核对。
 */
function agentSwitchesCard() {
  const world = ui.config.world || {};
  const agent = world.agent || (world.agent = {});
  const card = el("div", "card agent-card agent-card-wide");
  card.appendChild(el("h2", "", "权限与开关"));
  const host = el("div");
  card.appendChild(host);

  const COMMON_ITEMS = [
    ["翻聊天记录", "history_lookup_enabled"],
    ["办不成先查资料", "research_enabled"],
    ["生成文件", "artifact_generation_enabled"],
    ["把文件发出去", "file_send_enabled"],
    ["编辑世界与官方技能", "world_edit_enabled"],
    ["缺信息时问一句", "ask_user_enabled"],
    ["查看动作说明", "inspect_capability_enabled"],
  ];

  const renderInner = () => {
    host.innerHTML = "";
    const bar = el("div", "agent-cfg-bar");
    bar.appendChild(
      checkboxField(
        "总开关（允许她做事）",
        agent.enabled === true,
        (value) => {
          agent.enabled = value === true;
          markDirty();
          groups.classList.toggle("is-disabled", !agent.enabled);
        },
        {},
      ),
    );
    const presets = el("div", "agent-preset-bar");
    presets.appendChild(el("span", "muted", "一键预设："));
    Object.entries(AGENT_PRESETS).forEach(([key, preset]) => {
      const btn = el("button", "agent-preset-btn", preset.label);
      btn.type = "button";
      btn.title = preset.hint;
      btn.addEventListener("click", async () => {
        if (!(await applyAgentPreset(agent, key))) return;
        markDirty();
        renderInner();
      });
      presets.appendChild(btn);
    });
    bar.appendChild(presets);
    host.appendChild(bar);

    const groups = el("div", agent.enabled ? "agent-cfg-groups" : "agent-cfg-groups is-disabled");

    const commonGroup = el("div", "agent-cfg-group");
    commonGroup.appendChild(el("div", "agent-cfg-group-title", "常用能力"));
    const commonGrid = el("div", "agent-cfg-grid");
    COMMON_ITEMS.forEach(([label, key]) => {
      const checked = key === "world_edit_enabled" ? agent.world_edit_enabled !== false : agent[key] === true;
      commonGrid.appendChild(
        checkboxField(
          label,
          checked,
          (value) => {
            agent[key] = value === true;
            markDirty();
          },
          { confirm: key === "artifact_generation_enabled" ? AGENT_FILE_POWER_WARNING : "" },
        ),
      );
    });
    commonGroup.appendChild(commonGrid);
    groups.appendChild(commonGroup);

    const riskGroup = el("div", "agent-cfg-group agent-cfg-group-warn");
    riskGroup.appendChild(el("div", "agent-cfg-group-title", "⚠️ 高风险与主人审批"));
    const riskRow = el("div", "agent-cfg-row");
    let forgeSelectWrap = null;
    forgeSelectWrap = selectField(
      "插件工坊模式",
      pluginForgeModeOf(agent),
      PLUGIN_FORGE_MODES,
      async (value) => {
        await confirmPluginForgeChange(agent, value, forgeSelectWrap);
      },
      {},
    );
    riskRow.appendChild(forgeSelectWrap);
    riskRow.appendChild(
      selectField(
        "动系统的事先问主人",
        ownerApprovalModeOf(world),
        OWNER_APPROVAL_MODES,
        (value) => {
          agent.owner_approval_mode = value;
          agent.owner_approval_enabled = value !== "off";
          markDirty();
        },
        {},
      ),
    );
    riskRow.appendChild(
      checkboxField(
        "允许跑代码",
        agent.code_execution_enabled === true,
        (value) => {
          agent.code_execution_enabled = value === true;
          markDirty();
        },
        { confirm: AGENT_FILE_POWER_WARNING },
      ),
    );
    riskGroup.appendChild(riskRow);
    groups.appendChild(riskGroup);

    host.appendChild(groups);
    host.appendChild(
      el("p", "muted", "主人账号 ID 与频率上限在「全局设置 → Agent」调整；改动后点右上角保存。"),
    );
  };

  renderInner();
  return card;
}

/** Agent 页正文：状态条 + 五块事实卡，其余四块按页签现取（用户 m45903）。 */
function renderAgentPage(agent) {
  const info = agent && typeof agent === "object" ? agent : {};
  const head = $("agent-head");
  if (head) {
    head.innerHTML = "";
    head.appendChild(el("span", "chip", agentStatusText(info)));
    head.appendChild(el("span", "chip", `模型：${agentModelText(info)}`));
  }
  const box = $("agent-cards");
  if (!box) return;
  box.innerHTML = "";
  box.appendChild(agentSwitchesCard());
  agentFactCards(info).forEach((card) => box.appendChild(card));
  const work = $("agent-work");
  if (work) {
    work.innerHTML = "";
    agentWorkCards(info).forEach((card) => work.appendChild(card));
  }
  showAgentPane(ui.agent.pane || "work");
}

/** 插件草稿：她自己写的东西，装不装由人按（用户 m31581 / m31660）。 */
function agentDraftsPanel() {
  const card = el("div", "card agent-card agent-card-wide");
  card.appendChild(el("h2", "", "插件草稿"));
  const body = el("div", "agent-draft-body");
  body.appendChild(el("p", "muted", "读不到草稿清单。"));
  card.appendChild(body);
  // 记住这块面板：装完/删完要原地重读一遍，重新渲染整页会把滚动位置和别的页签状态丢掉。
  agentDraftsPane = body;
  return { card, body };
}

/** 一份草稿：叫什么、几个文件、装没装，以及三个只读动作。 */
function agentDraftLines(data) {
  const rows = [];
  const forge = (data && data.forge) || {};
  const drafts = (data && Array.isArray(data.drafts) && data.drafts) || [];
  if (!forge.enabled) {
    rows.push(["开关", "她还没被允许写插件（全局设置 → Agent（自主能力）里的「允许她写插件」）"]);
  } else if (!forge.auto_install) {
    rows.push(["自装", "关着：她只写草稿，装不装由你按"]);
  }
  if (!drafts.length) {
    rows.push(["草稿", "还没有。让她办一件要动手的事，才可能写出一份。"]);
    return rows;
  }
  drafts.forEach((item, index) => {
    const files = Array.isArray(item.files) ? item.files : [];
    const state = item.installed ? "已装进宿主" : "还没装";
    rows.push([
      `草稿 ${index + 1}`,
      `${item.name}（${item.dir}）· ${files.length} 个文件 · ${state}`,
    ]);
  });
  return rows;
}

async function loadAgentDrafts(pane = null) {
  // 一律由 renderAgentPage 把面板交进来：这一段会被单独抽出来跑，别在模块里找 id。
  // 装完/删完的重新加载不给 pane，走这里记住的那块（见 agentDraftsPanel）。
  const body = pane || agentDraftsPane;
  if (!body) return;
  let data = null;
  try {
    data = await apiGet("plugin-drafts");
  } catch (exc) {
    body.innerHTML = "";
    body.appendChild(el("p", "muted", `读不到草稿清单：${exc && exc.message ? exc.message : exc}`));
    return;
  }
  body.innerHTML = "";
  agentDraftLines(data).forEach(([label, text]) => {
    const row = el("div", "agent-draft-row");
    row.appendChild(el("span", "muted", label));
    row.appendChild(el("span", "", text));
    body.appendChild(row);
  });
  const drafts = (data && Array.isArray(data.drafts) && data.drafts) || [];
  drafts.forEach((item) => {
    const row = el("div", "agent-draft-actions");
    row.appendChild(el("span", "muted", item.name));
    const look = el("button", "small", "看全文");
    look.type = "button";
    look.addEventListener("click", () => showDraftDetail(item.slug));
    row.appendChild(look);
    if (!item.installed) {
      const install = el("button", "small", "装上");
      install.type = "button";
      install.addEventListener("click", () => installDraft(item.slug, install));
      row.appendChild(install);
    }
    const drop = el("button", "small danger", "删掉");
    drop.type = "button";
    drop.addEventListener("click", () => deleteDraft(item.slug, drop));
    row.appendChild(drop);
    body.appendChild(row);
  });
}

async function showDraftDetail(slug) {
  try {
    const data = await apiGet(`plugin-drafts/detail?slug=${encodeURIComponent(slug)}`);
    const files = (data && data.files) || {};
    const names = Object.keys(files);
    if (!names.length) {
      toast("这份草稿读不出来");
      return;
    }
    const parts = names.map((name) => `${name}（${String(files[name]).length} 字）`);
    const check = (data && data.check) || {};
    const trouble = [].concat(check.errors || [], check.warnings || []);
    toast(
      `${data.name}：${parts.join("、")}${trouble.length ? `｜${trouble[0]}` : "｜校验通过"}`,
    );
  } catch (exc) {
    toast(`读不到这份草稿：${exc && exc.message ? exc.message : exc}`);
  }
}

async function installDraft(slug, button) {
  if (button) button.disabled = true;
  try {
    const result = await apiPost("plugin-drafts/install", { slug });
    toast((result && result.reason) || "已装进 AstrBot，重启后生效");
    await loadAgentDrafts();
  } catch (exc) {
    toast(`装不上：${exc && exc.message ? exc.message : exc}`);
  } finally {
    if (button) button.disabled = false;
  }
}

async function deleteDraft(slug, button) {
  if (button) button.disabled = true;
  try {
    const result = await apiPost("plugin-drafts/delete", { slug });
    toast((result && result.reason) || "已删掉这份草稿");
    await loadAgentDrafts();
  } catch (exc) {
    toast(`删不掉：${exc && exc.message ? exc.message : exc}`);
  } finally {
    if (button) button.disabled = false;
  }
}
/* WP8C-AGENT-END */

/** 进 Agent 页就现读一次 /state：跟控制台同一份快照，读不到就照旧渲染上次那份。 */
async function loadAgentPage() {
  const select = $("status-session");
  const sessionId = select ? select.value : "";
  if (!sessionId) {
    renderAgentPage(null);
    return;
  }
  try {
    const data = await apiGet("state", { session: sessionId });
    ui.status = data;
    renderAgentPage(data.agent);
  } catch (error) {
    renderAgentPage((ui.status || {}).agent);
    const head = $("agent-head");
    // 一句 muted 就够：这一页是事实陈列，读不到不该弹错误框打断
    if (head) {
      const reason = error && error.message ? String(error.message) : String(error);
      head.appendChild(el("span", "chip", `读取失败：${reason}`));
    }
  }
}

/* ---------------- 工具调用：她调用过哪些工具（只读，倒序分页） ---------------- */

/** 一页拉多少条。后端硬上限 100，这里 50，翻页只认 next_cursor。 */
const AGENT_RUNS_PAGE = 50;

function agentRunStamp(seconds) {
  const value = num(seconds, 0);
  return value > 0 ? formatStamp(value) : "—";
}

/** 耗时：毫秒 → 人话（跨 tick 的动作能跑几十分钟，写 3628227 ms 没人看得懂）。 */
function agentDurationText(value) {
  const ms = num(value, 0);
  if (ms <= 0) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  // 先取整到秒再进位，否则 899989ms 会写成「14 分 60 秒」
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${Math.round(ms / 100) / 10} 秒`;
  const minutes = Math.floor(seconds / 60);
  const restSeconds = seconds % 60;
  if (minutes < 60) {
    return restSeconds ? `${minutes} 分 ${restSeconds} 秒` : `${minutes} 分`;
  }
  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  return restMinutes ? `${hours} 小时 ${restMinutes} 分` : `${hours} 小时`;
}

/** 一行明细：只写有值的字段，缺字段就跳过（这一页一律按缺省容错）。 */
function agentRunDetail(item) {
  const kv = el("div", "agent-kv");
  const add = (label, value) => {
    const text = String(value === null || value === undefined ? "" : value).trim();
    if (!text) return;
    kv.appendChild(el("span", "agent-kv-key", label));
    kv.appendChild(el("span", "agent-kv-val", text));
  };
  add("事件编号", item.id);
  add("会话", item.session);
  add("工具调用", item.tool_call_id);
  add("任务", item.task_id);
  add("产物句柄", item.artifact_id);
  add("下一页游标", item.next_cursor);
  add("副作用", (item.side_effects || []).join("、"));
  add("来源事件", (item.source_event_ids || []).join("、"));
  const content = String(item.content || "");
  if (content) {
    const chars = num(item.content_chars, 0);
    add(`回执原文（${chars} 字${item.truncated ? "，已截断" : ""}）`, content);
  }
  return kv;
}

/** 一行：一句话看完，点开才是编号、回执原文这些排查用的东西。 */
function agentRunRow(item) {
  const wrap = el("details", "agent-run");
  const head = el("summary", "agent-run-row");
  head.appendChild(el("span", "agent-run-cell time", agentRunStamp(item.at)));
  head.appendChild(el("span", "agent-run-cell name", item.name || "（没记名字）"));
  head.appendChild(el("span", "agent-run-cell where", item.target || "—"));
  head.appendChild(
    el("span", `agent-run-cell status ${item.ok ? "ok" : "bad"}`, item.status_label || ""),
  );
  head.appendChild(el("span", "agent-run-cell cost", agentDurationText(item.duration_ms)));
  head.appendChild(el("span", "agent-run-cell note", item.summary || ""));
  wrap.appendChild(head);
  const body = el("div", "agent-run-body");
  body.appendChild(agentRunDetail(item));
  wrap.appendChild(body);
  return wrap;
}

function renderAgentRuns() {
  const box = $("agent-runs");
  if (!box) return;
  const state = ui.agent;
  const rows = state.items || [];
  box.innerHTML = "";
  if (state.loading && !rows.length) {
    box.appendChild(el("p", "muted", "读取中…"));
  }
  if (rows.length) {
    const table = el("div", "agent-run-table");
    rows.forEach((row) => table.appendChild(agentRunRow(row)));
    box.appendChild(table);
    // 已经有记录了：这一句只是"这一页没拉全"的说明，不能把表顶掉
    if (state.note) box.appendChild(el("p", "muted", state.note));
  } else if (!state.loading) {
    box.appendChild(el("p", "muted", state.note || "她还没有调用过工具。"));
  }
  const count = $("agent-runs-count");
  if (count) {
    count.textContent = rows.length ? `第 ${state.page || 1} 页 · ${rows.length} 条` : "";
  }
  const prev = $("agent-runs-prev");
  if (prev) prev.classList.toggle("hidden", !((state.page || 1) > 1 && !state.loading));
  const more = $("agent-runs-more");
  if (more) more.classList.toggle("hidden", !(state.hasMore && !state.loading));
}

/** 拉第 N 页（用户 m45903：要能前后翻）。游标是"比它更早"，所以往回翻靠手上记的游标栈。 */
async function loadAgentRunsPage(page = 1) {
  const state = ui.agent;
  if (state.loading) return;
  const wanted = Math.max(1, Math.floor(num(page, 1)) || 1);
  const before = num((state.cursors || [])[wanted - 1], 0);
  const select = $("status-session");
  const sessionId = select ? select.value : "";
  const params = { limit: AGENT_RUNS_PAGE };
  // 不传 session = 全部会话（用户 m20719：默认看全部会话最近 50 条）
  if (sessionId) params.session = sessionId;
  if (before) params.before = before;
  if (state.onlyFailed) params.only_failed = 1;
  state.loading = true;
  renderAgentRuns();
  try {
    const data = await apiGet("agent/runs", params);
    if (!data || data.ok === false) {
      state.note = String((data && data.reason) || "读不到工具调用记录");
      return;
    }
    const rows = Array.isArray(data.items) ? data.items : [];
    state.items = rows;
    state.cursor = num(data.next_cursor, 0);
    state.hasMore = data.has_more === true;
    state.note = rows.length ? "" : "她还没有调用过工具。";
    state.page = wanted;
    state.cursors[wanted - 1] = before;
    if (state.hasMore) state.cursors[wanted] = state.cursor;
    state.cursors.length = state.hasMore ? wanted + 1 : wanted;
  } catch (error) {
    state.note = `读取工具调用记录失败：${error && error.message ? error.message : error}`;
  } finally {
    state.loading = false;
    renderAgentRuns();
  }
}

/** 回到第一页（换会话、换筛选、点刷新都走这里）。 */
function loadAgentRuns() {
  ui.agent.cursors = [0];
  return loadAgentRunsPage(1);
}

/** Agent 页的刷新：五块事实现取，页签里那一块在看着才跟着重取（用户 m45903）。 */
function refreshAgentPage() {
  loadAgentPage();
  showAgentPane(ui.agent.pane || "work", true);
}

/* ================================================================== */
/* 谈资：她经历的事里能拿去讲给别人听的信息                              */
/* ================================================================== */

/** 列表一页拉多少条。后端硬上限 100，这里默认 20，翻页只认 next_cursor。 */
const TOPIC_PAGE_SIZE = 20;

const TOPIC_SOURCE_LABELS = {
  chat: "聊天",
  event: "事件",
  activity: "经历",
  tool: "工具",
  media: "媒体",
  manual: "手写",
  dream: "梦境",
};

function topicPolicyText(topic) {
  const policy = ((topic.details || {}).visibility || {});
  const state = topic.policy_state || topic.policy_status || topic.authority || policy.authority || "legacy_unknown";
  if (topic.invalid_reason || state === "invalid" || policy.deny_all) return "来源失效 / 不可使用";
  if (state === "legacy_unknown" || !(topic.source_event_ids || []).length) return "旧版 / 来源不明（受限）";
  if (policy.hard_private) return "用户保密硬锁";
  return state === "explicit" ? "明确授权" : "来源规则许可";
}

const TOPIC_STATUS_LABELS = {
  archived: "已归档",
  available: "可用",
  disabled: "已禁用",
  expired: "已过期",
  deleted: "已删除",
};

const TOPIC_ACT_LABELS = {
  introduce: "主动介绍",
  progress: "进展",
  outcome: "结果",
  answer: "回答",
  reference: "引用",
};

function topicLabel(table, raw, fallback) {
  const key = raw === null || raw === undefined ? "" : String(raw);
  if (!key) return fallback;
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : key;
}

/** 状态给 CSS 用：只放行纯小写字母，别把后端字段直接拼进 class。 */
function topicStatusKey(topic) {
  const key = String((topic || {}).status || "available");
  return /^[a-z]+$/.test(key) ? key : "unknown";
}

function topicStamp(seconds) {
  const value = num(seconds, 0);
  return value > 0 ? formatStamp(value) : "";
}

/** 谈资一律挂在全局会话选择器上：换会话就得把上一条会话的数据丢掉。 */
function topicSession() {
  const node = $("status-session");
  return node ? String(node.value || "") : "";
}

function topicVersion(topic) {
  return num((topic || {}).version, 0);
}

function topicForget() {
  ui.topics.session = "";
  ui.topics.items = [];
  ui.topics.total = 0;
  ui.topics.nextCursor = "";
  ui.topics.enabled = null;
  ui.topics.selected = "";
  ui.topics.detail = null;
  ui.topics.shares = [];
  // 召回轨迹也是按会话存的：换了会话就得连它一起丢掉
  ui.topics.recall = { session: "", records: [], note: "", loading: false };
}

/**
 * 版本冲突。bridge 把 HTTP 409 包成什么样没人保证过，
 * 所以状态码、响应体、文案三路都认一遍。
 */
function topicConflict(error) {
  if (!error) return false;
  const response = error.response || {};
  const status =
    num(error.status, 0) || num(error.statusCode, 0) || num(response.status, 0);
  if (status === 409) return true;
  const data = error.data || error.body || response.data || {};
  if (num(data.status, 0) === 409 || data.conflict === true) return true;
  return /409|conflict|冲突/i.test(`${error.message || error} ${error.statusText || ""}`);
}

function topicFailText(error) {
  return error && error.message ? String(error.message) : String(error);
}

function topicConflictText() {
  return "这条谈资在别处被改过，刷新后再试";
}

function topicConflictError() {
  const conflict = new Error(topicConflictText());
  conflict.status = 409;
  return conflict;
}

/**
 * 写操作统一走这里：把 409 归一成一种带 status 的错误，
 * 调用方只需要判断一次。``run`` 里那一行要写字面量的接口名（注释里别写样例，
 * 否则会被 tests/test_web_routes.py 的正则当成真调用的接口去核对后端注册表）。
 */
async function topicSend(run) {
  try {
    const data = await run();
    if (data && data.ok === false && num(data.status, 0) === 409) {
      throw topicConflictError();
    }
    return data || {};
  } catch (error) {
    if (topicConflict(error)) throw topicConflictError();
    throw error;
  }
}

/** 已向哪些会话分享过：后端给什么形状就认什么形状，去重后按顺序返回。 */
function topicSharedSessions(topic) {
  const seen = [];
  const push = (value) => {
    const text = value === null || value === undefined ? "" : String(value);
    if (text && seen.indexOf(text) < 0) seen.push(text);
  };
  const row = topic || {};
  if (Array.isArray(row.share_session_ids)) {
    row.share_session_ids.forEach((item) => push(item));
  }
  if (Array.isArray(row.shared_sessions)) {
    row.shared_sessions.forEach((item) => push(item));
  }
  if (Array.isArray(row.shares)) {
    row.shares.forEach((item) => {
      if (item && typeof item === "object") push(item.session_id);
      else push(item);
    });
  }
  return seen;
}

function topicSharedText(topic) {
  const ids = topicSharedSessions(topic);
  if (ids.length) {
    const head = ids.slice(0, 3).join("、");
    return ids.length > 3 ? `已分享给 ${head} 等 ${ids.length} 个会话` : `已分享给 ${head}`;
  }
  const count = num((topic || {}).share_count, 0);
  return count > 0 ? `已分享给 ${count} 个会话` : "";
}

/** 来源事实：details.facts 可能是字符串、也可能是对象列表。 */
function topicFacts(topic) {
  const details = (topic || {}).details || {};
  const raw = details.facts || details.fact || [];
  const list = Array.isArray(raw) ? raw : [raw];
  return list
    .filter((item) => item !== null && item !== undefined && String(item).trim() !== "")
    .map((item) => (typeof item === "string" ? item : JSON.stringify(item)));
}

function topicFeedback(topic) {
  const row = topic || {};
  const details = row.details || {};
  const raw = row.feedback || details.feedback || details.feedbacks || [];
  const list = Array.isArray(raw) ? raw : [raw];
  return list
    .filter((item) => item !== null && item !== undefined && String(item).trim() !== "")
    .map((item) => (typeof item === "string" ? item : JSON.stringify(item)));
}

function topicStoreRow(row) {
  if (!row || !row.topic_id) return;
  ui.topics.items = (ui.topics.items || []).map((item) =>
    item.topic_id === row.topic_id ? row : item,
  );
  if (ui.topics.selected === row.topic_id) ui.topics.detail = row;
}

/** 功能开关 + 底部那一行小字 + 「加载更多」的显隐。 */
function topicSyncFlag() {
  const enabled = ui.topics.enabled !== false;
  const button = $("material-seg-topics");
  if (button) {
    button.classList.toggle("off", !enabled);
    button.setAttribute("aria-disabled", enabled ? "false" : "true");
    button.setAttribute(
      "title",
      enabled
        ? "她能拿去讲给别人听的信息"
        : "谈资功能关着，去「全局设置 → 说话与决策 → 谈资」里打开",
    );
  }
  const pane = $("topic-pane");
  if (pane) pane.classList.toggle("off", !enabled);
  const note = $("topic-note");
  if (note) {
    if (ui.topics.enabled === null) note.textContent = "";
    else if (!enabled)
      note.textContent = "谈资功能关着：在「全局设置 → 说话与决策 → 谈资」里打开";
    else if (!(ui.topics.items || []).length) note.textContent = "没有谈资";
    else note.textContent = `共 ${ui.topics.total || ui.topics.items.length} 条`;
  }
  const more = $("topic-more");
  if (more) more.classList.toggle("hidden", !ui.topics.nextCursor);
}

/* ---------------------------------------------------------------- */
/* 最近召回：她最近几次回话时系统翻过哪些谈资、哪几条进了上下文           */
/* 只读。没通过授权检查的谈资后端不给摘要，这里也只显示位置与原因。        */
/* ---------------------------------------------------------------- */
/* RECALL-VIEW-BEGIN */

const TOPIC_RECALL_USAGE_LABELS = {
  reference: "被动回复",
  introduce: "主动提起",
};

const TOPIC_RECALL_RANKING_LABELS = {
  semantic_vector: "语义重排",
  lexical_substring: "字面命中",
  neutral: "按时间",
};

/** 没进她上下文的原因（短句，一行放得下；完整说法在悬停提示里）。 */
const TOPIC_RECALL_REASON_LABELS = {
  blocked_by_policy: "没通过授权检查",
  authorized_but_over_limit: "名额用完",
  disabled: "谈资功能关着",
};

/** 一次召回明细里最多铺几行候选（再多就写「还有 N 条」）。 */
const TOPIC_RECALL_ROWS = 3;

function topicRecallUsageText(raw) {
  const key = raw === null || raw === undefined ? "" : String(raw);
  if (!key) return "（未知路径）";
  return Object.prototype.hasOwnProperty.call(TOPIC_RECALL_USAGE_LABELS, key)
    ? TOPIC_RECALL_USAGE_LABELS[key]
    : key;
}

function topicRecallModeText(raw) {
  const key = raw === null || raw === undefined ? "" : String(raw);
  if (!key) return "（未知模式）";
  return Object.prototype.hasOwnProperty.call(TOPIC_RECALL_RANKING_LABELS, key)
    ? TOPIC_RECALL_RANKING_LABELS[key]
    : key;
}

function topicRecallStamp(seconds) {
  return topicStamp(seconds) || "（时间不详）";
}

/** 悬停提示里的完整说法（页面上只印短句，别让每一行都写一长串）。 */
function topicRecallReasonText(row) {
  if (row && row.injected) return "已经进了她这次的上下文";
  const reason = String((row && row.reason) || "");
  if (!reason || reason === "injected") return "没进她这次的上下文";
  if (Object.prototype.hasOwnProperty.call(TOPIC_RECALL_REASON_LABELS, reason)) {
    return `没进她这次的上下文：${TOPIC_RECALL_REASON_LABELS[reason]}`;
  }
  return `没进她这次的上下文（${reason}）`;
}

/** 行内那一格：短到一眼看完（没通过授权检查时**不显示内容**这条纪律不变）。 */
function topicRecallShortReason(row) {
  if (row && row.injected) return "已进入上下文";
  const reason = String((row && row.reason) || "");
  if (!reason || reason === "injected") return "没进上下文";
  if (Object.prototype.hasOwnProperty.call(TOPIC_RECALL_REASON_LABELS, reason)) {
    return TOPIC_RECALL_REASON_LABELS[reason];
  }
  return "没进上下文";
}

/** 内部编号拆成能读懂的部分：谈资 id 与「一次经历」的位置格式不同。 */
function topicRecallIdInfo(raw) {
  const value = String(raw || "");
  const info = { kind: "topic", label: "一条谈资", action: "", session: "" };
  if (!value.startsWith("episode:")) return info;
  const parts = value.slice("episode:".length).split(":");
  if (parts.length > 1 && /^plan\d+\.\d+$/.test(parts[parts.length - 1])) parts.pop();
  info.kind = "episode";
  info.label = "一段经历记录";
  if (parts.length > 1 && /^\d+$/.test(parts[parts.length - 1])) {
    parts.pop();
    info.action = parts.pop() || "";
  }
  info.session = parts.join(":");
  return info;
}

/** 主信息：有摘要就显示摘要；没有摘要只说清这是什么，不自己编内容。 */
function topicRecallHeadline(row) {
  const summary = String((row && row.summary) || "").trim();
  if (summary) return summary;
  return topicRecallIdInfo(row && row.topic_id).kind === "episode"
    ? "一段经历记录（没有摘要）"
    : "一条谈资（没有摘要）";
}

/** 没有摘要时补一句它是哪儿来的：本会话还是别处（不再印会话 id）。 */
function topicRecallScopeText(row) {
  const info = topicRecallIdInfo(row && row.topic_id);
  if (!info.session) return "当前会话";
  return info.session === topicSession() ? "当前会话" : "其它会话";
}

/** 字面命中还是意思相近：一眼看出这条是凭什么被翻出来的。 */
function topicRecallHowText(row) {
  const bits = [];
  if (row && row.lexical) bits.push("字面命中");
  const score = row ? row.semantic : null;
  if (typeof score === "number" && Number.isFinite(score)) {
    bits.push(`意思相近 ${Math.round(score * 100)}%`);
  }
  return bits.length ? bits.join(" · ") : "没记下翻出来的方式";
}

/**
 * 面板只搭一次（谈资页签反复进出，不能每次进来都多长一层）。
 *
 * 版面口径（用户 m20「你自己看下谈资页面 是给人看的吗 重做」）：**这一页的主角是谈资本身**，
 * 所以「最近召回」只剩一行小结 + 一个默认收起的「看每次召回的明细」——以前它铺满整屏，
 * 真正的列表被压到看不见。
 */
function topicRecallBox() {
  const host = $("topic-recall");
  if (!host) return null;
  if (!host.dataset.built) {
    host.dataset.built = "1";
    const section = settingsSection("最近召回", "", "", "topic-recall");
    const bar = el("div", "toolbar");
    const refresh = el("button", "ghost small", "刷新");
    refresh.type = "button";
    refresh.addEventListener("click", () => loadTopicRecall());
    bar.appendChild(refresh);
    const summary = el("span", "muted topic-recall-summary");
    bar.appendChild(summary);
    const body = el("div", "topic-recall");
    const more = el("details", "topic-recall-more");
    more.appendChild(el("summary", "", "看每次召回的明细"));
    more.appendChild(body);
    // 卡片里那一格 .fields 是网格：整块占满一行，别让按钮和记录并排成两列
    const wrap = el("div", "full");
    wrap.appendChild(bar);
    wrap.appendChild(more);
    section._fields.appendChild(wrap);
    host.appendChild(section);
    host._recallSummary = summary;
    host._recallBody = body;
  }
  return host;
}

/** 一行候选：这是什么 / 进没进 / 凭什么翻出来的（长解释与内部编号都收起来）。 */
function topicRecallCandidateLine(row) {
  const line = el("div", "topic-recall-candidate");
  const injected = !!(row && row.injected);
  const authorized = !!(row && row.authorized);
  line.appendChild(el("span", "topic-recall-mark", injected ? "✓" : authorized ? "·" : "⨯"));
  const main = el("div", "topic-recall-main");
  main.appendChild(el("span", "topic-recall-title", topicRecallHeadline(row)));
  const verdict = el("span", "topic-recall-verdict", topicRecallShortReason(row));
  verdict.classList.add(injected ? "on" : "off");
  verdict.setAttribute("title", topicRecallReasonText(row));
  main.appendChild(verdict);
  if (!String((row && row.summary) || "").trim()) {
    main.appendChild(el("span", "muted topic-recall-how", topicRecallScopeText(row)));
  }
  main.appendChild(el("span", "muted topic-recall-how", topicRecallHowText(row)));
  // 内部编号降到次要位置：默认收起，排查时才展开
  const detail = el("details", "topic-recall-id");
  detail.appendChild(el("summary", "", "编号"));
  detail.appendChild(
    el("span", "topic-recall-id-value", String((row && row.topic_id) || "（没有编号）")),
  );
  main.appendChild(detail);
  line.appendChild(main);
  return line;
}

function topicRecallRecordBlock(record) {
  const block = el("div", "topic-recall-record");
  const head = el("div", "topic-recall-head");
  head.appendChild(el("span", "topic-recall-when", topicRecallStamp(record.at)));
  head.appendChild(el("span", "pill", topicRecallUsageText(record.usage)));
  head.appendChild(el("span", "muted", topicRecallModeText(record.ranking)));
  const all = Array.isArray(record.candidates) ? record.candidates : [];
  const picked = all.filter((row) => row && row.injected).length;
  head.appendChild(el("span", "muted", `翻到 ${all.length} 条，进入 ${picked} 条`));
  block.appendChild(head);
  // 她这一轮看到的原话：只有一句，放在明细里
  const text = String(record.query_text || "");
  if (text) block.appendChild(el("p", "muted topic-recall-query", `她看到的原话：${text}`));
  if (!all.length) {
    block.appendChild(el("p", "muted", "这一轮没有候选。"));
    return block;
  }
  const shown = all.slice(0, TOPIC_RECALL_ROWS);
  shown.forEach((row) => block.appendChild(topicRecallCandidateLine(row)));
  if (all.length > shown.length) {
    block.appendChild(
      el("p", "muted topic-recall-rest", `还有 ${all.length - shown.length} 条没显示`),
    );
  }
  return block;
}

function renderTopicRecall() {
  const host = topicRecallBox();
  if (!host) return;
  const body = host._recallBody;
  const summary = host._recallSummary;
  const state = ui.topics.recall;
  const records = state.records || [];
  body.innerHTML = "";
  if (summary) summary.textContent = "";
  if (state.loading) {
    body.appendChild(el("p", "muted", "读取中…"));
    return;
  }
  if (state.note) body.appendChild(el("p", "muted", state.note));
  if (!records.length) {
    if (!state.note) body.appendChild(el("p", "muted", "还没有记录。"));
    return;
  }
  // 一行小结：几轮、翻到几条、几条真进了上下文
  let total = 0;
  let picked = 0;
  records.forEach((record) => {
    const rows = Array.isArray(record.candidates) ? record.candidates : [];
    total += rows.length;
    picked += rows.filter((row) => row && row.injected).length;
  });
  if (summary) {
    summary.textContent = `最近 ${records.length} 轮：翻到 ${total} 条，进入上下文 ${picked} 条`;
  }
  records.forEach((record) => body.appendChild(topicRecallRecordBlock(record)));
}

async function loadTopicRecall() {
  const state = ui.topics.recall;
  const session = topicSession();
  // 同一个会话正在读就别重复发；换了会话必须重来
  if (state.loading && state.session === session) return;
  state.session = session;
  state.records = [];
  state.note = "";
  if (!session) {
    state.note = "还没有会话。";
    renderTopicRecall();
    return;
  }
  state.loading = true;
  renderTopicRecall();
  try {
    const data = await apiGet("topics/recall", { session });
    if (state.session !== session) return; // 读的过程中换了会话
    if (!data || data.ok === false) {
      state.note = String((data && data.reason) || "还没有召回记录");
      return;
    }
    state.records = (Array.isArray(data.records) ? data.records : []).slice(0, 5);
    state.note = state.records.length ? "" : "还没有召回记录。";
  } catch (error) {
    if (state.session !== session) return;
    state.note = `读取最近召回失败：${topicFailText(error)}`;
  } finally {
    if (state.session === session) {
      state.loading = false;
      renderTopicRecall();
    }
  }
}

async function loadTopics({ append = false } = {}) {
  const box = $("topic-list");
  if (!box) return;
  const session = topicSession();
  if (!session) {
    topicForget();
    box.innerHTML = "";
    box.appendChild(el("p", "muted", "还没有会话。"));
    topicSyncFlag();
    return;
  }
  // 换了会话：先丢掉上一个会话的谈资，再拉新的
  if (ui.topics.session && ui.topics.session !== session) topicForget();
  ui.topics.session = session;
  if (append && !ui.topics.nextCursor) return;
  if (ui.topics.loading) return;
  ui.topics.loading = true;
  if (!append) {
    box.innerHTML = "";
    box.appendChild(el("p", "muted", "读取中…"));
  }
  const params = { session, limit: TOPIC_PAGE_SIZE };
  if (ui.topics.status) params.status = ui.topics.status;
  if (ui.topics.source) params.source = ui.topics.source;
  if (append) params.cursor = ui.topics.nextCursor;
  try {
    const data = await apiGet("topics", params);
    if (ui.topics.session !== session) return; // 拉的过程中换了会话
    if (data.error || data.degraded) throw new Error(data.error || "谈资查询降级，请稍后重试");
    ui.topics.enabled = data.enabled !== false;
    ui.topics.total = num(data.total, 0);
    const rows = Array.isArray(data.items) ? data.items : [];
    ui.topics.items = append ? ui.topics.items.concat(rows) : rows;
    ui.topics.nextCursor = String(data.next_cursor || "");
    const stillHere = ui.topics.items.some(
      (item) => item.topic_id === ui.topics.selected,
    );
    if (ui.topics.selected && !stillHere) {
      ui.topics.selected = "";
      ui.topics.detail = null;
      ui.topics.shares = [];
    }
    renderTopicsList();
    renderTopicDetail();
  } catch (error) {
    if (ui.topics.session !== session) return;
    if (append) {
      toast(`加载更多失败：${topicFailText(error)}`);
    } else {
      box.innerHTML = "";
      box.appendChild(el("p", "muted", `读取谈资失败：${topicFailText(error)}`));
    }
  } finally {
    ui.topics.loading = false;
    topicSyncFlag();
  }
}

function renderTopicsList() {
  const box = $("topic-list");
  if (!box) return;
  box.innerHTML = "";
  if (ui.topics.enabled === false) {
    box.appendChild(
      el(
        "p",
        "muted",
        "谈资功能关着：在「全局设置 → 说话与决策 → 谈资」里打开，这里才会出现内容。",
      ),
    );
    return;
  }
  const items = ui.topics.items || [];
  if (!items.length) {
    box.appendChild(
      el(
        "p",
        "muted",
        "还没有谈资。她经历的事和聊天里的新信息都会成为素材，也可以点「新建谈资」自己写一条。",
      ),
    );
    return;
  }
  items.forEach((topic) => box.appendChild(topicListRow(topic)));
}

/**
 * 列表行：**一眼看懂这一条是什么**。
 *
 * 版面口径（m20）：一行摘要 + 一行出处与时间；状态只在"不是正常可用"时出现，
 * 授权口径的长句子从列表里去掉（放详情），会话 id 不印（这一页本来就按会话筛过）。
 */
function topicListRow(topic) {
  const row = el("div", "list-item topic-row");
  if (topic.topic_id === ui.topics.selected) row.classList.add("selected");
  const main = el("div", "list-main");
  const head = el("div", "topic-row-head");
  head.appendChild(el("strong", "", topic.summary || "（还没有表达）"));
  if (topic.pinned) head.appendChild(el("span", "pill topic-pin", "已固定"));
  const state = topic.status || "available";
  if (state !== "available") {
    head.appendChild(
      el(
        "span",
        `pill topic-status topic-status-${topicStatusKey(topic)}`,
        topicLabel(TOPIC_STATUS_LABELS, state, state),
      ),
    );
  }
  // 不可用/受限的谈资必须一眼认出来（能改的那几种，详情里有完整说明）
  const policy = topicPolicyShort(topic);
  if (policy) head.appendChild(el("span", "pill topic-status topic-status-disabled", policy));
  main.appendChild(head);
  const bits = [
    topicLabel(TOPIC_SOURCE_LABELS, topic.source_kind, "未知来源"),
    topicStamp(topic.updated_at) ? topicStamp(topic.updated_at) : "",
    topicSharedText(topic),
  ].filter((item) => Boolean(item));
  main.appendChild(el("div", "meta", bits.join(" · ")));
  row.appendChild(main);
  row.addEventListener("click", () => loadTopicDetail(topic.topic_id));
  return row;
}

/** 授权口径的一句话版本：正常可用就不占地方，受限/失效才标出来。 */
function topicPolicyShort(topic) {
  const state = String((topic && (topic.policy_state || topic.policy_status || topic.authority)) || "");
  if (topic && topic.invalid_reason) return "已失效";
  if (state === "invalid") return "已失效";
  if (topic && (topic.details || {}).visibility && (topic.details || {}).visibility.deny_all) {
    return "不可使用";
  }
  if (state === "legacy_unknown") return "来源不明";
  if (!Array.isArray(topic && topic.source_event_ids) || !(topic.source_event_ids || []).length) {
    return "来源不明";
  }
  const hard = ((topic && topic.details) || {}).visibility || {};
  return hard.hard_private ? "用户保密" : "";
}

async function loadTopicDetail(topicId) {
  const id = String(topicId || "");
  const box = $("topic-detail");
  const session = ui.topics.session || topicSession();
  if (!id || !session) return;
  ui.topics.selected = id;
  renderTopicsList();
  if (box) {
    box.innerHTML = "";
    box.appendChild(el("p", "muted", "读取中…"));
  }
  try {
    const data = await apiGet("topics/item", { session, topic: id });
    if (ui.topics.selected !== id) return;
    ui.topics.detail = data.topic || null;
    ui.topics.shares = Array.isArray(data.shares) ? data.shares : [];
    renderTopicDetail();
  } catch (error) {
    if (ui.topics.selected !== id) return;
    if (box) {
      box.innerHTML = "";
      box.appendChild(el("p", "muted", `读取详情失败：${topicFailText(error)}`));
    }
  }
}

/** 只重拉曝光记录：分享是异步发生的，可能刚讲出去。 */
async function topicReloadShares(topicId) {
  const session = ui.topics.session || topicSession();
  if (!session || !topicId) return;
  try {
    const data = await apiGet("topics/shares", { session, topic: topicId });
    if (ui.topics.selected !== topicId) return;
    ui.topics.shares = Array.isArray(data.shares) ? data.shares : [];
    renderTopicDetail();
  } catch (error) {
    toast(`读不到分享记录：${topicFailText(error)}`);
  }
}

function topicSection(parent, heading, action) {
  const head = el("div", "section-head topic-section");
  head.appendChild(el("h3", "", heading));
  if (action) head.appendChild(action);
  parent.appendChild(head);
  return head;
}

function topicLine(parent, label, value) {
  const text = value === null || value === undefined || value === "" ? "—" : String(value);
  const row = el("div", "topic-line");
  row.appendChild(el("span", "topic-line-label", label));
  row.appendChild(el("span", "topic-line-value", text));
  parent.appendChild(row);
  return row;
}

function topicSharesNode(shares) {
  const list = el("div", "list topic-shares");
  if (!shares.length) {
    list.appendChild(el("p", "muted", "还没讲出去过。"));
    return list;
  }
  shares.forEach((share) => {
    const row = el("div", "list-item");
    const main = el("div", "list-main");
    const head = el("div", "topic-row-head");
    head.appendChild(
      el(
        "strong",
        "",
        `${share.session_id || "未知会话"} · ${topicLabel(TOPIC_ACT_LABELS, share.communicative_act, "分享")}`,
      ),
    );
    head.appendChild(el("span", "pill", String(share.status || "未知状态")));
    main.appendChild(head);
    if (share.text) main.appendChild(el("div", "topic-share-text", share.text));
    const bits = [
      topicStamp(share.created_at) ? `创建 ${topicStamp(share.created_at)}` : "",
      topicStamp(share.sent_at) ? `发出 ${topicStamp(share.sent_at)}` : "还没发出",
      `信息版本 ${num(share.information_revision, 0)}`,
      Array.isArray(share.media_ids) && share.media_ids.length
        ? `媒体 ${share.media_ids.join("、")}`
        : "",
      Array.isArray(share.platform_message_ids) && share.platform_message_ids.length
        ? `消息 ${share.platform_message_ids.join("、")}`
        : "",
    ].filter((item) => Boolean(item));
    main.appendChild(el("div", "meta", bits.join(" · ")));
    row.appendChild(main);
    list.appendChild(row);
  });
  return list;
}

function renderTopicDetail() {
  const box = $("topic-detail");
  if (!box) return;
  const title = $("topic-title");
  if (title) title.textContent = "谈资详情";
  box.innerHTML = "";
  const topic = ui.topics.detail;
  if (!topic) {
    box.appendChild(
      el("p", "muted", "左边点一条谈资，这里看它的来源事实、曝光记录和能做的操作。"),
    );
    return;
  }
  if (ui.topics.enabled === false) {
    box.appendChild(
      el("p", "muted", "谈资功能关着：在「全局设置 → 说话与决策 → 谈资」里打开才能改。"),
    );
    return;
  }

  const head = el("div", "topic-head");
  head.appendChild(
    el(
      "span",
      `pill topic-status topic-status-${topicStatusKey(topic)}`,
      topicLabel(TOPIC_STATUS_LABELS, topic.status, "可用"),
    ),
  );
  head.appendChild(
    el("span", "pill", topicLabel(TOPIC_SOURCE_LABELS, topic.source_kind, "未知来源")),
  );
  if (topic.pinned) head.appendChild(el("span", "pill topic-pin", "已固定"));
  if (topic.user_edited) head.appendChild(el("span", "pill", "人工改过"));
  head.appendChild(el("span", "pill", `版本 v${topicVersion(topic)}`));
  box.appendChild(head);

  topicLine(box, "能不能用", topicPolicyText(topic));
  if (topic.invalid_reason) topicLine(box, "为什么不能用", topic.invalid_reason);
  if (topic.archived_at) topicLine(box, "归档时间", topicStamp(topic.archived_at));
  topicLine(box, "信息版本", String(num(topic.information_revision, 0)));
  topicLine(box, "重要度", `${Math.round(num(topic.importance, 0) * 100)}%`);
  topicLine(
    box,
    "时间",
    [topicStamp(topic.created_at) ? `创建 ${topicStamp(topic.created_at)}` : "",
     topicStamp(topic.updated_at) ? `更新 ${topicStamp(topic.updated_at)}` : ""]
      .filter(Boolean)
      .join(" · "),
  );
  topicLine(box, "什么时候过期", topic.expires_at ? topicStamp(topic.expires_at) : "不过期");

  const edit = el("button", "ghost small", "改表达");
  edit.addEventListener("click", () => openTopicEditDialog(topic));
  topicSection(box, "她怎么讲（表达）", edit);
  box.appendChild(el("p", "topic-summary", topic.summary || "（还没有表达）"));
  box.appendChild(
    el("p", "muted topic-note-line", "这里只改她怎么讲；事实要去下面的来源事件里改。"),
  );

  const sharesRefresh = el("button", "ghost small", "刷新分享记录");
  sharesRefresh.addEventListener("click", () => topicReloadShares(topic.topic_id));
  topicSection(box, "来源事实", sharesRefresh);
  const ids = Array.isArray(topic.source_event_ids) ? topic.source_event_ids : [];
  if (!ids.length) {
    box.appendChild(el("p", "muted", "这条谈资没有关联的源事件（是手工写的一条）。"));
  }
  ids.forEach((id) => {
    const link = el("button", "ghost small topic-source", String(id));
    link.addEventListener("click", () => openTopicSourceDialog(id));
    box.appendChild(link);
  });
  const facts = topicFacts(topic);
  if (facts.length) {
    const list = el("ul", "topic-facts");
    facts.forEach((item) => list.appendChild(el("li", "", item)));
    box.appendChild(list);
  }

  topicSection(box, "曝光记录（她什么时候讲给了谁）", null);
  box.appendChild(topicSharesNode(ui.topics.shares || []));

  const feedback = topicFeedback(topic);
  if (feedback.length) {
    topicSection(box, "相关反馈", null);
    const list = el("ul", "topic-facts");
    feedback.forEach((item) => list.appendChild(el("li", "", item)));
    box.appendChild(list);
  }

  topicSection(box, "操作", null);
  box.appendChild(topicActions(topic));
}

function topicActions(topic) {
  const wrap = el("div", "toolbar topic-actions");
  const pin = el("button", "ghost small", topic.pinned ? "取消固定" : "固定");
  pin.addEventListener("click", () =>
    topicPatch(
      topic,
      { pinned: !topic.pinned },
      topic.pinned ? "已经取消固定" : "已经固定",
    ),
  );
  wrap.appendChild(pin);

  const live = topic.status !== "disabled";
  const toggle = el("button", "ghost small", live ? "禁用" : "启用");
  toggle.addEventListener("click", () =>
    topicPatch(
      topic,
      { status: live ? "disabled" : "available" },
      live ? "已经禁用" : "已经启用",
    ),
  );
  wrap.appendChild(toggle);

  if (topic.status === "deleted") {
    const restore = el("button", "ghost small", "恢复");
    restore.addEventListener("click", () =>
      topicPatch(topic, { status: "available" }, "已经恢复"),
    );
    wrap.appendChild(restore);
  }

  const remove = el("button", "danger small", "删除");
  remove.addEventListener("click", () => topicDelete(topic));
  wrap.appendChild(remove);
  return wrap;
}

/** 版本冲突时提示 + 重新拉这条谈资（列表也一起对齐）。 */
async function topicAfterConflict(topicId) {
  toast(topicConflictText());
  await loadTopicDetail(topicId);
  await loadTopics();
}

async function topicPatch(topic, patch, okText) {
  if (!topic || !topic.topic_id) return false;
  const body = {
    session: ui.topics.session || topicSession(),
    topic: topic.topic_id,
    version: topicVersion(topic),
  };
  Object.keys(patch).forEach((key) => {
    body[key] = patch[key];
  });
  try {
    const data = await topicSend(() => apiPost("topics/update", body));
    if (data.topic) topicStoreRow(data.topic);
    toast(okText || "已经保存");
    renderTopicsList();
    renderTopicDetail();
    return true;
  } catch (error) {
    if (topicConflict(error)) {
      await topicAfterConflict(topic.topic_id);
      return false;
    }
    toast(`改不动：${topicFailText(error)}`);
    return false;
  }
}

async function topicDelete(topic) {
  if (!topic || !topic.topic_id) return;
  const yes = await confirmDialog({
    title: "删除这条谈资",
    message:
      "删除只是把这条谈资标成已删除，她以后不会再讲它。" +
      "不会删掉来源聊天、来源事件，也不会撤回已经发出去的消息。",
    confirmText: "删除",
  });
  if (!yes) return;
  const body = {
    session: ui.topics.session || topicSession(),
    topic: topic.topic_id,
    version: topicVersion(topic),
  };
  try {
    await topicSend(() => apiPost("topics/delete", body));
    toast("已经删除（源聊天、源事件和已发出的消息都没动）");
    ui.topics.selected = "";
    ui.topics.detail = null;
    ui.topics.shares = [];
    await loadTopics();
  } catch (error) {
    if (topicConflict(error)) {
      await topicAfterConflict(topic.topic_id);
      return;
    }
    toast(`删不掉：${topicFailText(error)}`);
  }
}

/** 把来源事实（源事件 + 它当时讲出去的样子）单独开一个弹窗看。 */
function openTopicSourceDialog(eventId) {
  const id = String(eventId || "");
  const session = ui.topics.session || topicSession();
  if (!id || !session) return;
  const state = { id, session, body: null };
  openCustomDialog({
    title: "来源事实",
    hint:
      "这是谈资的出处。要纠正事实请在来源事件里改，系统会留下审计记录；" +
      "谈资页面只改她怎么讲。",
    confirmText: "关闭",
    hideCancel: true,
    build: (body, inner) => {
      inner.body = body;
      body.appendChild(el("p", "muted", `读取事件 ${id}…`));
      topicRenderSource(inner);
    },
    onSubmit: () => true,
  });
}

function topicSourceAlive(state) {
  return Boolean(
    state &&
      state.body &&
      state.body.isConnected &&
      dialogState &&
      dialogState.values === state,
  );
}

async function topicRenderSource(state) {
  let data = null;
  try {
    data = await apiGet("experience", { session: state.session, id: state.id });
  } catch (error) {
    if (!topicSourceAlive(state)) return;
    state.body.innerHTML = "";
    state.body.appendChild(el("p", "muted", `读不到这个事件：${topicFailText(error)}`));
    return;
  }
  if (!topicSourceAlive(state)) return;
  const body = state.body;
  body.innerHTML = "";
  const experience = data.experience || {};
  topicLine(body, "事件", experience.id || state.id);
  Object.keys(experience)
    .filter((key) => {
      const value = experience[key];
      return value === null || value === undefined ? false : typeof value !== "object";
    })
    .slice(0, 12)
    .forEach((key) => topicLine(body, key, experience[key]));
  const dump = el("pre", "topic-json", JSON.stringify(experience, null, 2));
  const fold = document.createElement("details");
  fold.appendChild(el("summary", "", "这个事件的全部字段"));
  fold.appendChild(dump);
  body.appendChild(fold);

  topicSection(body, "这条事实当时讲出去的样子", null);
  body.appendChild(
    topicSharesNode(Array.isArray(data.shares) ? data.shares : []),
  );
}

function openTopicCreateDialog() {
  const session = ui.topics.session || topicSession();
  if (!session) {
    toast("先在右上角选一个会话");
    return;
  }
  openFormDialog({
    title: "新建谈资",
    hint: "手工写的谈资没有来源事件；事实仍以事件和聊天为准，这里只定她怎么讲。",
    confirmText: "创建",
    fields: [
      {
        key: "summary",
        label: "她怎么讲",
        type: "textarea",
        rows: 3,
        placeholder: "例如：她学会了用烤箱",
      },
      {
        key: "facts",
        label: "来源事实（一行一条，可选）",
        type: "textarea",
        rows: 3,
        placeholder: "一行写一条",
      },
      {
        key: "importance",
        label: "重要度（0~1）",
        type: "number",
        min: 0,
        max: 1,
        step: 0.1,
        value: "0.5",
      },
      { key: "pinned", label: "固定（优先讲）", type: "checkbox" },
    ],
    onSubmit: async (values) => {
      const summary = String(values.summary || "").trim();
      if (!summary) {
        toast("先写一句她怎么讲");
        return false;
      }
      const facts = String(values.facts || "")
        .split("\n")
        .map((item) => item.trim())
        .filter((item) => Boolean(item));
      const body = {
        session,
        summary,
        details: facts.length ? { facts } : {},
        importance: num(values.importance, 0),
        pinned: Boolean(values.pinned),
      };
      let created = null;
      try {
        const data = await topicSend(() => apiPost("topics/create", body));
        created = data.topic || null;
      } catch (error) {
        toast(`建不了：${topicFailText(error)}`);
        return false;
      }
      toast("已经新建");
      await loadTopics();
      if (created) await loadTopicDetail(created.topic_id);
      return true;
    },
  });
}

function openTopicEditDialog(topic) {
  if (!topic) return;
  openFormDialog({
    title: "改表达",
    hint:
      "只改她怎么讲这句话，事实不动。要纠正事实请回来源事实里改，" +
      "系统会记下审计记录。",
    confirmText: "保存",
    fields: [
      {
        key: "summary",
        label: "她怎么讲",
        type: "textarea",
        rows: 4,
        value: topic.summary || "",
      },
      {
        key: "importance",
        label: "重要度（0~1）",
        type: "number",
        min: 0,
        max: 1,
        step: 0.1,
        value: String(num(topic.importance, 0)),
      },
      { key: "pinned", label: "固定（优先讲）", type: "checkbox", value: Boolean(topic.pinned) },
      { key: "status", label: "启用", type: "checkbox", value: topic.status !== "disabled" },
    ],
    onSubmit: async (values) => {
      const summary = String(values.summary || "").trim();
      if (!summary) {
        toast("表达不能是空的");
        return false;
      }
      const patch = {
        summary,
        importance: num(values.importance, 0),
        pinned: Boolean(values.pinned),
        status: values.status ? "available" : "disabled",
      };
      return topicPatch(topic, patch, "已经保存");
    },
  });
}

function showMaterialPane(name) {
  const paneKey = name === "meme" ? "meme" : "topics";
  ui.materialPane = paneKey;
  const seg = $("material-seg");
  if (seg) {
    seg.querySelectorAll("button[data-seg]").forEach((item) => {
      item.classList.toggle("on", item.dataset.seg === paneKey);
    });
  }
  const topics = $("topic-pane");
  const meme = $("meme-pane");
  if (topics) topics.classList.toggle("hidden", paneKey !== "topics");
  if (meme) meme.classList.toggle("hidden", paneKey !== "meme");
  if (paneKey === "topics") {
    loadTopics();
    loadTopicRecall();
  } else {
    // 这三块（配额 / 发送缩放 / 攒图）只在 init 建过一次，切走再切回就显示旧值：
    // 每次进入都按当前世界配置重画一遍。
    // 设置默认收起，但人已经切到表情包这一栏，多半就是来调的：进来就展开。
    const settingsDetails = $("meme-settings-details");
    if (settingsDetails) settingsDetails.open = true;
    memeMasterField();
    memeMasterBox();
    memeQuotaFields();
    memeScaleFields();
    memeCollectFields();
    loadMemes();
  }
}

function bindTopics() {
  const seg = $("material-seg");
  if (seg) {
    seg.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-seg]");
      if (button) showMaterialPane(button.dataset.seg);
    });
  }
  if ($("topic-refresh")) {
    $("topic-refresh").addEventListener("click", () => loadTopics());
  }
  if ($("topic-add")) {
    $("topic-add").addEventListener("click", openTopicCreateDialog);
  }
  if ($("topic-more")) {
    $("topic-more").addEventListener("click", () => loadTopics({ append: true }));
  }
  if ($("topic-status")) {
    $("topic-status").addEventListener("change", () => {
      ui.topics.status = $("topic-status").value;
      loadTopics();
    });
  }
  if ($("topic-source")) {
    $("topic-source").addEventListener("change", () => {
      ui.topics.source = $("topic-source").value;
      loadTopics();
    });
  }
  topicSyncFlag();
  renderTopicsList();
  renderTopicDetail();
  topicRecallBox();
  renderTopicRecall();
}

