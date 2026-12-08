/* ================================================================== */
/* MEME-VIEW-BEGIN 表情包：收着的图、还能不能用                        */
/*                                                                     */
/* M1 只管"收藏 / 展示记录 / 可用状态"这一层：这里能看、能改名字与含义、  */
/* 能停用与删除、能清过期的展示记录。提示词与动作在 M2/M3 才接。         */
/* 总开关关着时这一页照常能看与清理，只是聊天里不会出现表情包动作。      */
/* ================================================================== */

/** 一进页面先主动排这么多张的缩略图（再多的等滚到视口附近再补，别一次把首页刷爆）。 */
const MEME_THUMB_LIMIT = 36;

/** 列表一次铺多少张卡片（用户 m18846：一百多张一起渲染太卡，先 30 张 + 「加载更多」）。 */
const MEME_PAGE_SIZE = 30;

/** 缩略图同时发几个请求：串行太慢（60 张要等半天），一次全发又会把宿主打满。 */
const MEME_THUMB_CONCURRENCY = 4;

/** 滚动补取的提前量：图位离视口还有这么远就开始取，滚到底时图已经在路上了。 */
const MEME_THUMB_MARGIN = "400px 0px";

/** 等发出去的缩略图（按 media id 去重）；正在跑的放在 MEME_THUMB_RUNNING 里。 */
const MEME_THUMB_QUEUE = [];
const MEME_THUMB_RUNNING = new Set();

/** 滚动补取用的 observer：重渲染时先 disconnect 再建，别让旧图位一直挂在上面。 */
let memeThumbObserver = null;

const MEME_STATE_LABELS = {
  enabled: "可用",
  disabled: "已禁用",
  deleted: "已删除（文件还在）",
  missing: "文件缺失",
};

/** 收藏编号 ``meme_000123`` 在页面上只显示尾号，方便对照回执里的话。 */
function memeShortId(value) {
  const text = String(value || "");
  const digits = text.replace(/^meme_/, "");
  return digits ? `meme_${digits}` : text;
}

/** 一条收藏的搜索键：名字、含义、什么时候用、编号都算。 */
function memeSearchText(entry) {
  return [
    entry.entry_id,
    entry.name,
    entry.meaning,
    entry.use_when,
    entry.avoid_when,
    entry.personal_note,
  ]
    .map((item) => String(item || ""))
    .join(" ")
    .toLowerCase();
}

/** 按页面上的筛选条件挑出要显示的那些（在本地筛，翻页由后端给）。 */
function memeVisibleItems() {
  const state = (ui.meme.state || "").trim();
  const keyword = (ui.meme.search || "").trim().toLowerCase();
  return (ui.meme.items || []).filter((entry) => {
    if (state && String(entry.state || "") !== state) return false;
    if (keyword && !memeSearchText(entry).includes(keyword)) return false;
    return true;
  });
}

function memeScopeParams(offset) {
  // 一页 30 条：后端按 offset+limit 分页；启用/禁用/已删除透传给后端过滤，确保跨页完整
  const order = ui.meme.order === "used" ? "used" : "collected";
  const desc = ui.meme.desc !== false;
  const params = {
    limit: MEME_PAGE_SIZE,
    offset: Math.max(0, Number(offset) || 0),
    order,
    desc: desc ? "1" : "0",
  };
  const state = String(ui.meme.state || "").trim();
  if (state && state !== "missing") params.status = state;
  return params;
}

function renderMemeKpi() {
  const host = $("meme-kpi-grid");
  const summary = ui.meme.summary || {};
  const counts = summary.counts || {};
  const total = Number(ui.meme.total) || Number(counts.enabled || 0) + Number(counts.disabled || 0) || (ui.meme.items || []).length;
  const enabledCount = num(counts.enabled, 0);
  const disabledCount = num(counts.disabled, 0);
  const usedBytes = num(summary.used_bytes, 0);
  const quotaBytes = num(summary.quota_bytes, 0);
  const budget = summary.budget || {};
  const exposures = summary.exposures || {};

  if (ui.materialPane === "meme" && $("materials-head-summary")) {
    $("materials-head-summary").textContent = `表情包共 ${total} 张 · 可用 ${enabledCount} 张`;
  }
  if (!host) return;
  host.innerHTML = "";

  const addCard = (label, value, sub, pct) => {
    const card = el("div", "memory-kpi");
    card.appendChild(el("div", "memory-kpi-label", label));
    card.appendChild(el("div", "memory-kpi-val", value));
    if (typeof pct === "number") {
      const bar = el("div", "memory-kpi-bar");
      const fill = el("div", "memory-kpi-fill");
      fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
      bar.appendChild(fill);
      card.appendChild(bar);
    }
    card.appendChild(el("div", "memory-kpi-sub", sub));
    host.appendChild(card);
  };

  addCard("收藏总数", `${total} 张`, `可用 ${enabledCount} · 已禁用 ${disabledCount}`);
  const usagePct = quotaBytes > 0 ? Math.round((usedBytes / quotaBytes) * 100) : null;
  addCard(
    "磁盘占用",
    formatBytes(usedBytes),
    quotaBytes > 0 ? `配额上限 ${formatBytes(quotaBytes)}（${usagePct}%）` : "未限制配额上限",
    usagePct === null ? undefined : usagePct,
  );
  addCard(
    "发送额度",
    `${num(budget.max_send_per_reply, 1)} 张/轮`,
    `每小时 ${num(budget.send_meme_per_hour, 20)} · 每日 ${num(budget.max_send_per_day, 100)}`,
  );
  addCard(
    "展示记录",
    `${num(exposures.delivered, 0)} 已展示`,
    `待补 ${num(exposures.pending, 0)} · 失败 ${num(exposures.failed, 0)}`,
  );
}

async function loadMemes() {
  if (ui.meme.loading) return;
  ui.meme.loading = true;
  const box = $("meme-grid");
  if (box) {
    box.innerHTML = "";
    box.appendChild(el("p", "muted", "读取中…"));
  }
  try {
    const data = await apiGet("meme/list", memeScopeParams(0));
    ui.meme.enabled = data.enabled !== false;
    ui.meme.reason = String(data.global_reason || "");
    ui.meme.summary = data.summary || null;
    ui.meme.items = data.entries || [];
    ui.meme.total = Number(data.total) || (ui.meme.items || []).length;
    ui.meme.hasMore = data.has_more === true;
    // 选中集只保留库里还在的 id：删掉的、别的页面删掉的、这次没取回来的，
    // 统统移出去。否则「导出选中（N）」的 N 是虚的，点下去后端过滤后为空。
    memePruneChecked();
    // 列表一变，按钮上的 N 也得跟着变：计数只认「交集」，不能等下次点勾选框才更新。
    memeSyncCheckedButtons();
    if (ui.meme.selected) {
      const hit = ui.meme.items.filter((item) => item.entry_id === ui.meme.selected)[0];
      if (!hit) ui.meme.selected = "";
    }
    renderMemeList();
    renderMemeDetail();
    // 卡片一进来就去取缩略图（用户 m20：不要点了才显示）
    memeLoadThumbnails();
  } catch (error) {
    if (box) {
      box.innerHTML = "";
      box.appendChild(el("p", "muted", `读取失败：${error.message || error}`));
    }
    const note = $("meme-note");
    if (note) note.textContent = `读取失败：${error.message || error}`;
  } finally {
    ui.meme.loading = false;
    renderMemeKpi();
    memeMasterBox();
    memeSummaryBox();
  }
}

/** 卡片的图位：`data-media` 标着它属于哪张图，缩略图到了就地填上去（不整页重绘）。 */
function memeThumbSlot(mediaId) {
  const box = el("div", "meme-thumb-box loading");
  box.dataset.media = String(mediaId || "");
  box.appendChild(el("span", "meme-thumb-label", "读取中…"));
  return box;
}

/** 缩略图拿到之后，把所有指向这张图的图位填上（同一张图可能出现在列表与详情两处）。 */
function memeFillThumb(mediaId, dataUrl, firstFrameOnly) {
  const slots = document.querySelectorAll(`.meme-thumb-box[data-media="${mediaId}"]`);
  Array.prototype.forEach.call(slots, (box) => {
    box.innerHTML = "";
    box.classList.remove("loading", "empty");
    const image = el("img", "meme-thumb-image");
    image.src = dataUrl;
    image.alt = "表情包";
    box.appendChild(image);
    if (firstFrameOnly) box.appendChild(el("span", "meme-thumb-label meme-thumb-badge", "GIF 首帧"));
  });
}

/** 缩略图拿不到（文件不在/格式怪）：把图位改成说明性文字，别一直转圈。 */
function memeMarkThumbMissing(mediaId, reason) {
  const slots = document.querySelectorAll(`.meme-thumb-box[data-media="${mediaId}"]`);
  Array.prototype.forEach.call(slots, (box) => {
    box.innerHTML = "";
    box.classList.remove("loading");
    box.classList.add("empty");
    box.appendChild(el("span", "meme-thumb-label", String(reason || "没有图片文件")));
  });
}

/** 把一张图排进取图队列（已经在排队/在跑/取过/已知取不到的都不重复排）。 */
function memeQueueThumb(mediaId) {
  const key = String(mediaId || "");
  if (!key) return;
  if (ui.meme.previews[key] || ui.meme.missing[key]) return;
  if (MEME_THUMB_RUNNING.has(key) || MEME_THUMB_QUEUE.indexOf(key) >= 0) return;
  MEME_THUMB_QUEUE.push(key);
  memeDrainThumbs();
}

/** 并发池：同时最多跑 MEME_THUMB_CONCURRENCY 个；坏一张不挡整批（失败由 memePreview 记进 missing）。 */
function memeDrainThumbs() {
  while (MEME_THUMB_RUNNING.size < MEME_THUMB_CONCURRENCY && MEME_THUMB_QUEUE.length) {
    const key = MEME_THUMB_QUEUE.shift();
    MEME_THUMB_RUNNING.add(key);
    const done = () => {
      MEME_THUMB_RUNNING.delete(key);
      memeDrainThumbs();
    };
    memePreview(key, { silent: true }).then(done, done);
  }
}

