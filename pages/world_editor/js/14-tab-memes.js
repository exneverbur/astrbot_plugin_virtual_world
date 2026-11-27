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
  // 表情包一律通用（用户 m20）：范围维度已经不参与判定，页面也不再传它。
  // 一页 30 条（用户 m18846/m18961）：后端按 offset+limit 分页，页面靠「加载更多」翻页。
  // 排序（用户 m21273）：收藏时间 / 使用次数，正序倒序都能切；默认收藏时间倒序。
  const order = ui.meme.order === "used" ? "used" : "collected";
  const desc = ui.meme.desc !== false;
  return {
    limit: MEME_PAGE_SIZE,
    offset: Math.max(0, Number(offset) || 0),
    order,
    desc: desc ? "1" : "0",
  };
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
    if (!data.ok) toast(data.reason || "读不到这条收藏");
  } catch (error) {
    ui.meme.detail = null;
    toast(error.message || "读不到这条收藏");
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

/** 勾选状态变了：让「删除选中 / 导出选中 / 全部导出」跟着亮或灰。 */
function memeSyncCheckedButtons() {
  const count = memeCheckedIds().length;
  const del = $("meme-delete-checked");
  const exp = $("meme-export-checked");
  if (del) {
    del.disabled = count === 0;
    del.textContent = count ? `删除选中（${count}）` : "删除选中";
    del.title = count ? `删除选中的 ${count} 条（连图片文件一起删）` : "先选几张";
  }
  if (exp) {
    exp.disabled = count === 0;
    exp.textContent = count ? `导出选中（${count}）` : "导出选中";
  }
  // 全部导出跟勾选无关，只看列表里有没有东西：空列表点它只会换来一句失败。
  const all = $("meme-export-all");
  if (all) all.disabled = !(ui.meme.items || []).length;
}

/** 把一份 base64 存成用户的下载文件。 */
/** 导出：选中了几张就只导这几张，``null`` 才是全部。
 *
 * 空数组不再等于「全部」：勾选集与列表求交后为空时（刚把选中的都删了这类），
 * 顺手导出全库会让人以为勾选没生效。那种情况下直接返回，顺手把按钮刷新一遍。
 */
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
      // 后端把「选中的没了 / 一条都没收藏 / 文件不在盘」拆成了不同的人话，
      // 这里照抄；只有它什么都没说时才用兜底文案。
      toast(String(data.reason || data.error || data.message || "导出失败"), "warn");
      return;
    }
    // 包直接落在宿主的插件数据目录里（<data>/exports/…）：页面不下载，只报路径。
    const where = String(data.relative || data.filename || "");
    toast(`导出 ${data.count} 张 → ${where}`, "ok");
    if (data.path) console.info("表情包导出：", data.path);
  } catch (error) {
    toast(`导出失败：${error.message || error}`, "warn");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = label || "导出";
    }
    memeSyncCheckedButtons();
  }
}

/** 多选删除（默认只删记录，文件留给资产库清理；与单条删除同一套语义）。 */
async function memeDeleteChecked() {
  const ids = memeCheckedIds();
  if (!ids.length) return;
  const ok = await confirmDialog({
    title: `删除这 ${ids.length} 条收藏？`,
    message:
      "收藏记录与图片文件都会一起删掉，不能恢复。" +
      "同一张图如果还挂在别的收藏上、或者正被使用，文件会先留着。",
    confirmText: "删除",
    danger: true,
  });
  if (!ok) return;
  try {
    const data = await apiPost("meme/delete", { ids });
    toast(String(data.message || "删好了"), "ok");
    ui.meme.checked.clear();
    ui.meme.selected = "";
    await loadMemes();
  } catch (error) {
    toast(`删除失败：${error.message || error}`, "warn");
  }
}

/** 导入压缩包（同名冲突默认改名，另一台机器导出的包可直接吃）。 */
async function memeImportPack(file) {
  if (!file) return;
  // 几十 MB 的包过一遍 base64 页面桥并不可靠（用户 m07774：导出那么干就失败过）：
  // 超过 1.5MB 就让他把包放进 data/exports/，从下拉框里导。
  if (Number(file.size || 0) > 1.5 * 1024 * 1024) {
    toast("这个包太大，页面传不过去：把它放进插件数据目录的 exports/ 里，再用「导入压缩包」里的下拉框导入", "warn");
    return;
  }
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(reader.error || new Error("读不出文件"));
      reader.readAsDataURL(file);
    });
    const data = await apiPost("meme/import-pack", {
      data: dataUrl,
      on_conflict: "rename",
    });
    if (!data) {
      toast("后端没有响应这条导入接口：插件可能还没重载，重启 AstrBot 再试", "warn");
      return;
    }
    if (!data.ok) {
      toast(String(data.reason || "这个压缩包用不了"), "warn");
      return;
    }
    toast(String(data.message || "导入完成"), "ok");
    await loadMemes();
  } catch (error) {
    toast(`导入失败：${error.message || error}`, "warn");
  }
}

