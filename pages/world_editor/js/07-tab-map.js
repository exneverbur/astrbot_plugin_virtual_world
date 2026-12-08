/* ================================================================== */
/* 地图（高性能 GPU 拖拽 + 双层防遮挡 SVG + 避让弧线 + 天气微氛围）        */
/* ================================================================== */

const MAP_GRID_SIZE = 22;
const ZONE_CARD_W = 152;
const ZONE_CARD_H = 74;
const NODE_CARD_W = 132;
const NODE_CARD_H = 62;
const SVG_NS = "http://www.w3.org/2000/svg";

const ZONE_ICON_MAP = {
  home: "🏡",
  house: "🏠",
  room: "🛋️",
  bedroom: "🛏️",
  shop: "🛍️",
  store: "🏪",
  mall: "🏬",
  market: "🛒",
  street: "🛣️",
  school: "🏫",
  campus: "🎓",
  class: "📖",
  library: "📚",
  book: "📚",
  tree: "🌳",
  park: "🌳",
  garden: "🌿",
  forest: "🌲",
  flower: "🌸",
  wave: "🌊",
  beach: "🏖️",
  sea: "🌊",
  ocean: "🌊",
  river: "🏞️",
  lake: "🏞️",
  cafe: "☕",
  coffee: "☕",
  tea: "🍵",
  food: "🍜",
  restaurant: "🍽️",
  bar: "🍸",
  office: "🏢",
  work: "💼",
  company: "🏢",
  station: "🚉",
  subway: "🚇",
  train: "🚆",
  hospital: "🏥",
  clinic: "🏥",
  cinema: "🎬",
  movie: "🎬",
  game: "🎮",
  gym: "🏋️",
  mountain: "⛰️",
  hill: "⛰️",
  temple: "⛩️",
  church: "⛪",
  night: "🌙",
  star: "⭐",
};

let mapDragEndedAt = 0;
let mapControlsBound = false;
let mapEdgeRecords = [];
let mapPortalRecords = [];
let mapCurrentItemsById = {};
let mapActiveCardW = ZONE_CARD_W;
let mapActiveCardH = ZONE_CARD_H;

/** 将配置里的英文关键词（如 home/wave）规范映射为 Emoji，避免直接把英文标识拼在名称前。 */
function resolveZoneIcon(raw) {
  const text = String(raw || "").trim();
  if (!text) return "🗺️";
  const lower = text.toLowerCase();
  if (ZONE_ICON_MAP[lower]) return ZONE_ICON_MAP[lower];
  // 未收录的纯 ASCII 标识符（字母/数字/下划线/短横线）统一兜底为地图图标
  if (/^[a-z0-9_-]+$/i.test(text)) return "🗺️";
  return text;
}

/** 当前地图缩放倍数（0.5 ~ 1.5）。 */
function mapZoom() {
  const z = Number(ui.mapZoom);
  return Number.isFinite(z) && z >= 0.5 && z <= 1.5 ? z : 1;
}

/** 根据天气描述推断微氛围类型。 */
function resolveWeatherKey(desc) {
  const text = String(desc || "");
  if (/雷/.test(text)) return "storm";
  if (/雪|冰/.test(text)) return "snow";
  if (/雨/.test(text)) return "rain";
  if (/雾|霾/.test(text)) return "fog";
  if (/阴|云/.test(text)) return "cloudy";
  if (/晴/.test(text)) return "clear";
  return "default";
}

/** 结合当前小时推断昼夜时段。 */
function resolveDayPhase() {
  const hour = new Date().getHours();
  if (hour >= 6 && hour < 17) return "day";
  if (hour >= 17 && hour < 20) return "dusk";
  return "night";
}

const AMBIENT_WEATHER_LABELS = {
  clear: "晴朗",
  cloudy: "多云",
  rain: "微雨",
  storm: "雷雨",
  snow: "飘雪",
  fog: "薄雾",
  default: "常景",
};

const AMBIENT_TIME_LABELS = {
  day: "昼",
  dusk: "暮",
  night: "夜",
};

/** 更新画布的天气与昼夜微氛围层（可由右下角「氛围」按钮即时开关）。 */
function applyMapAmbient() {
  const shell = $("map-canvas-shell");
  const badge = $("map-ambient-badge");
  const toggleBtn = $("map-ambient-toggle");
  const enabled = ui.mapAmbient !== false;
  const weather = (ui.config && ui.config.weather) || {};
  const wKey = resolveWeatherKey(weather.desc || weather.text || "");
  const tKey = resolveDayPhase();

  if (shell) {
    shell.dataset.weather = wKey;
    shell.dataset.time = tKey;
    shell.dataset.ambient = enabled ? "on" : "off";
  }
  if (toggleBtn) {
    toggleBtn.classList.toggle("on", enabled);
    toggleBtn.setAttribute("aria-pressed", enabled ? "true" : "false");
  }
  if (badge) {
    badge.classList.toggle("hidden", !enabled);
    if (enabled) {
      const icon = weatherIcon(weather.desc || weather.text || "");
      const wName = AMBIENT_WEATHER_LABELS[wKey] || "常景";
      const tName = AMBIENT_TIME_LABELS[tKey] || "昼";
      badge.textContent = `${icon} ${wName} · ${tName}`;
    }
  }
}

/** 渲染整张地图（含工具条、天气栏、微氛围与画布节点/连线）。 */
function renderMap() {
  if (typeof bindMapInteractiveControls === "function") {
    bindMapInteractiveControls();
  }
  updateMapToolbar();
  renderWeatherBanner();
  applyMapAmbient();
  if (ui.mapLevel === "world") {
    renderWorldMap();
  } else {
    renderZoneMap();
  }
  applyCanvasScaleAndTransition();
}

/** 天气图标：根据天气关键词匹配图标。 */
function weatherIcon(desc) {
  const text = String(desc || "");
  if (/雷/.test(text)) return "⛈";
  if (/雪|冰/.test(text)) return "❄️";
  if (/雨/.test(text)) return "🌧";
  if (/雾|霾/.test(text)) return "🌫";
  if (/阴|云/.test(text)) return "☁️";
  if (/晴/.test(text)) return "☀️";
  return "🌤";
}

/** 将时间戳格式化为书面化的更新时间说明。 */
function weatherAge(at) {
  const stamp = Number(at);
  if (!Number.isFinite(stamp) || stamp <= 0) return "";
  const now = new Date();
  const then = new Date(stamp * 1000);
  const hours = (now.getTime() - then.getTime()) / 3600000;
  if (hours < 1) return "刚刚更新";
  const startOfDay = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const days = Math.round((startOfDay(now) - startOfDay(then)) / 86400000);
  if (days <= 0) return `${Math.floor(hours)} 小时前更新`;
  return `${days} 天前更新`;
}

/** 地图顶部实时天气栏：数据来自 /config 的 weather 字段。 */
function renderWeatherBanner() {
  const box = $("map-weather");
  if (!box) return;
  const weather = (ui.config && ui.config.weather) || {};
  const text = String(weather.text || "").trim();
  const main = $("map-weather-main");
  const age = $("map-weather-age");
  if (!text) {
    box.classList.remove("hidden");
    if ($("map-weather-icon")) $("map-weather-icon").textContent = "🌤";
    if (main) {
      main.textContent = "暂无天气记录";
      main.className = "weather-main muted";
    }
    if (age) age.textContent = "";
    applyMapAmbient();
    return;
  }
  box.classList.remove("hidden");
  box.setAttribute("title", text);
  if ($("map-weather-icon")) {
    $("map-weather-icon").textContent = weatherIcon(weather.desc || text);
  }
  const head = [weather.city, weather.desc, weather.temp].filter(Boolean).join(" ");
  if (main) {
    main.className = "weather-main";
    main.textContent = head || text;
  }
  const rest = head && text !== head ? text : "";
  if (age) {
    age.innerHTML = "";
    if (rest) {
      age.appendChild(el("span", "weather-line", rest));
      age.appendChild(el("span", "", " · "));
    }
    age.appendChild(el("span", "", weatherAge(weather.at)));
  }
  applyMapAmbient();
}

async function refreshWeatherNow() {
  const button = $("map-weather-refresh");
  if (!button) return;
  button.disabled = true;
  button.textContent = "查询中…";
  try {
    const session =
      ($("map-session") && $("map-session").value) ||
      ($("status-session") && $("status-session").value) ||
      "";
    const data = await apiPost("state/action", {
      action: "refresh_weather",
      ...(session ? { session } : {}),
    });
    if (data && data.weather) {
      ui.config.weather = data.weather;
    }
    renderWeatherBanner();
    toast((data && data.note) || "天气已更新");
  } catch (error) {
    toast(`查询天气失败：${error.message || error}`);
  } finally {
    button.disabled = false;
    button.textContent = "刷新";
  }
}

/** 创建 SVG defs 中的路线箭头标记。 */
function appendSvgDefs(svg) {
  const defs = document.createElementNS(SVG_NS, "defs");

  const makeMarker = (id, className) => {
    const marker = document.createElementNS(SVG_NS, "marker");
    marker.setAttribute("id", id);
    marker.setAttribute("viewBox", "0 0 10 10");
    marker.setAttribute("refX", "8");
    marker.setAttribute("refY", "5");
    marker.setAttribute("markerWidth", "6");
    marker.setAttribute("markerHeight", "6");
    marker.setAttribute("orient", "auto-start-reverse");
    const poly = document.createElementNS(SVG_NS, "path");
    poly.setAttribute("d", "M 1 1.5 L 8.5 5 L 1 8.5 z");
    poly.setAttribute("class", className);
    marker.appendChild(poly);
    return marker;
  };

  defs.appendChild(makeMarker("map-arrow", "map-arrow-head"));
  defs.appendChild(makeMarker("map-arrow-active", "map-arrow-head is-active"));
  svg.appendChild(defs);
}

/**
 * 计算二次贝塞尔曲线路径与标签中心坐标。
 * 若线段中段穿过第三方节点卡片附近，则自动增大法向弓起弧度，绕开中间卡片及直连边的 tick 标签。
 */
function buildCurvedEdgeGeometry(x1, y1, x2, y2, pairIndex, pairTotal, obstacles) {
  const dx = x2 - x1;
  const dy = y2 - y1;
  const dist = Math.hypot(dx, dy) || 1;
  // 统一法向量朝向（优先向上弓起），保证同向/反向视觉稳定
  let nx = -dy / dist;
  let ny = dx / dist;
  if (ny > 0.1 || (Math.abs(ny) <= 0.1 && nx < 0)) {
    nx = -nx;
    ny = -ny;
  }

  let curve = 0;
  if (pairTotal > 1) {
    const step = 30;
    const centered = pairIndex - (pairTotal - 1) / 2;
    curve = centered * step;
  } else {
    curve = Math.min(14, Math.max(6, dist * 0.04));
  }

  // 检查同层中是否有第三张卡片挡在线段中间区域
  if (Array.isArray(obstacles) && obstacles.length) {
    const ux = dx / dist;
    const uy = dy / dist;
    let blocked = false;
    for (let i = 0; i < obstacles.length; i += 1) {
      const obs = obstacles[i];
      const ox = obs.cx - x1;
      const oy = obs.cy - y1;
      const proj = ox * ux + oy * uy;
      if (proj > dist * 0.14 && proj < dist * 0.86) {
        const perp = Math.abs(ox * nx + oy * ny);
        if (perp < 54) {
          blocked = true;
          break;
        }
      }
    }
    if (blocked) {
      const baseAvoid = 76 + pairIndex * 24;
      curve = curve < 0 ? -Math.max(Math.abs(curve), baseAvoid) : Math.max(curve, baseAvoid);
    }
  }

  const mx = (x1 + x2) / 2;
  const my = (y1 + y2) / 2;
  const cx = mx + nx * curve;
  const cy = my + ny * curve;

  // 二次贝塞尔 t=0.5 处的真实中点：(P0 + 2*C + P1) / 4
  const lx = (x1 + 2 * cx + x2) / 4;
  const ly = (y1 + 2 * cy + y2) / 4;

  // 箭头略微退让卡片中心区域
  const shorten = Math.min(28, dist * 0.16);
  const sx = x1 + (dx / dist) * shorten;
  const sy = y1 + (dy / dist) * shorten;
  const ex = x2 - (dx / dist) * shorten;
  const ey = y2 - (dy / dist) * shorten;

  return {
    d: `M ${sx.toFixed(1)} ${sy.toFixed(1)} Q ${cx.toFixed(1)} ${cy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`,
    lx,
    ly,
  };
}