/** 滚动补取：图位进到视口（外 400px）才取，首屏之外的不用一进场就全发出去。
 *
 *  ``renderMemeList`` 每次重渲染都会调这里：旧图位已经不在 DOM 里了，先 disconnect
 *  再建，否则 observer 会一个接一个攒着（也把旧节点一起攒着）。
 */
function memeObserveThumbs() {
  if (memeThumbObserver) {
    memeThumbObserver.disconnect();
    memeThumbObserver = null;
  }
  const box = $("meme-grid");
  if (!box) return;
  const slots = box.querySelectorAll(".meme-thumb-box.loading[data-media]");
  if (!slots.length) return;
  if (typeof IntersectionObserver !== "function") {
    // 没有 IntersectionObserver 的浏览器：退回一次全排，总比图位一直停在"读取中"好
    Array.prototype.forEach.call(slots, (slot) => memeQueueThumb(slot.dataset.media));
    return;
  }
  memeThumbObserver = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const slot = entry.target;
        if (memeThumbObserver) memeThumbObserver.unobserve(slot);
        // 还是"读取中"才排：已经填上图或标成缺失的图位不用再要一次
        if (slot.classList.contains("loading")) memeQueueThumb(slot.dataset.media);
      });
    },
    { root: null, rootMargin: MEME_THUMB_MARGIN },
  );
  Array.prototype.forEach.call(slots, (slot) => memeThumbObserver.observe(slot));
}

/** 先给头几张排队取图（其余的在滚到视口附近时由 memeObserveThumbs 补取）。 */
function memeLoadThumbnails() {
  // 只在"已经铺出来的卡片"里主动取图（用户 m18846：列表只铺 30 张，就别去要 36 张图）；
  // 加载更多之后新卡片仍由 IntersectionObserver 滚到附近才取。
  const shown = Math.max(MEME_PAGE_SIZE, Number(ui.meme.shown) || MEME_PAGE_SIZE);
  const rows = memeVisibleItems().slice(0, Math.min(MEME_THUMB_LIMIT, shown));
  rows.forEach((entry) => memeQueueThumb(memeMediaOf(entry)));
  memeObserveThumbs();
}

async function loadMemeDetail(entryId) {
  if (!entryId) {
    ui.meme.detail = null;
    renderMemeDetail();
    return;
  }
  try {
    const data = await apiGet("meme/detail", { id: entryId });
    ui.meme.detail = data.ok ? data : null;
    if (!data.ok) toast(data.reason || "读取收藏详情失败");
  } catch (error) {
    ui.meme.detail = null;
    toast(error.message || "读取收藏详情失败");
  }
  renderMemeDetail();
}

/** 拿一张缩略图（取过的留在内存里不重复要；到了就地填进图位，不整页重绘）。 */
async function memePreview(mediaId, { silent = false } = {}) {
  const key = String(mediaId || "");
  if (!key) return null;
  if (Object.prototype.hasOwnProperty.call(ui.meme.previews, key)) {
    return ui.meme.previews[key];
  }
  if (Object.prototype.hasOwnProperty.call(ui.meme.missing, key)) return null;
  if (ui.meme.previews[key] === undefined) {
    ui.meme.previews[key] = null;
    try {
      const data = await apiGet("meme/preview", { media: key });
      if (data.ok && data.data_url) {
        ui.meme.previews[key] = data;
      } else {
        ui.meme.missing[key] = data.reason || "取不到这张图";
      }
    } catch (error) {
      ui.meme.missing[key] = error.message || "取不到这张图";
    }
  }
  const ready = ui.meme.previews[key];
  if (ready && !ui.meme.missing[key]) {
    memeFillThumb(key, ready.data_url, ready.first_frame_only);
  } else if (ui.meme.missing[key]) {
    memeMarkThumbMissing(key, ui.meme.missing[key]);
  }
  return ready;
}

function memeMediaOf(entry) {
  return String((entry && (entry.media_id || entry.asset_media_id)) || "");
}

function memeThumbBox(entry) {
  const mediaId = memeMediaOf(entry);
  if (!mediaId) {
    const wrap = el("div", "meme-thumb-box empty");
    wrap.appendChild(el("span", "meme-thumb-label", "没有图片文件"));
    return wrap;
  }
  const preview = ui.meme.previews[mediaId];
  if (preview && preview.data_url) {
    const image = el("img", "meme-thumb-image");
    image.src = preview.data_url;
    image.alt = entry.name || "表情包";
    const wrap = el("div", "meme-thumb-box");
    wrap.dataset.media = mediaId;
    wrap.appendChild(image);
    if (preview.first_frame_only) {
      wrap.appendChild(el("span", "meme-thumb-label meme-thumb-badge", "GIF 首帧"));
    }
    return wrap;
  }
  const missing = ui.meme.missing[mediaId];
  if (missing) {
    const wrap = el("div", "meme-thumb-box empty");
    wrap.dataset.media = mediaId;
    wrap.appendChild(el("span", "meme-thumb-label", String(missing)));
    wrap.setAttribute("title", String(missing));
    return wrap;
  }
  // 还没取到：先占位（缩略图一到就填进去），点一下也能立刻取这张
  // 注意：这里不能拦事件冒泡——点一张还没出图的卡，应当同时取图并打开抽屉
  const wrap = memeThumbSlot(mediaId);
  wrap.addEventListener("click", () => {
    memePreview(mediaId);
  });
  return wrap;
}

function memeStateChip(entry) {
  const state = String(entry.state || "");
  const chip = el("span", `meme-chip meme-chip-${state}`, MEME_STATE_LABELS[state] || state || "未知");
  if (entry.state_reason) chip.setAttribute("title", String(entry.state_reason));
  return chip;
}

/** 卡片上的操作：只改状态与删除，改文案与看细节在右边那一栏。 */
function memeCardActions(entry) {
  const box = el("div", "meme-card-actions");
  const add = (label, handler, hide) => {
    if (hide) return;
    const button = el("button", "ghost small", label);
    button.type = "button";
    button.addEventListener("click", (event) => {
      // 卡片本身是选中并看详情的按钮，卡片上的按钮不能顺带触发它
      event.stopPropagation();
      handler();
    });
    box.appendChild(button);
  };
  const status = String((entry && entry.status) || "");
  add("启用", () => memeSetEnabled(entry, true), status !== "disabled");
  add("停用", () => memeSetEnabled(entry, false), status === "disabled" || status === "deleted");
  // 只有「删除」一个入口：删就连图片文件一起删（用户 2026-10-29 口径）。
  // 「只是不想让她用」点停用，停用不删任何东西。
  add("删除", () => memeDelete(entry), false);
  return box;
}

/** 多选辅助：Shift 连选用的"上一次点过的位置"（只在当前列表内有效）。 */
let memeAnchorIndex = -1;

/** 当前列表在页面上的顺序（筛选后的顺序，不是库里的顺序）。 */
function memeVisibleRows() {
  return Array.from(document.querySelectorAll("#meme-grid .meme-tile"));
}

/** 按 id 同步勾选状态到界面（拖框与全选都走这里，不再逐个点）。 */
function memeApplySelection() {
  const box = $("meme-grid");
  if (!box) return;
  Array.from(box.querySelectorAll(".meme-tile")).forEach((tile) => {
    const id = String(tile.dataset.entryId || "");
    const on = Boolean(id) && ui.meme.checked.has(id);
    tile.classList.toggle("checked", on);
    const input = tile.querySelector("input.meme-tile-check");
    if (input) input.checked = on;
  });
  memeSyncCheckedButtons();
}

/** 全选当前筛选结果 / 清空。 */
function memeSelectAll(select) {
  if (!ui.meme.checked) ui.meme.checked = new Set();
  if (select) {
    memeVisibleItems().forEach((entry) => {
      if (entry.entry_id) ui.meme.checked.add(entry.entry_id);
    });
  } else {
    ui.meme.checked.clear();
  }
  memeApplySelection();
}

/**
 * 拖框多选：在网格上按下左键拖一个框，碰到的卡片都加进选中集。
 *
 * 用户 m21273：「能不能在卡片上也可以拖拽选取 而且拖拽似乎会错乱」。
 * 老实现的三个毛病：①`pointerdown` 只绑在网格上，卡片铺满格子，按在卡片上根本起不来；
 * ②选框用**视口坐标**算、命中却用**文档滚动后的**卡片 rect，滚一下就错位；
 * ③拖到空白处松手才收尾，指针移出网格后 `pointerup` 收不到，选框就留在屏幕上。
 * 改成：文档级 pointer 事件 + 文档坐标算矩形 + rAF 拖边自动滚 + 任何位置松手都收尾。
 */
