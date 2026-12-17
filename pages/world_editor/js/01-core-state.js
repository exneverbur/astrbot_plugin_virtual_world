/**
 * SOLIS世界编辑器前端。
 *
 * 设计原则：能点就不要手输、每一个输入框都有悬停说明、按动作类型显示/隐藏无关字段。
 * 运行在 AstrBot 插件 Page 的沙箱 iframe 里，只能通过 window.AstrBotPluginPage bridge
 * 调用插件后端，不能直接访问 Dashboard 的 cookie（所以插件二次密码的 token 只放内存）。
 */

const bridge = window.AstrBotPluginPage;

const ui = {
  status: {},
  config: { world: {}, schedules: {}, sessions: {} },
  sessions: [],
  // 临时会话（用户 m00001）：她私聊出去的陌生人，来自 GET /temp_sessions
  tempSessions: [],
  tools: [],
  overview: [],
  selectedNode: "",
  selectedAction: "",
  selectedZone: "",
  mapLevel: "world",
  mapZoom: 1,
  mapSnapGrid: false,
  mapAmbient: true,
  mapSearch: "",
  mapInspectorTab: "basic",
  mapHoverId: "",
  mapTransition: "",
  mapLastExitedZone: "",
  // 全局设置：当前选中的分类标签，以及哪些标签里有未保存的改动
  settingsTab: "profile",
  // 设置首页默认只显示 5 张常用卡；切到 advanced 才铺开全部分类
  settingsMode: "common",
  passwordRequired: false,
  dirtyTabs: new Set(),
  // 每改一次 +1：保存只清"提交那一刻"的脏标记，保存期间的新编辑不许被 loadAll 冲掉
  editRevision: 0,
  // 保存正在进行（防重复提交；不是"退出编辑"的意思）
  saving: false,
  // 有未保存改动的**域**：world / schedules / sessions / executors
  dirtyDomains: new Set(),
  domainRevisions: new Map(),
  events: {},
  // 素材页当前页签：谈资 / 表情包（离开再回来保持上次选择）
  materialPane: "topics",
  // 「数值」默认只读展示（彩色条），点「编辑数值」才切成滑杆
  valuesEdit: false,
  valueDraft: {},
  selectedSchedule: "",
  scheduleStatusFilter: "all",
  scheduleEditorTab: "basic",
  selectedGroup: "",
  sessionSearch: "",
  sessionGroupFilter: "all",
  // 动作库左侧菜单选中的那一组（""=全部；"group:名字" / "ext:扩展名"）
  actionGroup: "",
  actionStatusFilter: "all",
  actionKindFilter: "all",
  actionDrawerTab: "basic",
  actionDraftIsNew: false,
  presets: [],
  activePreset: "",
  token: "",
  statusTimer: null,
  historyHours: 24,
  historyBusy: false,
  defaults: { actions: {}, captions: {} },
  // 内容迁移（T17）：GET /migrations 的清单 + 这一次启动里已经问过的条目指纹
  // （保存会改 world_rev，但同一批迁移不该再问一遍，所以按条目 id 去重）
  migrations: { items: [], skipped: [], world_rev: "" },
  migrationPromptShown: "",
  // 通讯录：子页签、列表筛选/排序、详情内页签、事实分类筛选
  contacts: [],
  contactUser: "",
  contactDetail: null,
  contactsPane: "people", // "people" | "rules"
  contactsSchemaTab: "bonds", // "bonds" | "levels"
  contactsSort: "recent", // "recent" | "affinity" | "messages"
  contactsFilter: "all", // "all" | "bonded" | "claimed"
  contactDetailTab: "facts", // "facts" | "fields" | "grudge"
  contactFactFilter: "all", // "all" | 具体 kind
  // 记忆库：子页签、缓存列表、筛选与分页状态
  memoryPane: "list", // "list" | "summaries" | "knowledge" | "rules" | "trace"
  memoryItems: [],
  memoryStats: null,
  memoryTierFilter: "all", // "all" | "gist" | "raw"
  memorySort: "recent", // "recent" | "weight" | "recall"
  memoryShown: 30,
  memoryServerQuery: "",
  memoryLastConsolidate: "",
  memoryTraceItems: [],
  memoryTraceSemanticReady: false,
  memoryTraceSelectedId: 0,
  memoryTraceSourceFilter: "all",
  // 日志页：子页签、已加载列表、分类过滤、游标分页与当前选中条目
  logPane: "timeline", // "timeline" | "stream"
  logItems: [],
  logHasMore: false,
  logCategories: ["chat", "warn"], // 默认聚焦对话与异常，可多选其他类别
  logSelectedId: 0,
  logSelectedRaw: "",
  logServerQuery: "",
  // 调试页：子页签、当前预览模式与已注册工具筛选状态
  debugPane: "prompt", // "prompt" | "tools"
  debugMode: "takeover", // "takeover" | "autonomous"
  debugPrompt: "",
  debugTools: [],
  debugToolsGlobalAllowed: [],
  debugToolsSource: "all", // "all" | "builtin" | "plugin" | "mcp"
  // 谈资：列表、翻页游标、功能开关，以及当前选中的那一条（详情 + 曝光记录）
  topics: {
    session: "",
    status: "",
    source: "",
    items: [],
    total: 0,
    nextCursor: "",
    enabled: null,
    selected: "",
    keyword: "",
    detail: null,
    shares: [],
    loading: false,
    // 「最近召回」：只读的观测面板，跟会话走（records 就是后端存的那几条轨迹）
    recall: { session: "", records: [], note: "", loading: false },
  },
  // 表情包：收藏列表、筛选条件、当前选中的那一条（详情在右边）
  meme: {
    scope: "",
    state: "",
    search: "",
    items: [],
    selected: "",
    detail: null,
    loading: false,
    summary: null,
    previews: {},
    missing: {},
    enabled: null,
    reason: "",
    // 用户 m14731：多选（删除 / 导出都认这份集合，换筛选条件不清空）
    checked: new Set(),
    // 批量补描述的后台任务（页面只轮询；见 memeDescribeMissing）
    describeJob: null,
    describeTimer: 0,
    // 「从文件夹导入」的后台任务（用户 m18755：要进度条）
    importJob: null,
    importTimer: 0,
    importPolling: false,
    // 列表现在铺了多少张（用户 m18846：先 30 张，点「加载更多」再往上加）
    shown: 30,
    // 排序（用户 m21273）：collected=收藏时间 / used=使用次数；desc=true 为倒序
    order: "collected",
    desc: true,
    // 后端一共多少条、还能不能翻（用户 m18961：后端也分页）
    total: 0,
    hasMore: false,
  },
  // Agent 页的工具调用记录：她调用过哪些工具（倒序分页，游标按事件 id）
  agent: {
    items: [],
    cursor: 0,
    hasMore: false,
    onlyFailed: false,
    note: "",
    loading: false,
    // 分页（用户 m45903）：cursors[i] 是第 i+1 页的 before 游标，第 1 页是 0
    page: 1,
    cursors: [0],
    executorForm: null,
    // 当前停在哪一页签：tools / executors / overview / work / learning / drafts / runs
    pane: "work",
  },
  // 事件页分栏与档案筛选状态
  eventPane: "live",
  eventArchiveFilter: { query: "", filter: "all" },
  eventArchiveOpenRows: new Set(),
};