/** 收集与当前边无关的其他卡片中心点，供连线自动绕开中间节点。 */
function obstaclesForEdge(fromId, toId) {
  const list = [];
  const halfW = mapActiveCardW / 2;
  const halfH = mapActiveCardH / 2;
  Object.keys(mapCurrentItemsById).forEach((id) => {
    if (id === fromId || id === toId) return;
    const item = mapCurrentItemsById[id];
    list.push({ cx: num(item.x) + halfW, cy: num(item.y) + halfH });
  });
  return list;
}

/** 根据当前模型坐标就地计算某条边记录的最新几何与更新 DOM。 */
function syncEdgeRecordGeometry(rec) {
  const from = mapCurrentItemsById[rec.fromId];
  const to = mapCurrentItemsById[rec.toId];
  if (!from || !to) return;
  const halfW = mapActiveCardW / 2;
  const halfH = mapActiveCardH / 2;
  const geom = buildCurvedEdgeGeometry(
    num(from.x) + halfW,
    num(from.y) + halfH,
    num(to.x) + halfW,
    num(to.y) + halfH,
    rec.pairIndex,
    rec.pairTotal,
    obstaclesForEdge(rec.fromId, rec.toId),
  );
  rec.pathEl.setAttribute("d", geom.d);
  if (rec.rectEl && rec.textEl) {
    rec.rectEl.setAttribute("x", (geom.lx - rec.estWidth / 2).toFixed(1));
    rec.rectEl.setAttribute("y", (geom.ly - 10).toFixed(1));
    rec.textEl.setAttribute("x", geom.lx.toFixed(1));
    rec.textEl.setAttribute("y", (geom.ly + 3).toFixed(1));
  }
}

/** 在严格双层（#map-edges-layer 底线层 + #map-labels-layer 顶层标签层）中绘制单条路线。 */
function drawSvgEdge(edgesLayer, labelsLayer, spec) {
  const { fromId, toId, pairIndex, pairTotal, bidirectional, labelText, tooltip, isPortal } = spec;

  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute(
    "class",
    `map-edge${bidirectional ? "" : " is-oneway"}${isPortal ? " is-portal" : ""}`,
  );
  path.dataset.from = String(fromId || "");
  path.dataset.to = String(toId || "");
  if (!bidirectional) {
    path.setAttribute("marker-end", "url(#map-arrow)");
  }
  if (tooltip) {
    const title = document.createElementNS(SVG_NS, "title");
    title.textContent = tooltip;
    path.appendChild(title);
  }
  edgesLayer.appendChild(path);

  let labelGroup = null;
  let rect = null;
  let text = null;
  let estWidth = 0;

  if (labelText) {
    labelGroup = document.createElementNS(SVG_NS, "g");
    labelGroup.setAttribute("class", "edge-label-group");
    labelGroup.dataset.from = String(fromId || "");
    labelGroup.dataset.to = String(toId || "");
    estWidth = Math.max(40, labelText.length * 6.8 + 16);

    rect = document.createElementNS(SVG_NS, "rect");
    rect.setAttribute("width", estWidth.toFixed(1));
    rect.setAttribute("height", "20");
    rect.setAttribute("rx", "10");
    rect.setAttribute("class", "edge-label-bg");
    labelGroup.appendChild(rect);

    text = document.createElementNS(SVG_NS, "text");
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("class", "edge-ticks");
    text.textContent = labelText;
    labelGroup.appendChild(text);

    // 永远加入顶层标签组，绝不被后续连线路径覆盖
    labelsLayer.appendChild(labelGroup);
  }

  const record = {
    fromId,
    toId,
    pairIndex,
    pairTotal,
    pathEl: path,
    labelGroupEl: labelGroup,
    rectEl: rect,
    textEl: text,
    estWidth,
  };
  syncEdgeRecordGeometry(record);
  mapEdgeRecords.push(record);
}

/** 高亮选中/悬停节点的直连边；非悬停静息态不暗化未选中路线，确保全图路线始终清晰可见。 */
function updateMapEdgeHighlights() {
  const selectedId = (ui.mapLevel === "world" ? ui.selectedZone : ui.selectedNode) || "";
  const hoverId = ui.mapHoverId || "";
  const focusId = hoverId || selectedId;
  const shouldDimOthers = Boolean(hoverId);

  mapEdgeRecords.forEach((rec) => {
    const matchFocus = Boolean(focusId) && (rec.fromId === focusId || rec.toId === focusId);
    rec.pathEl.classList.toggle("is-active", matchFocus);
    rec.pathEl.classList.toggle("is-dim", shouldDimOthers && !matchFocus);
    if (rec.pathEl.classList.contains("is-oneway")) {
      rec.pathEl.setAttribute(
        "marker-end",
        matchFocus ? "url(#map-arrow-active)" : "url(#map-arrow)",
      );
    }
    if (rec.labelGroupEl) {
      rec.labelGroupEl.classList.toggle("is-active", matchFocus);
      rec.labelGroupEl.classList.toggle("is-dim", shouldDimOthers && !matchFocus);
    }
  });
}

/** 仅重建 SVG 双层结构（底线层 + 顶层标签层）并同步跨区引线。 */
function redrawMapEdgesOnly() {
  const svg = $("canvas-edges");
  const container = $("canvas-nodes");
  if (!svg || !container) return;
  svg.innerHTML = "";
  mapEdgeRecords = [];
  mapPortalRecords = [];
  appendSvgDefs(svg);

  const edgesLayer = document.createElementNS(SVG_NS, "g");
  edgesLayer.setAttribute("id", "map-edges-layer");
  const labelsLayer = document.createElementNS(SVG_NS, "g");
  labelsLayer.setAttribute("id", "map-labels-layer");
  svg.appendChild(edgesLayer);
  svg.appendChild(labelsLayer);

  if (ui.mapLevel === "world") {
    mapActiveCardW = ZONE_CARD_W;
    mapActiveCardH = ZONE_CARD_H;
    const byId = {};
    zones().forEach((z) => {
      byId[z.id] = z;
    });
    mapCurrentItemsById = byId;

    const pairTotals = {};
    zoneEdges().forEach((edge) => {
      if (!byId[edge.from_zone] || !byId[edge.to_zone]) return;
      const key = [edge.from_zone, edge.to_zone].sort().join("|");
      pairTotals[key] = (pairTotals[key] || 0) + 1;
    });
    const pairIdx = {};
    zoneEdges().forEach((edge) => {
      if (!byId[edge.from_zone] || !byId[edge.to_zone]) return;
      const key = [edge.from_zone, edge.to_zone].sort().join("|");
      const idx = pairIdx[key] || 0;
      pairIdx[key] = idx + 1;
      const bidi = edge.bidirectional !== false;
      drawSvgEdge(edgesLayer, labelsLayer, {
        fromId: edge.from_zone,
        toId: edge.to_zone,
        pairIndex: idx,
        pairTotal: pairTotals[key] || 1,
        bidirectional: bidi,
        labelText: `${num(edge.ticks, 1)} tick`,
        tooltip: `${nodeLabel(edge.from_node)} ${bidi ? "↔" : "→"} ${nodeLabel(edge.to_node)}（耗时 ${num(edge.ticks, 1)} tick）`,
        isPortal: true,
      });
    });
  } else {
    mapActiveCardW = NODE_CARD_W;
    mapActiveCardH = NODE_CARD_H;
    const zoneId = ui.selectedZone;
    const inside = nodesInZone(zoneId);
    const byId = {};
    inside.forEach((n) => {
      byId[n.id] = n;
    });
    mapCurrentItemsById = byId;

    const pairTotals = {};
    edges().forEach((edge) => {
      if (!byId[edge.from] || !byId[edge.to]) return;
      const key = [edge.from, edge.to].sort().join("|");
      pairTotals[key] = (pairTotals[key] || 0) + 1;
    });
    const pairIdx = {};
    edges().forEach((edge) => {
      if (!byId[edge.from] || !byId[edge.to]) return;
      const key = [edge.from, edge.to].sort().join("|");
      const idx = pairIdx[key] || 0;
      pairIdx[key] = idx + 1;
      const bidi = edge.bidirectional !== false;
      drawSvgEdge(edgesLayer, labelsLayer, {
        fromId: edge.from,
        toId: edge.to,
        pairIndex: idx,
        pairTotal: pairTotals[key] || 1,
        bidirectional: bidi,
        labelText: `${num(edge.ticks, 1)} tick`,
        tooltip: `${nodeLabel(edge.from)} ${bidi ? "↔" : "→"} ${nodeLabel(edge.to)}（耗时 ${num(edge.ticks, 1)} tick）`,
        isPortal: false,
      });
    });

    const anchorCounts = {};
    document.querySelectorAll("#canvas-nodes .portal-chip").forEach((chip) => {
      const here = chip.dataset.here || "";
      const anchor = byId[here];
      if (!anchor) return;
      const nth = anchorCounts[here] || 0;
      anchorCounts[here] = nth + 1;
      const cx = num(anchor.x) + 12;
      const cy = num(anchor.y) + NODE_CARD_H + 16 + nth * 28;
      chip.style.left = `${cx}px`;
      chip.style.top = `${cy}px`;
      chip.style.transform = "";

      const leader = document.createElementNS(SVG_NS, "path");
      const ax = num(anchor.x) + 22;
      const ay = num(anchor.y) + NODE_CARD_H;
      leader.setAttribute("d", `M ${ax} ${ay} Q ${ax} ${cy + 10} ${cx} ${cy + 11}`);
      leader.setAttribute("class", "portal-leader");
      edgesLayer.appendChild(leader);
      mapPortalRecords.push({ here, nth, chipEl: chip, leaderEl: leader });
    });
  }
  updateMapEdgeHighlights();
}

/** 拖拽过程中就地更新相连的边与跨区引线，零 DOM 销毁与重建，保持 60fps 顺滑。 */
function updateConnectedEdgesInPlace(movedId, dxFromOrigin, dyFromOrigin) {
  mapEdgeRecords.forEach((rec) => {
    // 若附近节点也经过该边中间，统一在 rAF 内就地刷新曲线路径与胶囊坐标（成本极低）
    syncEdgeRecordGeometry(rec);
  });
  mapPortalRecords.forEach((p) => {
    if (p.here !== movedId) return;
    const anchor = mapCurrentItemsById[p.here];
    if (!anchor) return;
    const cx = num(anchor.x) + 12;
    const cy = num(anchor.y) + NODE_CARD_H + 16 + p.nth * 28;
    const ax = num(anchor.x) + 22;
    const ay = num(anchor.y) + NODE_CARD_H;
    p.chipEl.style.transform = `translate3d(${dxFromOrigin}px, ${dyFromOrigin}px, 0)`;
    p.leaderEl.setAttribute("d", `M ${ax} ${ay} Q ${ax} ${cy + 10} ${cx} ${cy + 11}`);
  });
}

/** 同步舞台缩放尺寸与一次性进入/退出动画类。 */
function applyCanvasScaleAndTransition() {
  const stage = $("canvas-stage");
  const container = $("canvas-nodes");
  const svg = $("canvas-edges");
  const canvas = $("canvas");
  if (!stage || !container || !svg) return;

  const zoom = mapZoom();
  const baseW = Number(container.dataset.baseWidth) || 760;
  const baseH = Number(container.dataset.baseHeight) || 440;
  stage.style.width = `${Math.round(baseW * zoom)}px`;
  stage.style.height = `${Math.round(baseH * zoom)}px`;
  container.style.transform = `scale(${zoom})`;
  container.style.transformOrigin = "0 0";
  svg.style.transform = `scale(${zoom})`;
  svg.style.transformOrigin = "0 0";

  if (canvas) {
    const grid = (MAP_GRID_SIZE * zoom).toFixed(2);
    canvas.style.backgroundSize = `${grid}px ${grid}px`;
  }
  const readout = $("map-zoom-reset");
  if (readout) {
    readout.textContent = `${Math.round(zoom * 100)}%`;
  }
  const snapBtn = $("map-snap-toggle");
  if (snapBtn) {
    const on = Boolean(ui.mapSnapGrid);
    snapBtn.classList.toggle("on", on);
    snapBtn.setAttribute("aria-pressed", on ? "true" : "false");
  }

  if (ui.mapTransition === "enter" || ui.mapTransition === "exit") {
    const cls = ui.mapTransition === "enter" ? "map-anim-enter" : "map-anim-exit";
    ui.mapTransition = "";
    stage.classList.remove("map-anim-enter", "map-anim-exit");
    void stage.offsetWidth;
    stage.classList.add(cls);
    stage.addEventListener(
      "animationend",
      () => {
        stage.classList.remove("map-anim-enter", "map-anim-exit");
      },
      { once: true },
    );
  }
}

/**
 * 按「独立角色（会话组 / 未分组会话）」归并当前在线位置：
 * 同一个会话组下若有多个群或私聊，均代表同一个人格，只计算一次位置。
 * 默认仅返回当前所选会话/组的位置；勾选「显示其他角色」时一并展示其他独立角色。
 */