function memeBindMarquee() {
  const box = $("meme-grid");
  if (!box || box.dataset.marquee === "1") return;
  box.dataset.marquee = "1";

  let start = null; // {x, y} 文档坐标
  let base = null; // 按下时已经选中的集合（Ctrl/Shift 拖框是"追加"）
  let marquee = null;
  let raf = 0;
  let dragging = false;
  let pointer = { x: 0, y: 0 };
  let dragEndedAt = 0;

  const marqueeRect = () => {
    const scrollX = window.scrollX || window.pageXOffset || 0;
    const scrollY = window.scrollY || window.pageYOffset || 0;
    const left = Math.min(start.x, pointer.x) - scrollX;
    const top = Math.min(start.y, pointer.y) - scrollY;
    return {
      left,
      top,
      width: Math.abs(pointer.x - start.x),
      height: Math.abs(pointer.y - start.y),
    };
  };

  const paint = () => {
    if (!marquee || !start) return;
    const rect = marqueeRect();
    marquee.style.left = `${rect.left}px`;
    marquee.style.top = `${rect.top}px`;
    marquee.style.width = `${rect.width}px`;
    marquee.style.height = `${rect.height}px`;
    // 命中：卡片 rect 是视口坐标，选框也算成视口坐标再比（滚动不会错位）
    const hit = new Set(base || []);
    Array.prototype.forEach.call(box.querySelectorAll(".meme-tile"), (tile) => {
      const card = tile.getBoundingClientRect();
      const overlap =
        card.left < rect.left + rect.width &&
        card.right > rect.left &&
        card.top < rect.top + rect.height &&
        card.bottom > rect.top;
      if (overlap && tile.dataset.entryId) hit.add(String(tile.dataset.entryId));
    });
    const before = ui.meme.checked.size;
    let changed = before !== hit.size;
    if (!changed) {
      for (const id of hit) {
        if (!ui.meme.checked.has(id)) {
          changed = true;
          break;
        }
      }
    }
    if (changed) {
      ui.meme.checked = hit;
      memeApplySelection();
    }
  };

  const tick = () => {
    if (!dragging) return;
    // 拖到边缘自动滚：长列表里不用来回松手
    const margin = 64;
    const speed = 18;
    if (pointer.y > window.innerHeight - margin) window.scrollBy(0, speed);
    else if (pointer.y < margin) window.scrollBy(0, -speed);
    paint();
    raf = window.requestAnimationFrame(tick);
  };

  const cleanup = () => {
    if (raf) window.cancelAnimationFrame(raf);
    raf = 0;
    if (marquee && marquee.parentNode) marquee.parentNode.removeChild(marquee);
    marquee = null;
    start = null;
    base = null;
    dragging = false;
    document.body.classList.remove("meme-dragging");
  };

  document.addEventListener(
    "pointerdown",
    (event) => {
      if (event.button !== 0) return;
      if (event.pointerType === "touch") return; // 触屏上拖框和滚动冲突，保持原样
      const grid = event.target.closest ? event.target.closest("#meme-grid") : null;
      if (!grid) return;
      if (event.target.closest("input, button, a, textarea, select, label")) return;
      start = {
        x: event.clientX + (window.scrollX || 0),
        y: event.clientY + (window.scrollY || 0),
      };
      pointer = { x: start.x, y: start.y };
      base = new Set(event.ctrlKey || event.metaKey || event.shiftKey ? ui.meme.checked : []);
      dragging = false;
    },
    true,
  );

  document.addEventListener("pointermove", (event) => {
    if (!start) return;
    if (event.buttons === 0) {
      cleanup();
      return;
    }
    pointer = {
      x: event.clientX + (window.scrollX || 0),
      y: event.clientY + (window.scrollY || 0),
    };
    const moved = Math.hypot(pointer.x - start.x, pointer.y - start.y);
    if (!dragging) {
      // 手抖几像素不算拖：否则点一下卡片就变成"框选"，抽屉打不开
      if (moved < 6) return;
      dragging = true;
      document.body.classList.add("meme-dragging");
      marquee = el("div", "meme-marquee");
      document.body.appendChild(marquee);
      if (window.getSelection) window.getSelection().removeAllRanges();
      raf = window.requestAnimationFrame(tick);
    }
    paint();
  });

  const finish = () => {
    if (!start) return;
    if (dragging) dragEndedAt = Date.now();
    cleanup();
  };
  document.addEventListener("pointerup", finish, true);
  document.addEventListener("pointercancel", finish, true);
  window.addEventListener("blur", finish);

  // 拖图会把图片本身拖走（浏览器默认行为），期间一律拦掉
  box.addEventListener("dragstart", (event) => event.preventDefault());

  box.addEventListener(
    "click",
    (event) => {
      // 刚拖完紧跟一次 click：吞掉它，别顺手打开某张卡的抽屉
      if (Date.now() - dragEndedAt < 320) {
        event.stopPropagation();
        event.preventDefault();
        return;
      }
      const tile = event.target.closest(".meme-tile");
      if (!tile) return;
      if (event.target.closest("input, button, a, label")) return;
      const id = String(tile.dataset.entryId || "");
      if (!id) return;
      if (event.shiftKey) {
        // Shift 连选：从上次点过的那张到这里，中间的一起选上
        const tiles = memeVisibleRows();
        const index = tiles.indexOf(tile);
        if (memeAnchorIndex >= 0 && index >= 0) {
          const [from, to] = [Math.min(index, memeAnchorIndex), Math.max(index, memeAnchorIndex)];
          tiles.slice(from, to + 1).forEach((node) => {
            if (node.dataset.entryId) ui.meme.checked.add(String(node.dataset.entryId));
          });
          memeApplySelection();
          event.stopPropagation();
          event.preventDefault();
          return;
        }
      }
      if (event.ctrlKey || event.metaKey) {
        if (ui.meme.checked.has(id)) ui.meme.checked.delete(id);
        else ui.meme.checked.add(id);
        memeAnchorIndex = memeVisibleRows().indexOf(tile);
        memeApplySelection();
        event.stopPropagation();
        event.preventDefault();
        return;
      }
      memeAnchorIndex = memeVisibleRows().indexOf(tile);
    },
    true,
  );
}

function openMemeDrawer(entryId) {
  if (entryId) ui.meme.selected = entryId;
  const backdrop = $("meme-drawer-backdrop");
  const drawer = $("meme-drawer");
  if (backdrop) backdrop.classList.remove("hidden");
  if (drawer) drawer.classList.remove("hidden");
  // 用户 m21273：「点开详情怎么还要再发一次请求」——列表一页已经带了描述、用途、
  // 状态原因和使用次数，直接用那一行；只有本地没有这条（比如刷新后深链）才去问后端。
  const row = (ui.meme.items || []).filter((item) => item.entry_id === ui.meme.selected)[0];
  if (row) {
    ui.meme.detail = { entry: row, ...memeDetailFromRow(row) };
    renderMemeDetail();
    return;
  }
  if (ui.meme.selected) loadMemeDetail(ui.meme.selected);
}

/** 列表行 → 详情视图（不查库：字段本来就在同一行里）。 */
function memeDetailFromRow(row) {
  return {
    state: row.state,
    state_label: row.state_label,
    state_reason: row.state_reason || "",
    file_present: row.file_present,
    media_id: row.media_id || "",
    pinned: !!row.pinned,
    use_count: Number(row.use_count) || 0,
    asset: {
      mime: row.asset_mime,
      size_bytes: row.asset_size_bytes,
      width: row.asset_width,
      height: row.asset_height,
      frame_count: row.asset_frame_count,
      is_animated: row.asset_is_animated,
    },
  };
}

function closeMemeDrawer() {
  const backdrop = $("meme-drawer-backdrop");
  const drawer = $("meme-drawer");
  if (backdrop) backdrop.classList.add("hidden");
  if (drawer) drawer.classList.add("hidden");
}


/** 选中集的唯一可信读法：与当前列表求交。
 * 直接数 ``checked.size`` 会把已经删掉、或这次没取回来的 id 也算进去，
 * 于是按钮写着「导出选中（2）」，发出去却是一条都不在库里的幽灵 id。
 * 计数、按钮亮不亮、真正发出去的 ids 都从这里取，三者才不会各说各话。
 */
function memeCheckedIds() {
  const live = new Set((ui.meme.items || []).map((item) => entryIdOf(item)));
  return [...(ui.meme.checked || [])].filter((entryId) => live.has(entryId));
}

/** 把不在当前列表里的 id 从选集中摘掉（保留还在的，丢掉没了的）。 */
function memePruneChecked() {
  if (!ui.meme.checked) return;
  const live = new Set((ui.meme.items || []).map((item) => entryIdOf(item)));
  [...ui.meme.checked].forEach((entryId) => {
    if (!live.has(entryId)) ui.meme.checked.delete(entryId);
  });
}

function entryIdOf(item) {
  return String((item && item.entry_id) || "");
}

/** 勾选状态变了：控制动态批量操作栏显隐及按钮计数。 */
function memeSyncCheckedButtons() {
  const count = memeCheckedIds().length;
  const bulkBar = $("meme-bulk-bar");
  const bulkCount = $("meme-bulk-count");
  if (bulkBar) bulkBar.classList.toggle("hidden", count === 0);
  if (bulkCount) bulkCount.textContent = `已选 ${count} 张`;

  const del = $("meme-delete-checked");
  const exp = $("meme-export-checked");
  if (del) {
    del.disabled = count === 0;
    del.textContent = count ? `删除选中（${count}）` : "删除选中";
    del.title = count ? `删除选中的 ${count} 条收藏与无引用图片文件` : "请先勾选图片";
  }
  if (exp) {
    exp.disabled = count === 0;
    exp.textContent = count ? `导出选中并下载（${count}）` : "导出选中并下载";
  }
  const describeBtn = $("meme-describe");
  if (describeBtn && !ui.meme.describeTimer) {
    describeBtn.textContent = count ? `重写选中描述（${count}）` : "AI 补全描述";
  }
  const all = $("meme-export-all");
  if (all) all.disabled = !(ui.meme.items || []).length;
}

/** 打包并触发浏览器直接下载（服务端同时留存 data/exports/ 副本）。 */
async function memeExport(ids) {
  const picked = Array.isArray(ids) ? ids.filter(Boolean) : [];
  if (Array.isArray(ids) && !picked.length) {
    memeSyncCheckedButtons();
    return;
  }
  const button = picked.length ? $("meme-export-checked") : $("meme-export-all");
  const label = button ? button.textContent : "";
  if (button) button.disabled = true;
  try {
    const params = picked.length ? { ids: picked.join(",") } : {};
    const data = await apiGet("meme/export", params);
    if (!data.ok) {
      toast(String(data.reason || data.error || data.message || "导出失败"), "warn");
      return;
    }
    const where = String(data.relative || data.filename || "");
    if (data.filename && bridge && typeof bridge.download === "function") {
      try {
        const dlParams = { name: data.filename };
        if (ui.token) dlParams.token = ui.token;
        await bridge.download("meme/export/download", dlParams, data.filename);
        toast(`已导出 ${data.count} 张并开始下载（副本：${where}）`, "ok");
      } catch (dlError) {
        toast(`已打包 ${data.count} 张 → ${where}（触发下载失败：${dlError.message || dlError}）`, "warn");
      }
    } else {
      toast(`已导出 ${data.count} 张 → ${where}`, "ok");
    }
  } catch (error) {
    toast(`导出失败：${error.message || error}`, "warn");
  } finally {
    if (button) {
      button.disabled = false;
      if (label) button.textContent = label;
    }
    memeSyncCheckedButtons();
  }
}