/* ================================================================== */
/* 常量：中文标签与说明                                                 */
/* ================================================================== */

const ATTRS = [
  { key: "energy", label: "精力", hint: "越低越想睡觉，睡觉会恢复" },
  { key: "loneliness", label: "孤独感", hint: "越高越想找人说话" },
  { key: "curiosity", label: "好奇心", hint: "越高越想掏手机查点什么；门槛会随无聊/精力浮动" },
  {
    key: "affect",
    label: "心潮",
    hint: "情绪被激起的强度（不是开心程度）：越高越容易冲动、表达越浓；被夸、吵架、被冷落都会推高，之后慢慢回落。",
  },
  {
    key: "valence",
    label: "效价",
    hint: "心情好坏（0.5 为中性，越高越正面）：基线由精力 / 孤独 / 无聊 / 好奇推导，事件只造成短期偏移，之后回落。",
  },
  { key: "boredom", label: "无聊", hint: "越高越想换个地方待着" },
  {
    key: "desire",
    label: "欲求",
    hint: "想被人实实在在地碰一下（摸摸头、抱抱、亲亲）：没人碰就慢慢涨，被亲近一次落一截。",
  },
];

/** 地点「氛围」六个维度：中文名 + 影响说明（键名照旧写进提示词，方便和 JSON 对照）。 */
const ATMOSPHERES = [
  { key: "calm", label: "安静", hint: "越安静，精力恢复越快、无聊增长越慢" },
  { key: "intimacy", label: "私密", hint: "越私密，越适合休息和说心里话" },
  { key: "visibility", label: "显眼", hint: "越高越容易被大家注意到" },
  { key: "liveliness", label: "热闹", hint: "越热闹，心潮回落得越慢、无聊下降" },
  { key: "loneliness", label: "孤单", hint: "越高，在这里越容易觉得孤单" },
  { key: "curiosity", label: "新鲜", hint: "越高，在这里越容易好奇想找新鲜事" },
];