function mapPersonaPositions() {
  const focusSession = $("map-session") ? String($("map-session").value || "") : "";
  const showAll = $("map-show-all") ? Boolean($("map-show-all").checked) : false;
  const focusGroup = typeof groupOwning === "function" ? groupOwning(focusSession) : null;
  const focusKey = focusGroup
    ? `group:${focusGroup.id}`
    : focusSession
      ? `session:${focusSession}`
      : "";

  const byPersona = new Map();
  (ui.overview || []).forEach((item) => {
    if (!item || !item.node_id) return;
    const ownerGroup =
      typeof groupOwning === "function" ? groupOwning(item.session_id) : null;
    const personaKey = ownerGroup
      ? `group:${ownerGroup.id}`
      : `session:${item.session_id}`;
    const personaLabel = ownerGroup
      ? String(ownerGroup.name || ownerGroup.id || "")
      : sessionShortName(item.session_id);
    const isFocused = Boolean(focusKey) && personaKey === focusKey;

    const existing = byPersona.get(personaKey);
    const preferThis =
      !existing ||
      item.session_id === focusSession ||
      (ownerGroup && item.session_id === String(ownerGroup.main_session || ""));
    if (preferThis) {
      byPersona.set(personaKey, {
        ...item,
        personaKey,
        personaLabel,
        isFocused,
      });
    }
  });

  const list = Array.from(byPersona.values());
  if (showAll || !focusKey) return list;
  return list.filter((item) => item.isFocused);
}

/** 世界地图：渲染各区域卡片及跨区连接路线。 */
function renderWorldMap() {
  const container = $("canvas-nodes");
  const svg = $("canvas-edges");
  if (!container || !svg) return;
  container.innerHTML = "";
  svg.innerHTML = "";

  const positions = mapPersonaPositions();
  const zoneOfSession = (item) => {
    const node = nodes().find((row) => row.id === item.node_id);
    return node ? zoneOfNode(node) : "";
  };

  const maxX = zones().reduce((acc, zone) => Math.max(acc, num(zone.x)), 0);
  const maxY = zones().reduce((acc, zone) => Math.max(acc, num(zone.y)), 0);
  const mapWidth = Math.max(760, maxX + ZONE_CARD_W + 120);
  const mapHeight = Math.max(420, maxY + ZONE_CARD_H + 100);
  container.dataset.baseWidth = String(mapWidth);
  container.dataset.baseHeight = String(mapHeight);
  container.style.width = `${mapWidth}px`;
  container.style.height = `${mapHeight}px`;
  svg.setAttribute("width", String(mapWidth));
  svg.setAttribute("height", String(mapHeight));

  const exitedZone = ui.mapLastExitedZone || "";
  if (exitedZone) ui.mapLastExitedZone = "";

  zones().forEach((zone) => {
    const box = el("div", "node is-zone");
    if (zone.id === ui.selectedZone) box.classList.add("selected");
    if (zone.id === exitedZone) {
      box.classList.add("just-exited");
      setTimeout(() => box.classList.remove("just-exited"), 1100);
    }

    const inside = nodesInZone(zone.id);
    const portalCount = zoneEdges().filter(
      (edge) => edge.from_zone === zone.id || edge.to_zone === zone.id,
    ).length;
    const markers = positions.filter((item) => zoneOfSession(item) === zone.id);
    if (markers.length) {
      box.classList.add("here");
      const focused = markers.some((item) => item.isFocused);
      let labelText = "";
      if (focused) {
        labelText = markers.length > 1 ? `当前位于此区（共 ${markers.length} 位）` : "当前位于此区";
      } else if (markers.length === 1) {
        labelText = markers[0].personaLabel;
        box.classList.add("other");
      } else {
        labelText = `${markers.length} 位角色位于此区`;
        box.classList.add("other");
      }
      const badge = el("div", "node-here");
      badge.appendChild(el("span", "here-dot"));
      badge.appendChild(el("span", "", labelText));
      badge.setAttribute(
        "title",
        markers
          .map((item) => `${item.personaLabel}：${nodeLabel(item.node_id)}`)
          .join("\n"),
      );
      box.appendChild(badge);
    }

    box.style.left = `${num(zone.x)}px`;
    box.style.top = `${num(zone.y)}px`;
    if (zone.color) box.style.setProperty("--node-color", zone.color);
    box.dataset.id = zone.id;
    box.dataset.kind = "zone";

    const head = el("div", "node-head");
    head.appendChild(el("span", "node-icon", resolveZoneIcon(zone.icon)));
    head.appendChild(el("span", "node-name", zone.name || zone.id));
    if (zone.is_home) {
      head.appendChild(el("span", "node-home-tag", "住所"));
    }
    box.appendChild(head);
    box.appendChild(
      el("div", "node-meta", `${inside.length} 处地点 · ${portalCount} 条跨区通道`),
    );

    box.addEventListener("mousedown", (event) => startDrag(event, zone, box, "zone"));
    box.addEventListener("mouseenter", () => {
      ui.mapHoverId = zone.id;
      updateMapEdgeHighlights();
    });
    box.addEventListener("mouseleave", () => {
      if (ui.mapHoverId === zone.id) {
        ui.mapHoverId = "";
        updateMapEdgeHighlights();
      }
    });
    box.addEventListener("click", (event) => {
      if (Date.now() - mapDragEndedAt < 180) return;
      event.stopPropagation();
      selectZone(zone.id);
    });
    box.addEventListener("dblclick", (event) => {
      event.preventDefault();
      enterZone(zone.id);
    });
    container.appendChild(box);
  });

  redrawMapEdgesOnly();
}

/** 选中区域（仅同步高亮和右侧检查器，不重建画布节点）。 */
function selectZone(zoneId) {
  ui.selectedZone = zoneId;
  document.querySelectorAll("#canvas-nodes .node[data-kind='zone']").forEach((item) => {
    item.classList.toggle("selected", item.dataset.id === zoneId);
  });
  updateMapEdgeHighlights();
  renderNodeForm();
}

/** 选中区域内的地点。 */
function selectNode(nodeId) {
  ui.selectedNode = nodeId;
  document.querySelectorAll("#canvas-nodes .node[data-kind='node']").forEach((item) => {
    item.classList.toggle("selected", item.dataset.id === nodeId);
  });
  updateMapEdgeHighlights();
  renderNodeForm();
}

/** 区域地图：绘制本区域下属地点、区域内路线与跨区出口徽章。 */
function renderZoneMap() {
  const container = $("canvas-nodes");
  const svg = $("canvas-edges");
  if (!container || !svg) return;
  container.innerHTML = "";
  svg.innerHTML = "";

  const zoneId = ui.selectedZone;
  const inside = nodesInZone(zoneId);
  const insideIds = new Set(inside.map((node) => node.id));

  const positions = mapPersonaPositions().filter((item) => insideIds.has(item.node_id));
  const hereMarkers = (nodeId) => positions.filter((item) => item.node_id === nodeId);

  const exits = zoneEdges().filter(
    (edge) => edge.from_zone === zoneId || edge.to_zone === zoneId,
  );
  const maxX = inside.reduce((acc, node) => Math.max(acc, num(node.x)), 0);
  const maxY = inside.reduce((acc, node) => Math.max(acc, num(node.y)), 0);
  const mapWidth = Math.max(760, maxX + NODE_CARD_W + 180);
  const mapHeight = Math.max(420, maxY + NODE_CARD_H + 140 + Math.min(exits.length, 4) * 28);
  container.dataset.baseWidth = String(mapWidth);
  container.dataset.baseHeight = String(mapHeight);
  container.style.width = `${mapWidth}px`;
  container.style.height = `${mapHeight}px`;
  svg.setAttribute("width", String(mapWidth));
  svg.setAttribute("height", String(mapHeight));

  const byId = {};
  inside.forEach((node) => {
    byId[node.id] = node;
  });

  const scopedActions = actions().filter((item) => (item.scope || "global") === "node");

  inside.forEach((node) => {
    const box = el("div", "node is-place");
    if (node.id === ui.selectedNode) box.classList.add("selected");
    const markers = hereMarkers(node.id);
    if (markers.length) {
      box.classList.add("here");
      const focused = markers.some((item) => item.isFocused);
      let labelText = "";
      if (focused) {
        labelText = markers.length > 1 ? `当前位于此（共 ${markers.length} 位）` : "当前位于此";
      } else if (markers.length === 1) {
        labelText = markers[0].personaLabel;
        box.classList.add("other");
      } else {
        labelText = `${markers.length} 位角色位于此`;
        box.classList.add("other");
      }
      const badge = el("div", "node-here");
      badge.appendChild(el("span", "here-dot"));
      badge.appendChild(el("span", "", labelText));
      badge.setAttribute(
        "title",
        markers.map((item) => item.personaLabel).join("\n"),
      );
      box.appendChild(badge);
    }

    box.style.left = `${num(node.x)}px`;
    box.style.top = `${num(node.y)}px`;
    if (node.color) box.style.setProperty("--node-color", node.color);
    box.dataset.id = node.id;
    box.dataset.kind = "node";

    const head = el("div", "node-head");
    head.appendChild(el("span", "node-dot"));
    head.appendChild(el("span", "node-name", node.name || node.id));
    box.appendChild(head);

    const actionCount = scopedActions.filter((a) => (a.allowed_nodes || []).includes(node.id)).length;
    const edgeCount = edges().filter((e) => e.from === node.id || e.to === node.id).length;
    box.appendChild(
      el("div", "node-meta", `${actionCount} 动作 · ${edgeCount} 路线`),
    );

    box.addEventListener("mousedown", (event) => startDrag(event, node, box, "node"));
    box.addEventListener("mouseenter", () => {
      ui.mapHoverId = node.id;
      updateMapEdgeHighlights();
    });
    box.addEventListener("mouseleave", () => {
      if (ui.mapHoverId === node.id) {
        ui.mapHoverId = "";
        updateMapEdgeHighlights();
      }
    });
    box.addEventListener("click", (event) => {
      if (Date.now() - mapDragEndedAt < 180) return;
      event.stopPropagation();
      selectNode(node.id);
    });
    container.appendChild(box);
  });

  exits.forEach((edge) => {
    const here = edge.from_zone === zoneId ? edge.from_node : edge.to_node;
    const thereZone = edge.from_zone === zoneId ? edge.to_zone : edge.from_zone;
    const thereNode = edge.from_zone === zoneId ? edge.to_node : edge.from_node;
    const anchor = byId[here];
    if (!anchor) return;
    const zone = zones().find((item) => item.id === thereZone);
    const chip = el(
      "button",
      "portal-chip",
      `↗ 通往 ${zone ? zone.name || zone.id : thereZone} · ${nodeLabel(thereNode)}（${num(edge.ticks, 1)} tick）`,
    );
    chip.type = "button";
    chip.dataset.here = here;
    chip.title = "点击跳转查看目标区域";
    chip.addEventListener("click", (event) => {
      event.stopPropagation();
      enterZone(thereZone, thereNode);
    });
    container.appendChild(chip);
  });

  redrawMapEdgesOnly();
}

/** 进入指定区域（可选指定落点选中），带空间放大转场动画。 */
function enterZone(zoneId, focusNodeId = "") {
  ui.mapLevel = "zone";
  ui.selectedZone = zoneId;
  const inside = nodesInZone(zoneId);
  if (focusNodeId && inside.some((item) => item.id === focusNodeId)) {
    ui.selectedNode = focusNodeId;
  } else {
    ui.selectedNode = inside[0] ? inside[0].id : "";
  }
  ui.mapHoverId = "";
  ui.mapInspectorTab = "basic";
  ui.mapTransition = "enter";
  renderMap();
  renderNodeForm();
}

/** 返回世界地图，带空间缩小转场并高亮刚刚退出的区域。 */
function backToWorldMap() {
  ui.mapLastExitedZone = ui.selectedZone || "";
  ui.mapLevel = "world";
  ui.mapHoverId = "";
  ui.mapInspectorTab = "basic";
  ui.mapTransition = "exit";
  renderMap();
  renderNodeForm();
}

function updateMapToolbar() {
  const world = ui.mapLevel === "world";
  const zone = zones().find((item) => item.id === ui.selectedZone);
  if ($("toolbar-world")) $("toolbar-world").classList.toggle("hidden", !world);
  if ($("toolbar-zone")) $("toolbar-zone").classList.toggle("hidden", world);
  if ($("map-back")) $("map-back").classList.toggle("hidden", world);

  const crumbs = $("map-crumbs");
  if (crumbs) {
    crumbs.textContent = world
      ? "世界地图"
      : `世界地图 / ${zone ? zone.name || zone.id : ""}`;
    crumbs.classList.toggle("is-clickable", !world);
    crumbs.title = world ? "" : "点击返回世界地图";
  }
  if ($("map-crumbs-note")) {
    $("map-crumbs-note").textContent = world
      ? "展示全部区域卡片。双击区域或点击「进入区域」可查看并编辑下属地点。"
      : "仅展示当前区域下属地点；虚线引导标为通往其他区域的跨区出口。";
  }
  if ($("node-title")) {
    $("node-title").textContent = world ? "区域属性" : "地点属性";
  }
}