/** 多选删除：删除记录并后台清理无引用的图片文件。 */
async function memeDeleteChecked() {
  const ids = memeCheckedIds();
  if (!ids.length) return;
  const ok = await confirmDialog({
    title: `删除这 ${ids.length} 条收藏？`,
    message:
      "收藏记录与图片文件都会一并清理，删除后无法恢复。" +
      "若同一张图仍被其他条目引用，文件会保留至最后一条删除时释放。",
    confirmText: "删除",
    danger: true,
  });
  if (!ok) return;
  try {
    const data = await apiPost("meme/delete", { ids });
    toast(String(data.message || "已删除"), "ok");
    ui.meme.checked.clear();
    ui.meme.selected = "";
    closeMemeDrawer();
    await loadMemes();
  } catch (error) {
    toast(`删除失败：${error.message || error}`, "warn");
  }
}

/** 通过 bridge.upload() 原生二进制直传 .zip 压缩包并流式导入（最大 128 MB）。 */
async function memeImportPack(file) {
  if (!file) return;
  if (Number(file.size || 0) > 128 * 1024 * 1024) {
    toast("压缩包超过 128 MB 上限，请放入插件数据目录 exports/ 后从下拉框导入", "warn");
    return;
  }
  const note = $("meme-pack-note");
  if (note) note.textContent = `正在上传并导入：${file.name}…`;
  memeProgress(`正在上传并导入压缩包：${file.name}…`, 35, 100);
  try {
    const query = ["on_conflict=rename"];
    if (ui.token) query.push(`token=${encodeURIComponent(ui.token)}`);
    const endpoint = `meme/import-pack/upload?${query.join("&")}`;
    const data = await bridge.upload(endpoint, file);
    if (!data) {
      toast("后端未响应上传导入接口，请确认插件已重启加载最新路由", "warn");
      return;
    }
    if (!data.ok) {
      toast(String(data.reason || "压缩包导入失败"), "warn");
      return;
    }
    toast(String(data.note || data.message || "导入完成"), "ok");
    await loadMemes();
  } catch (error) {
    toast(`导入失败：${error.message || error}`, "warn");
  } finally {
    memeProgressHide();
    if (note) note.textContent = "";
  }
}

async function memeRefreshExportPacks() {
  const select = $("meme-pack-select");
  const note = $("meme-pack-note");
  if (!select) return false;
  if (note) note.textContent = "正在读取导出目录…";
  try {
    const data = await apiGet("meme/export/packs");
    if (!data) {
      if (note) note.textContent = "";
      toast("后端未响应导出目录列表接口", "warn");
      return false;
    }
    const packs = data.packs || [];
    select.innerHTML = "";
    if (!packs.length) {
      const emptyOpt = el("option", "", "（导出目录暂无压缩包）");
      emptyOpt.value = "";
      select.appendChild(emptyOpt);
      select.value = "";
      if (note) note.textContent = `可将大包放入 data/${(data && data.relative) || "exports"}/ 后刷新选择`;
    } else {
      packs.forEach((pack) => {
        const size = Number(pack.size || 0);
        const text = `${pack.name}（${(size / 1024 / 1024).toFixed(1)} MB）`;
        const node = el("option", "", text);
        node.value = pack.name;
        select.appendChild(node);
      });
      if (note) note.textContent = `导出目录共 ${packs.length} 个压缩包`;
    }
    return true;
  } catch (error) {
    if (note) note.textContent = "";
    toast(`读取导出目录失败：${error.message || error}`, "warn");
    return false;
  }
}

/** 切换「导入与导出」统一折叠面板。 */
async function memeToggleIoPanel() {
  const panel = $("meme-io-panel");
  if (!panel) return;
  const willOpen = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !willOpen);
  if ($("meme-io-toggle")) {
    $("meme-io-toggle").classList.toggle("on", willOpen);
  }
  if (willOpen) {
    await memeRefreshExportPacks();
  }
}

/** 从 data/exports 里直接流式导一个包（服务端读盘，不经过页面桥）。 */
async function memeImportPackFromDir() {
  const select = $("meme-pack-select");
  const note = $("meme-pack-note");
  const name = select ? String(select.value || "") : "";
  if (!name) {
    toast("请先选择一个导出目录中的压缩包", "warn");
    return;
  }
  if (note) note.textContent = "正在流式导入…";
  try {
    const data = await apiPost("meme/import-pack/file", { name, on_conflict: "rename" });
    if (!data) {
      if (note) note.textContent = "";
      toast("后端未响应目录包导入接口", "warn");
      return;
    }
    if (!data.ok) {
      if (note) note.textContent = "";
      toast(String(data.reason || "压缩包导入失败"), "warn");
      return;
    }
    if (note) note.textContent = "";
    toast(String(data.note || data.message || "导入完成"), "ok");
    await loadMemes();
  } catch (error) {
    if (note) note.textContent = "";
    toast(`导入失败：${error.message || error}`, "warn");
  }
}

/** 「加载更多」：先多铺 30 张；本地不够了就跟后端要下一页（用户 m18846/m18961）。 */
async function memeLoadMore() {
  ui.meme.shown = (Number(ui.meme.shown) || MEME_PAGE_SIZE) + MEME_PAGE_SIZE;
  const loaded = (ui.meme.items || []).length;
  const needMore = ui.meme.hasMore && loaded < (Number(ui.meme.total) || 0);
  if (needMore && memeVisibleItems().length < ui.meme.shown) {
    try {
      const data = await apiGet("meme/list", memeScopeParams(loaded));
      const page = data.entries || [];
      if (page.length) ui.meme.items = (ui.meme.items || []).concat(page);
      ui.meme.hasMore = data.has_more === true;
      if (Number(data.total)) ui.meme.total = Number(data.total);
    } catch (error) {
      toast(`读下一页失败：${error.message || error}`);
    }
  }
  renderMemeList();
  memeLoadThumbnails();
  const last = document.querySelector("#meme-grid .meme-more");
  if (last && last.scrollIntoView) last.scrollIntoView({ block: "nearest" });
}

function renderMemeList() {
  const box = $("meme-grid");
  const note = $("meme-note");
  if (!box) return;
  box.innerHTML = "";
  const all = ui.meme.items || [];
  const rows = memeVisibleItems();
  if (!all.length) {
    box.appendChild(
      el(
        "p",
        "muted",
        "暂无表情包收藏。对话中自动收录或手动上传的图片将展示于此。",
      ),
    );
  } else if (!rows.length) {
    box.appendChild(el("p", "muted", "当前筛选条件下无匹配收藏。"));
  }
  const shown = Math.max(
    MEME_PAGE_SIZE,
    Math.min(Number(ui.meme.shown) || MEME_PAGE_SIZE, rows.length)
  );
  const pageRows = rows.slice(0, shown);
  pageRows.forEach((entry) => {
    const state = String(entry.state || "");
    const name = entry.name || "未命名表情";
    const tile = el("div", "meme-tile");
    tile.dataset.entryId = String(entry.entry_id || "");
    tile.classList.toggle("selected", entry.entry_id === ui.meme.selected);
    tile.classList.toggle("checked", ui.meme.checked.has(entry.entry_id));
    // 多选：点勾选框不打开详情（stopPropagation），选中态独立于"正在看哪条"
    const check = el("input", "meme-tile-check");
    check.type = "checkbox";
    check.checked = ui.meme.checked.has(entry.entry_id);
    check.title = "选中这一张";
    check.addEventListener("click", (event) => event.stopPropagation());
    check.addEventListener("change", () => {
      if (check.checked) ui.meme.checked.add(entry.entry_id);
      else ui.meme.checked.delete(entry.entry_id);
      tile.classList.toggle("checked", check.checked);
      memeSyncCheckedButtons();
    });
    tile.appendChild(check);
    tile.classList.toggle("off", state !== "enabled");
    tile.setAttribute("role", "button");
    tile.setAttribute("tabindex", "0");
    tile.setAttribute("aria-label", `查看 ${name} 的收藏详情`);
    tile.title = [name, MEME_STATE_LABELS[state] || state || "未知", String(entry.meaning || "").trim()]
      .filter(Boolean)
      .join(" · ");

    const media = el("div", "meme-tile-media");
    media.appendChild(memeThumbBox(entry));
    const overlay = el("div", "meme-tile-overlay");
    overlay.appendChild(el("strong", "meme-tile-name", name));
    const used = Number(entry.use_count) || 0;
    const meta = [
      MEME_STATE_LABELS[state] || state || "未知",
      entry.is_animated || entry.asset_is_animated ? "动图" : "",
      memePixelText(entry),
      used > 0 ? `已用 ${used} 次` : "未使用",
    ].filter(Boolean);
    overlay.appendChild(el("span", "meme-tile-meta", meta.join(" · ")));
    const meaning = String(entry.meaning || "").trim();
    if (meaning) overlay.appendChild(el("span", "meme-tile-meaning", meaning));
    if (entry.state_reason) overlay.title = String(entry.state_reason);
    media.appendChild(overlay);
    media.appendChild(
      el("span", `meme-tile-state ${state}`, MEME_STATE_LABELS[state] || state || "未知"),
    );
    const useBadge = el(
      "span",
      `meme-tile-uses${used > 0 ? " has-uses" : ""}`,
      used > 0 ? `已用 ${used} 次` : "0 次",
    );
    useBadge.title = `累计使用 ${used} 次`;
    media.appendChild(useBadge);
    tile.appendChild(media);

    const open = () => {
      ui.meme.selected = entry.entry_id;
      renderMemeList();
      openMemeDrawer(entry.entry_id);
    };
    tile.addEventListener("click", open);
    tile.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
    box.appendChild(tile);
  });
  // 「加载更多」：一次多铺 MEME_PAGE_SIZE 张；本地翻完了就跟后端要下一页（用户 m18846/m18961）
  const rest = rows.length - pageRows.length;
  const totalHint = Number(ui.meme.total) || rows.length;
  const backendRest = Math.max(0, totalHint - all.length);
  if (rest > 0 || ui.meme.hasMore) {
    const more = el("button", "ghost meme-more");
    more.type = "button";
    const remain = Math.max(rest, backendRest);
    more.textContent = remain > 0 ? `加载更多（还有 ${remain} 张）` : "加载更多";
    more.addEventListener("click", () => {
      memeLoadMore();
    });
    box.appendChild(more);
  }
  // 重新渲染后旧图位已经不在了：observer 在这里重挂，滚到附近才补取缩略图
  memeObserveThumbs();
  memeBindMarquee();
  memeSyncCheckedButtons();
  if (note) {
    const total = Number(ui.meme.total) || (ui.meme.summary && ui.meme.summary.count) || all.length;
    const parts = [];
    if (rows.length !== all.length) parts.push(`筛出 ${rows.length} 条`);
    // 铺不满（还有没显示的）就把「已显示多少」写出来，别让人以为收藏少了
    if (pageRows.length < rows.length) {
      parts.push(`已显示 ${pageRows.length} 条，点下面「加载更多」看剩下的`);
    }
    if (total > all.length) {
      parts.push(`这次只读了最近 ${all.length} 条，共 ${total} 条收藏`);
    } else {
      parts.push(`共 ${total} 条收藏`);
    }
    note.textContent = parts.join("，");
    note.classList.toggle("meme-note-capped", total > all.length);
  }
}

