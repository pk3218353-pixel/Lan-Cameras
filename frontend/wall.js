/**
 * Unified Camera Wall: merge DVR channels, Tapo/Ezykam Wi-Fi cameras, and custom RTSP feeds on one screen.
 */

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

const wallState = {
  items: [],
  sources: { dvrs: [], cameras: [] },
  grid: "auto", // auto | 1x1 | 2x2 | 3x2 | 3x3 | 4x4
  prevGrid: "auto",
  streamQuality: "auto", // auto | sub | main
  fitMode: "contain",
  streaming: false,
  selectedItemId: null,
  ws: null,
  blobUrls: new Map(),
  fpsCounts: new Map(),
  fpsTimer: null,
  zoom: new Map(), // itemId -> { scale, tx, ty }
  active: false,
};

let _apiFetch = null;
let _showToast = null;
let _openCameraById = null;
let _activeDrag = null;

const screenEl = document.getElementById("cameraWallScreen");
const pickerModal = document.getElementById("wallPickerModal");
const pickerBackdrop = document.getElementById("wallPickerBackdrop");

export function initWallModule({ apiFetch, showToast, openCameraById }) {
  _apiFetch = apiFetch;
  _showToast = showToast;
  _openCameraById = openCameraById;

  document.getElementById("wallAddSourcesBtn").onclick = openWallPicker;
  document.getElementById("wallEmptyPickerBtn").onclick = openWallPicker;
  document.getElementById("wallAutoPopulateBtn").onclick = autoPopulateWall;
  document.getElementById("wallPickerCloseBtn").onclick = closeWallPicker;
  pickerBackdrop.onclick = closeWallPicker;

  const fsBtn = document.getElementById("wallFullscreenBtn");
  fsBtn.onclick = toggleWallFullscreen;
  document.addEventListener("fullscreenchange", () => {
    const isFs = document.fullscreenElement === screenEl;
    fsBtn.textContent = isFs ? "🗗 Exit Fullscreen" : "⛶ Fullscreen";
  });

  document.getElementById("wallToggleStreamBtn").onclick = () => {
    if (wallState.streaming) {
      stopWallStreams();
      wallState.streaming = false;
    } else {
      wallState.streaming = true;
    }
    renderWall();
  };

  document.querySelectorAll("[data-wall-grid]").forEach((btn) => {
    btn.onclick = () => {
      if (wallState.grid !== "1x1") wallState.prevGrid = wallState.grid;
      wallState.grid = btn.dataset.wallGrid;
      renderWall();
    };
  });

  const qSel = document.getElementById("wallQualitySelect");
  qSel.onchange = () => {
    wallState.streamQuality = qSel.value;
    if (wallState.streaming) renderWall();
  };

  const fitSel = document.getElementById("wallFitSelect");
  fitSel.onchange = () => {
    wallState.fitMode = fitSel.value;
    const g = document.getElementById("wallGrid");
    g.classList.remove("fit-contain", "fit-cover", "fit-fill");
    g.classList.add(`fit-${wallState.fitMode}`);
  };

  document.addEventListener("keydown", handleWallKeydown);
  window.addEventListener("mousemove", (e) => {
    if (!_activeDrag) return;
    const { itemId, startX, startY, originTx, originTy } = _activeDrag;
    const z = getZoom(itemId);
    const clamped = clampPan(itemId, z.scale, originTx + (e.clientX - startX), originTy + (e.clientY - startY));
    wallState.zoom.set(itemId, { scale: z.scale, ...clamped });
    applyZoomTransform(itemId);
  });
  window.addEventListener("mouseup", () => {
    if (!_activeDrag) return;
    _activeDrag.box.classList.remove("panning");
    _activeDrag = null;
  });
}

function toggleWallFullscreen() {
  if (document.fullscreenElement === screenEl) {
    document.exitFullscreen?.();
  } else {
    screenEl.requestFullscreen?.().catch((err) => _showToast(`Fullscreen unavailable: ${err.message}`));
  }
}