const GENDERS = [
  { key: "male", label: "男", hint: "文案里用「他」" },
  { key: "female", label: "女", hint: "文案里用「她」" },
  { key: "other", label: "塑料袋", hint: "不分性别，文案里用「ta」" },
];

/**
 * 「调试输出」可以勾选的事件类型。
 * key 必须和 core/models.py 里的 ECHO_EVENT_TYPES 一致（有一条单测做对齐检查）。
 */
const ECHO_TYPE_CHOICES = [
  {
    key: "incoming",
    icon: "📨",
    label: "收到消息",
    hint:
      "每一条到达插件的消息都记一笔（谁说的、说了什么、有没有喊她）。" +
      "选「完整」才发到群里，「精简」只留在日志页。",
    group: "core",
  },
  {
    key: "plan",
    icon: "🧠",
    label: "她的决定",
    hint: "这一轮打算做什么、为什么这么做、是谁定的（规则 / 大模型 / 日程 / 极端保护）。",
    group: "core",
  },
  {
    key: "action_start",
    icon: "▶️",
    label: "开始动作",
    hint: "开始一个动作，带预计耗时；移动还会写明去哪个地点。",
    group: "core",
  },
  {
    key: "action_done",
    icon: "✅",
    label: "动作完成",
    hint: "持续动作做完；精简模式下只显示做完了哪个动作。",
    group: "core",
  },
  {
    key: "action",
    icon: "🎬",
    label: "静默动作的内容",
    hint: "想事情这类本来不发到群里的动作写了什么。她自己说过的话不会重复发。",
    group: "core",
  },
  {
    key: "tool_call",
    icon: "🔧",
    label: "调用工具",
    hint: "她调了哪个工具、实际传出去的参数；精简模式下只留工具名。",
    group: "tool",
  },
  {
    key: "tool_result",
    icon: "📥",
    label: "工具返回",
    hint: "工具返回了什么、失败了报什么错，用来核对她说的是不是编的。",
    group: "tool",
  },
  {
    key: "command_call",
    icon: "🧩",
    label: "触发指令",
    hint: "她把哪条 AstrBot 指令发出去了（指令型动作）。",
    group: "tool",
  },
  {
    key: "command_result",
    icon: "📤",
    label: "指令返回",
    hint: "那条指令返回了什么、有没有跑失败。",
    group: "tool",
  },
  {
    key: "skip",
    icon: "⏭️",
    label: "被跳过的动作",
    hint: "某个动作没做成的具体原因（缺参数、地点不对、工具不存在…）。",
    group: "core",
  },
  {
    key: "memory",
    icon: "📝",
    label: "写了一条记忆",
    hint: "一段对话被总结成记忆时会发出来，便于核对是否准确。",
    group: "mind",
  },
  {
    key: "remember",
    icon: "🗂️",
    label: "她主动记进通讯录",
    hint: "她当场用「记住」动作写进通讯录的东西：记住了什么、没记成的原因。",
    group: "mind",
  },
  {
    key: "drowsy",
    icon: "😪",
    label: "困了（临睡期）",
    hint: "到点了先迷糊一会儿再睡，这段时间她还没躺下。",
    group: "sleep",
  },
  {
    key: "goodnight",
    icon: "🌙",
    label: "睡前晚安",
    hint: "睡前她自己决定要不要说晚安、发给谁；不说也会记一笔。",
    group: "sleep",
  },
  {
    key: "goodmorning",
    icon: "☀️",
    label: "睡醒早安",
    hint: "睡醒后她自己决定要不要说早安。",
    group: "sleep",
  },
  {
    key: "nickname",
    icon: "🏷️",
    label: "群名片变化",
    hint: "群名片变动的目标文案与是否成功。",
    group: "misc",
  },
  {
    key: "cancel",
    icon: "🛑",
    label: "按你说的停下",
    hint: "对方明确说别做了时，她停掉了哪个动作、放弃了哪些安排。",
    group: "sleep",
  },
  {
    key: "vision",
    icon: "🖼️",
    label: "图片内容",
    hint: "她是怎么看图的：转述成功时写了什么、失败是为什么、或者直接把图片交给多模态主模型。",
    group: "misc",
  },
  {
    key: "recall_start",
    icon: "💭",
    label: "回想开始",
    hint: "她想回忆什么（大模型给的意图），以及解析出来的检索范围（地点 / 区域 / 主题词）。",
    group: "mind",
  },
  {
    key: "recall_done",
    icon: "📖",
    label: "回想完成",
    hint: "她从记忆里翻出了什么；什么都没翻到时会写明。",
    group: "mind",
  },
  {
    key: "schedule_edit",
    icon: "🗓️",
    label: "改日程",
    hint: "她自己查看 / 添加 / 删除了哪条日程，成功了还是被拒了（用户配的日程她删不掉）。",
    group: "schedule",
  },
  {
    key: "schedule",
    icon: "📅",
    label: "日程开始执行",
    hint: "哪条日程开始执行了、是到点触发的还是你点了「立即执行」、这一串要跑哪些动作。",
    group: "schedule",
  },
  {
    key: "engagement",
    icon: "💤",
    label: "进入安静期",
    hint: "连续主动说话没人回应，触发无人回应保护。",
    group: "sleep",
  },
  {
    key: "extreme",
    icon: "🚨",
    label: "极端保护",
    hint: "精力透支、太久没人说话这类兜底规则被触发。",
    group: "sleep",
  },
  {
    key: "context",
    icon: "🗜️",
    label: "上下文压缩",
    hint: "群聊留档攒太多、被压成摘要的时候。",
    group: "misc",
  },
  {
    key: "wake_up",
    icon: "🌅",
    label: "被叫醒",
    hint: "她睡觉时被唤醒词叫起来。",
    group: "sleep",
  },
  {
    key: "sleep_reply",
    icon: "😴",
    label: "睡着时的回话",
    hint: "睡着时被 @，只回了一句固定文案。",
    group: "sleep",
  },
  {
    key: "sleep_skip",
    icon: "🤐",
    label: "睡着时没回复",
    hint: "睡着时被消息叫到，但按配置保持安静。",
    group: "sleep",
  },
  {
    key: "mood_reset",
    icon: "🌤️",
    label: "心情缓过来了",
    hint: "心情低落持续太久时，她自己缓一缓：效价朝基线拉回一半。",
    group: "sleep",
  },
  {
    key: "soothed",
    icon: "🫂",
    label: "被安抚 / 被理解",
    hint: "她低落时，抱一抱或有人听懂她那几句带来的那份心情回升（不占日常聊天额度）。",
    group: "mind",
  },
  {
    key: "poke",
    icon: "👉",
    label: "戳一戳",
    hint: "她戳某个群友的结果；没戳成时会写明原因（协议端不支持 / 冷却中…）。",
    group: "tool",
  },
  {
    key: "search_sources",
    icon: "🔗",
    label: "检索来源",
    hint: "这一轮联网查到了哪几条、来自哪些链接（默认不在群里发，只在日志里）。",
    group: "tool",
  },
  {
    key: "weather",
    icon: "🌤️",
    label: "天气",
    hint: "她查到 / 后台静默查到的天气写成了什么（也会写进提示词当背景）。",
    group: "misc",
  },
  {
    key: "search",
    icon: "🌐",
    label: "联网搜索",
    hint:
      "她开始联网检索时发一条。**检索期间的工具调用不会逐条发到群里**" +
      "（只在「日志」页里逐条保留），免得一次检索刷出十几行。",
    group: "tool",
  },
  {
    key: "search_digest",
    icon: "🧾",
    label: "检索整理",
    hint:
      "检索到的材料（条数、开头几条的预览）与压缩模型返回的要点。" +
      "用来分辨「源站只有入口页」和「压缩丢内容」这两种情况。",
    group: "tool",
  },
  {
    key: "event",
    icon: "🎰",
    label: "遇到事件",
    hint: "她自己遇上了什么事（做饭糊了、锅盖卡住、群里吵起来了…）。",
    group: "event",
  },
  {
    key: "event_choice",
    icon: "🌙",
    label: "事件抉择",
    hint: "这件事她打算怎么处理、派哪项能力值上。",
    group: "event",
  },
  {
    key: "event_action",
    icon: "🧰",
    label: "事件中调用动作",
    hint:
      "她为了这件事去调了动作（查资料、拍张照…），以及动作拿回来的结果。" +
      "这类结果默认只用来帮她判断，不直接发到群里。",
    group: "event",
  },
  {
    key: "event_check",
    icon: "🎲",
    label: "掷骰判定",
    hint: "能力值 × 情境修正 × 难度 = 概率 → 掷骰 → 四档结果（大成功 / 成功 / 勉强成功 / 失败）。",
    group: "event",
  },
  {
    key: "event_result",
    icon: "📖",
    label: "事件结果",
    hint: "这件事的结果、能力值变化，以及线索还有没有后续。",
    group: "event",
  },
  {
    key: "help",
    icon: "🆘",
    label: "求助与建议",
    hint: "她开口求助、收到群友的建议、等超时自己收尾。",
    group: "event",
  },
  {
    key: "event_idle",
    icon: "⏳",
    label: "挂起与收尾",
    hint: "线索挂起 / 过期 / 收尾：这件事暂时告一段落。",
    group: "event",
  },
  {
    key: "timeline",
    icon: "⏱️",
    label: "消息时间线",
    hint: "从收到到发完各段用了多久——排查「@ 了她很久才回」用。",
    group: "core",
  },
];