function memeLine(label, value) {
  const row = el("p", "meme-line");
  row.appendChild(el("span", "meme-line-label", label));
  row.appendChild(el("span", "", String(value === undefined || value === null || value === "" ? "—" : value)));
  return row;
}

function renderMemeDetail() {
  const box = $("meme-detail");
  const title = $("meme-detail-title");
  if (!box) return;
  box.innerHTML = "";
  const entry = (ui.meme.detail && ui.meme.detail.entry) || null;
  if (!entry) {
    if (title) title.textContent = "收藏详情";
    box.appendChild(el("p", "muted", "从左侧选择一条收藏，可查看状态、参数与编辑信息。"));
    return;
  }
  if (title) title.textContent = entry.name || memeShortId(entry.entry_id);
  const view = ui.meme.detail;
  const listRow = (ui.meme.items || []).find((item) => item.entry_id === entry.entry_id);
  const used =
    Number(
      entry.use_count !== undefined
        ? entry.use_count
        : view.use_count !== undefined
          ? view.use_count
          : (listRow && listRow.use_count) || 0,
    ) || 0;
  box.appendChild(memeThumbBox(entry));

  const metaRow = el("div", "meme-detail-meta-row");
  metaRow.appendChild(memeStateChip(entry));
  metaRow.appendChild(
    el("span", "pill", view.file_present ? "文件在本地" : "文件缺失"),
  );
  metaRow.appendChild(
    el("span", `pill${used > 0 ? " on" : ""}`, `使用 ${used} 次`),
  );
  const chipText = MEME_STATE_LABELS[entry.state] || entry.state || "";
  const reasonText = String(view.state_reason || "").trim();
  if (reasonText && reasonText !== chipText) {
    metaRow.appendChild(el("span", "muted", reasonText));
  }
  box.appendChild(metaRow);

  const fields = el("div", "meme-fields");
  fields.appendChild(
    inputField("名称", entry.name || "", (value) => memePatch(entry, { name: value })),
  );
  fields.appendChild(
    textareaField("含义", entry.meaning || "", (value) => memePatch(entry, { meaning: value })),
  );
  fields.appendChild(
    textareaField("适用场景", entry.use_when || "", (value) => memePatch(entry, { use_when: value })),
  );
  fields.appendChild(
    textareaField("禁用场景", entry.avoid_when || "", (value) => memePatch(entry, { avoid_when: value })),
  );
  fields.appendChild(
    textareaField("备注", entry.personal_note || "", (value) => memePatch(entry, { personal_note: value })),
  );
  box.appendChild(fields);

  const actions = el("div", "topic-actions");
  const enableButton = el("button", "ghost small", "启用");
  enableButton.type = "button";
  if (entry.status !== "disabled") enableButton.classList.add("hidden");
  enableButton.addEventListener("click", () => memeSetEnabled(entry, true));
  const disableButton = el("button", "ghost small", "停用");
  disableButton.type = "button";
  if (entry.status === "disabled" || entry.status === "deleted") disableButton.classList.add("hidden");
  disableButton.addEventListener("click", () => memeSetEnabled(entry, false));
  const deleteButton = el("button", "danger small", "删除");
  deleteButton.type = "button";
  deleteButton.addEventListener("click", () => memeDelete(entry));
  actions.appendChild(enableButton);
  actions.appendChild(disableButton);
  actions.appendChild(deleteButton);
  box.appendChild(actions);
  box.appendChild(
    el(
      "p",
      "muted",
      "停用仅禁止发送并保留文件；删除将移除收藏记录并在后台清理未被引用的图片文件。",
    ),
  );

  const facts = el("div", "topic-section");
  facts.appendChild(el("div", "pane-label", "收藏明细"));
  facts.appendChild(memeLine("编号", memeShortId(entry.entry_id)));
  facts.appendChild(memeLine("使用次数", `${used} 次`));
  facts.appendChild(memeLine("图片身份", entry.media_id || "—"));
  facts.appendChild(memeLine("类型", entry.asset_mime || "—"));
  facts.appendChild(memeLine("大小", entry.asset_size_bytes ? formatBytes(entry.asset_size_bytes) : "—"));
  facts.appendChild(memeLine("尺寸", entry.asset_width ? `${entry.asset_width}×${entry.asset_height}` : "—"));
  facts.appendChild(memeLine("帧数", entry.asset_frame_count || "—"));
  facts.appendChild(memeLine("修改次数", entry.revision || 1));
  facts.appendChild(memeLine("收藏时间", memeTimeText(entry.created_at)));
  const sources = (view.sources || []).map((item) => {
    const where = item.session_id || "未知会话";
    const who = item.sender_id || item.origin_kind || "";
    return `${where}${who ? ` / ${who}` : ""}`;
  });
  facts.appendChild(memeLine("来源", sources.length ? sources.join("；") : "—"));
  const variants = (view.variants || []).map((item) => {
    const other = item.entry_a === entry.entry_id ? item.entry_b : item.entry_a;
    const relation = item.relation === "confirmed" ? "确认是变体" : "疑似是变体";
    return `${relation}：${memeShortId(other)}`;
  });
  facts.appendChild(memeLine("相似条目", variants.length ? variants.join("；") : "—"));
  const usage = (view.usage || []).map((item) => {
    const kind = MEME_USAGE_LABELS[item.kind] || item.kind;
    return `${kind}${item.reason ? `（${item.reason}）` : ""}`;
  });
  facts.appendChild(memeLine("最近使用记录", usage.length ? usage.slice(0, 5).join("；") : "—"));
  box.appendChild(facts);
}

const MEME_USAGE_LABELS = {
  attempted: "尝试使用",
  sent: "已发出",
  receipt: "平台回执",
  accepted: "平台已接收",
  rejected: "发送被拒",
  failed: "发送失败",
};

function memeTimeText(value) {
  const seconds = Number(value || 0);
  if (!seconds) return "—";
  const date = new Date(seconds * 1000);
  if (Number.isNaN(date.getTime())) return "—";
  const pad = (number) => String(number).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}

/** 改一条收藏的语义（带上 revision，撞上别人改过就提示刷新）。 */
async function memePatch(entry, fields) {
  const body = {
    id: entry.entry_id,
    revision: entry.revision || 0,
    fields,
  };
  try {
    const data = await apiPost("meme/edit", body);
    if (!data.ok) {
      toast(data.reason || "保存失败");
      await loadMemeDetail(entry.entry_id);
      return;
    }
    toast("已保存");
    await loadMemes();
    await loadMemeDetail(entry.entry_id);
  } catch (error) {
    toast(error.message || "保存失败");
  }
}

async function memeSetEnabled(entry, enabled) {
  try {
    const data = await apiPost("meme/toggle", { id: entry.entry_id, enabled });
    if (!data.ok) {
      toast(data.reason || "操作失败");
      return;
    }
    toast(enabled ? "已启用" : "已停用（对话中将不再发送此表情）");
    await loadMemes();
    await loadMemeDetail(entry.entry_id);
  } catch (error) {
    toast(error.message || "操作失败");
  }
}

async function memeDelete(entry) {
  const ok = await confirmDialog({
    title: "删除这条收藏？",
    message:
      `将删除 ${memeShortId(entry.entry_id)} 的收藏记录及来源/用法明细，并在后台清理未被引用的图片文件，删除后无法恢复。若仅需停用请点「停用」。`,
    confirmText: "删除",
    danger: true,
  });
  if (!ok) {
    return;
  }
  const body = { id: entry.entry_id };
  try {
    const data = await apiPost("meme/delete", body);
    if (!data.ok) {
      toast(data.reason || "删除失败");
      return;
    }
    toast(data.note || "已删除");
    if (ui.meme.checked) ui.meme.checked.delete(entry.entry_id);
    ui.meme.selected = "";
    ui.meme.detail = null;
    closeMemeDrawer();
    await loadMemes();
    renderMemeDetail();
  } catch (error) {
    toast(error.message || "删除失败");
  }
}

/** 同步总开关状态徽标（正式书面状态文案，不显示冗余提示句）。 */
function memeMasterBox() {
  const badge = $("meme-state-badge");
  const world = (ui.config && ui.config.world) || {};
  const meme = world.meme || {};
  const on = meme.enabled !== false;
  const live = ui.meme.enabled;
  if (badge) {
    let text = "已启用";
    if (!on) text = "已禁用";
    else if (live === false) text = "待保存生效";
    badge.textContent = text;
    badge.classList.toggle("off", !on);
  }
  if (ui.materialPane === "meme-rules" && $("materials-head-summary")) {
    $("materials-head-summary").textContent = on ? "表情包规则 · 已启用" : "表情包规则 · 已禁用";
  }
}

function memeMasterField() {
  if ($("meme-rules-bento")) renderMemeRulesPane();
}