/** 「导入压缩包」：先列 data/exports 里现成的包（大包不过页面桥），也能转去选本机文件。 */
async function memeTogglePackBar() {
  const bar = $("meme-pack-bar");
  const select = $("meme-pack-select");
  const note = $("meme-pack-note");
  if (!bar || !select) return;
  if (!bar.classList.contains("hidden")) {
    bar.classList.add("hidden");
    return;
  }
  if (note) note.textContent = "正在看导出目录…";
  try {
    const data = await apiGet("meme/export/packs");
    if (!data) {
      if (note) note.textContent = "";
      toast("后端没有响应导出目录列表：插件可能还没重载，重启 AstrBot 再试", "warn");
      return;
    }
    const packs = data.packs || [];
    select.innerHTML = "";
    if (!packs.length) {
      select.appendChild(el("option", "", "（导出目录里还没有压缩包）"));
      select.value = "";
      if (note) note.textContent = `把压缩包放进 data/${(data && data.relative) || "exports"}/，刷新这里就能选`;
    } else {
      packs.forEach((pack) => {
        const size = Number(pack.size || 0);
        const text = `${pack.name}（${(size / 1024 / 1024).toFixed(1)} MB）`;
        const node = el("option", "", text);
        node.value = pack.name;
        select.appendChild(node);
      });
      if (note) note.textContent = `共 ${packs.length} 个，按时间新的在前`;
    }
    bar.classList.remove("hidden");
  } catch (error) {
    if (note) note.textContent = "";
    toast(`读不出导出目录：${error.message || error}`, "warn");
  }
}

/** 从 data/exports 里导一个包：只传文件名，字节由服务端自己读。 */
async function memeImportPackFromDir() {
  const select = $("meme-pack-select");
  const note = $("meme-pack-note");
  const name = select ? String(select.value || "") : "";
  if (!name) {
    toast("先选一个压缩包", "warn");
    return;
  }
  if (note) note.textContent = "导入中…";
  try {
    const data = await apiPost("meme/import-pack/file", { name, on_conflict: "rename" });
    if (!data) {
      if (note) note.textContent = "";
      toast("后端没有响应这条导入接口：插件可能还没重载，重启 AstrBot 再试", "warn");
      return;
    }
    if (!data.ok) {
      if (note) note.textContent = "";
      toast(String(data.reason || "这个压缩包用不了"), "warn");
      return;
    }
    if (note) note.textContent = "";
    toast(String(data.message || "导入完成"), "ok");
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
        "还没有收藏。等她在群里决定收下第一张表情，这里就会出现；" +
          "总开关关着时只会记录，不会在聊天里发图。",
      ),
    );
  } else if (!rows.length) {
    box.appendChild(el("p", "muted", "按当前筛选条件没有符合条件的收藏。"));
  }
  // 只铺前 N 张（用户 m18846）：剩下的靠「加载更多」，别一次把一百多张卡片塞进 DOM
  const shown = Math.max(
    MEME_PAGE_SIZE,
    Math.min(Number(ui.meme.shown) || MEME_PAGE_SIZE, rows.length)
  );
  const pageRows = rows.slice(0, shown);
  pageRows.forEach((entry) => {
    const state = String(entry.state || "");
    const name = entry.name || "还没有起名字";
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
      used > 0 ? `已用 ${used} 次` : "还没用过",
    ].filter(Boolean);
    overlay.appendChild(el("span", "meme-tile-meta", meta.join(" · ")));
    const meaning = String(entry.meaning || "").trim();
    if (meaning) overlay.appendChild(el("span", "meme-tile-meaning", meaning));
    if (entry.state_reason) overlay.title = String(entry.state_reason);
    media.appendChild(overlay);
    media.appendChild(
      el("span", `meme-tile-state ${state}`, MEME_STATE_LABELS[state] || state || "未知"),
    );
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
    box.appendChild(el("p", "muted", "从左侧选择一条收藏，这里显示它的可用状态与原因。"));
    return;
  }
  if (title) title.textContent = entry.name || memeShortId(entry.entry_id);
  const view = ui.meme.detail;
  box.appendChild(memeThumbBox(entry));
  box.appendChild(memeStateChip(entry));
  if (view.state_reason) box.appendChild(el("p", "muted", view.state_reason));
  box.appendChild(el("p", "muted", view.file_present ? "底层图片文件在本机。" : "底层图片文件不在本机。"));

  const fields = el("div", "meme-fields");
  fields.appendChild(
    inputField("名字", entry.name || "", (value) => memePatch(entry, { name: value })),
  );
  fields.appendChild(
    textareaField("含义", entry.meaning || "", (value) => memePatch(entry, { meaning: value })),
  );
  fields.appendChild(
    textareaField("什么时候用", entry.use_when || "", (value) => memePatch(entry, { use_when: value })),
  );
  fields.appendChild(
    textareaField("什么时候不要用", entry.avoid_when || "", (value) => memePatch(entry, { avoid_when: value })),
  );
  fields.appendChild(
    textareaField("备注", entry.personal_note || "", (value) => memePatch(entry, { personal_note: value })),
  );
  // 范围那一栏已经拆掉：表情包一律通用（用户 m20），没有再让用户填会话的理由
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
  const forgetButton = el("button", "ghost small", "删掉收藏记录");
  forgetButton.type = "button";
  forgetButton.addEventListener("click", () => memeDelete(entry, false));
  const purgeButton = el("button", "ghost small", "彻底清掉这条记录");
  purgeButton.type = "button";
  purgeButton.addEventListener("click", () => memeDelete(entry, true));
  actions.appendChild(enableButton);
  actions.appendChild(disableButton);
  actions.appendChild(forgetButton);
  actions.appendChild(purgeButton);
  box.appendChild(actions);
  box.appendChild(
    el(
      "p",
      "muted",
      "停用与删除都只改收藏记录，底层图片文件留在资产库里（需要释放空间时用「媒体」一节的清理）。",
    ),
  );

  const facts = el("div", "topic-section");
  facts.appendChild(el("div", "pane-label", "这条收藏的明细"));
  facts.appendChild(memeLine("编号", memeShortId(entry.entry_id)));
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
      toast(data.reason || "改不动这条收藏");
      await loadMemeDetail(entry.entry_id);
      return;
    }
    toast("已经保存");
    await loadMemes();
    await loadMemeDetail(entry.entry_id);
  } catch (error) {
    toast(error.message || "改不动这条收藏");
  }
}