/**
 * 60fps 零卡顿 GPU 拖拽：
 * 移动过程中仅设置 translate3d 与就地修改关联 SVG path 属性；松手后再落盘坐标并 markDirty("world")。
 */
function startDrag(event, item, boxEl, kind) {
  if (event.button !== 0) return;
  event.preventDefault();
  event.stopPropagation();

  const canvas = $("canvas");
  const shell = $("map-canvas-shell");
  if (!canvas || !boxEl) return;
  const startX = event.clientX;
  const startY = event.clientY;
  const startScrollLeft = canvas.scrollLeft;
  const startScrollTop = canvas.scrollTop;
  const originX = num(item.x);
  const originY = num(item.y);
  let moved = false;
  let rafId = 0;

  const paintDragFrame = () => {
    rafId = 0;
    const dxFromOrigin = num(item.x) - originX;
    const dyFromOrigin = num(item.y) - originY;
    boxEl.style.transform = `translate3d(${dxFromOrigin}px, ${dyFromOrigin}px, 0)`;
    updateConnectedEdgesInPlace(item.id, dxFromOrigin, dyFromOrigin);
  };

  function onMove(moveEvent) {
    const rawDist = Math.hypot(moveEvent.clientX - startX, moveEvent.clientY - startY);
    if (!moved && rawDist < 4) return;
    if (!moved) {
      moved = true;
      boxEl.classList.add("dragging");
      if (shell) shell.classList.add("is-dragging");
      if (kind === "zone") {
        ui.selectedZone = item.id;
      } else {
        ui.selectedNode = item.id;
      }
      document.querySelectorAll(`#canvas-nodes .node[data-kind='${kind}']`).forEach((nodeEl) => {
        nodeEl.classList.toggle("selected", nodeEl.dataset.id === item.id);
      });
    }
    const zoom = mapZoom();
    const dx = (moveEvent.clientX - startX + (canvas.scrollLeft - startScrollLeft)) / zoom;
    const dy = (moveEvent.clientY - startY + (canvas.scrollTop - startScrollTop)) / zoom;
    let nextX = Math.max(0, Math.round(originX + dx));
    let nextY = Math.max(0, Math.round(originY + dy));
    if (ui.mapSnapGrid) {
      nextX = Math.max(0, Math.round(nextX / MAP_GRID_SIZE) * MAP_GRID_SIZE);
      nextY = Math.max(0, Math.round(nextY / MAP_GRID_SIZE) * MAP_GRID_SIZE);
    }
    item.x = nextX;
    item.y = nextY;
    if (!rafId) {
      rafId = window.requestAnimationFrame(paintDragFrame);
    }
  }

  function onUp() {
    document.removeEventListener("mousemove", onMove);
    document.removeEventListener("mouseup", onUp);
    if (rafId) {
      window.cancelAnimationFrame(rafId);
      rafId = 0;
    }
    boxEl.classList.remove("dragging");
    if (shell) shell.classList.remove("is-dragging");
    if (moved) {
      mapDragEndedAt = Date.now();
      boxEl.style.transform = "";
      boxEl.style.left = `${num(item.x)}px`;
      boxEl.style.top = `${num(item.y)}px`;
      markDirty("world");
      // 同步扩大画布边界（仅在节点超出时扩张，避免整盘重绘卡顿）
      const container = $("canvas-nodes");
      const svg = $("canvas-edges");
      if (container && svg) {
        const curW = Number(container.dataset.baseWidth) || 760;
        const curH = Number(container.dataset.baseHeight) || 440;
        const needW = Math.max(curW, num(item.x) + mapActiveCardW + 120);
        const needH = Math.max(curH, num(item.y) + mapActiveCardH + 100);
        if (needW > curW || needH > curH) {
          container.dataset.baseWidth = String(needW);
          container.dataset.baseHeight = String(needH);
          container.style.width = `${needW}px`;
          container.style.height = `${needH}px`;
          svg.setAttribute("width", String(needW));
          svg.setAttribute("height", String(needH));
          applyCanvasScaleAndTransition();
        }
      }
      redrawMapEdgesOnly();
      renderNodeForm();
    }
  }

  document.addEventListener("mousemove", onMove);
  document.addEventListener("mouseup", onUp);
}

/** 更新画布缩放并保持中心参考稳态。 */
function setMapZoom(nextZoom) {
  const clamped = Math.max(0.5, Math.min(1.5, Math.round(Number(nextZoom || 1) * 100) / 100));
  ui.mapZoom = clamped;
  applyCanvasScaleAndTransition();
}

/** 自适应当前层所有节点的视图缩放并居中滚动条（只调整视野，不篡改配置坐标）。 */
function fitMapViewport() {
  const canvas = $("canvas");
  if (!canvas) return;
  const level = ui.mapLevel === "zone" ? "zone" : "world";
  const list = level === "zone" ? nodesInZone(ui.selectedZone) : zones();
  if (!(list || []).length) {
    toast(level === "zone" ? "当前区域尚未创建地点" : "尚未创建任何区域");
    return;
  }
  const cardW = level === "world" ? ZONE_CARD_W : NODE_CARD_W;
  const cardH = level === "world" ? ZONE_CARD_H : NODE_CARD_H;
  const xs = list.map((item) => num(item.x, 0));
  const ys = list.map((item) => num(item.y, 0));
  const minX = Math.min(...xs);
  const minY = Math.min(...ys);
  const maxX = Math.max(...xs) + cardW;
  const maxY = Math.max(...ys) + cardH;

  const spanW = Math.max(120, maxX - minX + 96);
  const spanH = Math.max(120, maxY - minY + 96);
  const fitX = (canvas.clientWidth - 40) / spanW;
  const fitY = (canvas.clientHeight - 40) / spanH;
  const targetZoom = Math.max(0.55, Math.min(1.15, Math.min(fitX, fitY)));
  ui.mapZoom = Math.round(targetZoom * 100) / 100;
  applyCanvasScaleAndTransition();

  const cx = ((minX + maxX) / 2) * ui.mapZoom;
  const cy = ((minY + maxY) / 2) * ui.mapZoom;
  canvas.scrollLeft = Math.max(0, Math.round(cx - canvas.clientWidth / 2));
  canvas.scrollTop = Math.max(0, Math.round(cy - canvas.clientHeight / 2));
}

/** 滚动定位到指定区域或地点卡片。 */
function focusMapCard(kind, id) {
  const canvas = $("canvas");
  const target = document.querySelector(
    `#canvas-nodes .node[data-kind='${kind}'][data-id='${CSS.escape(id)}']`,
  );
  if (!canvas || !target) return;
  const zoom = mapZoom();
  const x = (parseFloat(target.style.left) || 0) * zoom;
  const y = (parseFloat(target.style.top) || 0) * zoom;
  canvas.scrollTo({
    left: Math.max(0, x - canvas.clientWidth / 2 + 70),
    top: Math.max(0, y - canvas.clientHeight / 2 + 35),
    behavior: "smooth",
  });
  target.classList.add("just-exited");
  setTimeout(() => target.classList.remove("just-exited"), 1100);
}

/** 渲染快速搜索下拉结果并支持一键跨区跳转定位。 */
function renderMapSearchMenu() {
  const input = $("map-search");
  const menu = $("map-search-menu");
  if (!input || !menu) return;
  const kw = String(input.value || "").trim().toLowerCase();
  if (!kw) {
    menu.classList.add("hidden");
    menu.innerHTML = "";
    return;
  }

  const hits = [];
  zones().forEach((zone) => {
    const label = String(zone.name || zone.id);
    if (label.toLowerCase().includes(kw) || String(zone.id).toLowerCase().includes(kw)) {
      hits.push({
        kind: "zone",
        id: zone.id,
        title: `${resolveZoneIcon(zone.icon)} ${label}`,
        sub: `区域 · ${zone.id}`,
      });
    }
  });
  nodes().forEach((node) => {
    const label = String(node.name || node.id);
    if (label.toLowerCase().includes(kw) || String(node.id).toLowerCase().includes(kw)) {
      const zId = zoneOfNode(node);
      const z = zones().find((item) => item.id === zId);
      hits.push({
        kind: "node",
        id: node.id,
        zoneId: zId,
        title: label,
        sub: `地点 · ${(z && (z.name || z.id)) || zId} · ${node.id}`,
      });
    }
  });

  menu.innerHTML = "";
  if (!hits.length) {
    menu.appendChild(el("div", "map-search-empty", "未找到匹配的区域或地点"));
  } else {
    hits.slice(0, 12).forEach((hit) => {
      const btn = el("button", "map-search-item");
      btn.type = "button";
      btn.appendChild(el("strong", "", hit.title));
      btn.appendChild(el("span", "muted", hit.sub));
      btn.addEventListener("click", () => {
        menu.classList.add("hidden");
        input.value = "";
        if (hit.kind === "zone") {
          ui.mapLevel = "world";
          ui.selectedZone = hit.id;
          renderMap();
          renderNodeForm();
          focusMapCard("zone", hit.id);
        } else {
          enterZone(hit.zoneId || defaultZoneId(), hit.id);
          focusMapCard("node", hit.id);
        }
      });
      menu.appendChild(btn);
    });
  }
  menu.classList.remove("hidden");
}

/** 幂等绑定地图交互控件（缩放、拖拽平移、网格吸附、氛围开关、快速检索、面包屑）。 */
function bindMapInteractiveControls() {
  if (mapControlsBound) return;
  mapControlsBound = true;

  const canvas = $("canvas");
  if (canvas) {
    canvas.addEventListener("mousedown", (event) => {
      if (event.button !== 0) return;
      if (event.target.closest(".node, .portal-chip, #map-back")) return;
      const startX = event.clientX;
      const startY = event.clientY;
      const startLeft = canvas.scrollLeft;
      const startTop = canvas.scrollTop;
      let panned = false;
      canvas.classList.add("is-panning");

      const onPanMove = (moveEvent) => {
        const dx = moveEvent.clientX - startX;
        const dy = moveEvent.clientY - startY;
        if (Math.hypot(dx, dy) > 3) panned = true;
        canvas.scrollLeft = Math.max(0, startLeft - dx);
        canvas.scrollTop = Math.max(0, startTop - dy);
      };
      const onPanUp = () => {
        canvas.classList.remove("is-panning");
        document.removeEventListener("mousemove", onPanMove);
        document.removeEventListener("mouseup", onPanUp);
        if (panned) mapDragEndedAt = Date.now();
      };
      document.addEventListener("mousemove", onPanMove);
      document.addEventListener("mouseup", onPanUp);
    });

    canvas.addEventListener(
      "wheel",
      (event) => {
        if (!event.ctrlKey && !event.metaKey) return;
        event.preventDefault();
        const delta = event.deltaY < 0 ? 0.1 : -0.1;
        setMapZoom(mapZoom() + delta);
      },
      { passive: false },
    );
  }

  if ($("map-zoom-in")) {
    $("map-zoom-in").addEventListener("click", () => setMapZoom(mapZoom() + 0.15));
  }
  if ($("map-zoom-out")) {
    $("map-zoom-out").addEventListener("click", () => setMapZoom(mapZoom() - 0.15));
  }
  if ($("map-zoom-reset")) {
    $("map-zoom-reset").addEventListener("click", () => setMapZoom(1));
  }
  if ($("map-hud-fit")) {
    $("map-hud-fit").addEventListener("click", () => fitMapViewport());
  }
  if ($("map-snap-toggle")) {
    $("map-snap-toggle").addEventListener("click", () => {
      ui.mapSnapGrid = !ui.mapSnapGrid;
      applyCanvasScaleAndTransition();
      toast(ui.mapSnapGrid ? "已开启 22px 网格对齐" : "已关闭网格对齐");
    });
  }
  if ($("map-ambient-toggle")) {
    $("map-ambient-toggle").addEventListener("click", () => {
      ui.mapAmbient = ui.mapAmbient === false;
      applyMapAmbient();
    });
  }
  if ($("map-crumbs")) {
    $("map-crumbs").addEventListener("click", () => {
      if (ui.mapLevel !== "world") backToWorldMap();
    });
  }
  if ($("map-search")) {
    $("map-search").addEventListener("input", renderMapSearchMenu);
    $("map-search").addEventListener("focus", renderMapSearchMenu);
  }
  document.addEventListener("click", (event) => {
    const wrap = event.target.closest ? event.target.closest(".map-search-wrap") : null;
    if (!wrap && $("map-search-menu")) {
      $("map-search-menu").classList.add("hidden");
    }
  });
}