function memeQuotaFields() {
  const box = $("meme-quota-fields");
  if (!box) return;
  box.innerHTML = "";
  const world = (ui.config && ui.config.world) || {};
  const meme = world.meme || {};
  const effective = ((ui.meme.summary || {}).budget) || {};
  const fallback = { max_send_per_reply: 1, send_meme_per_hour: 20, max_send_per_day: 100 };
  const shown = (key) => {
    const configured = meme[key];
    if (configured !== undefined && configured !== null && configured !== "") {
      return Math.round(num(configured, fallback[key]));
    }
    const live = effective[key];
    return Math.round(num(live === undefined || live === null ? fallback[key] : live, fallback[key]));
  };
  const write = (key, value) => {
    if (!ui.config.world) ui.config.world = {};
    if (!ui.config.world.meme) ui.config.world.meme = {};
    ui.config.world.meme[key] = value;
    markDirty();
    memeSummaryBox();
  };
  const limits = [
    ["max_send_per_reply", "单轮回复发送上限", "0 表示单轮不自动发送表情；同时受媒体附图上限约束。", 0, 3],
    ["send_meme_per_hour", "每小时发送上限", "全局跨会话累计，每小时发出总数不超过该值。", 0, 200],
    ["max_send_per_day", "每日发送上限", "0 表示关闭发送；全局跨会话累计，次日零点重置。", 0, 1000],
  ];
  limits.forEach(([key, label, hint, low, high]) => {
    box.appendChild(
      inputField(
        label,
        String(shown(key)),
        (value) => write(key, Math.max(low, Math.min(high, Math.round(num(value, 0))))),
        { type: "number", min: low, max: high, step: 1, hint },
      ),
    );
  });
}

function memeScaleFields() {
  const box = $("meme-scale-fields");
  if (!box) return;
  box.innerHTML = "";
  const world = (ui.config && ui.config.world) || {};
  const section = world.meme_send_scale || {};
  const fallback = { enabled: true, max_side: 320, animated: "keep", gif: true };
  const shown = (key) => {
    const value = section[key];
    return value === undefined || value === null || value === "" ? fallback[key] : value;
  };
  const write = (key, value) => {
    if (!ui.config.world) ui.config.world = {};
    if (!ui.config.world.meme_send_scale) ui.config.world.meme_send_scale = {};
    ui.config.world.meme_send_scale[key] = value;
    markDirty();
    ui.memeScalePending = true;
  };
  const enabled = !!shown("enabled");

  const paramsGrid = el("div", "contact-rule-params");
  paramsGrid.appendChild(
    inputField(
      "缩图长边（像素）",
      String(Math.round(num(shown("max_side"), fallback.max_side))),
      (value) => write("max_side", Math.max(240, Math.min(1024, Math.round(num(value, 320))))),
      {
        type: "number",
        min: 240,
        max: 1024,
        step: 40,
        hint: "默认 320 px（与列表缩略图一致）；仅影响出站传输，图库保留原图。",
      },
    ),
  );
  paramsGrid.appendChild(
    selectField(
      "动图处理方式",
      String(shown("animated") || "keep"),
      [
        ["keep", "保持动图（逐帧缩放至长边）"],
        ["first", "转为静态（仅首帧）"],
        ["skip", "原样发送（跳过缩放）"],
      ],
      (value) => write("animated", value),
      {
        hint: "超过 120 帧或处理耗时超过 3 秒时将自动回退原图。",
      },
    ),
  );
  box.appendChild(paramsGrid);

  const subRow = el("div", "contact-rule-subtoggle");
  const subInfo = el("div", "contact-rule-subtoggle-info");
  subInfo.appendChild(el("strong", "", "静态图转 GIF 发送"));
  subInfo.appendChild(
    el("span", "muted", "以 GIF 格式发出可优化客户端气泡显示比例；原动图保持帧动画不变。"),
  );
  subRow.appendChild(subInfo);
  subRow.appendChild(
    uiSwitchControl(!!shown("gif"), (val) => write("gif", !!val), { disabled: !enabled }),
  );
  box.appendChild(subRow);
  box.appendChild(
    el(
      "p",
      "field-note",
      "原图长边不超过目标像素时，保持动图与原样发送效果一致；仅「转为静态」会抽帧。",
    ),
  );
}

function memeCollectFields() {
  const box = $("meme-collect-fields");
  const cleanupBox = $("meme-cleanup-fields");
  if (!box) return;
  box.innerHTML = "";
  if (cleanupBox) cleanupBox.innerHTML = "";
  const world = (ui.config && ui.config.world) || {};
  const section = world.meme_collect || {};
  const fallback = {
    enabled: true,
    batch_probability: 0.35,
    min_batch: 6,
    max_batch: 18,
    review_interval_hours: 12,
    max_reviews_per_day: 3,
    sheet_size: 9,
    candidate_ttl_days: 7,
  };
  const shown = (key) => {
    const value = section[key];
    return value === undefined || value === null || value === "" ? fallback[key] : value;
  };
  const write = (key, value) => {
    if (!ui.config.world) ui.config.world = {};
    if (!ui.config.world.meme_collect) ui.config.world.meme_collect = {};
    ui.config.world.meme_collect[key] = value;
    markDirty();
  };

  const grid = el("div", "contact-rule-params");
  const collectNumbers = [
    ["batch_probability", "候选入池概率", 0, 1, 0.05, "0 表示仅明确指令时收录；1 表示全部入池。", null],
    ["min_batch", "触发评审最少张数", 1, 18, 1, "达到该数量后才启动批量拼图评审。", "round"],
    ["max_batch", "单批评审最大张数", 1, 18, 1, "超出部分延后至下一轮评审。", "round"],
    ["review_interval_hours", "评审冷却间隔（小时）", 1, 72, 1, "两次评审之间的最小间隔时长。", "round"],
    ["max_reviews_per_day", "每日最大评审次数", 0, 12, 1, "0 表示不自动评审（仍可手动触发）。", "round"],
    ["sheet_size", "单张拼图容量（格）", 1, 9, 1, "默认 3×3（9 格），单批最多生成 2 张拼图。", "round"],
  ];
  collectNumbers.forEach(([key, label, low, high, step, hint, kind]) => {
    const scale = key === "batch_probability" ? 100 : 1;
    const current = num(shown(key), fallback[key]);
    grid.appendChild(
      inputField(
        label,
        String(kind === "round" ? Math.round(current) : Math.round(current * scale) / scale),
        (value) => {
          const raw = num(value, fallback[key]);
          const next = kind === "round" ? Math.round(raw) : Math.round(raw * scale) / scale;
          write(key, Math.max(low, Math.min(high, next)));
        },
        { type: "number", min: low, max: high, step, hint },
      ),
    );
  });
  box.appendChild(grid);

  if (cleanupBox) {
    const ttlCurrent = num(shown("candidate_ttl_days"), fallback.candidate_ttl_days);
    cleanupBox.appendChild(
      inputField(
        "候选图片保留天数",
        String(Math.round(ttlCurrent)),
        (value) => {
          const raw = Math.round(num(value, fallback.candidate_ttl_days));
          write("candidate_ttl_days", Math.max(1, Math.min(60, raw)));
        },
        {
          type: "number",
          min: 1,
          max: 60,
          step: 1,
          hint: "未触发评审的候选图超过该天数后自动清理。",
        },
      ),
    );
  }
}

/** 渲染「表情包规则」Bento 布局：Row 1 通栏配额 + Row 2 双列平衡 + Row 3 通栏维护。 */
function renderMemeRulesPane() {
  const host = $("meme-rules-bento");
  if (!host) return;
  host.innerHTML = "";

  const world = (ui.config && ui.config.world) || {};
  if (!world.meme) world.meme = {};
  if (!world.meme_collect) world.meme_collect = {};
  if (!world.meme_send_scale) world.meme_send_scale = {};

  const memeEnabled = world.meme.enabled !== false;
  const collectEnabled = world.meme_collect.enabled !== false;
  const scaleEnabled = world.meme_send_scale.enabled !== false;

  // Row 1 (全宽)：发送开关与配额
  const sendCard = buildContactRuleCard({
    icon: "sparkles",
    title: "发送开关与配额",
    desc: "控制对话中表情包发送能力及单轮/每小时/每日配额上限；关闭后已收藏图片与记录均保留。",
    fullWidth: true,
    enabled: memeEnabled,
    onToggle: (val) => {
      world.meme.enabled = !!val;
      markDirty();
      memeMasterBox();
      memeSummaryBox();
    },
  });
  const sendBadge = el("span", "pane-badge", "");
  sendBadge.id = "meme-state-badge";
  const sendTitleRow = sendCard.querySelector(".contact-rule-card-title");
  if (sendTitleRow) sendTitleRow.appendChild(sendBadge);

  const quotaBox = el("div", "meme-quota-grid");
  quotaBox.id = "meme-quota-fields";
  sendCard._body.appendChild(quotaBox);
  host.appendChild(sendCard);

  // Row 2 左卡：自动收录与拼图评审
  const collectCard = buildContactRuleCard({
    icon: "package",
    title: "自动收录与拼图评审",
    desc: "设置图片入池概率、拼图评审周期与单批容量，达到条件后自动拼图评审入库。",
    enabled: collectEnabled,
    onToggle: (val) => {
      world.meme_collect.enabled = !!val;
      markDirty();
    },
  });
  const collectBox = el("div", "");
  collectBox.id = "meme-collect-fields";
  collectCard._body.appendChild(collectBox);
  host.appendChild(collectCard);

  // Row 2 右卡：发送缩放与动图策略
  const scaleCard = buildContactRuleCard({
    icon: "sliders",
    title: "发送缩放与动图策略",
    desc: "控制出站发送时的缩图尺寸、GIF 转换与动图处理方式，不影响图库原图。",
    enabled: scaleEnabled,
    onToggle: (val) => {
      world.meme_send_scale.enabled = !!val;
      markDirty();
      memeScaleFields();
    },
  });
  const scaleBox = el("div", "");
  scaleBox.id = "meme-scale-fields";
  scaleCard._body.appendChild(scaleBox);
  host.appendChild(scaleCard);

  // Row 3 (全宽)：存储维护与展示记录清理
  const cleanCard = buildContactRuleCard({
    icon: "history",
    title: "存储维护与展示记录清理",
    desc: "设置候选保留周期并清理过期展示记录与无引用资产元数据（不删除本地图片文件）。",
    fullWidth: true,
  });
  const cleanRow = el("div", "meme-cleanup-row");
  const cleanFields = el("div", "meme-cleanup-field-wrap");
  cleanFields.id = "meme-cleanup-fields";
  const summaryBox = el("div", "meme-summary-inline");
  summaryBox.id = "meme-summary";
  const cleanBtn = el("button", "ghost small meme-cleanup-button", "清理过期展示记录");
  cleanBtn.id = "meme-cleanup";
  cleanBtn.type = "button";
  cleanBtn.addEventListener("click", () => memeCleanup());

  cleanRow.appendChild(cleanFields);
  cleanRow.appendChild(summaryBox);
  cleanRow.appendChild(cleanBtn);
  cleanCard._body.appendChild(cleanRow);
  host.appendChild(cleanCard);

  memeMasterBox();
  memeQuotaFields();
  memeCollectFields();
  memeScaleFields();
  memeSummaryBox();
}