async function memeSetEnabled(entry, enabled) {
  try {
    const data = await apiPost("meme/toggle", { id: entry.entry_id, enabled });
    if (!data.ok) {
      toast(data.reason || "改不动这条收藏");
      return;
    }
    toast(enabled ? "已经启用" : "已经停用（聊天里不会再发这一张）");
    await loadMemes();
    await loadMemeDetail(entry.entry_id);
  } catch (error) {
    toast(error.message || "改不动这条收藏");
  }
}

async function memeDelete(entry) {
  // 裸 confirm 在插件的 sandbox iframe 里会被拦掉（没有 allow-modals），
  // 点了像"没反应"；统一走 confirmDialog。
  const ok = await confirmDialog({
    title: "删除这条收藏？",
    message:
      `删除 ${memeShortId(entry.entry_id)}：收藏记录、来源与用法记录一起删掉，` +
      "图片文件也会从本机删掉，不能恢复。「只是不想让她用」请点停用。",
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
      toast(data.reason || "删不掉这条收藏");
      return;
    }
    toast(data.note || "已经删掉");
    // 删掉的这条必须同时离开多选集合。留着它，「导出选中（2）」会一直显示 2，
    // 点下去后端按 id 过滤后一条都不剩——真机就是这么报「图都不在本机了」的。
    if (ui.meme.checked) ui.meme.checked.delete(entry.entry_id);
    ui.meme.selected = "";
    ui.meme.detail = null;
    closeMemeDrawer();
    await loadMemes();
    renderMemeDetail();
  } catch (error) {
    toast(error.message || "删不掉这条收藏");
  }
}

/** 顶部总开关：读写的是世界配置，跟别的设置一样"保存后生效"。 */
function memeMasterField() {
  const box = $("meme-master-field");
  if (!box) return;
  box.innerHTML = "";
  const world = (ui.config && ui.config.world) || {};
  const meme = world.meme || {};
  const on = meme.enabled !== false;
  const field = checkboxField(
    "打开表情包动作",
    on,
    (value) => {
      if (!ui.config.world) ui.config.world = {};
      if (!ui.config.world.meme) ui.config.world.meme = {};
      ui.config.world.meme.enabled = value;
      ui.settingsTab = "world";  // 表情包那一节在「世界与事件」里
      markDirty();
      memeMasterBox();
      memeSummaryBox();
    },
    { hint: "关掉之后聊天里不会出现表情包动作；已收的图与记录都不会被删除。" },
  );
  box.appendChild(field);
  // 这里以前每次渲染都往「收图与评审」里追加一个「自动收图」开关（绑的字段前端
  // 根本不读），切几次标签就叠出两三个一模一样的开关（用户 2026-10-29 的截图）。
  // 那个字段与这段追加都删了：收图只有「攒进池子 → 拼图评审 → 通过才收藏」一条路。
}

function memeMasterBox() {
  const badge = $("meme-state-badge");
  const note = $("meme-master-note");
  const hint = $("meme-master-hint");
  const world = (ui.config && ui.config.world) || {};
  const meme = world.meme || {};
  const on = meme.enabled !== false;
  const live = ui.meme.enabled;
  if (badge) {
    badge.textContent = on ? "开着" : "关着";
    badge.classList.toggle("off", !on);
  }
  if (note) {
    if (!on) {
      note.textContent =
        "表情包总开关关着，聊天里不会出现表情包动作。这一页照常能看、能改、能清理，" +
        "已收的图与记录都不会被删除。";
    } else if (live === false) {
      note.textContent = "配置里已经打开；保存并生效之后聊天里才会有表情包动作。";
    } else {
      note.textContent = ui.meme.reason || "表情包总开关开着，表情包动作可用。";
    }
  }
  if (hint) {
    hint.textContent = "当前生效状态：" + (live === false ? "关着" : "开着") + "。";
  }
}