/** 调试输出的分组：类型多了以后按用途分块，找起来快。 */
const ECHO_GROUPS = [
  { key: "core", label: "决定与动作", hint: "她这一轮想做什么、做成了没有" },
  { key: "tool", label: "工具与指令", hint: "调用了哪个工具 / 指令，拿回了什么" },
  { key: "mind", label: "记忆与回想", hint: "记忆写成什么样、主动回想翻到了什么" },
  { key: "schedule", label: "日程", hint: "日程什么时候被触发、她怎么改自己的日程" },
  { key: "sleep", label: "睡眠与保护", hint: "睡觉门禁、被叫醒、打断、兜底保护" },
  { key: "event", label: "事件与线索", hint: "遇上什么事、怎么判定、求助与后续" },
  { key: "misc", label: "图片 · 上下文 · 名片", hint: "看图、上下文压缩、群名片变化" },
];

/** 日志页：事件类型 → 图标与中文名。 */
const LOG_TYPES = {
  reply: { icon: "💬", label: "回复（含推理草稿）" },
  plan: { icon: "🧠", label: "决策 / 计划" },
  action: { icon: "🎬", label: "执行动作" },
  action_start: { icon: "▶️", label: "开始持续动作" },
  action_done: { icon: "✅", label: "动作完成" },
  bot_message: { icon: "📣", label: "主动发言" },
  user_message: { icon: "👤", label: "用户消息" },
  tool: { icon: "🔧", label: "工具调用" },
  move: { icon: "🚶", label: "移动" },
  schedule: { icon: "⏰", label: "日程到点" },
  skip: { icon: "⏭️", label: "被跳过" },
  image_reaction: { icon: "🖼️", label: "看图接话（说了）" },
  image_reaction_skip: { icon: "🤐", label: "看图接话（没插话）" },
  nickname: { icon: "🪪", label: "群名片" },
  engagement: { icon: "🔇", label: "进入安静期" },
  extreme: { icon: "⚠️", label: "极端保护" },
  wake_up: { icon: "👋", label: "被叫醒" },
  interrupt: { icon: "✋", label: "打断" },
  pause: { icon: "⏸️", label: "先暂停" },
  resume: { icon: "▶️", label: "接着做" },
  trouble: { icon: "⚠️", label: "出错了" },
  dm_send: { icon: "📨", label: "主动私聊" },
  delivery_skip: { icon: "🚫", label: "没发出去" },
  cancel: { icon: "🛑", label: "按你说的停下" },
  vision: { icon: "🖼️", label: "图片内容" },
  recall_start: { icon: "💭", label: "回想开始" },
  recall_done: { icon: "📖", label: "想起了什么" },
  remember: { icon: "🗂️", label: "她主动记进通讯录" },
  drowsy: { icon: "😪", label: "困了（临睡期）" },
  goodnight: { icon: "🌙", label: "睡前晚安" },
  goodmorning: { icon: "☀️", label: "睡醒早安" },
  schedule_edit: { icon: "🗓️", label: "改日程" },
  command: { icon: "🧩", label: "触发指令" },
  command_call: { icon: "🧩", label: "触发指令" },
  command_result: { icon: "📤", label: "指令返回" },
  tool_call: { icon: "🔧", label: "调用工具" },
  tool_result: { icon: "📥", label: "工具返回" },
  mood_reset: { icon: "🌤️", label: "心情缓过来" },
  plugin_forge_draft: { icon: "🧪", label: "写了插件草稿" },
  plugin_forge_install: { icon: "🧩", label: "装了插件" },
  day_mood: { icon: "🌅", label: "今天的调子" },
  desire_push: { icon: "🫂", label: "想被碰一碰" },
  soothed: { icon: "🫂", label: "被安抚 / 被理解" },
  storm: { icon: "🌩️", label: "情绪上头 / 平复" },
  poke: { icon: "👉", label: "戳一戳" },
  search_sources: { icon: "🔗", label: "检索来源" },
  weather: { icon: "🌤️", label: "天气" },
  search: { icon: "🌐", label: "联网搜索" },
  event: { icon: "🎰", label: "遇到事件" },
  event_choice: { icon: "🌙", label: "事件抉择" },
  event_check: { icon: "🎲", label: "掷骰判定" },
  event_result: { icon: "📖", label: "事件结果" },
  help: { icon: "🆘", label: "求助与建议" },
  event_idle: { icon: "⏳", label: "挂起与收尾" },
  chain: { icon: "🔗", label: "动作链" },
  cold_start: { icon: "🌅", label: "冷启动" },
  bot_spoke: { icon: "🗣️", label: "发言等待回应" },
  timeline: { icon: "⏱️", label: "消息时间线" },
  follow_up: { icon: "⏳", label: "追问（等回话）" },
};