/* ================================================================== */
/* 右侧属性检查器（分段页签化）                                           */
/* ================================================================== */

function renderInspectorSegmented(tabs) {
  const seg = $("map-inspector-seg");
  if (!seg) return;
  seg.innerHTML = "";
  if (!tabs.length) {
    seg.classList.add("hidden");
    return;
  }
  seg.classList.remove("hidden");
  if (!tabs.some((item) => item.key === ui.mapInspectorTab)) {
    ui.mapInspectorTab = tabs[0].key;
  }
  tabs.forEach((tab) => {
    const btn = el("button", `seg-item${ui.mapInspectorTab === tab.key ? " on" : ""}`, tab.label);
    btn.type = "button";
    btn.dataset.seg = tab.key;
    btn.addEventListener("click", () => {
      ui.mapInspectorTab = tab.key;
      renderNodeForm();
    });
    seg.appendChild(btn);
  });
}

/* ---------------- 区域属性（世界地图层级） ---------------- */

function renderZoneForm(form) {
  const zone = zones().find((item) => item.id === ui.selectedZone);
  $("node-title").textContent = zone ? zone.name || zone.id : "区域属性";
  if ($("map-inspector-sub")) {
    $("map-inspector-sub").textContent = zone ? `区域 · ${zone.id}` : "未选中";
  }
  if (!zone) {
    renderInspectorSegmented([]);
    form.appendChild(
      el("p", "muted", "请在画布中选择一个区域进行编辑，或点击「新增区域」创建新区域。"),
    );
    return;
  }

  renderInspectorSegmented([
    { key: "basic", label: "基础与定位" },
    { key: "routes", label: "跨区与地点" },
  ]);

  const inside = nodesInZone(zone.id);
  if (ui.mapInspectorTab === "routes") {
    form.appendChild(portalEditor(zone));
    form.appendChild(zoneGeneratorBox(zone));

    const listBox = el("div", "subsection");
    listBox.appendChild(el("div", "section-title", `下属地点列表（${inside.length}）`));
    const list = el("div", "rows");
    inside.forEach((node) => {
      const line = el("div", "row-item");
      line.appendChild(el("span", "grow", `${node.name || node.id}（${node.id}）`));
      const go = el("button", "small ghost", "查看");
      go.type = "button";
      go.addEventListener("click", () => enterZone(zone.id, node.id));
      line.appendChild(go);
      list.appendChild(line);
    });
    if (!inside.length) {
      list.appendChild(el("p", "muted", "当前区域尚未创建地点，进入区域后点击「新增地点」即可添加。"));
    }
    listBox.appendChild(list);
    form.appendChild(listBox);
    return;
  }

  form.appendChild(
    inputField("区域 ID", zone.id || "", (value) => renameZone(zone.id, value), {
      hint: "内部标识，地点通过该标识归属区域；修改后将同步更新下属地点的归属关系。",
    }),
  );
  form.appendChild(
    inputField(
      "区域名称",
      zone.name || "",
      (value) => {
        zone.name = value;
        renderMap();
      },
      {
        hint: "世界地图与系统提示词中展示的名称。",
      },
    ),
  );
  form.appendChild(
    textareaField("区域描述", zone.note || "", (value) => (zone.note = value), {
      hint: "简要描述该区域的整体风貌与氛围，将注入角色上下文提示词。",
      rows: 2,
    }),
  );
  const styleRow = el("div", "row-item");
  styleRow.appendChild(
    inputField(
      "主题颜色",
      zone.color || "#7FB2E5",
      (value) => {
        zone.color = value;
        renderMap();
      },
      {
        hint: "用于世界地图卡片的主题色标识。",
        type: "color",
      },
    ),
  );
  styleRow.appendChild(
    inputField(
      "区域图标",
      zone.icon || "",
      (value) => {
        zone.icon = value;
        renderMap();
      },
      {
        hint: "可选图标（支持 Emoji 或英文词如 home / park / shop，卡片自动显示对应图标）。",
        placeholder: "如 🏡",
      },
    ),
  );
  form.appendChild(styleRow);

  form.appendChild(
    checkboxField(
      "设为住所区域",
      zone.is_home === true,
      (value) => {
        zones().forEach((item) => {
          item.is_home = item.id === zone.id ? Boolean(value) : false;
        });
        markDirty("world");
        renderMap();
        renderNodeForm();
      },
      {
        hint: "长期停留于住所区域会触发外出散心倾向；若未指定则按卧室所在区域判定。",
      },
    ),
  );

  const position = el("div", "row-item");
  const zxField = inputField("世界地图 X", num(zone.x), (value) => {
    zone.x = num(value);
    renderMap();
  });
  const zyField = inputField("世界地图 Y", num(zone.y), (value) => {
    zone.y = num(value);
    renderMap();
  });
  const zxInput = zxField.querySelector("input");
  const zyInput = zyField.querySelector("input");
  if (zxInput) zxInput.classList.add("map-coord-input");
  if (zyInput) zyInput.classList.add("map-coord-input");
  position.appendChild(zxField);
  position.appendChild(zyField);
  form.appendChild(position);

  const enterRow = el("div", "row-item");
  const enterBtn = el("button", "ghost small grow", `进入「${zone.name || zone.id}」查看 ${inside.length} 处地点 →`);
  enterBtn.type = "button";
  enterBtn.addEventListener("click", () => enterZone(zone.id));
  enterRow.appendChild(enterBtn);
  form.appendChild(enterRow);
}

/** 区域级大模型批量生成入口（生成地点 / 批量生成动作）。 */
function zoneGeneratorBox(zone) {
  const wrapper = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "AI 辅助生成"));
  title.appendChild(
    tipBox(
      "基于当前区域设定自动生成新地点或各处地点的候选动作，结果将在预览弹窗中确认后写入配置。",
    ),
  );
  wrapper.appendChild(title);

  const row2 = el("div", "row-item");
  const countInput = document.createElement("input");
  countInput.type = "number";
  countInput.min = "1";
  countInput.max = "5";
  countInput.value = "3";
  countInput.className = "w-sm";
  countInput.title = "单次生成地点数量（1~5）";
  const runNodes = el("button", "ghost small", "生成地点");
  runNodes.type = "button";
  runNodes.addEventListener("click", () =>
    generateZoneNodes(zone.id, countInput.value, runNodes),
  );
  row2.appendChild(el("span", "muted", "生成"));
  row2.appendChild(countInput);
  row2.appendChild(el("span", "muted", "个地点"));
  row2.appendChild(runNodes);
  wrapper.appendChild(row2);

  const row3 = el("div", "row-item");
  const actionCount = document.createElement("input");
  actionCount.type = "number";
  actionCount.min = "1";
  actionCount.max = "5";
  actionCount.value = "3";
  actionCount.className = "w-sm";
  actionCount.title = "每个地点生成的动作数量（1~5）";
  const runActions = el("button", "ghost small", "批量生成动作");
  runActions.type = "button";
  runActions.title = "为区域内每个地点分别生成候选动作，确认后写入配置";
  runActions.addEventListener("click", () =>
    generateZoneActions(zone.id, actionCount.value, runActions),
  );
  row3.appendChild(el("span", "muted", "每处生成"));
  row3.appendChild(actionCount);
  row3.appendChild(el("span", "muted", "个动作"));
  row3.appendChild(runActions);
  wrapper.appendChild(row3);
  return wrapper;
}

/** 地点级大模型生成动作入口。 */
function nodeGeneratorBox(node) {
  const wrapper = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "AI 生成候选动作"));
  title.appendChild(
    tipBox(
      "结合当前地点与所属区域设定生成专属动作，经预览确认后写入配置（使用「内容生成模型」）。",
    ),
  );
  wrapper.appendChild(title);
  const row = el("div", "row-item");
  const countInput = document.createElement("input");
  countInput.type = "number";
  countInput.min = "1";
  countInput.max = "5";
  countInput.value = "3";
  countInput.className = "w-sm";
  countInput.title = "生成动作数量（1~5）";
  const run = el("button", "ghost small", "生成动作");
  run.type = "button";
  run.addEventListener("click", () =>
    generateNodeActions(node.id, countInput.value, run),
  );
  row.appendChild(el("span", "muted", "数量"));
  row.appendChild(countInput);
  row.appendChild(el("span", "muted", "个"));
  row.appendChild(run);
  wrapper.appendChild(row);
  return wrapper;
}

/** 生成按钮并发保护与加载态。 */
async function withLoading(button, text, task) {
  if (!button) return task();
  if (button.dataset.busy === "1") return undefined;
  const original = button.textContent;
  button.dataset.busy = "1";
  button.disabled = true;
  button.textContent = text;
  try {
    return await task();
  } finally {
    button.dataset.busy = "";
    button.disabled = false;
    button.textContent = original;
  }
}

async function generateNodeActions(nodeId, perNode, button) {
  return withLoading(button, "生成中…", async () => {
    try {
      const result = await apiPost("generate/actions", {
        node: nodeId,
        per_node: num(perNode, 3),
      });
      const drafts = result.actions || [];
      if (!drafts.length) {
        toast((result.problems || []).join("；") || "未能生成有效动作");
        return;
      }
      openCustomDialog({
        title: `生成的候选动作（${drafts.length} 个）`,
        hint: "可编辑名称、调整归属地点或取消勾选；点击「确认加入」后将自动保存生效。",
        confirmText: "确认加入所选项",
        build: (body) => buildActionDraftList(body, drafts, result.problems || []),
        onSubmit: () => commitGeneratedActions(drafts),
      });
    } catch (error) {
      toast(error.message || "生成失败");
    }
  });
}

async function generateZoneActions(zoneId, perNode, button) {
  return withLoading(button, "生成中…", async () => {
    try {
      const result = await apiPost("generate/actions", {
        zone: zoneId,
        per_node: num(perNode, 3),
      });
      const drafts = result.actions || [];
      if (!drafts.length) {
        toast((result.problems || []).join("；") || "未能生成有效动作");
        return;
      }
      openCustomDialog({
        title: `批量生成的候选动作（${drafts.length} 个）`,
        hint: "可逐项修改或筛选，确认后将自动保存至配置。",
        confirmText: "确认加入所选项",
        build: (body) => buildActionDraftList(body, drafts, result.problems || []),
        onSubmit: () => commitGeneratedActions(drafts),
      });
    } catch (error) {
      toast(error.message || "生成失败");
    }
  });
}

function buildActionDraftList(body, drafts, problems) {
  drafts.forEach((draft) => {
    draft._pick = draft._pick !== false;
  });
  const toolbar = el("div", "row-item");
  const all = el("button", "ghost small", "全选");
  all.type = "button";
  all.addEventListener("click", () => {
    drafts.forEach((item) => (item._pick = true));
    renderDraftRows();
  });
  const none = el("button", "ghost small", "全不选");
  none.type = "button";
  none.addEventListener("click", () => {
    drafts.forEach((item) => (item._pick = false));
    renderDraftRows();
  });
  toolbar.appendChild(all);
  toolbar.appendChild(none);
  const count = el("span", "muted", "");
  toolbar.appendChild(count);
  body.appendChild(toolbar);

  const list = el("div", "draft-list");
  body.appendChild(list);

  if (problems.length) {
    body.appendChild(el("div", "hint", `模型返回提示：\n${problems.join("\n")}`));
  }

  function renderDraftRows() {
    list.innerHTML = "";
    count.textContent = `已勾选 ${drafts.filter((item) => item._pick !== false).length} 项`;
    drafts.forEach((draft, index) => {
      const row = el("div", "draft-row");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = draft._pick !== false;
      box.addEventListener("change", () => {
        draft._pick = box.checked;
        count.textContent = `已勾选 ${drafts.filter((item) => item._pick !== false).length} 项`;
      });
      row.appendChild(box);

      const nameInput = document.createElement("input");
      nameInput.className = "grow";
      nameInput.value = draft.name || draft.id;
      nameInput.title = "动作名称";
      nameInput.addEventListener("input", () => (draft.name = nameInput.value));
      row.appendChild(nameInput);

      const nodeButton = el(
        "button",
        "ghost small",
        (draft.allowed_nodes || []).map((id) => nodeLabel(id)).join("、") || "选择地点",
      );
      nodeButton.type = "button";
      nodeButton.title = "设置该动作允许执行的地点范围";
      nodeButton.addEventListener("click", () => {
        openPicker({
          title: "选择该动作的适用地点",
          items: nodeItems(),
          selected: draft.allowed_nodes || [],
          multi: true,
          onConfirm: (chosen) => {
            draft.allowed_nodes = chosen;
            draft.scope = chosen.length ? "node" : "global";
            nodeButton.textContent = chosen.map((id) => nodeLabel(id)).join("、") || "全局";
          },
        });
      });
      row.appendChild(nodeButton);

      const remove = el("button", "icon-btn danger", "🗑");
      remove.type = "button";
      remove.title = "移除此项";
      remove.addEventListener("click", () => {
        drafts.splice(index, 1);
        renderDraftRows();
      });
      row.appendChild(remove);

      row.appendChild(
        el("div", "draft-desc", `${draft.id}｜${draft.description || ""}`),
      );
      list.appendChild(row);
    });
    if (!drafts.length) list.appendChild(el("p", "muted", "已全部移除。"));
  }

  renderDraftRows();
}