/** 内联收藏总览胶囊（替代嵌套卡片与冗余长段说明）。 */
function memeSummaryBox() {
  const box = $("meme-summary");
  if (!box) return;
  box.innerHTML = "";
  const summary = ui.meme.summary;
  if (!summary) {
    box.appendChild(el("span", "muted", "统计数据将在加载表情库后更新。"));
    return;
  }
  const counts = summary.counts || {};
  const enabledCount = num(counts.enabled, 0);
  const disabledCount = num(counts.disabled, 0);
  const usedBytes = formatBytes(num(summary.used_bytes, 0));
  const quota = num(summary.quota_bytes, 0);
  const exposures = summary.exposures || {};

  box.appendChild(el("span", "pill", `可用 ${enabledCount} · 禁用 ${disabledCount}`));
  box.appendChild(
    el("span", "pill", quota ? `占用 ${usedBytes} / ${formatBytes(quota)}` : `占用 ${usedBytes}`),
  );
  box.appendChild(
    el(
      "span",
      "pill",
      `展示记录：已展示 ${num(exposures.delivered, 0)} · 待补 ${num(exposures.pending, 0)} · 失败 ${num(exposures.failed, 0)}`,
    ),
  );
}

async function memeCleanup() {
  try {
    const plan = await apiPost("meme/cleanup", {});
    if (!plan.ok) {
      toast(plan.reason || "无法计算需要清理的内容");
      return;
    }
    const info = plan.plan || {};
    const ok = await confirmDialog({
      title: "清理过期记录",
      message:
        `将清理超过 ${num(info.exposure_keep_days, 30)} 天的展示记录，` +
          "以及没有被引用的资产元数据。图片文件不受影响。是否继续？",
    });
    if (!ok) {
      return;
    }
    const done = await apiPost("meme/cleanup", { confirm: true });
    if (!done.ok) {
      toast(done.reason || "清理失败");
      return;
    }
    toast(
      `已清理 ${num(done.removed_exposures, 0)} 条展示记录、` +
        `${num(done.removed_assets, 0)} 条没有被引用的资产元数据`,
    );
    await loadMemes();
  } catch (error) {
    toast(error.message || "清理失败");
  }
}

/** 读一个本地文件成 data URL（上传表情包用；浏览器自己的 FileReader，不引依赖）。 */
function memeReadFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("读取文件失败"));
    reader.readAsDataURL(file);
  });
}

/** 「上传表情包」：点按钮就是打开选文件，选完立刻传——不额外弹窗问名字。 */
function memeOpenUpload() {
  const input = $("meme-upload-file");
  if (!input) return;
  // 同一个文件连着选两次也要能触发 change
  input.value = "";
  input.click();
}

/** 一张一张传（用户可以一次选多张，见 :func:`memeUploadFiles`）。 */
async function memeUploadFile(file) {
  if (!file) return { ok: false, reason: "没有文件" };
  if (!String(file.type || "").startsWith("image/")) {
    return { ok: false, reason: "只能上传图片" };
  }
  try {
    const dataUrl = await memeReadFile(file);
    const comma = dataUrl.indexOf(",");
    const body = {
      data: comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl,
      // 文件名去掉扩展名当默认名字；之后能在右侧详情里改
      name: String(file.name || "").replace(/\.[^.]+$/, ""),
    };
    const result = await apiPost("meme/upload", body);
    if (!result || result.ok === false) {
      return { ok: false, reason: (result && result.reason) || "上传失败" };
    }
    return { ok: true, id: String(result.id || ""), created: result.created !== false };
  } catch (error) {
    return { ok: false, reason: error && error.message ? error.message : "上传失败" };
  }
}

/** 「上传表情包」支持一次选多张：逐个传，最后一句汇总（失败的把原因写清）。 */
async function memeUploadFiles(files) {
  const list = Array.prototype.slice.call(files || []);
  if (!list.length) return;
  const note = $("meme-note");
  let added = 0;
  let existed = 0;
  const problems = [];
  const ids = [];
  for (let index = 0; index < list.length; index += 1) {
    if (note) note.textContent = `上传中…（${index + 1}/${list.length}）`;
    // 一张一张传，所以进度是"已传张数 / 总张数"（用户 m18755 要进度条）
    memeProgress(
      `上传中 ${index}/${list.length}（新增 ${added} 张）`,
      index,
      list.length
    );
    const result = await memeUploadFile(list[index]);
    if (!result.ok) {
      problems.push(`${list[index].name || "这张图"}：${result.reason}`);
      continue;
    }
    if (result.created) added += 1;
    else existed += 1;
    if (result.id) ids.push(result.id);
  }
  if (note) note.textContent = "";
  const parts = [];
  if (added) parts.push(`新增 ${added} 张`);
  if (existed) parts.push(`已有 ${existed} 张（没重复收）`);
  if (problems.length) parts.push(`${problems.length} 张没传上`);
  toast(parts.length ? parts.join("，") : "什么都没传");
  if (problems.length) console.warn("[virtual_world] 上传失败：", problems);
  // 一张没传上的时候把进度条留成红的再收（一眼能看出这次不是全成功）
  if (problems.length) {
    memeProgress(
      `上传完：新增 ${added} 张，${problems.length} 张没传上`,
      list.length,
      list.length,
      { error: true }
    );
  } else {
    memeProgressHide();
  }
  await loadMemes();
  if (ids.length) {
    ui.meme.selected = ids[0];
    renderMemeList();
    await loadMemeDetail(ui.meme.selected);
  }
}

/** 宽高与帧数的一句话（没有就不显示，不硬编“未知”）。 */
function memePixelText(entry) {
  const width = num(entry && entry.asset_width, 0);
  const height = num(entry && entry.asset_height, 0);
  const frames = num(entry && entry.asset_frame_count, 0);
  const parts = [];
  if (width > 0 && height > 0) parts.push(`${width}×${height}`);
  if (frames > 1) parts.push(`${frames} 帧`);
  return parts.join(" · ");
}

/** AI 补全描述：后台并发为无描述（或勾选重写的）图片补齐含义与使用场景。 */
async function memeDescribeMissing() {
  if (ui.meme.describeTimer) {
    try {
      const stopped = await apiPost("meme/describe", { stop: true });
      const job = (stopped && stopped.job) || {};
      const note = $("meme-note");
      if (note) {
        note.textContent = `正在停止…（已完成 ${num(job.done, 0)}/${num(job.total, 0)}）`;
      }
    } catch (error) {
      toast(error.message || "停止失败");
    }
    return;
  }
  try {
    const current = await apiPost("meme/describe", { status: true });
    const running = (current && current.job) || {};
    if (
      num(running.total, 0) &&
      ["running", "cancelling"].indexOf(String(running.status || "")) >= 0
    ) {
      ui.meme.describeJob = running;
      memeDescribePoll();
      return;
    }
    const checked = memeCheckedIds();
    const body = checked.length ? { ids: checked, force: true } : {};
    const dry = await apiPost("meme/describe", body);
    if (!dry.ok) {
      toast(dry.reason || "获取待补全列表失败");
      return;
    }
    const total = num(dry.blank, 0) || num(dry.total, 0);
    if (!total) {
      toast(dry.reason || "所有图片均已包含描述");
      return;
    }
    const scanned = num(dry.scanned, 0);
    const workers = Math.max(1, Math.min(4, Math.ceil(total / 8)));
    const minutes = Math.max(1, Math.round((total * 6) / (workers * 60)));
    const isReadableMemeName = (raw) => {
      const text = String(raw || "").trim();
      if (!text) return false;
      if (/^[0-9a-f]{16,}$/i.test(text)) return false;
      if (/^meme_\d+$/i.test(text)) return false;
      if (/^[a-z0-9_-]{24,}$/i.test(text) && !/[\u4e00-\u9fff\s]/.test(text)) return false;
      return true;
    };
    const names = (dry.targets || [])
      .map((item) => String(item.name || "").trim())
      .filter(isReadableMemeName)
      .slice(0, 4)
      .join("、");
    if (
      !(await confirmDialog({
        title: checked.length ? "重写所选图片描述？" : "AI 补全缺失描述？",
        message:
          (checked.length ? `已选中 ${total} 张` : `共检测到 ${total} 张缺失含义或适用场景`) +
          (scanned ? `（已扫描 ${scanned} 条）` : "") +
          `。将自动补全「含义 / 适用场景 / 禁用场景」。` +
          `并发 ${workers} 路后台处理，预计约 ${minutes} 分钟，可随时再次点击按钮中止` +
          (names ? `（含：${names}）。` : "。"),
        confirmText: "开始处理",
      }))
    ) {
      return;
    }
    const started = await apiPost("meme/describe", {
      ...body,
      all: true,
      confirm: true,
      workers,
    });
    if (!started.ok) {
      toast(started.reason || "启动批量补全任务失败");
      return;
    }
    const job = started.job || {};
    if (!job.id) {
      toast("后端未返回任务编号");
      return;
    }
    ui.meme.describeJob = job;
    memeDescribePoll();
  } catch (error) {
    toast(error.message || "补全描述失败");
  }
}