/**
 * 一条事件在日志页里显示成什么。
 *
 * `follow_up` 不能一律叫「追问（等回话）」：老版本把她每说一句都记一条，
 * 没起算的也记（`detail.armed === false`），时间线上就成了"她每句都在追人"。
 * 现在只记真起算的，盘上的老记录按 `armed` 分开显示。
 */
function eventMeta(event) {
  const type = String((event && event.event_type) || "");
  const meta = LOG_TYPES[type] || { icon: "•", label: type };
  const detail = event && event.detail && typeof event.detail === "object" ? event.detail : {};
  if (type === "follow_up" && detail.armed === false) {
    // 到点该追、模型却说不用等了：那是"没追"，不是"她还在等人接话"
    if (detail.closed) return { icon: "💤", label: "到点没追（不用等了）" };
    return { icon: "💤", label: "不追问（这句不用等）" };
  }
  return meta;
}

/** 扩展注册的事件类型（`/config` 里的 `debug_events`）：并进上面那张表。 */
let EXT_DEBUG_TYPES = [];
/** 扩展注册的调试类型在「调试输出」清单里长什么样（每种一行）。 */
let EXT_ECHO_CHOICES = [];
/** 它们各自归到哪一组（一个扩展一组）。 */
let EXT_ECHO_GROUPS = [];