async function commitGeneratedActions(drafts) {
  const picked = drafts.filter((item) => item._pick !== false);
  if (!picked.length) {
    toast("请至少勾选一项");
    return false;
  }
  const used = new Set(actions().map((item) => item.id));
  let added = 0;
  picked.forEach((draft) => {
    const payload = { ...draft };
    delete payload._pick;
    if (used.has(payload.id)) {
      let id = `${payload.id}_2`;
      let index = 3;
      while (used.has(id)) id = `${payload.id}_${index++}`;
      payload.id = id;
    }
    used.add(payload.id);
    payload.created_at = payload.created_at || Date.now();
    actions().push(payload);
    added += 1;
  });
  markDirty();
  renderActionGrid();
  const saved = await saveAll();
  toast(
    saved && saved.ok
      ? `已加入 ${added} 个动作并保存`
      : `已加入 ${added} 个动作，但保存未完成：修改保留在编辑器内，请点击右上角「保存」重试`,
  );
  return true;
}

async function generateZoneNodes(zoneId, count, button) {
  return withLoading(button, "生成中…", async () => {
    try {
      const result = await apiPost("generate/nodes", {
        zone: zoneId,
        count: num(count, 3),
      });
      const drafts = result.nodes || [];
      if (!drafts.length) {
        toast((result.problems || []).join("；") || "未能生成有效地点");
        return;
      }
      const problems = result.problems || [];
      openCustomDialog({
        title: `生成的候选地点（${drafts.length} 个）`,
        hint:
          "已自动排版并生成相邻连线（默认 1 tick）。点击「确认加入所选项」后将自动保存。" +
          (problems.length ? ` 模型返回提示：${problems.join("；")}` : ""),
        confirmText: "确认加入所选项",
        build: (body) => buildNodeDraftList(body, drafts),
        onSubmit: () => commitGeneratedNodes(drafts, result.edges || []),
      });
    } catch (error) {
      toast(error.message || "生成失败");
    }
  });
}

function buildNodeDraftList(body, drafts) {
  drafts.forEach((draft) => {
    draft._pick = draft._pick !== false;
  });
  const toolbar = el("div", "row-item");
  const all = el("button", "ghost small", "全选");
  all.type = "button";
  all.addEventListener("click", () => {
    drafts.forEach((item) => (item._pick = true));
    renderNodeDraftRows();
  });
  const none = el("button", "ghost small", "全不选");
  none.type = "button";
  none.addEventListener("click", () => {
    drafts.forEach((item) => (item._pick = false));
    renderNodeDraftRows();
  });
  toolbar.appendChild(all);
  toolbar.appendChild(none);
  const count = el("span", "muted", "");
  toolbar.appendChild(count);
  body.appendChild(toolbar);

  const list = el("div", "draft-list");
  body.appendChild(list);

  function renderNodeDraftRows() {
    list.innerHTML = "";
    count.textContent = `已勾选 ${drafts.filter((item) => item._pick !== false).length} 项`;
    drafts.forEach((draft, index) => {
      const row = el("div", "draft-row");
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = draft._pick !== false;
      box.addEventListener("change", () => {
        draft._pick = box.checked;
        count.textContent = `已勾选 ${drafts.filter((item) => item._pick !== false).length} 项`;
      });
      row.appendChild(box);

      const nameInput = document.createElement("input");
      nameInput.className = "grow";
      nameInput.value = draft.name || draft.id;
      nameInput.title = "地点名称";
      nameInput.addEventListener("input", () => (draft.name = nameInput.value));
      row.appendChild(nameInput);

      const remove = el("button", "icon-btn danger", "🗑");
      remove.type = "button";
      remove.title = "移除此项";
      remove.addEventListener("click", () => {
        drafts.splice(index, 1);
        renderNodeDraftRows();
      });
      row.appendChild(remove);

      const desc = document.createElement("input");
      desc.className = "grow";
      desc.value = draft.prompt || "";
      desc.title = "地点描述（将注入系统提示词）";
      desc.addEventListener("input", () => (draft.prompt = desc.value));
      row.appendChild(desc);

      row.appendChild(el("div", "draft-desc", draft.id));
      list.appendChild(row);
    });
    if (!drafts.length) list.appendChild(el("p", "muted", "已全部移除。"));
  }

  renderNodeDraftRows();
}

async function commitGeneratedNodes(drafts, newEdges) {
  const picked = drafts.filter((item) => item._pick !== false);
  if (!picked.length) {
    toast("请至少勾选一项");
    return false;
  }
  const usedNodes = new Set(nodes().map((item) => item.id));
  picked.forEach((draft) => {
    const payload = { ...draft };
    delete payload._pick;
    if (usedNodes.has(payload.id)) {
      let id = `${payload.id}_2`;
      let index = 3;
      while (usedNodes.has(id)) id = `${payload.id}_${index++}`;
      payload.id = id;
    }
    usedNodes.add(payload.id);
    nodes().push(payload);
  });
  const kept = new Set(picked.map((item) => item.id));
  (newEdges || [])
    .filter((edge) => kept.has(edge.from) && kept.has(edge.to))
    .forEach((edge) => edges().push({ ...edge }));
  markDirty("world");
  renderMap();
  renderNodeForm();
  const saved = await saveAll();
  toast(
    saved && saved.ok
      ? `已加入 ${picked.length} 处地点及关联路线并保存`
      : `已加入 ${picked.length} 处地点，但保存未完成：修改保留在编辑器内，请点击右上角「保存」重试`,
  );
  return true;
}

function portalEditor(zone) {
  const wrapper = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "跨区通道（连接其他区域）"));
  title.appendChild(
    tipBox(
      "每条通道需指定两端具体出入口地点（例如「北门 ↔ 商场大门」）。同一对区域可配置多条通道，寻路时自动选取耗时最短路径。",
    ),
  );
  wrapper.appendChild(title);

  const list = el("div", "rows");
  const mine = zoneEdges().filter(
    (edge) => edge.from_zone === zone.id || edge.to_zone === zone.id,
  );
  mine.forEach((edge) => list.appendChild(portalRow(edge, zone)));
  if (!mine.length) {
    list.appendChild(el("p", "muted", "暂无跨区通道，可点击「跨区连线…」新建。"));
  }
  wrapper.appendChild(list);
  return wrapper;
}

function portalRow(edge, zone) {
  const line = el("div", "row-item edge-editor");
  const isFrom = edge.from_zone === zone.id;
  const hereZone = () => (isFrom ? edge.from_zone : edge.to_zone);
  const thereZone = () => (isFrom ? edge.to_zone : edge.from_zone);
  const hereNode = () => (isFrom ? edge.from_node : edge.to_node);
  const thereNode = () => (isFrom ? edge.to_node : edge.from_node);

  const hereSelect = document.createElement("select");
  hereSelect.title = "本区域侧的出入口地点";
  nodesInZone(hereZone()).forEach((node) => {
    hereSelect.appendChild(option(node.id, `${node.name || node.id}`));
  });
  hereSelect.value = hereNode();
  hereSelect.addEventListener("change", () => {
    if (isFrom) edge.from_node = hereSelect.value;
    else edge.to_node = hereSelect.value;
    markDirty("world");
    renderMap();
  });
  line.appendChild(hereSelect);
  line.appendChild(el("span", "muted", "↔"));

  const zoneSelect = document.createElement("select");
  zoneSelect.title = "目标区域";
  zones()
    .filter((item) => item.id !== zone.id)
    .forEach((item) => zoneSelect.appendChild(option(item.id, item.name || item.id)));
  zoneSelect.value = thereZone();
  zoneSelect.addEventListener("change", () => {
    const target = zoneSelect.value;
    const firstNode = nodesInZone(target)[0];
    if (isFrom) {
      edge.to_zone = target;
      edge.to_node = firstNode ? firstNode.id : "";
    } else {
      edge.from_zone = target;
      edge.from_node = firstNode ? firstNode.id : "";
    }
    markDirty("world");
    renderNodeForm();
    renderMap();
  });
  line.appendChild(zoneSelect);

  const thereSelect = document.createElement("select");
  thereSelect.title = "目标区域侧的出入口地点";
  nodesInZone(thereZone()).forEach((node) => {
    thereSelect.appendChild(option(node.id, `${node.name || node.id}`));
  });
  thereSelect.value = thereNode();
  thereSelect.addEventListener("change", () => {
    if (isFrom) edge.to_node = thereSelect.value;
    else edge.from_node = thereSelect.value;
    markDirty("world");
    renderMap();
  });
  line.appendChild(thereSelect);

  const tickField = el("span", "row-item");
  tickField.appendChild(el("span", "muted", "耗时"));
  const tickInput = document.createElement("input");
  tickInput.type = "number";
  tickInput.min = "1";
  tickInput.className = "w-sm";
  tickInput.value = num(edge.ticks, 1);
  tickInput.title = "通行所需时钟步数（1 tick 即一次世界时钟间隔）";
  tickInput.addEventListener("change", () => {
    edge.ticks = Math.max(1, Math.round(num(tickInput.value, 1)));
    markDirty("world");
    renderMap();
  });
  tickField.appendChild(tickInput);
  tickField.appendChild(el("span", "muted", "tick"));
  line.appendChild(tickField);

  const bidi = el("label", "inline");
  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = edge.bidirectional !== false;
  box.addEventListener("change", () => {
    edge.bidirectional = box.checked;
    markDirty("world");
    renderMap();
  });
  bidi.appendChild(box);
  bidi.appendChild(el("span", "", "双向"));
  line.appendChild(bidi);

  const remove = el("button", "icon-btn danger", "🗑");
  remove.type = "button";
  remove.title = "删除该跨区通道";
  remove.addEventListener("click", () => {
    ui.config.world.zone_edges = zoneEdges().filter((row) => row !== edge);
    markDirty("world");
    renderNodeForm();
    renderMap();
  });
  line.appendChild(remove);
  return line;
}

function addPortal() {
  const zone = zones().find((item) => item.id === ui.selectedZone);
  if (!zone) {
    toast("请先选择一个区域");
    return;
  }
  const others = zones().filter((item) => item.id !== zone.id);
  if (!others.length) {
    toast("至少需要两个区域才能建立跨区通道");
    return;
  }
  const here = nodesInZone(zone.id);
  if (!here.length) {
    toast(`「${zone.name || zone.id}」尚无地点，请先新增至少一处地点作为出口`);
    return;
  }
  const firstThere = nodesInZone(others[0].id);
  if (!firstThere.length) {
    toast(`「${others[0].name || others[0].id}」尚无地点，请先为目标区域添加入口地点`);
    return;
  }

  const draft = {
    to_zone: others[0].id,
    from_node: here[0].id,
    to_node: firstThere[0].id,
    ticks: 1,
    bidirectional: true,
  };

  const field = (label, hint, control) => {
    const wrap = el("label", "field");
    wrap.appendChild(fieldHead(label, hint));
    wrap.appendChild(control);
    return wrap;
  };
  const makeSelect = (choices, value, onChange) => {
    const select = document.createElement("select");
    choices.forEach((item) => select.appendChild(option(item.id, item.label)));
    select.value = value;
    select.addEventListener("change", () => onChange(select.value));
    return select;
  };

  openCustomDialog({
    title: `新建跨区通道（起始自「${zone.name || zone.id}」）`,
    hint: "跨区通道由两端的具体地点构成；同一对区域允许存在多条通道。",
    confirmText: "添加通道",
    build: (body) => {
      body.appendChild(
        field(
          "目标区域",
          "选择通道另一端所在的区域。",
          makeSelect(
            others.map((item) => ({ id: item.id, label: item.name || item.id })),
            draft.to_zone,
            (value) => {
              draft.to_zone = value;
              const list = nodesInZone(value);
              if (list.length) draft.to_node = list[0].id;
              render();
            },
          ),
        ),
      );
      const detail = el("div");
      body.appendChild(detail);

      function render() {
        detail.innerHTML = "";
        detail.appendChild(
          field(
            `本区域出口（${zone.name || zone.id}）`,
            "离开本区域时经过的具体地点。",
            makeSelect(
              here.map((item) => ({ id: item.id, label: `${item.name || item.id}（${item.id}）` })),
              draft.from_node,
              (value) => (draft.from_node = value),
            ),
          ),
        );
        const thereNodes = nodesInZone(draft.to_zone);
        const target = zones().find((item) => item.id === draft.to_zone);
        detail.appendChild(
          field(
            `目标区域入口（${target ? target.name || target.id : draft.to_zone}）`,
            "进入目标区域后抵达的具体地点。",
            makeSelect(
              thereNodes.length
                ? thereNodes.map((item) => ({
                    id: item.id,
                    label: `${item.name || item.id}（${item.id}）`,
                  }))
                : [{ id: "", label: "（目标区域暂无地点）" }],
              draft.to_node,
              (value) => (draft.to_node = value),
            ),
          ),
        );
        const ticks = document.createElement("input");
        ticks.type = "number";
        ticks.min = "1";
        ticks.className = "w-sm";
        ticks.value = String(draft.ticks);
        ticks.addEventListener("change", () => {
          draft.ticks = Math.max(1, Math.round(num(ticks.value, 1)));
        });
        detail.appendChild(field("通行耗时（tick）", "1 tick 对应一次世界时钟步进间隔。", ticks));

        const bidi = el("label", "inline");
        const box = document.createElement("input");
        box.type = "checkbox";
        box.checked = draft.bidirectional !== false;
        box.addEventListener("change", () => (draft.bidirectional = box.checked));
        bidi.appendChild(box);
        bidi.appendChild(el("span", "", "双向通行"));
        detail.appendChild(bidi);
      }

      render();
    },
    onSubmit: () => {
      if (!draft.from_node || !draft.to_node) {
        toast("请为通道两端各指定一个地点");
        return false;
      }
      zoneEdges().push({
        id: `z_${draft.from_node}_${draft.to_node}`,
        from_zone: zone.id,
        to_zone: draft.to_zone,
        from_node: draft.from_node,
        to_node: draft.to_node,
        ticks: buildPortalTicks(draft.ticks),
        bidirectional: draft.bidirectional !== false,
      });
      markDirty("world");
      renderNodeForm();
      renderMap();
      toast("已添加跨区通道，请点击右上角「保存」生效");
      return true;
    },
  });
}