/** 轮询批量补全任务进度。 */
function memeDescribePoll() {
  const note = $("meme-note");
  const button = $("meme-describe");
  const paint = (job) => {
    if (button) button.textContent = job && job.total ? "停止补全" : "AI 补全描述";
    if (!job || !job.total) return;
    const where = job.status === "cancelling" ? "正在停止" : "补全中";
    const line =
      `${where} ${num(job.done, 0)}/${num(job.total, 0)}，完成 ${num(job.updated, 0)} 张` +
      (num(job.failed, 0) ? `，失败 ${num(job.failed, 0)} 张` : "");
    if (note) note.textContent = line;
    memeProgress(line, num(job.done, 0), num(job.total, 0));
  };
  paint(ui.meme.describeJob);
  const tick = async () => {
    if (!ui.meme.describeTimer) return;
    try {
      const data = await apiPost("meme/describe", { status: true });
      const job = (data && data.job) || {};
      ui.meme.describeJob = job;
      paint(job);
      const status = String(job.status || "");
      if (status === "running" || status === "cancelling") return;
      window.clearInterval(ui.meme.describeTimer);
      ui.meme.describeTimer = 0;
      if (button) memeSyncCheckedButtons();
      if (note) note.textContent = "";
      if (status === "error") {
        memeProgress(`补全出错：${job.error || "未知原因"}`, num(job.done, 0), num(job.total, 0), {
          error: true,
        });
      } else {
        memeProgressHide();
      }
      const failed = num(job.failed, 0);
      if (status === "error") {
        toast(job.error || "批量补全出错");
      } else {
        toast(
          `${status === "cancelled" ? "已中止" : "补全完成"}：成功 ${num(job.updated, 0)} 张` +
            (failed ? `，失败 ${failed} 张` : "") +
            (failed && (job.failures || []).length
              ? `（${(job.failures || [])
                  .slice(0, 2)
                  .map((item) => String(item.reason || ""))
                  .filter(Boolean)
                  .join("；")}）`
              : ""),
        );
      }
      await loadMemes();
    } catch (error) {
      if (note) note.textContent = `查询进度失败：${error.message || error}`;
    }
  };
  ui.meme.describeTimer = window.setInterval(tick, 1500);
}

/** 表情包页统一进度条（导入与 AI 补全共用）。 */
function memeProgress(label, done, total, options) {
  const box = $("meme-progress");
  const text = $("meme-progress-text");
  const fill = $("meme-progress-fill");
  if (!box || !fill) return;
  const cap = Math.max(0, num(total, 0));
  const did = Math.max(0, num(done, 0));
  const ratio = cap > 0 ? Math.min(1, did / cap) : 0;
  box.classList.remove("hidden");
  box.classList.toggle("is-error", Boolean(options && options.error));
  if (text) text.textContent = label || (cap > 0 ? `${did}/${cap}` : "");
  fill.style.width = `${cap > 0 ? Math.round(ratio * 100) : 8}%`;
  box.setAttribute(
    "aria-valuenow",
    String(cap > 0 ? Math.round(ratio * 100) : 0)
  );
}

function memeProgressHide() {
  const box = $("meme-progress");
  if (!box) return;
  box.classList.add("hidden");
  box.classList.remove("is-error");
  const fill = $("meme-progress-fill");
  if (fill) fill.style.width = "0";
}

/** 从文件夹导入后台任务轮询：实际拉取后端最新进度并妥善清理定时器。 */
async function memeImportPoll() {
  if (ui.meme.importPolling) return;
  ui.meme.importPolling = true;
  const button = $("meme-import-go");
  const note = $("meme-import-note");
  try {
    const res = await apiPost("meme/import", { status: true });
    const job = (res && res.job) || ui.meme.importJob || {};
    ui.meme.importJob = job;
    const status = String(job.status || "");
    const total = num(job.total, 0);
    const done = num(job.done, 0);
    memeProgress(
      status === "cancelling"
        ? `正在停止…（${done}/${total}）`
        : `导入中 ${done}/${total}（新增 ${num(job.created, 0)} 张）`,
      done,
      total,
    );
    if (button) button.textContent = ["running", "cancelling"].includes(status) ? "停止导入" : "开始导入";
    if (["running", "cancelling"].includes(status)) return;

    if (ui.meme.importTimer) window.clearInterval(ui.meme.importTimer);
    ui.meme.importTimer = 0;
    ui.meme.importJob = null;
    if (button) button.textContent = "开始导入";
    const bits = [];
    if (num(job.created, 0) > 0) bits.push(`新增 ${num(job.created, 0)} 张`);
    if (num(job.existed, 0) > 0) bits.push(`${num(job.existed, 0)} 张已存在`);
    if (num(job.failed, 0) > 0) bits.push(`${num(job.failed, 0)} 张失败`);
    if (total > done) bits.push(`已运行 ${done}/${total}（已中止）`);
    const reasons = (job.reasons || []).slice(0, 3);
    if (status === "error") {
      memeProgress(`导入出错：${job.error || "未知原因"}`, done, total, {
        error: true,
      });
      toast(job.error || "导入失败");
    } else {
      memeProgressHide();
      toast(bits.length ? bits.join("，") : "目录内没有可导入的图片");
    }
    if (note) note.textContent = reasons.length ? reasons.join("；") : "";
    await loadMemes();
  } catch (error) {
    if (note) note.textContent = `查询导入进度失败：${error.message || error}`;
  } finally {
    ui.meme.importPolling = false;
  }
}

async function memeImportFolder() {
  const button = $("meme-import-go");
  if (ui.meme.importTimer) {
    const stopped = await apiPost("meme/import", { stop: true });
    if (stopped && stopped.job) ui.meme.importJob = stopped.job;
    if (button) button.textContent = "正在停止…";
    return false;
  }
  const path = String(($("meme-import-path") || {}).value || "").trim();
  if (!path) {
    toast("请填写运行 AstrBot 主机上的图片目录路径");
    return false;
  }
  const recursive = ($("meme-import-recursive") || {}).checked !== false;
  const note = $("meme-import-note");
  if (note) note.textContent = "正在扫描目录…";
  try {
    const started = await apiPost("meme/import", { path, recursive, all: true });
    if (!started || !started.ok) {
      toast((started && started.reason) || "导入失败");
      if (note) note.textContent = "";
      return false;
    }
    const job = started.job || {};
    if (!job.id) {
      toast("后端未返回导入任务编号");
      if (note) note.textContent = "";
      return false;
    }
    if (note) note.textContent = "";
    ui.meme.importJob = job;
    if (num(job.total, 0) > num(started.picked, 0)) {
      toast(
        `目录共 ${num(job.total, 0)} 张，本批先导入 ${num(started.picked, 0)} 张（完成后可再次点击续传）`
      );
    }
    memeProgress(`导入中 0/${num(job.total, 0)}`, 0, num(job.total, 0));
    if (Number(ui.meme.importTimer || 0) === 0) {
      ui.meme.importTimer = window.setInterval(() => {
        void memeImportPoll();
      }, 1000);
    }
    return true;
  } catch (error) {
    toast(error.message || "导入失败");
    if (note) note.textContent = "";
    return false;
  }
}

function bindMemes() {
  if ($("meme-drawer-close")) {
    $("meme-drawer-close").addEventListener("click", closeMemeDrawer);
  }
  if ($("meme-drawer-backdrop")) {
    $("meme-drawer-backdrop").addEventListener("click", closeMemeDrawer);
  }
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    const drawer = $("meme-drawer");
    if (drawer && !drawer.classList.contains("hidden")) closeMemeDrawer();
  });
  if ($("meme-refresh")) {
    $("meme-refresh").addEventListener("click", () => loadMemes());
  }
  if ($("meme-describe")) {
    $("meme-describe").addEventListener("click", () => memeDescribeMissing());
  }
  if ($("meme-io-toggle")) {
    $("meme-io-toggle").addEventListener("click", () => {
      void memeToggleIoPanel();
    });
  }
  if ($("meme-select-all")) {
    $("meme-select-all").addEventListener("click", () => memeSelectAll(true));
  }
  if ($("meme-clear-select")) {
    $("meme-clear-select").addEventListener("click", () => memeSelectAll(false));
  }
  if ($("meme-delete-checked")) {
    $("meme-delete-checked").addEventListener("click", () => memeDeleteChecked());
  }
  if ($("meme-export-checked")) {
    $("meme-export-checked").addEventListener("click", () => memeExport(memeCheckedIds()));
  }
  if ($("meme-export-all")) {
    $("meme-export-all").addEventListener("click", () => memeExport(null));
  }
  if ($("meme-pack-go")) {
    $("meme-pack-go").addEventListener("click", () => memeImportPackFromDir());
  }
  if ($("meme-pack-browse")) {
    $("meme-pack-browse").addEventListener("click", () => $("meme-pack-file").click());
  }
  if ($("meme-pack-file")) {
    $("meme-pack-file").addEventListener("change", (event) => {
      const file = event.target.files && event.target.files[0];
      memeImportPack(file);
      event.target.value = "";
    });
  }
  if ($("meme-import-go")) {
    $("meme-import-go").addEventListener("click", () => memeImportFolder());
  }
  if ($("meme-import-path")) {
    $("meme-import-path").addEventListener("keydown", (event) => {
      if (event.key === "Enter") memeImportFolder();
    });
  }
  if ($("meme-upload")) {
    $("meme-upload").addEventListener("click", () => memeOpenUpload());
  }
  if ($("meme-upload-file")) {
    $("meme-upload-file").addEventListener("change", () => {
      const input = $("meme-upload-file");
      memeUploadFiles(input && input.files ? input.files : null);
    });
  }
  if ($("meme-cleanup")) {
    $("meme-cleanup").addEventListener("click", () => memeCleanup());
  }
  if ($("meme-filter-state")) {
    $("meme-filter-state").addEventListener("change", () => {
      ui.meme.state = $("meme-filter-state").value;
      ui.meme.shown = MEME_PAGE_SIZE;
      void loadMemes();
    });
  }
  if ($("meme-sort")) {
    $("meme-sort").addEventListener("change", () => {
      ui.meme.order = $("meme-sort").value === "used" ? "used" : "collected";
      ui.meme.shown = MEME_PAGE_SIZE;
      void loadMemes();
    });
  }
  if ($("meme-sort-dir")) {
    $("meme-sort-dir").addEventListener("click", () => {
      ui.meme.desc = !(ui.meme.desc !== false);
      if ($("meme-sort-dir")) {
        $("meme-sort-dir").textContent = ui.meme.desc ? "倒序 ↓" : "正序 ↑";
      }
      ui.meme.shown = MEME_PAGE_SIZE;
      void loadMemes();
    });
  }
  if ($("meme-search")) {
    $("meme-search").addEventListener("input", () => {
      ui.meme.search = $("meme-search").value;
      ui.meme.shown = MEME_PAGE_SIZE;
      renderMemeList();
      memeLoadThumbnails();
    });
  }
  renderMemeRulesPane();
  renderMemeKpi();
  renderMemeList();
  renderMemeDetail();
}

/* MEME-VIEW-END */