function handleWallKeydown(e) {
  if (!wallState.active || !pickerModal.classList.contains("hidden")) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;

  if (e.key === "Escape" && wallState.grid === "1x1") {
    wallState.grid = wallState.prevGrid === "1x1" ? "auto" : wallState.prevGrid;
    renderWall();
  } else if (e.key === "f" || e.key === "F") {
    toggleWallFullscreen();
  } else if ((e.key === "+" || e.key === "=") && wallState.selectedItemId) {
    adjustZoom(wallState.selectedItemId, 0.4);
  } else if (e.key === "-" && wallState.selectedItemId) {
    adjustZoom(wallState.selectedItemId, -0.4);
  } else if (e.key === "0" && wallState.selectedItemId) {
    resetZoom(wallState.selectedItemId);
  } else if (/^[1-9]$/.test(e.key)) {
    const idx = Number(e.key) - 1;
    if (wallState.items[idx]) {
      toggleFocusItem(wallState.items[idx].id);
    }
  }
}

export async function refreshWallCount() {
  try {
    wallState.items = await _apiFetch("/api/plugins/wall/items");
    document.getElementById("navWallCount").textContent = wallState.items.length;
  } catch {}
}

export async function enterWallView() {
  wallState.active = true;
  await refreshWallCount();
  if (wallState.items.length > 0) {
    wallState.streaming = true;
  }
  renderWall();
}

export function leaveWallView() {
  wallState.active = false;
  stopWallStreams();
  wallState.streaming = false;
}

export function stopWallStreams() {
  if (wallState.ws) {
    try {
      wallState.ws.onclose = null;
      wallState.ws.close();
    } catch {}
    wallState.ws = null;
  }
  if (wallState.fpsTimer) {
    clearInterval(wallState.fpsTimer);
    wallState.fpsTimer = null;
  }
  wallState.fpsCounts.clear();
  for (const url of wallState.blobUrls.values()) {
    URL.revokeObjectURL(url);
  }
  wallState.blobUrls.clear();
}

function resolveEffectiveGrid(count) {
  if (wallState.grid !== "auto") return wallState.grid;
  if (count <= 1) return "1x1";
  if (count <= 4) return "2x2";
  if (count <= 6) return "3x2";
  if (count <= 9) return "3x3";
  return "4x4";
}

function getGridMaxTiles(effectiveGrid) {
  if (effectiveGrid === "1x1") return 1;
  if (effectiveGrid === "2x2") return 4;
  if (effectiveGrid === "3x2") return 6;
  if (effectiveGrid === "3x3") return 9;
  return 16;
}

function resolveEffectiveStream(effectiveGrid) {
  if (wallState.streamQuality === "auto") {
    return effectiveGrid === "1x1" ? "main" : "sub";
  }
  return wallState.streamQuality;
}

function toggleFocusItem(itemId) {
  if (wallState.grid === "1x1" && wallState.selectedItemId === itemId) {
    wallState.grid = wallState.prevGrid === "1x1" ? "auto" : wallState.prevGrid;
  } else {
    if (wallState.grid !== "1x1") wallState.prevGrid = wallState.grid;
    wallState.selectedItemId = itemId;
    wallState.grid = "1x1";
  }
  wallState.streaming = true;
  renderWall();
}

function getZoom(itemId) {
  return wallState.zoom.get(itemId) || { scale: 1, tx: 0, ty: 0 };
}

function clampPan(itemId, scale, tx, ty) {
  if (scale <= 1.01) return { tx: 0, ty: 0 };
  const box = document.querySelector(`.dvr-tile[data-wall-id="${itemId}"] .dvr-tile-video`);
  if (!box) return { tx, ty };
  const maxX = ((scale - 1) * box.clientWidth) / 2;
  const maxY = ((scale - 1) * box.clientHeight) / 2;
  return {
    tx: Math.max(-maxX, Math.min(maxX, tx)),
    ty: Math.max(-maxY, Math.min(maxY, ty)),
  };
}

function applyZoomTransform(itemId) {
  const tile = document.querySelector(`.dvr-tile[data-wall-id="${itemId}"]`);
  if (!tile) return;
  const img = tile.querySelector("img.dvr-stream-img");
  const box = tile.querySelector(".dvr-tile-video");
  const label = tile.querySelector(".dvr-zoom-label");
  const resetBtn = tile.querySelector("[data-wzoom-reset]");
  const z = getZoom(itemId);

  if (img) img.style.transform = `translate(${z.tx}px, ${z.ty}px) scale(${z.scale})`;
  if (box) box.classList.toggle("can-pan", z.scale > 1.01);
  if (label) label.textContent = `${z.scale.toFixed(1)}×`;
  if (resetBtn) resetBtn.classList.toggle("hidden", z.scale <= 1.01);
}