function applyDebugEvents(rows) {
  EXT_DEBUG_TYPES = [];
  EXT_ECHO_CHOICES = [];
  EXT_ECHO_GROUPS = [];
  const byGroup = new Map();
  (Array.isArray(rows) ? rows : []).forEach((item) => {
    const key = String((item && item.type) || "").trim();
    if (!key) return;
    EXT_DEBUG_TYPES.push(key);
    if (!LOG_TYPES[key]) {
      LOG_TYPES[key] = {
        icon: String((item && item.icon) || "•"),
        label: String((item && item.label) || key),
      };
    }
    const owner = String((item && item.ext) || "扩展");
    const groupKey = `ext:${owner}`;
    if (!byGroup.has(groupKey)) {
      byGroup.set(groupKey, true);
      EXT_ECHO_GROUPS.push({
        key: groupKey,
        label: `扩展：${owner}`,
        hint: "扩展自己注册的调试类型：勾上就把它们也发到群里（完整 / 精简各选一次）。",
      });
    }
    EXT_ECHO_CHOICES.push({
      key,
      icon: String((item && item.icon) || "•"),
      label: String((item && item.label) || key),
      hint: String((item && item.hint) || "扩展注册的调试类型。"),
      group: groupKey,
    });
  });
}

const OPS = [
  { key: "+", label: "增加" },
  { key: "-", label: "减少" },
  { key: "=", label: "设为" },
  { key: "×", label: "乘以" },
];