function buildPortalTicks(value) {
  return Math.max(1, Math.round(num(value, 1)));
}

/* ---------------- 地点动作与属性检查器 ---------------- */

function nodeActionBinding(node) {
  const wrapper = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "专属可用动作"));
  title.appendChild(
    tipBox(
      "与动作库中的「限定地点」共享同一份配置：在此勾选地点，动作库的限定范围也会同步更新。",
    ),
  );
  wrapper.appendChild(title);

  const scoped = actions().filter((item) => (item.scope || "global") === "node");
  const chosen = scoped
    .filter((item) => (item.allowed_nodes || []).includes(node.id))
    .map((item) => item.id);
  wrapper.appendChild(
    pickerField(
      "已绑定的地点专属动作",
      chosen,
      scoped.map((item) => ({
        id: item.id,
        name: item.name || item.id,
        desc: item.description || describeAction(item),
        group: groupOfAction(item),
        tag: item.enabled === false ? "已停用" : "",
      })),
      (picked) => {
        const wanted = new Set(picked);
        scoped.forEach((item) => {
          const list = Array.isArray(item.allowed_nodes) ? item.allowed_nodes.slice() : [];
          const has = list.includes(node.id);
          if (wanted.has(item.id) && !has) {
            item.allowed_nodes = list.concat([node.id]);
          } else if (!wanted.has(item.id) && has) {
            item.allowed_nodes = list.filter((id) => id !== node.id);
          }
        });
        markDirty();
        renderMap();
        renderNodeForm();
      },
      {
        hint: "留空表示无专属动作，通用动作在所有地点均可用。",
        empty: "点击选择专属动作…",
        renderChips: true,
      },
    ),
  );

  const globalOnes = actions().filter((item) => (item.scope || "global") === "global");
  wrapper.appendChild(
    el(
      "p",
      "muted",
      globalOnes.length
        ? `通用动作（所有地点可用，请至动作库修改）：${globalOnes
            .map((item) => item.name || item.id)
            .join("、")}`
        : "暂无通用动作。",
    ),
  );
  const add = el("button", "ghost small", "＋ 新建并绑定至此地点");
  add.type = "button";
  add.addEventListener("click", () => createActionForNode(node.id));
  wrapper.appendChild(add);
  return wrapper;
}

function createActionForNode(nodeId) {
  const base = "new_action";
  let id = base;
  let index = 2;
  while (actions().some((item) => item.id === id)) {
    id = `${base}_${index++}`;
  }
  actions().push({
    id,
    name: "新动作",
    category: "instant",
    llm_level: "template",
    scope: "node",
    allowed_nodes: [nodeId],
    target_type: "none",
    template: "（{bot}正在做某件事）",
    visible: true,
    description: "",
    enabled: true,
    created_at: Date.now(),
  });
  markDirty();
  openActionDrawer(id);
}

function renderNodeForm() {
  const form = $("node-form");
  if (!form) return;
  form.innerHTML = "";
  if (ui.mapLevel === "world") {
    return renderZoneForm(form);
  }
  const node = nodes().find((item) => item.id === ui.selectedNode);
  if ($("node-title")) {
    $("node-title").textContent = node ? node.name || node.id : "地点属性";
  }
  if ($("map-inspector-sub")) {
    $("map-inspector-sub").textContent = node ? `地点 · ${node.id}` : "未选中";
  }
  if (!node) {
    renderInspectorSegmented([]);
    form.appendChild(el("p", "muted", "请在画布中选择一个地点进行编辑，或点击「新增地点」。"));
    return;
  }
  node.atmosphere = node.atmosphere || {};

  renderInspectorSegmented([
    { key: "basic", label: "基础与氛围" },
    { key: "routes", label: "路线与出口" },
    { key: "actions", label: "动作与记忆" },
  ]);

  if (ui.mapInspectorTab === "routes") {
    form.appendChild(nodeEdgeEditor(node));
    const zoneId = zoneOfNode(node) || ui.selectedZone;
    const nodeExits = zoneEdges().filter(
      (edge) =>
        (edge.from_zone === zoneId && edge.from_node === node.id) ||
        (edge.to_zone === zoneId && edge.to_node === node.id),
    );
    const exitBox = el("div", "subsection");
    exitBox.appendChild(el("div", "sub-title", "关联跨区通道"));
    if (!nodeExits.length) {
      exitBox.appendChild(el("p", "muted", "该地点暂无跨区出入口，可通过工具栏「跨区连线…」添加。"));
    } else {
      const list = el("div", "rows");
      nodeExits.forEach((edge) => {
        const isFrom = edge.from_zone === zoneId && edge.from_node === node.id;
        const thereZ = isFrom ? edge.to_zone : edge.from_zone;
        const thereN = isFrom ? edge.to_node : edge.from_node;
        const z = zones().find((item) => item.id === thereZ);
        const line = el("div", "row-item");
        line.appendChild(
          el("span", "grow", `↗ ${(z && (z.name || z.id)) || thereZ} · ${nodeLabel(thereN)}（${num(edge.ticks, 1)} tick）`),
        );
        const jump = el("button", "ghost small", "跳转区域");
        jump.type = "button";
        jump.addEventListener("click", () => enterZone(thereZ, thereN));
        line.appendChild(jump);
        list.appendChild(line);
      });
      exitBox.appendChild(list);
    }
    form.appendChild(exitBox);
    return;
  }

  if (ui.mapInspectorTab === "actions") {
    form.appendChild(nodeGeneratorBox(node));
    form.appendChild(nodeActionBinding(node));

    const memoryBox = el("div", "subsection");
    const memoryTitle = el("div", "sub-title");
    memoryTitle.appendChild(el("span", "", "预设记忆"));
    memoryTitle.appendChild(
      tipBox("角色与该地点绑定的初始印象，将体现在上下文提示词的「场景记忆」段中。"),
    );
    memoryBox.appendChild(memoryTitle);
    const memoryRows = el("div", "rows");
    node.preset_memories = node.preset_memories || [];
    node.preset_memories.forEach((memory, index) => {
      const line = el("div", "row-item");
      const contentInput = document.createElement("input");
      contentInput.className = "grow";
      contentInput.placeholder = "记忆内容，例如：曾在此处度过一个安静的下午";
      contentInput.value = memory.content || "";
      contentInput.addEventListener("change", () => {
        memory.content = contentInput.value.trim();
        markDirty("world");
      });
      line.appendChild(contentInput);
      const emotionInput = document.createElement("input");
      emotionInput.className = "w-md";
      emotionInput.placeholder = "情绪";
      emotionInput.value = memory.emotion || "";
      emotionInput.addEventListener("change", () => {
        memory.emotion = emotionInput.value.trim();
        markDirty("world");
      });
      line.appendChild(emotionInput);
      const weightInput = document.createElement("input");
      weightInput.type = "number";
      weightInput.step = "0.1";
      weightInput.min = "0";
      weightInput.max = "1";
      weightInput.className = "w-sm";
      weightInput.title = "权重范围 0~1，数值越高越容易被召回";
      weightInput.value = memory.weight ?? 0.6;
      weightInput.addEventListener("change", () => {
        memory.weight = num(weightInput.value, 0.6);
        markDirty("world");
      });
      line.appendChild(weightInput);
      const remove = el("button", "small danger", "删除");
      remove.type = "button";
      remove.addEventListener("click", () => {
        node.preset_memories.splice(index, 1);
        markDirty("world");
        renderNodeForm();
      });
      line.appendChild(remove);
      memoryRows.appendChild(line);
    });
    if (!node.preset_memories.length) memoryRows.appendChild(el("p", "muted", "暂无预设记忆。"));
    memoryBox.appendChild(memoryRows);
    const addMemoryRow = el("div", "row-item");
    const addMemory = el("button", "small ghost", "+ 添加预设记忆");
    addMemory.type = "button";
    addMemory.addEventListener("click", () => {
      node.preset_memories.push({ content: "", emotion: "", weight: 0.6, scope: "persona" });
      markDirty("world");
      renderNodeForm();
    });
    addMemoryRow.appendChild(addMemory);
    memoryBox.appendChild(addMemoryRow);
    form.appendChild(memoryBox);
    return;
  }

  // 默认页签：基础与氛围
  form.appendChild(
    inputField("地点 ID", node.id, (value) => renameNode(node.id, value), {
      hint: "内部标识，用于日程落点与动作限定引用；修改后自动同步相关连线与动作。",
    }),
  );
  form.appendChild(
    inputField(
      "地点名称",
      node.name || "",
      (value) => {
        node.name = value;
        renderMap();
      },
      {
        hint: "展示名称，将出现在系统提示词与状态栏中。",
      },
    ),
  );
  form.appendChild(
    textareaField("地点描述", node.prompt || "", (value) => (node.prompt = value), {
      hint: "该地点的环境设定与氛围描述，直接影响角色在此处的对话与行为倾向。",
    }),
  );
  form.appendChild(
    inputField(
      "停留名片文案",
      node.nickname_text || "",
      (value) => (node.nickname_text = value.trim()),
      {
        hint: "当角色停留于此且未执行带专属文案的动作时，群名片显示的后缀文本（留空则不修改）。",
        placeholder: "例如 在书房",
      },
    ),
  );

  const colorField = inputField(
    "主题颜色",
    node.color || "#8B7DD8",
    (value) => {
      node.color = value;
      renderMap();
    },
    {
      hint: "仅用于画布卡片色点区分。",
      type: "color",
    },
  );
  form.appendChild(colorField);

  const position = el("div", "row-item");
  const xField = inputField("画布 X", num(node.x), (value) => {
    node.x = num(value);
    renderMap();
  });
  const yField = inputField("画布 Y", num(node.y), (value) => {
    node.y = num(value);
    renderMap();
  });
  const xInput = xField.querySelector("input");
  const yInput = yField.querySelector("input");
  if (xInput) xInput.classList.add("map-coord-input");
  if (yInput) yInput.classList.add("map-coord-input");
  position.appendChild(xField);
  position.appendChild(yField);
  form.appendChild(position);

  form.appendChild(el("div", "section-title", "环境氛围参数（影响角色状态变化速率）"));
  ATMOSPHERES.forEach(({ key, label, hint }) => {
    form.appendChild(
      sliderField(
        `${label}（${key}）`,
        num(node.atmosphere[key], 0.5),
        (value) => {
          node.atmosphere[key] = value;
          markDirty("world");
        },
        hint,
      ),
    );
  });
}