function adjustZoom(itemId, delta) {
  const prev = getZoom(itemId);
  const nextScale = Math.max(1, Math.min(5, Math.round((prev.scale + delta) * 100) / 100));
  const clamped = clampPan(itemId, nextScale, prev.tx, prev.ty);
  wallState.zoom.set(itemId, { scale: nextScale, ...clamped });
  applyZoomTransform(itemId);
}

function resetZoom(itemId) {
  wallState.zoom.set(itemId, { scale: 1, tx: 0, ty: 0 });
  applyZoomTransform(itemId);
}

function renderWall() {
  stopWallStreams();
  document.getElementById("navWallCount").textContent = wallState.items.length;

  document.querySelectorAll("[data-wall-grid]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.wallGrid === wallState.grid);
  });

  const toggleBtn = document.getElementById("wallToggleStreamBtn");
  toggleBtn.textContent = wallState.streaming ? "⏹ Stop Wall" : "▶ Start Wall";
  toggleBtn.className = `btn ${wallState.streaming ? "btn-danger" : "btn-primary"}`;

  const emptyEl = document.getElementById("wallEmptyState");
  const gridEl = document.getElementById("wallGrid");

  if (!wallState.items.length) {
    emptyEl.classList.remove("hidden");
    gridEl.classList.add("hidden");
    return;
  }

  emptyEl.classList.add("hidden");
  gridEl.classList.remove("hidden");

  const effectiveGrid = resolveEffectiveGrid(wallState.items.length);
  gridEl.className = `dvr-grid grid-${effectiveGrid} fit-${wallState.fitMode} wall-grid-host`;

  let visibleItems;
  if (effectiveGrid === "1x1") {
    visibleItems = [wallState.items.find((i) => i.id === wallState.selectedItemId) || wallState.items[0]];
    wallState.selectedItemId = visibleItems[0].id;
  } else {
    visibleItems = wallState.items.slice(0, getGridMaxTiles(effectiveGrid));
  }

  const quality = resolveEffectiveStream(effectiveGrid);

  gridEl.innerHTML = visibleItems
    .map((item, idx) => {
      const z = getZoom(item.id);
      const badge =
        item.source_type === "dvr_channel"
          ? `DVR CH${item.channel}`
          : item.source_type === "wifi_camera"
          ? "Wi-Fi Cam"
          : "RTSP";
      const snapUrl = `/api/plugins/wall/items/${encodeURIComponent(item.id)}/snapshot.jpg?stream=${quality}&t=${Date.now()}`;

      return `
        <div class="dvr-tile" data-wall-id="${esc(item.id)}" data-slot="${idx}">
          <div class="dvr-tile-header">
            <span class="dvr-tile-title">
              <span class="dvr-live-dot"></span>
              <strong>${esc(item.label)}</strong>
              <span class="mini-tag">${esc(badge)}</span>
              <span class="dvr-fps-badge">${wallState.streaming ? "…" : "Idle"}</span>
            </span>
            <div class="dvr-tile-actions">
              <button class="tile-btn" data-wzoom-out="${esc(item.id)}" title="Zoom Out">−</button>
              <span class="dvr-zoom-label mono" style="font-size:0.72rem; min-width:30px; text-align:center;">${z.scale.toFixed(1)}×</span>
              <button class="tile-btn" data-wzoom-in="${esc(item.id)}" title="Zoom In">+</button>
              <button class="tile-btn ${z.scale <= 1.01 ? "hidden" : ""}" data-wzoom-reset="${esc(item.id)}" title="Reset Zoom">1:1</button>
              <button class="tile-btn" data-wmove="${esc(item.id)}:-1" title="Move Left">◀</button>
              <button class="tile-btn" data-wmove="${esc(item.id)}:1" title="Move Right">▶</button>
              <a class="tile-btn" href="${esc(snapUrl)}" download="wall-${esc(item.id)}.jpg" title="Snapshot">📷</a>
              <button class="tile-btn" data-wfocus="${esc(item.id)}" title="${effectiveGrid === "1x1" ? "Back to Wall" : "Expand 1×1"}">${effectiveGrid === "1x1" ? "⊞" : "⛶"}</button>
              <button class="tile-btn" data-wremove="${esc(item.id)}" title="Remove from Wall">✕</button>
            </div>
          </div>
          <div class="dvr-tile-video ${z.scale > 1.01 ? "can-pan" : ""}" data-wvideo="${esc(item.id)}">
            ${
              wallState.streaming
                ? `<img class="dvr-stream-img" alt="${esc(item.label)}" />
                   <div class="dvr-tile-overlay">Connecting to ${esc(item.label)} (${quality})…</div>
                   <div class="dvr-tile-hint">${effectiveGrid === "1x1" ? "Double-click: Back to wall • Scroll: Zoom • Drag: Pan" : "Double-click: Expand 1×1 • Scroll: Zoom"}</div>`
                : `<div class="dvr-tile-idle">
                     <div>${esc(item.label)} (${esc(badge)})</div>
                     <button class="btn" data-wsnap-one="${esc(item.id)}">▶ Preview Snapshot</button>
                   </div>`
            }
          </div>
        </div>
      `;
    })
    .join("");

  visibleItems.forEach((item) => applyZoomTransform(item.id));

  gridEl.querySelectorAll("[data-wzoom-in]").forEach((b) => {
    b.onclick = (e) => { e.stopPropagation(); adjustZoom(b.dataset.wzoomIn, 0.5); };
  });
  gridEl.querySelectorAll("[data-wzoom-out]").forEach((b) => {
    b.onclick = (e) => { e.stopPropagation(); adjustZoom(b.dataset.wzoomOut, -0.5); };
  });
  gridEl.querySelectorAll("[data-wzoom-reset]").forEach((b) => {
    b.onclick = (e) => { e.stopPropagation(); resetZoom(b.dataset.wzoomReset); };
  });
  gridEl.querySelectorAll("[data-wfocus]").forEach((b) => {
    b.onclick = (e) => { e.stopPropagation(); toggleFocusItem(b.dataset.wfocus); };
  });
  gridEl.querySelectorAll("[data-wremove]").forEach((b) => {
    b.onclick = async (e) => {
      e.stopPropagation();
      const id = b.dataset.wremove;
      wallState.items = wallState.items.filter((i) => i.id !== id);
      await saveWallOrder();
      renderWall();
    };
  });
  gridEl.querySelectorAll("[data-wmove]").forEach((b) => {
    b.onclick = async (e) => {
      e.stopPropagation();
      const [id, dirStr] = b.dataset.wmove.split(":");
      const idx = wallState.items.findIndex((i) => i.id === id);
      const target = idx + Number(dirStr);
      if (idx < 0 || target < 0 || target >= wallState.items.length) return;
      const copy = [...wallState.items];
      [copy[idx], copy[target]] = [copy[target], copy[idx]];
      wallState.items = copy;
      await saveWallOrder();
      renderWall();
    };
  });

  gridEl.querySelectorAll("[data-wvideo]").forEach((box) => {
    const itemId = box.dataset.wvideo;
    box.ondblclick = () => toggleFocusItem(itemId);
    box.onwheel = (e) => {
      e.preventDefault();
      wallState.selectedItemId = itemId;
      adjustZoom(itemId, e.deltaY < 0 ? 0.35 : -0.35);
    };
    box.onmousedown = (e) => {
      const z = getZoom(itemId);
      if (z.scale <= 1.01 || e.button !== 0) return;
      _activeDrag = { itemId, box, startX: e.clientX, startY: e.clientY, originTx: z.tx, originTy: z.ty };
      box.classList.add("panning");
    };
  });

  gridEl.querySelectorAll("[data-wsnap-one]").forEach((b) => {
    b.onclick = () => {
      const id = b.dataset.wsnapOne;
      const box = b.closest(".dvr-tile-video");
      box.innerHTML = `<img class="dvr-stream-img" src="/api/plugins/wall/items/${encodeURIComponent(id)}/snapshot.jpg?stream=sub&t=${Date.now()}" alt="Snapshot" />`;
    };
  });

  if (wallState.streaming && visibleItems.length) {
    connectWallSocket(visibleItems, effectiveGrid);
  }
}