const WEEKDAYS = [
  { key: "mon", label: "周一" },
  { key: "tue", label: "周二" },
  { key: "wed", label: "周三" },
  { key: "thu", label: "周四" },
  { key: "fri", label: "周五" },
  { key: "sat", label: "周六" },
  { key: "sun", label: "周日" },
];

/** 推理草稿的五个字段（和 core/prompt.py 里的 reasoning 协议一致）。 */
const REASONING_LABELS = [
  ["env", "在哪"],
  ["state", "状态"],
  ["mood", "心情"],
  ["who", "在和谁说话"],
  ["inner", "心里想的"],
  ["intent", "下一步计划"],
];

const STATES = [
  { key: "idle", label: "空闲" },
  { key: "awakening", label: "刚醒" },
  { key: "sleeping", label: "睡觉" },
  { key: "napping", label: "小睡" },
  { key: "drowsy", label: "犯困了" },
  { key: "staring", label: "发呆" },
  { key: "searching", label: "上网" },
  { key: "reading", label: "看书" },
  { key: "walking", label: "移动中" },
  { key: "thinking", label: "沉思" },
];

/**
 * 状态显示名：内置状态用内置中文；动作自己写的「执行期间状态标识」
 * （例如 watching）用「<动作名>中」，实在认不出来才退回原样——
 * 状态页不该出现让人看不懂的英文标识。
 */
function stateLabelOf(stateId, data) {
  const key = String(stateId || "");
  if (!key) return "";
  const known = STATES.find((item) => item.key === key);
  if (known) return known.label;
  // 扩展给的（"兴奋中"这种）优先于任何推断
  const fromExtension = String((data && data.extension_status) || "").trim();
  if (fromExtension && key === String((data && data.state) || "")) return fromExtension;
  const action = (actions() || []).find(
    (item) => String((item.during || {}).state || "") === key,
  );
  if (action) return `${action.name || action.id}中`;
  return key;
}

const CATEGORIES = [
  { key: "instant", label: "瞬时动作", hint: "立刻完成，不占用时间（例如说话、抱抱）" },
  { key: "continuous", label: "持续动作", hint: "要占用一段时间，期间她的状态会变成「执行期间状态」（例如睡觉、看书、上网）" },
];