/**
 * 「发图额度」：三档上限直接在这页改（用户口径：能点的就别去手改 world.json）。
 *
 * 这里只放**发图相关**的三档——其余二十来个媒体预算属于"调参"，留在世界配置里；
 * 少一个输入框就少一次误改。写完 markDirty，跟别的设置一样"保存后生效"。
 */
function memeQuotaFields() {
  const box = $("meme-quota-fields");
  if (!box) return;
  box.innerHTML = "";
  const world = (ui.config && ui.config.world) || {};
  const meme = world.meme || {};
  // 世界配置里**没有**这个键时不能显示 0：那样看起来像"一张都不发"，而实际生效值
  // 是后端的默认（1/20/100）。所以回退顺序是：配置里的值 → 后端报的生效值 → 内置默认。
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
    ui.settingsTab = "world";  // 表情包那一节在「世界与事件」里
    markDirty();
    memeSummaryBox();
  };
  const limits = [
    ["max_send_per_reply", "一次回复最多发几张", "0 = 这一轮不发；实际上限还会被「一轮最多附几张图」压住。", 0, 3],
    ["send_meme_per_hour", "每小时最多发几张", "跨会话一起算：一小时内所有群发出的表情加起来不超过它。", 0, 200],
    ["max_send_per_day", "每天最多发几张", "0 = 不发；跨会话一起算，第二天零点重新计。", 0, 1000],
  ];
  limits.forEach(([key, label, hint, low, high]) => {
    box.appendChild(
      // 数字输入用 inputField 的 number 形态（编辑器里没有单独的 numberField）
      inputField(
        label,
        String(shown(key)),
        (value) => write(key, Math.max(low, Math.min(high, Math.round(num(value, 0))))),
        { type: "number", min: low, max: high, step: 1, hint },
      ),
    );
  });
}

/**
 * 发送前缩图：长边 320、动图保真（用户要求“发出去省流量，但动图不能变静态”）。
 *
 * 三个控件都读写 `ui.config.world.meme_send_scale`（后端 `MemeSendScaleConfig`），
 * 走的是和小节里其它控件同一条 `saveAll` 通道，不新增 API。缺键时回退到后端默认，
 * 不能显示成 0——那看起来像"关掉了缩图"。
 */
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
    ui.settingsTab = "world"; // 表情包那一节在「世界与事件」里
    markDirty();
    ui.memeScalePending = true; // 保存成功后提示「下一张生效」
  };
  const enabled = !!shown("enabled");
  box.appendChild(
    checkboxField(
      "发表情包前先缩图",
      enabled,
      (value) => {
        write("enabled", !!value);
        memeScaleFields(); // 关掉时下面两项要一起变灰，立刻重画一次
      },
      {
        hint: "只改发出去的那一份：原图和收藏都不动，管理页里看到的还是原图。",
      },
    ),
  );
  const gifField = checkboxField(
    "发出去的表情转成 GIF",
    !!shown("gif"),
    (value) => write("gif", !!value),
    {
      hint: "QQ 里 GIF 的显示尺寸比同尺寸 PNG 更舒服；本身就是动图的不转（会掉帧）。",
    },
  );
  box.appendChild(gifField);
  const gifInput = gifField.querySelector("input");
  if (gifInput) gifInput.disabled = !enabled;
  if (!enabled) gifField.classList.add("field-disabled");
  const maxSideField = inputField(
    "缩图长边（像素）",
    String(Math.round(num(shown("max_side"), fallback.max_side))),
    (value) => write("max_side", Math.max(240, Math.min(1024, Math.round(num(value, 320))))),
    {
      type: "number",
      min: 240,
      max: 1024,
      step: 40,
    },
  );
  // 缩图总开关关着时，长边与动图两个控件没有意义：置灰并禁用，避免改了却没效果
  const maxSideInput = maxSideField.querySelector("input");
  if (maxSideInput) maxSideInput.disabled = !enabled;
  if (!enabled) maxSideField.classList.add("field-disabled");
  box.appendChild(maxSideField);
  box.appendChild(
    el("p", "field-note", "320 与管理页卡片缩略图同尺度；改小更省流量，改大更清楚。"),
  );
  const animatedField = selectField(
    "动图处理方式",
    String(shown("animated") || "keep"),
    [
      ["keep", "保持动图（逐帧缩放到长边 320）"],
      ["first", "转静态（只发第一帧）"],
      ["skip", "原样发送（不缩放）"],
    ],
    (value) => write("animated", value),
    {
      hint: "保持动图是最费 CPU 的一档：超过 120 帧、或算得超过 3 秒，会自动退回原图。",
    },
  );
  const animatedSelect = animatedField.querySelector("select");
  if (animatedSelect) animatedSelect.disabled = !enabled;
  if (!enabled) animatedField.classList.add("field-disabled");
  box.appendChild(animatedField);
  // 小图时 keep 与 skip 结果完全一样，只有 first 会改内容：常驻说明，别只放在 title 里
  box.appendChild(
    el(
      "p",
      "field-note",
      "长边已不超过 320 时，保持动图与原样发送的结果相同；只有转静态会改变内容。",
    ),
  );
}