async function saveWallOrder() {
  try {
    wallState.items = await _apiFetch("/api/plugins/wall/items", {
      method: "PUT",
      body: JSON.stringify({ items: wallState.items }),
    });
  } catch (err) {
    _showToast(`Could not save wall: ${err.message}`);
  }
}

function connectWallSocket(visibleItems, effectiveGrid) {
  const stream = resolveEffectiveStream(effectiveGrid);
  const fps = effectiveGrid === "1x1" ? 15 : effectiveGrid === "2x2" ? 12 : effectiveGrid === "3x2" ? 10 : 7;
  const width = effectiveGrid === "1x1" ? 1280 : effectiveGrid === "2x2" ? 800 : 640;

  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const idsCsv = encodeURIComponent(visibleItems.map((i) => i.id).join(","));
  const ws = new WebSocket(`${proto}//${location.host}/api/plugins/wall/ws?item_ids=${idsCsv}&stream=${stream}&fps=${fps}&width=${width}`);
  ws.binaryType = "arraybuffer";
  wallState.ws = ws;

  wallState.fpsTimer = setInterval(() => {
    visibleItems.forEach((item) => {
      const count = wallState.fpsCounts.get(item.id) || 0;
      wallState.fpsCounts.set(item.id, 0);
      const tile = document.querySelector(`.dvr-tile[data-wall-id="${item.id}"]`);
      if (tile) {
        const badge = tile.querySelector(".dvr-fps-badge");
        const dot = tile.querySelector(".dvr-live-dot");
        if (badge) badge.textContent = count > 0 ? `${count} fps` : "…";
        if (dot) dot.classList.toggle("live", count > 0);
      }
    });
  }, 1000);

  ws.onmessage = (event) => {
    if (typeof event.data === "string") {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "slot_error") {
          const tile = document.querySelector(`.dvr-tile[data-wall-id="${msg.item_id}"]`);
          const overlay = tile?.querySelector(".dvr-tile-overlay");
          if (overlay) {
            overlay.textContent = msg.error;
            overlay.classList.remove("hidden");
          }
        }
      } catch {}
      return;
    }

    const buf = new Uint8Array(event.data);
    if (buf.length < 4) return;
    const slot = buf[0];
    const item = visibleItems[slot];
    if (!item) return;

    const blob = new Blob([buf.subarray(1)], { type: "image/jpeg" });
    const nextUrl = URL.createObjectURL(blob);
    const tile = document.querySelector(`.dvr-tile[data-wall-id="${item.id}"]`);
    const img = tile?.querySelector("img.dvr-stream-img");
    if (!img) {
      URL.revokeObjectURL(nextUrl);
      return;
    }

    const prevUrl = wallState.blobUrls.get(item.id);
    wallState.blobUrls.set(item.id, nextUrl);
    img.classList.remove("hidden");
    tile.querySelector(".dvr-tile-overlay")?.classList.add("hidden");
    img.onload = () => {
      if (prevUrl && prevUrl !== nextUrl) URL.revokeObjectURL(prevUrl);
    };
    img.src = nextUrl;
    wallState.fpsCounts.set(item.id, (wallState.fpsCounts.get(item.id) || 0) + 1);
  };
}