/** 区域内地点连线编辑器。 */
function nodeEdgeEditor(node) {
  const wrapper = el("div", "subsection");
  const title = el("div", "sub-title");
  title.appendChild(el("span", "", "区域内路线（连通地点与耗时）"));
  title.appendChild(
    tipBox(
      "定义从当前地点出发的可达路线与通行步数（1 tick = 世界时钟间隔）。勾选双向表示往返均可通行。",
    ),
  );
  wrapper.appendChild(title);

  const list = el("div", "rows");
  const mine = () => edges().filter((edge) => edge.from === node.id || edge.to === node.id);
  mine().forEach((edge) => {
    const line = el("div", "edge-line");
    const outbound = edge.from === node.id;
    const otherId = outbound ? edge.to : edge.from;
    const other = nodes().find((item) => item.id === otherId);
    const top = el("div", "row-item");
    top.appendChild(el("span", "w-sm", outbound ? "去往 →" : "← 来自"));
    top.appendChild(el("span", "grow", other ? `${other.name}（${otherId}）` : otherId));
    line.appendChild(top);

    const bottom = el("div", "row-item");
    bottom.appendChild(el("span", "muted", "耗时"));
    const tickInput = document.createElement("input");
    tickInput.type = "number";
    tickInput.min = "1";
    tickInput.className = "w-sm";
    tickInput.value = num(edge.ticks, 1);
    tickInput.title = "通行所需 tick 数";
    tickInput.addEventListener("change", () => {
      edge.ticks = Math.max(1, Math.round(num(tickInput.value, 1)));
      markDirty("world");
      renderMap();
    });
    bottom.appendChild(tickInput);
    bottom.appendChild(el("span", "muted", "tick"));

    const bidi = el("label", "inline");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = edge.bidirectional !== false;
    box.addEventListener("change", () => {
      edge.bidirectional = box.checked;
      markDirty("world");
      renderMap();
    });
    bidi.appendChild(box);
    bidi.appendChild(el("span", "", "双向"));
    bottom.appendChild(bidi);

    const remove = el("button", "small danger", "删除");
    remove.type = "button";
    remove.addEventListener("click", () => {
      ui.config.world.edges = edges().filter((row) => row !== edge);
      markDirty("world");
      renderMap();
      renderNodeForm();
    });
    bottom.appendChild(remove);
    line.appendChild(bottom);
    list.appendChild(line);
  });
  if (!mine().length) list.appendChild(el("p", "muted", "该地点尚未连接任何同区域路线。"));
  wrapper.appendChild(list);

  const addRow = el("div", "row-item");
  const add = el("button", "small ghost", "+ 添加区域内路线");
  add.type = "button";
  add.addEventListener("click", () => {
    const items = nodeItems().filter((item) => item.id !== node.id);
    if (!items.length) {
      toast("至少需要两个地点才能建立连线");
      return;
    }
    openPicker({
      title: `选择「${node.name || node.id}」的目标地点`,
      hint: "添加后可在路线列表中调整耗时与是否双向通行。",
      items,
      multi: false,
      onConfirm: (chosen) => {
        const target = chosen[0];
        if (!target) return;
        edges().push({
          id: `e_${node.id}_${target}`,
          from: node.id,
          to: target,
          ticks: 1,
          bidirectional: true,
        });
        markDirty("world");
        renderMap();
        renderNodeForm();
      },
    });
  });
  addRow.appendChild(add);
  wrapper.appendChild(addRow);
  return wrapper;
}

function sliderField(label, value, onChange, hint) {
  const wrapper = el("label", "map-slider-field");
  const head = fieldHead(`${label}`, hint);
  const valueSpan = el("span", "pill map-slider-val", Number(value).toFixed(2));
  head.appendChild(valueSpan);
  wrapper.appendChild(head);
  const input = document.createElement("input");
  input.type = "range";
  input.min = "0";
  input.max = "1";
  input.step = "0.05";
  input.value = value;
  const syncTrack = (val) => {
    input.style.setProperty("--pct", `${Math.round(Number(val) * 100)}%`);
  };
  syncTrack(value);
  input.addEventListener("input", () => {
    const v = Number(input.value);
    valueSpan.textContent = v.toFixed(2);
    syncTrack(v);
    onChange(v);
  });
  wrapper.appendChild(input);
  return wrapper;
}

function renameNode(oldId, newId) {
  const clean = (newId || "").trim();
  if (!clean || clean === oldId) return;
  const node = nodes().find((item) => item.id === oldId);
  if (!node) return;
  if (nodes().some((item) => item.id === clean)) {
    toast("地点 ID 已存在");
    return;
  }
  node.id = clean;
  edges().forEach((edge) => {
    if (edge.from === oldId) edge.from = clean;
    if (edge.to === oldId) edge.to = clean;
  });
  zoneEdges().forEach((edge) => {
    if (edge.from_node === oldId) edge.from_node = clean;
    if (edge.to_node === oldId) edge.to_node = clean;
  });
  actions().forEach((action) => {
    if (Array.isArray(action.allowed_nodes)) {
      action.allowed_nodes = action.allowed_nodes.map((item) => (item === oldId ? clean : item));
    }
  });
  schedules().forEach((schedule) => {
    (schedule.action_chain || []).forEach((step) => {
      if (step.target_node === oldId) step.target_node = clean;
    });
  });
  ui.selectedNode = clean;
  markDirty("world");
  renderMap();
  renderNodeForm();
}

/** 地图 JSON 编辑弹窗：仅替换地图结构，保留全局设置、动作与日程。 */
async function editMapJson() {
  const payload = {
    zones: zones(),
    zone_edges: zoneEdges(),
    nodes: nodes(),
    edges: edges(),
  };
  openFormDialog({
    title: "编辑地图 JSON",
    hint: "完整替换 zones / zone_edges / nodes / edges 结构，不影响全局设置、动作与日程。",
    wide: true,
    fields: [
      {
        key: "json",
        label: "地图配置（JSON）",
        type: "textarea",
        value: JSON.stringify(payload, null, 2),
        rows: 20,
      },
    ],
    onSubmit: (values) => {
      let parsed = null;
      try {
        parsed = JSON.parse(values.json || "{}");
      } catch (error) {
        toast(`JSON 格式无效：${error.message}`);
        return false;
      }
      if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.nodes)) {
        toast("JSON 必须包含有效的 nodes 数组");
        return false;
      }
      if (!Array.isArray(parsed.zones) || !parsed.zones.length) {
        toast("JSON 至少须包含一个区域（zones）");
        return false;
      }
      const ids = new Set(parsed.nodes.map((node) => String(node.id || "").trim()));
      if (ids.has("")) {
        toast("所有地点条目均必须包含有效的 id");
        return false;
      }
      ui.config.world.zones = parsed.zones;
      ui.config.world.zone_edges = Array.isArray(parsed.zone_edges) ? parsed.zone_edges : [];
      ui.config.world.nodes = parsed.nodes;
      ui.config.world.edges = Array.isArray(parsed.edges) ? parsed.edges : [];
      ui.selectedZone = ui.config.world.zones[0].id;
      ui.selectedNode = "";
      ui.mapLevel = "world";
      markDirty("world");
      renderMap();
      renderNodeForm();
      renderActionGrid();
      toast("地图结构已更新，请点击右上角「保存」生效");
      return true;
    },
  });
}

function renameZone(oldId, newId) {
  const clean = (newId || "").trim();
  if (!clean || clean === oldId) return;
  const zone = zones().find((item) => item.id === oldId);
  if (!zone) return;
  if (zones().some((item) => item.id === clean)) {
    toast("区域 ID 已存在");
    return;
  }
  zone.id = clean;
  nodes().forEach((node) => {
    if (zoneOfNode(node) === oldId) node.zone_id = clean;
  });
  zoneEdges().forEach((edge) => {
    if (edge.from_zone === oldId) edge.from_zone = clean;
    if (edge.to_zone === oldId) edge.to_zone = clean;
  });
  ui.selectedZone = clean;
  markDirty("world");
  renderMap();
  renderNodeForm();
}

function addZone() {
  let id = "zone_1";
  let index = 2;
  while (zones().some((item) => item.id === id)) {
    id = `zone_${index++}`;
  }
  zones().push({
    id,
    name: "新区域",
    note: "",
    icon: "",
    color: "#7FB2E5",
    x: 80 + zones().length * 190,
    y: 80,
  });
  ui.selectedZone = id;
  markDirty("world");
  renderMap();
  renderNodeForm();
}

async function deleteZone() {
  const zone = zones().find((item) => item.id === ui.selectedZone);
  if (!zone) {
    toast("请先选择一个区域");
    return;
  }
  if (zones().length <= 1) {
    toast("系统至少须保留一个区域");
    return;
  }
  const inside = nodesInZone(zone.id);
  const ok = await confirmDialog({
    title: "确认删除该区域？",
    message:
      `将移除区域「${zone.name || zone.id}」及其内部 ${inside.length} 处地点与相关跨区通道，` +
      "动作库中对应的限定地点引用也将同步清理。",
    confirmText: "确认删除",
    danger: true,
  });
  if (!ok) return;
  const doomed = new Set(inside.map((node) => node.id));
  ui.config.world.zones = zones().filter((item) => item.id !== zone.id);
  ui.config.world.nodes = nodes().filter((node) => !doomed.has(node.id));
  ui.config.world.edges = edges().filter(
    (edge) => !doomed.has(edge.from) && !doomed.has(edge.to),
  );
  ui.config.world.zone_edges = zoneEdges().filter(
    (edge) => edge.from_zone !== zone.id && edge.to_zone !== zone.id,
  );
  actions().forEach((action) => {
    if (Array.isArray(action.allowed_nodes)) {
      action.allowed_nodes = action.allowed_nodes.filter((id) => !doomed.has(id));
    }
  });
  ui.selectedZone = zones()[0].id;
  ui.selectedNode = "";
  markDirty("world");
  renderMap();
  renderNodeForm();
  renderActionGrid();
}

function addNode() {
  const id = `node_${Date.now().toString(36).slice(-4)}`;
  const zoneId = ui.selectedZone || defaultZoneId();
  const mate = nodesInZone(zoneId);
  nodes().push({
    id,
    name: "新地点",
    zone_id: zoneId,
    x: mate.length ? Math.min(...mate.map((item) => num(item.x))) + mate.length * 48 : 80,
    y: mate.length ? Math.min(...mate.map((item) => num(item.y))) + (mate.length % 2) * 32 : 80,
    color: "#8B7DD8",
    prompt: "请补充该地点的环境设定与氛围描述。",
    atmosphere: {
      calm: 0.5,
      intimacy: 0.5,
      visibility: 0.5,
      liveliness: 0.5,
      loneliness: 0.3,
      curiosity: 0.5,
    },
    preset_memories: [],
  });
  ui.selectedNode = id;
  markDirty("world");
  renderMap();
  renderNodeForm();
}

async function deleteNode() {
  if (!ui.selectedNode) {
    toast("请先选择一个地点");
    return;
  }
  const node = nodes().find((item) => item.id === ui.selectedNode);
  const ok = await confirmDialog({
    title: "确认删除该地点？",
    message: `将移除地点「${node ? node.name || node.id : ui.selectedNode}」及其关联路线与跨区出入口。`,
    confirmText: "确认删除",
    danger: true,
  });
  if (!ok) return;
  ui.config.world.nodes = nodes().filter((item) => item.id !== ui.selectedNode);
  ui.config.world.edges = edges().filter(
    (edge) => edge.from !== ui.selectedNode && edge.to !== ui.selectedNode,
  );
  ui.config.world.zone_edges = zoneEdges().filter(
    (edge) =>
      edge.from_node !== ui.selectedNode && edge.to_node !== ui.selectedNode,
  );
  actions().forEach((action) => {
    if (Array.isArray(action.allowed_nodes)) {
      action.allowed_nodes = action.allowed_nodes.filter(
        (item) => item !== ui.selectedNode,
      );
    }
  });
  ui.selectedNode = "";
  markDirty("world");
  renderMap();
  renderNodeForm();
  renderActionGrid();
}

function addEdge() {
  if (!ui.selectedNode) {
    toast("请先选择起点地点");
    return;
  }
  const zoneId = ui.selectedZone || defaultZoneId();
  const items = nodesInZone(zoneId)
    .filter((item) => item.id !== ui.selectedNode)
    .map((item) => ({
      id: item.id,
      name: item.name || item.id,
      desc: item.prompt || "",
    }));
  if (!items.length) {
    toast("当前区域内至少需要两处地点才能建立路线");
    return;
  }
  openPicker({
    title: "选择路线目标地点",
    hint: "同区域内部道路配置；如需连接其他区域，请使用「跨区连线…」。",
    items,
    multi: false,
    onConfirm: (chosen) => {
      const target = chosen[0];
      if (!target) return;
      edges().push({
        id: `e_${ui.selectedNode}_${target}`,
        from: ui.selectedNode,
        to: target,
        ticks: 1,
        bidirectional: true,
      });
      markDirty("world");
      renderMap();
      renderNodeForm();
    },
  });
}