const LLM_LEVELS = [
  {
    key: "template",
    label: "模板",
    hint: "不调用大模型，直接发固定文案（最省钱）。适合「伸懒腰」这类固定小动作",
  },
  {
    key: "single",
    label: "单轮",
    hint: "让大模型说一句话。适合说话、抱抱、分享见闻",
  },
  {
    key: "tool",
    label: "工具型",
    hint: "调用 AstrBot 里已注册的工具（搜索、天气等）。她只需要说明想干什么，参数由插件自动补全",
  },
  {
    key: "command",
    label: "指令触发",
    hint: "触发其他插件的一条指令（例如 /天气）：她只说想干什么，参数由辅助模型拼好，结果再交回给她说一句。",
  },
];

const TRIGGERS = [
  {
    key: "none",
    label: "什么都不做",
    hint: "动作做完即结束。工具 / 指令型动作看「工具结果回话」：打开则把结果交回大模型说一句，关闭则不开口。",
  },
  {
    key: "llm_followup",
    label: "让她接着说一句",
    hint: "把动作结果交给大模型，用她自己的人设说出来（例如搜索完把结果讲成见闻）",
  },
  {
    key: "schedule",
    label: "接着执行另一个日程",
    hint: "动作完成后立刻执行指定日程里的动作链",
  },
];

const TARGET_TYPES = [
  { key: "none", label: "自己 / 空间", hint: "动作只作用于她自己或环境，默认不发到群里" },
  { key: "user", label: "某个群友", hint: "动作的目标是人（例如抱抱、挥手）" },
  { key: "group", label: "整个群", hint: "动作面向所有人（例如说话、分享）" },
];

/** 一个动作挂了多个工具时的用法。 */
const TOOL_MODES = [
  { key: "sequence", label: "按顺序都调", hint: "装了的都调一遍，按顺序，结果合并（例如先搜索、再抓正文）" },
  { key: "fallback", label: "依次尝试", hint: "只用一个：按顺序挑第一个能用的，失败了换下一个" },
  { key: "smart", label: "智能选择", hint: "让辅助模型按她的意图挑一个（选择与补参数一次完成），失败就换下一个" },
];

/** 工具型动作的编排形态。 */
const TOOL_FLOWS = [
  {
    key: "simple",
    label: "直接调用",
    hint: "调完把结果交回给她说一句；多个工具按上面的「工具用法」执行。",
  },
  {
    key: "search",
    label: "联网检索",
    hint: "查东西专用：多条查询词 → 整理成带编号的证据 → 可选抓正文 → 不够再补查，她照着证据讲，不许编。",
  },
];

/** 检索深度。 */
const SEARCH_DEPTHS = [
  { key: "quick", label: "快查", hint: "只查一轮，不读正文、不补查。问一句立刻要答案时用。" },
  { key: "standard", label: "标准", hint: "查一轮 + 读前两篇正文 + 不够时补查一轮（默认）。" },
  { key: "deep", label: "深挖", hint: "至少读三篇、最多补查两轮，适合让她把一件事讲透。" },
];

const SCOPE_MODES = [
  { key: "global", label: "全局", hint: "任何地点都能做这个动作" },
  { key: "node", label: "仅特定地点", hint: "这个动作属于指定地点；她不在那儿时想用它，会被带过去再做" },
];

const EVENT_USABLE_MODES = [
  {
    key: "auto",
    label: "跟随规则",
    hint: "工具型 / 指令型动作可用；会主动往群里发东西的动作（分享那类）排除在外",
  },
  { key: "allow", label: "强制允许", hint: "即使不符合上面的规则，事件里也可以调用它" },
  { key: "deny", label: "事件中禁用", hint: "事件里不允许调用它" },
];

const DURATION_MODES = [
  { key: "fixed", label: "固定时长", hint: "每次都用同样的时长" },
  {
    key: "llm",
    label: "由大模型决定",
    hint: "把时长交给大模型在区间内自己定（例如「小睡一会儿」睡多久由她决定），超出区间会被自动夹住",
  },
];

const SCOPE_MODES_MEMORY = [
  { key: "group_persona", label: "群 + 人格（推荐）", hint: "同一个她在不同群里共享人格记忆，但不串群" },
  { key: "group", label: "只看本群", hint: "记忆严格限制在当前会话" },
  { key: "persona", label: "按人格共享", hint: "该人格在所有群的记忆都能想起" },
  { key: "global", label: "全局共享", hint: "所有会话共享记忆（慎用）" },
];