async function autoPopulateWall() {
  try {
    const sources = await _apiFetch("/api/plugins/wall/sources");
    const items = [];
    for (const dvr of sources.dvrs) {
      for (const ch of dvr.channels) {
        if (ch.active === true || (ch.active === null && ch.channel <= 4)) {
          items.push({
            source_type: "dvr_channel",
            device_id: dvr.device_id,
            channel: ch.channel,
            label: `${ch.name}`,
          });
        }
      }
    }
    for (const cam of sources.cameras) {
      items.push({
        source_type: "wifi_camera",
        device_id: cam.device_id,
        label: cam.display_name,
      });
    }
    if (!items.length) {
      _showToast("No DVRs or Wi-Fi cameras found yet. Run a LAN Scan first.");
      return;
    }
    wallState.items = await _apiFetch("/api/plugins/wall/items", {
      method: "PUT",
      body: JSON.stringify({ items }),
    });
    wallState.streaming = true;
    renderWall();
    _showToast(`Added ${wallState.items.length} camera(s) to the wall!`);
  } catch (err) {
    _showToast(`Auto-add failed: ${err.message}`);
  }
}

async function openWallPicker() {
  pickerModal.classList.remove("hidden");
  pickerBackdrop.classList.remove("hidden");
  const body = document.getElementById("wallPickerBody");
  body.innerHTML = `<div class="sub-line">Loading LAN camera sources…</div>`;

  try {
    wallState.sources = await _apiFetch("/api/plugins/wall/sources");
    renderWallPicker();
  } catch (err) {
    body.innerHTML = `<div class="sub-line">Error loading sources: ${esc(err.message)}</div>`;
  }
}