/** 攒图收藏：她平时把看到过的图按概率攒着，够一批了再拼图评审（用户 2026-10-24）。
 *
 * 八个控件读写 `ui.config.world.meme_collect`（后端 `MemeCollectConfig`），和本节
 * 其它控件走同一条 `saveAll` 通道，不新增 API。缺键回退后端默认，不能显示成 0。
 * `enabled` 关掉 = 整个收图机制关闭（连聊天里的即时 `collect_meme` 也不出现）。
 */
function memeCollectFields() {
  const box = $("meme-collect-fields");
  if (!box) return;
  box.innerHTML = "";
  // 「候选保留几天」跟清理按钮同属「清理与存储」组，单独挂到那个容器
  const cleanupBox = $("meme-cleanup-fields");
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
    ui.settingsTab = "world";
    markDirty();
  };
  box.appendChild(
    checkboxField(
      "开启攒图收藏（她看到的图攒够一批再问要不要收）",
      !!shown("enabled"),
      (value) => write("enabled", !!value),
      {
        hint: "关掉后连聊天里的即时收图也一起停；已收藏的表情包照常能发、能搜。",
      },
    ),
  );
  const numbers = [
    [
      "batch_probability",
      "每张图入池概率",
      0,
      1,
      0.05,
      "0 = 只在聊天里被明确要求时收（不自动攒）；1 = 看到就攒。",
      null,
    ],
    ["min_batch", "攒够几张才评审", 1, 18, 1, "低于这个数不动，免得为一张图单独调模型。", "round"],
    ["max_batch", "一次评审最多几张", 1, 18, 1, "超过就截断，分到下一次。", "round"],
    [
      "review_interval_hours",
      "两次评审的间隔（小时）",
      1,
      72,
      1,
      "两次之间不再打扰她；攒着的图不会过期（见下面的保留天数）。",
      "round",
    ],
    [
      "max_reviews_per_day",
      "一天最多评审几次",
      0,
      12,
      1,
      "0 = 不自动评（仍可手动触发）；跨会话一起算。",
      "round",
    ],
    ["sheet_size", "每张拼图放几格", 1, 9, 1, "默认 3×3=9；两张拼图最多覆盖 18 张。", "round"],
    [
      "candidate_ttl_days",
      "候选保留几天",
      1,
      60,
      1,
      "攒着一直没轮到的候选到期清掉，不再出现在拼图里。",
      "round",
    ],
  ];
  numbers.forEach(([key, label, low, high, step, hint, kind]) => {
    const scale = key === "batch_probability" ? 100 : 1;
    const current = num(shown(key), fallback[key]);
    const target = key === "candidate_ttl_days" && cleanupBox ? cleanupBox : box;
    target.appendChild(
      inputField(
        label,
        String(kind === "round" ? Math.round(current) : Math.round(current * scale) / scale),
        (value) => {
          const raw = num(value, fallback[key]);
          const next =
            kind === "round" ? Math.round(raw) : Math.round(raw * scale) / scale;
          write(key, Math.max(low, Math.min(high, next)));
        },
        {
          type: "number",
          min: low,
          max: high,
          step,
          hint,
        },
      ),
    );
  });
}