function closeWallPicker() {
  pickerModal.classList.add("hidden");
  pickerBackdrop.classList.add("hidden");
}

function renderWallPicker() {
  const body = document.getElementById("wallPickerBody");
  const { dvrs, cameras } = wallState.sources;
  const current = wallState.items;

  const isDvrChSelected = (devId, ch) =>
    current.some((i) => i.source_type === "dvr_channel" && i.device_id === devId && i.channel === ch);
  const isCamSelected = (devId) =>
    current.some((i) => i.source_type === "wifi_camera" && i.device_id === devId);

  const dvrHtml = dvrs.length
    ? dvrs
        .map(
          (dvr) => `
      <div class="source-group">
        <div class="source-group-header">
          <div>
            <strong>📼 ${esc(dvr.display_name)}</strong>
            <span class="sub-line mono">(${esc(dvr.ip)})</span>
          </div>
          <span class="mini-tag">${dvr.configured ? "Auth Saved" : "Needs Setup"}</span>
        </div>
        <div class="source-check-grid">
          ${dvr.channels
            .map((c) => {
              const checked = isDvrChSelected(dvr.device_id, c.channel) ? "checked" : "";
              const statusBadge =
                c.active === true ? `<span class="mini-tag">${esc(c.codec || "OK")}</span>` : c.active === false ? `<span class="sub-line">Off</span>` : "";
              return `
                <label class="source-check-item">
                  <span>
                    <input type="checkbox" data-pick-dvr="${esc(dvr.device_id)}:${c.channel}" data-pick-label="${esc(c.name)}" ${checked} />
                    CH${c.channel}: ${esc(c.name)}
                  </span>
                  ${statusBadge}
                </label>
              `;
            })
            .join("")}
        </div>
      </div>`
        )
        .join("")
    : `<div class="source-group"><div class="sub-line">No DVRs detected on LAN yet.</div></div>`;

  const camHtml = cameras.length
    ? `
      <div class="source-group">
        <div class="source-group-header">
          <strong>📷 Wi-Fi / IP Cameras on LAN</strong>
          <span class="sub-line">Configure credentials if a camera shows "Needs Setup"</span>
        </div>
        <div class="source-check-grid">
          ${cameras
            .map((cam) => {
              const checked = isCamSelected(cam.device_id) ? "checked" : "";
              return `
                <div class="source-check-item">
                  <label style="display:flex; align-items:center; gap:7px; cursor:pointer; flex:1;">
                    <input type="checkbox" data-pick-cam="${esc(cam.device_id)}" data-pick-label="${esc(cam.display_name)}" ${checked} />
                    <span>
                      <strong>${esc(cam.display_name)}</strong>
                      <div class="sub-line mono">${esc(cam.ip)} • ${esc(cam.profile_id)}</div>
                    </span>
                  </label>
                  <button type="button" class="tile-btn" data-cfg-cam="${esc(cam.device_id)}">${cam.configured ? "⚙" : "Setup"}</button>
                </div>
              `;
            })
            .join("")}
        </div>
      </div>`
    : `<div class="source-group"><div class="sub-line">No Wi-Fi cameras detected yet (you can still add a custom RTSP URL below).</div></div>`;

  const customItems = current.filter((i) => i.source_type === "custom_rtsp");
  const customHtml = `
    <div class="source-group">
      <div class="source-group-header">
        <strong>🔗 Custom RTSP Stream (Any IP Camera / Subnet)</strong>
      </div>
      <div class="dvr-form-grid">
        <div class="form-field">
          <label for="customWallLabel">Camera Label</label>
          <input id="customWallLabel" class="text-input" placeholder="e.g. Tapo Garden Cam" />
        </div>
        <div class="form-field">
          <label for="customWallMain">RTSP URL (Main / HD)</label>
          <input id="customWallMain" class="text-input mono" placeholder="rtsp://user:pass@192.168.29.x:554/stream1" />
        </div>
        <div class="form-field">
          <label for="customWallSub">RTSP Sub URL (optional)</label>
          <input id="customWallSub" class="text-input mono" placeholder="rtsp://user:pass@192.168.29.x:554/stream2" />
        </div>
      </div>
      <button type="button" id="addCustomRtspBtn" class="btn">+ Add Custom RTSP Camera</button>
      ${
        customItems.length
          ? `<div class="chip-list" style="margin-top:10px;">
               ${customItems.map((ci) => `<span class="port-chip">${esc(ci.label)} (${esc(ci.main_url_redacted || "RTSP")})</span>`).join("")}
             </div>`
          : ""
      }
    </div>
  `;

  body.innerHTML = `
    ${dvrHtml}
    ${camHtml}
    ${customHtml}
    <div style="display:flex; justify-content:flex-end; gap:10px; margin-top:10px;">
      <button type="button" id="applyWallSelectionBtn" class="btn btn-primary">Apply &amp; Start Merged Wall</button>
    </div>
  `;

  body.querySelectorAll("[data-cfg-cam]").forEach((btn) => {
    btn.onclick = () => {
      closeWallPicker();
      if (_openCameraById) _openCameraById(btn.dataset.cfgCam);
    };
  });

  document.getElementById("addCustomRtspBtn").onclick = async () => {
    const label = document.getElementById("customWallLabel").value.trim() || "Custom RTSP Cam";
    const mainUrl = document.getElementById("customWallMain").value.trim();
    const subUrl = document.getElementById("customWallSub").value.trim() || mainUrl;
    if (!mainUrl.startsWith("rtsp://")) {
      _showToast("RTSP URL must start with rtsp://");
      return;
    }
    wallState.items.push({
      source_type: "custom_rtsp",
      label,
      main_url: mainUrl,
      sub_url: subUrl,
      enabled: true,
    });
    await saveWallOrder();
    _showToast(`Added "${label}"!`);
    renderWallPicker();
  };

  document.getElementById("applyWallSelectionBtn").onclick = async () => {
    const nextItems = [];
    // Keep existing items order if still checked, then append newly checked items
    const selectedDvr = new Map();
    body.querySelectorAll("[data-pick-dvr]:checked").forEach((cb) => {
      selectedDvr.set(cb.dataset.pickDvr, cb.dataset.pickLabel);
    });
    const selectedCams = new Map();
    body.querySelectorAll("[data-pick-cam]:checked").forEach((cb) => {
      selectedCams.set(cb.dataset.pickCam, cb.dataset.pickLabel);
    });

    for (const existing of wallState.items) {
      if (existing.source_type === "dvr_channel") {
        const key = `${existing.device_id}:${existing.channel}`;
        if (selectedDvr.has(key)) {
          nextItems.push(existing);
          selectedDvr.delete(key);
        }
      } else if (existing.source_type === "wifi_camera") {
        if (selectedCams.has(existing.device_id)) {
          nextItems.push(existing);
          selectedCams.delete(existing.device_id);
        }
      } else {
        nextItems.push(existing);
      }
    }

    for (const [key, label] of selectedDvr.entries()) {
      const [device_id, chStr] = key.split(":");
      nextItems.push({
        source_type: "dvr_channel",
        device_id,
        channel: Number(chStr),
        label,
        enabled: true,
      });
    }

    for (const [device_id, label] of selectedCams.entries()) {
      nextItems.push({
        source_type: "wifi_camera",
        device_id,
        label,
        enabled: true,
      });
    }

    wallState.items = nextItems;
    await saveWallOrder();
    wallState.streaming = true;
    closeWallPicker();
    renderWall();
    _showToast(`Camera Wall updated (${wallState.items.length} camera(s))!`);
  };
}