/** 计数、配额与"本轮最多几张"的只读说明。 */
function memeSummaryBox() {
  const box = $("meme-summary");
  if (!box) return;
  box.innerHTML = "";
  const summary = ui.meme.summary;
  if (!summary) return;
  const counts = summary.counts || {};
  // 用前端自己那份短文案：后端那份带「（底层文件还在）」这种长尾，而且还有已经取消的
  // 「范围不可用」那一态（用户 m20 去掉会话限制）
  const labels = MEME_STATE_LABELS;
  const card = el("div", "card");
  card.appendChild(el("h2", "", "收藏总览"));
  const line = el("p", "muted");
  line.textContent = Object.keys(labels)
    .map((key) => `${labels[key]} ${num(counts[key], 0)}`)
    .join("　");
  card.appendChild(line);
  const quota = num(summary.quota_bytes, 0);
  card.appendChild(
    el(
      "p",
      "muted",
      quota
        ? `收藏占用约 ${formatBytes(num(summary.used_bytes, 0))}，上限 ${formatBytes(quota)}。`
        : `收藏占用约 ${formatBytes(num(summary.used_bytes, 0))}。`,
    ),
  );
  const budget = summary.budget || {};
  card.appendChild(
    el(
      "p",
      "muted",
      "单轮上限：表情包补附 " +
        `${num(budget.meme_image_max, 0)} 张、候选预览 ${num(
          budget.max_candidate_images_per_prompt,
          0,
        )} 张、实际发出 ${num(budget.max_send_per_reply, 0)} 张；` +
        `每小时最多发出 ${num(budget.send_meme_per_hour, 0)} 张，` +
        `单次请求最多带 ${num(budget.max_prompt_images, 0)} 张图。`,
    ),
  );
  const exposures = summary.exposures || {};
  card.appendChild(
    el(
      "p",
      "muted",
      "展示记录：" +
        `待补 ${num(exposures.pending, 0)}、认领中 ${num(exposures.claimed, 0)}、` +
        `已展示 ${num(exposures.delivered, 0)}、失败 ${num(exposures.failed, 0)}；` +
        `保留 ${num(budget.exposure_keep_days, 30)} 天（只有"已展示"会封住那次出现）。`,
    ),
  );
  box.appendChild(card);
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
    reader.onerror = () => reject(new Error("读不到这个文件"));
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
      return { ok: false, reason: (result && result.reason) || "传不上去" };
    }
    return { ok: true, id: String(result.id || ""), created: result.created !== false };
  } catch (error) {
    return { ok: false, reason: error && error.message ? error.message : "传不上去" };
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

/** 「查一遍本机文件」：把列表里那些图各取一次，取不到的就标成文件缺失。 */
async function memeScanFiles() {
  const rows = ui.meme.items || [];
  const keys = [];
  rows.forEach((entry) => {
    const mediaId = memeMediaOf(entry);
    if (mediaId && keys.indexOf(mediaId) < 0) keys.push(mediaId);
  });
  if (!keys.length) {
    toast("还没有可以检查的图片");
    return;
  }
  for (const key of keys) {
    if (Object.prototype.hasOwnProperty.call(ui.meme.previews, key)) continue;
    await memePreview(key);
  }
  renderMemeList();
  toast(`已检查 ${keys.length} 张图片`);
}

/**
 * 「补齐图片信息」（M5）：把已收图的宽高与帧数补上。
 *
 * 两步走：先预览（一个字节都不写），确认之后再点一次才落盘——避免用户手一抖就把
 * 几百张图重读一遍。探不出来的（坏图/超大/没装 Pillow）如实报数，不编尺寸。
 */
async function memeBackfillFacts() {
  try {
    const dry = await apiPost("meme/backfill", {});
    if (!dry.ok) {
      toast(dry.reason || "补齐失败");
      return;
    }
    const plan = `${num(dry.scanned, 0)} 张待看：可补 ${num(dry.filled, 0) + num(dry.created, 0)} 张` +
      `、已经有了 ${num(dry.unchanged, 0) + num(dry.skipped, 0)} 张` +
      (num(dry.failed, 0) ? `、${num(dry.failed, 0)} 张读不出来` : "");
    if (!num(dry.filled, 0) && !num(dry.created, 0)) {
      toast(`没有要补的：${plan}`);
      return;
    }
    if (
      !(await confirmDialog({
        title: "现在补齐图片信息？",
        message: `${plan}。写完就存进本机清单，随时能再点一次（只会补空的）。`,
        confirmText: "补齐",
      }))
    ) {
      return;
    }
    const done = await apiPost("meme/backfill", { confirm: true });
    if (!done.ok) {
      toast(done.reason || "补齐失败");
      return;
    }
    toast(`已补 ${num(done.filled, 0) + num(done.created, 0)} 张` +
      (num(done.failed, 0) ? `，${num(done.failed, 0)} 张读不出来` : ""));
    await loadMemes();
  } catch (error) {
    toast(error.message || "补齐失败");
  }
}

/** 宽高与帧数的一句话（没有就不显示，不硬编"未知"）。 */
function memePixelText(entry) {
  const width = num(entry && entry.asset_width, 0);
  const height = num(entry && entry.asset_height, 0);
  const frames = num(entry && entry.asset_frame_count, 0);
  const parts = [];
  if (width > 0 && height > 0) parts.push(`${width}×${height}`);
  if (frames > 1) parts.push(`${frames} 帧`);
  return parts.join(" · ");
}

/**
 * 「给没描述的补一句」（S7）：上传只写了文件名，而她检索靠 `meaning` 这几个字段。
 *
 * 两步走：先要一份清单（不调模型），确认之后才真看。数量多时不再一次 12 张地挤
 * （用户 m18541）：后端起一个后台任务并发看图，页面只轮询进度，随时能停。
 */
async function memeDescribeMissing() {
  // 正在跑：这一次点击就是「停」。
  if (ui.meme.describeTimer) {
    try {
      const stopped = await apiPost("meme/describe", { stop: true });
      const job = (stopped && stopped.job) || {};
      const note = $("meme-note");
      if (note) {
        note.textContent = `正在停…（已完成 ${num(job.done, 0)}/${num(job.total, 0)}）`;
      }
    } catch (error) {
      toast(error.message || "停不下来");
    }
    return;
  }
  try {
    // 刷新过页面也能接上正在跑的那一轮（后端只允许一个任务）。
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
    // 勾了几张就只重写这几张（哪怕它们已经有描述）；没勾就从"没写含义的"里挑。
    const checked = Array.from(ui.meme.checked || []);
    const body = checked.length ? { ids: checked, force: true } : {};
    const dry = await apiPost("meme/describe", body);
    if (!dry.ok) {
      toast(dry.reason || "读不出要补的");
      return;
    }
    // 后端会带"扫了多少条 / 其中多少条含义是空的"（用户 m18371 要能核对）。
    const total = num(dry.blank, 0) || num(dry.total, 0);
    if (!total) {
      toast(dry.reason || "都有描述了");
      return;
    }
    const scanned = num(dry.scanned, 0);
    const workers = Math.max(1, Math.min(4, Math.ceil(total / 8)));
    const minutes = Math.max(1, Math.round((total * 6) / (workers * 60)));
    const names = (dry.targets || [])
      .map((item) => String(item.name || item.id || ""))
      .filter(Boolean)
      .slice(0, 5)
      .join("、");
    if (
      !(await confirmDialog({
        title: checked.length ? "重写这些的描述？" : "把这些的描述补上？",
        message:
          (checked.length ? `选中的 ${total} 张` : `有 ${total} 张还没写含义或用法`) +
          (scanned ? `（这一页共 ${scanned} 条）` : "") +
          `。每张会写「含义 / 什么时候用 / 什么时候不用」三栏。` +
          `开始后会并发 ${workers} 个请求在后台一张张看，估计 ${minutes} 分钟，` +
          "期间可以再点这个按钮停下。" +
          (names ? `先从：${names} 这几张开始。` : ""),
        confirmText: "开始补",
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
      toast(started.reason || "起不来批量任务");
      return;
    }
    const job = started.job || {};
    if (!job.id) {
      toast("后端没有交出任务编号");
      return;
    }
    ui.meme.describeJob = job;
    memeDescribePoll();
  } catch (error) {
    toast(error.message || "补描述失败");
  }
}

/** 轮询批量任务的进度；跑完（或出错）就停表，并把结果说清楚。 */
function memeDescribePoll() {
  const note = $("meme-note");
  const button = $("meme-describe");
  const paint = (job) => {
    if (button) button.textContent = job && job.total ? "停止补描述" : "给没描述的补一句";
    if (!job || !job.total) return;
    const where = job.status === "cancelling" ? "正在停" : "补描述中";
    const line =
      `${where} ${num(job.done, 0)}/${num(job.total, 0)}，写好 ${num(job.updated, 0)} 张` +
      (num(job.failed, 0) ? `，${num(job.failed, 0)} 张没成` : "");
    if (note) note.textContent = line;
    // 同一条进度条（用户 m18755）：补描述也走它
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
      if (button) button.textContent = "给没描述的补一句";
      if (note) note.textContent = "";
      if (status === "error") {
        memeProgress(`补描述出错了：${job.error || "未知原因"}`, num(job.done, 0), num(job.total, 0), {
          error: true,
        });
      } else {
        memeProgressHide();
      }
      const failed = num(job.failed, 0);
      if (status === "error") {
        toast(job.error || "批量补描述出错了");
      } else {
        toast(
          `${status === "cancelled" ? "停下了" : "补完了"}：写好 ${num(job.updated, 0)} 张` +
            (failed ? `，${failed} 张没成` : "") +
            (failed && (job.failures || []).length
              ? `（例如 ${(job.failures || [])
                  .slice(0, 2)
                  .map((item) => String(item.reason || ""))
                  .filter(Boolean)
                  .join("；")}）`
              : ""),
        );
      }
      await loadMemes();
    } catch (error) {
      // 一两次网络抖动不该把整轮停掉：等下一拍；连续失败由用户点停。
      if (note) note.textContent = `查进度失败：${error.message || error}`;
    }
  };
  ui.meme.describeTimer = window.setInterval(tick, 1500);
}

/** 表情包页的进度条（用户 m18755）：导入与补描述共用同一条。 */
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

/** 「从文件夹导入」的后台任务（用户 m18755）：起任务 → 轮询进度 → 报数。 */
async function memeImportPoll() {
  const button = $("meme-import-go");
  const note = $("meme-import-note");
  const job = ui.meme.importJob || {};
  const status = String(job.status || "");
  const total = num(job.total, 0);
  const done = num(job.done, 0);
  memeProgress(
    status === "cancelling"
      ? `正在停…（${done}/${total}）`
      : `导入中 ${done}/${total}（新增 ${num(job.created, 0)} 张）`,
    done,
    total
  );
  if (button) button.textContent = total ? "停止导入" : "开始导入";
  if (["running", "cancelling"].includes(status)) return;
  ui.meme.importTimer = 0;
  ui.meme.importJob = null;
  if (button) button.textContent = "开始导入";
  const bits = [];
  if (num(job.created, 0) > 0) bits.push(`收下 ${num(job.created, 0)} 张`);
  if (num(job.existed, 0) > 0) bits.push(`${num(job.existed, 0)} 张以前就有`);
  if (num(job.failed, 0) > 0) bits.push(`${num(job.failed, 0)} 张没成`);
  if (job.total > job.done) bits.push(`只跑了 ${done}/${total}，剩下的是你停掉的`);
  const reasons = (job.reasons || []).slice(0, 3);
  if (status === "error") {
    memeProgress(`导到一半出错了：${job.error || "未知原因"}`, done, total, {
      error: true,
    });
    toast(job.error || "导入失败");
  } else {
    memeProgressHide();
    toast(bits.length ? bits.join("，") : "没有可导入的图片");
  }
  if (note) note.textContent = reasons.length ? reasons.join("；") : "";
  await loadMemes();
}

async function memeImportFolder() {
  const button = $("meme-import-go");
  if (ui.meme.importTimer) {
    const stopped = await apiPost("meme/import", { stop: true });
    if (stopped && stopped.job) ui.meme.importJob = stopped.job;
    if (button) button.textContent = "正在停…";
    return false;
  }
  const path = String(($("meme-import-path") || {}).value || "").trim();
  if (!path) {
    toast("先写一个目录（服务器上存图的那个文件夹）");
    return false;
  }
  const recursive = ($("meme-import-recursive") || {}).checked !== false;
  const note = $("meme-import-note");
  if (note) note.textContent = "正在扫描…";
  try {
    const started = await apiPost("meme/import", { path, recursive, all: true });
    if (!started || !started.ok) {
      toast((started && started.reason) || "导入失败");
      if (note) note.textContent = "";
      return false;
    }
    const job = started.job || {};
    if (!job.id) {
      toast("后端没有交出任务编号");
      if (note) note.textContent = "";
      return false;
    }
    if (note) note.textContent = "";
    ui.meme.importJob = job;
    if (num(job.total, 0) > num(started.picked, 0)) {
      toast(
        `这个文件夹里共 ${num(job.total, 0)} 张，这次先导 ${num(started.picked, 0)} 张（再点一次接着导）`
      );
    }
    memeProgress(`导入中 0/${num(job.total, 0)}`, 0, num(job.total, 0));
    if (Number(ui.meme.importTimer || 0) === 0) {
      ui.meme.importTimer = window.setInterval(memeImportPoll, 1000);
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
  if ($("meme-scan")) {
    $("meme-scan").addEventListener("click", () => memeScanFiles());
  }
  if ($("meme-facts")) {
    $("meme-facts").addEventListener("click", () => memeBackfillFacts());
  }
  if ($("meme-describe")) {
    $("meme-describe").addEventListener("click", () => memeDescribeMissing());
  }
  if ($("meme-import")) {
    $("meme-import").addEventListener("click", () => {
      const bar = $("meme-import-bar");
      if (bar) bar.classList.toggle("hidden");
      const input = $("meme-import-path");
      if (bar && !bar.classList.contains("hidden") && input) input.focus();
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
    // 发出去的 ids 与按钮上的 N 同一来源（交集），不可能"显示 2 却导不出"
    $("meme-export-checked").addEventListener("click", () => memeExport(memeCheckedIds()));
  }
  if ($("meme-export-all")) {
    // null 才是"全部"；空数组现在表示"勾选里一条都不剩"，不会再误当成全部
    $("meme-export-all").addEventListener("click", () => memeExport(null));
  }
  if ($("meme-import-pack")) {
    $("meme-import-pack").addEventListener("click", () => memeTogglePackBar());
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
      // 换了筛选条件就从第一页重新铺（用户 m18846）
      ui.meme.shown = MEME_PAGE_SIZE;
      renderMemeList();
      memeLoadThumbnails();
    });
  }
  if ($("meme-sort")) {
    $("meme-sort").addEventListener("change", () => {
      ui.meme.order = $("meme-sort").value === "used" ? "used" : "collected";
      // 排序变了要重排：从库里重新取第一页（本地顺序已经不对了）
      void loadMemes();
    });
  }
  if ($("meme-sort-dir")) {
    $("meme-sort-dir").addEventListener("click", () => {
      ui.meme.desc = !(ui.meme.desc !== false);
      if ($("meme-sort-dir")) {
        $("meme-sort-dir").textContent = ui.meme.desc ? "倒序 ↓" : "正序 ↑";
      }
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
  memeMasterField();
  memeQuotaFields();
  memeScaleFields();
  memeCollectFields();
  memeMasterBox();
  renderMemeList();
  renderMemeDetail();
}

/* MEME-VIEW-END */

