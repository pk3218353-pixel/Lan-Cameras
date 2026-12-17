/**
 * Dedicated DVR / NVR Live View & Configuration module for LAN Lens.
 * Uses a single multiplexed WebSocket stream so 5-16 cameras play simultaneously
 * without hitting the browser's 6-connection-per-origin HTTP/1.1 limit.
 */

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

const dvrState = {
  device: null,
  profiles: [],
  config: null,
  probeResult: null,
  grid: "auto", // auto | 1x1 | 2x2 | 3x2 | 3x3 | 4x4
  prevGrid: "auto",
  streamQuality: "auto", // auto | sub | main
  fitMode: "contain", // contain | cover | fill
  streaming: false,
  selectedChannel: 1,
  setupOpen: true,
  ws: null,
  blobUrls: new Map(), // channel -> current objectURL
  fpsCounts: new Map(), // channel -> frame count in current 1s window
  fpsTimer: null,
  zoom: new Map(), // channel -> { scale, tx, ty }
};

let _apiFetch = null;
let _showToast = null;
let _activeDrag = null; // { ch, box, startX, startY, originTx, originTy }

const modal = document.getElementById("dvrModal");
const backdrop = document.getElementById("dvrModalBackdrop");

export function initDvrModule({ apiFetch, showToast }) {
  _apiFetch = apiFetch;
  _showToast = showToast;
  document.getElementById("dvrCloseBtn").onclick = closeDvrModal;
  backdrop.onclick = closeDvrModal;

  const fsBtn = document.getElementById("dvrFullscreenBtn");
  fsBtn.onclick = toggleModalFullscreen;
  document.addEventListener("fullscreenchange", () => {
    const isFs = document.fullscreenElement === modal;
    fsBtn.textContent = isFs ? "🗗 Exit Fullscreen" : "⛶ Fullscreen";
  });

  document.addEventListener("keydown", handleDvrKeydown);
  window.addEventListener("mousemove", (e) => {
    if (!_activeDrag) return;
    const { ch, startX, startY, originTx, originTy } = _activeDrag;
    const z = getZoomState(ch);
    const clamped = clampPan(ch, z.scale, originTx + (e.clientX - startX), originTy + (e.clientY - startY));
    dvrState.zoom.set(ch, { scale: z.scale, ...clamped });
    applyZoomTransform(ch);
  });
  window.addEventListener("mouseup", () => {
    if (!_activeDrag) return;
    _activeDrag.box.classList.remove("panning");
    _activeDrag = null;
  });
}

function toggleModalFullscreen() {
  if (document.fullscreenElement === modal) {
    document.exitFullscreen?.();
  } else {
    modal.requestFullscreen?.().catch((err) => {
      _showToast(`Fullscreen unavailable: ${err.message}`);
    });
  }
}

function handleDvrKeydown(e) {
  if (modal.classList.contains("hidden")) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;

  if (e.key === "Escape") {
    if (document.fullscreenElement === modal) return;
    if (dvrState.grid === "1x1") {
      dvrState.grid = dvrState.prevGrid === "1x1" ? "auto" : dvrState.prevGrid;
      renderDvrModal();
    } else {
      closeDvrModal();
    }
  } else if (e.key === "f" || e.key === "F") {
    toggleModalFullscreen();
  } else if (e.key === "+" || e.key === "=") {
    adjustZoom(dvrState.selectedChannel, 0.4);
  } else if (e.key === "-") {
    adjustZoom(dvrState.selectedChannel, -0.4);
  } else if (e.key === "0") {
    resetZoom(dvrState.selectedChannel);
  } else if (/^[1-9]$/.test(e.key)) {
    const ch = Number(e.key);
    const channels = getChannelList().filter((c) => c.active);
    if (channels.some((c) => c.channel === ch)) {
      toggleFocusChannel(ch);
    }
  }
}

export async function openDvrModal(device) {
  dvrState.device = device;
  dvrState.streaming = false;
  dvrState.selectedChannel = 1;
  dvrState.grid = "auto";
  dvrState.prevGrid = "auto";
  dvrState.zoom.clear();

  modal.classList.remove("hidden");
  backdrop.classList.remove("hidden");

  document.getElementById("dvrModalTitle").textContent = `${device.display_name} — DVR Live View`;
  document.getElementById("dvrModalSub").textContent = `${device.ip}${device.vendor ? " • " + device.vendor : ""}`;

  try {
    const [profiles, config] = await Promise.all([
      _apiFetch("/api/plugins/dvr/profiles"),
      _apiFetch(`/api/plugins/dvr/${encodeURIComponent(device.id)}/config`),
    ]);
    dvrState.profiles = profiles;
    dvrState.config = config;
    dvrState.probeResult = config.last_probe || null;
    dvrState.setupOpen = !config.has_password;
    if (config.has_password && dvrState.probeResult?.active_channels > 0) {
      dvrState.streaming = true;
    }
    renderDvrModal();
  } catch (err) {
    _showToast(`Failed to load DVR config: ${err.message}`);
  }
}

export function closeDvrModal() {
  stopAllStreams();
  dvrState.streaming = false;
  if (document.fullscreenElement === modal) {
    document.exitFullscreen?.();
  }
  modal.classList.add("hidden");
  backdrop.classList.add("hidden");
}

function stopAllStreams() {
  if (dvrState.ws) {
    try {
      dvrState.ws.onclose = null;
      dvrState.ws.close();
    } catch {}
    dvrState.ws = null;
  }
  if (dvrState.fpsTimer) {
    clearInterval(dvrState.fpsTimer);
    dvrState.fpsTimer = null;
  }
  dvrState.fpsCounts.clear();
  for (const url of dvrState.blobUrls.values()) {
    URL.revokeObjectURL(url);
  }
  dvrState.blobUrls.clear();
}

function getChannelList() {
  const count = Number(dvrState.config?.channel_count || 8);
  const probed = dvrState.probeResult?.channels || [];
  const probedMap = new Map(probed.map((c) => [c.channel, c]));
  const names = dvrState.config?.channel_names || {};

  const list = [];
  for (let ch = 1; ch <= count; ch++) {
    const p = probedMap.get(ch);
    list.push({
      channel: ch,
      name: names[String(ch)] || p?.name || `Camera ${ch}`,
      active: p ? p.active : true,
      probed: Boolean(p),
      codec: p?.codec || null,
      status_code: p?.status_code || null,
      error: p?.error || null,
    });
  }
  return list;
}

function resolveEffectiveGrid(activeCount) {
  if (dvrState.grid !== "auto") return dvrState.grid;
  if (activeCount <= 1) return "1x1";
  if (activeCount <= 4) return "2x2";
  if (activeCount <= 6) return "3x2";
  if (activeCount <= 9) return "3x3";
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
  if (dvrState.streamQuality === "auto") {
    return effectiveGrid === "1x1" ? "main" : "sub";
  }
  return dvrState.streamQuality;
}

function toggleFocusChannel(ch) {
  if (dvrState.grid === "1x1" && dvrState.selectedChannel === ch) {
    dvrState.grid = dvrState.prevGrid === "1x1" ? "auto" : dvrState.prevGrid;
  } else {
    if (dvrState.grid !== "1x1") {
      dvrState.prevGrid = dvrState.grid;
    }
    dvrState.selectedChannel = ch;
    dvrState.grid = "1x1";
  }
  dvrState.streaming = true;
  renderDvrModal();
}

function getZoomState(ch) {
  return dvrState.zoom.get(ch) || { scale: 1, tx: 0, ty: 0 };
}

function applyZoomTransform(ch) {
  const tile = document.querySelector(`.dvr-tile[data-ch="${ch}"]`);
  if (!tile) return;
  const img = tile.querySelector("img.dvr-stream-img");
  const videoBox = tile.querySelector(".dvr-tile-video");
  const label = tile.querySelector(".dvr-zoom-label");
  const resetBtn = tile.querySelector("[data-zoom-reset]");
  const z = getZoomState(ch);

  if (img) {
    img.style.transform = `translate(${z.tx}px, ${z.ty}px) scale(${z.scale})`;
  }
  if (videoBox) {
    videoBox.classList.toggle("can-pan", z.scale > 1.01);
  }
  if (label) {
    label.textContent = `${z.scale.toFixed(1)}×`;
  }
  if (resetBtn) {
    resetBtn.classList.toggle("hidden", z.scale <= 1.01);
  }
}

function clampPan(ch, scale, tx, ty) {
  if (scale <= 1.01) return { tx: 0, ty: 0 };
  const tile = document.querySelector(`.dvr-tile[data-ch="${ch}"] .dvr-tile-video`);
  if (!tile) return { tx, ty };
  const maxX = ((scale - 1) * tile.clientWidth) / 2;
  const maxY = ((scale - 1) * tile.clientHeight) / 2;
  return {
    tx: Math.max(-maxX, Math.min(maxX, tx)),
    ty: Math.max(-maxY, Math.min(maxY, ty)),
  };
}

function adjustZoom(ch, delta) {
  const prev = getZoomState(ch);
  const nextScale = Math.max(1, Math.min(5, Math.round((prev.scale + delta) * 100) / 100));
  const clamped = clampPan(ch, nextScale, prev.tx, prev.ty);
  dvrState.zoom.set(ch, { scale: nextScale, ...clamped });
  applyZoomTransform(ch);
}

function resetZoom(ch) {
  dvrState.zoom.set(ch, { scale: 1, tx: 0, ty: 0 });
  applyZoomTransform(ch);
}

function buildSnapshotUrl(channel, quality) {
  const devId = encodeURIComponent(dvrState.device.id);
  return `/api/plugins/dvr/${devId}/channels/${channel}/snapshot.jpg?stream=${quality}&t=${Date.now()}`;
}

function renderDvrModal() {
  if (!dvrState.device || !dvrState.config) return;
  const cfg = dvrState.config;
  const sysInfo = dvrState.probeResult?.system_info || {};
  const sysEntries = Object.entries(sysInfo).filter(([, v]) => v);

  const setupToggleBtn = document.getElementById("dvrToggleSetupBtn");
  setupToggleBtn.textContent = dvrState.setupOpen ? "Hide Setup" : "DVR Setup & Auth";
  setupToggleBtn.onclick = () => {
    dvrState.setupOpen = !dvrState.setupOpen;
    renderDvrModal();
  };

  const streamToggleBtn = document.getElementById("dvrToggleStreamBtn");
  streamToggleBtn.onclick = () => {
    if (dvrState.streaming) {
      stopAllStreams();
      dvrState.streaming = false;
    } else {
      dvrState.streaming = true;
    }
    renderGrid();
    renderDvrControlsState();
  };

  document.querySelectorAll("[data-dvr-grid]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.dvrGrid === dvrState.grid);
    btn.onclick = () => {
      if (dvrState.grid !== "1x1") dvrState.prevGrid = dvrState.grid;
      dvrState.grid = btn.dataset.dvrGrid;
      renderDvrModal();
    };
  });

  const qualitySel = document.getElementById("dvrQualitySelect");
  qualitySel.value = dvrState.streamQuality;
  qualitySel.onchange = () => {
    dvrState.streamQuality = qualitySel.value;
    if (dvrState.streaming) renderGrid();
  };

  const fitSel = document.getElementById("dvrFitSelect");
  fitSel.value = dvrState.fitMode;
  fitSel.onchange = () => {
    dvrState.fitMode = fitSel.value;
    const gridEl = document.getElementById("dvrGrid");
    gridEl.classList.remove("fit-contain", "fit-cover", "fit-fill");
    gridEl.classList.add(`fit-${dvrState.fitMode}`);
  };

  const setupPanel = document.getElementById("dvrSetupPanel");
  setupPanel.classList.toggle("hidden", !dvrState.setupOpen);

  const profileOpts = dvrState.profiles
    .map(
      (p) =>
        `<option value="${esc(p.id)}" ${cfg.profile_id === p.id ? "selected" : ""}>${esc(p.label)}</option>`
    )
    .join("");

  const activeForRename = getChannelList().filter((c) => c.active);
  const isCustom = cfg.profile_id === "custom";

  setupPanel.innerHTML = `
    <form id="dvrSetupForm" class="dvr-setup-form">
      <div class="dvr-form-grid">
        <div class="form-field">
          <label for="dvrProfile">DVR Brand / RTSP Profile</label>
          <select id="dvrProfile" class="select-input">${profileOpts}</select>
        </div>
        <div class="form-field">
          <label for="dvrUsername">DVR Username</label>
          <input id="dvrUsername" class="text-input" value="${esc(cfg.username || "admin")}" placeholder="admin (or blank if no auth)" />
        </div>
        <div class="form-field">
          <label for="dvrPassword">DVR Password</label>
          <input
            id="dvrPassword"
            type="password"
            class="text-input"
            placeholder="${cfg.has_password ? "Saved (leave blank to keep)" : "Enter DVR password"}"
          />
        </div>
        <div class="form-field">
          <label for="dvrChannels">Channels</label>
          <select id="dvrChannels" class="select-input">
            ${[4, 8, 16, 32]
              .map((n) => `<option value="${n}" ${Number(cfg.channel_count) === n ? "selected" : ""}>${n} Channels</option>`)
              .join("")}
          </select>
        </div>
        <div class="form-field">
          <label for="dvrRtspPort">RTSP Port</label>
          <input id="dvrRtspPort" type="number" class="text-input" value="${esc(cfg.rtsp_port || 554)}" />
        </div>
        <div class="form-field">
          <label for="dvrHttpPort">HTTP Port</label>
          <input id="dvrHttpPort" type="number" class="text-input" value="${esc(cfg.http_port || 80)}" />
        </div>
      </div>

      ${
        activeForRename.length
          ? `<div style="margin-top:8px;">
               <div class="sub-line" style="margin-bottom:6px;">Camera Labels</div>
               <div class="dvr-form-grid">
                 ${activeForRename
                   .map(
                     (c) => `
                   <div class="form-field" style="margin-bottom:4px;">
                     <label for="chName_${c.channel}">Channel ${c.channel}</label>
                     <input id="chName_${c.channel}" data-ch-name="${c.channel}" class="text-input" value="${esc(c.name)}" />
                   </div>`
                   )
                   .join("")}
               </div>
             </div>`
          : ""
      }

      <div id="dvrCustomTemplates" class="dvr-form-grid ${isCustom ? "" : "hidden"}">
        <div class="form-field">
          <label for="dvrCustomMain">Custom Main Stream RTSP Template</label>
          <input id="dvrCustomMain" class="text-input mono" value="${esc(cfg.custom_main_template || "")}" placeholder="rtsp://{auth}{ip}:{rtsp_port}/stream{ch}" />
        </div>
        <div class="form-field">
          <label for="dvrCustomSub">Custom Sub Stream RTSP Template</label>
          <input id="dvrCustomSub" class="text-input mono" value="${esc(cfg.custom_sub_template || "")}" placeholder="rtsp://{auth}{ip}:{rtsp_port}/stream{ch}_sub" />
        </div>
      </div>

      <div class="dvr-setup-actions">
        <button type="submit" id="dvrSaveProbeBtn" class="btn btn-primary">
          Save &amp; Test Channels
        </button>
        <span class="sub-line">Tip: Double-click any camera to expand/restore, scroll to zoom, drag to pan, press F for fullscreen.</span>
      </div>
    </form>

    ${
      sysEntries.length
        ? `<div class="dvr-sysinfo"><strong>DVR Info:</strong> ${sysEntries.map(([k, v]) => `${esc(k)}=<code>${esc(v)}</code>`).join(" • ")}</div>`
        : ""
    }
    ${renderProbeSummaryHtml()}
  `;

  document.getElementById("dvrProfile").onchange = (e) => {
    document.getElementById("dvrCustomTemplates").classList.toggle("hidden", e.target.value !== "custom");
  };

  document.getElementById("dvrSetupForm").onsubmit = async (e) => {
    e.preventDefault();
    const btn = document.getElementById("dvrSaveProbeBtn");
    btn.disabled = true;
    btn.textContent = "Saving & Probing RTSP…";

    const updatedNames = { ...(dvrState.config.channel_names || {}) };
    setupPanel.querySelectorAll("[data-ch-name]").forEach((inp) => {
      const val = inp.value.trim();
      if (val) updatedNames[inp.dataset.chName] = val;
    });

    const payload = {
      profile_id: document.getElementById("dvrProfile").value,
      username: document.getElementById("dvrUsername").value,
      password: document.getElementById("dvrPassword").value || null,
      keep_password: true,
      channel_count: Number(document.getElementById("dvrChannels").value),
      rtsp_port: Number(document.getElementById("dvrRtspPort").value) || 554,
      http_port: Number(document.getElementById("dvrHttpPort").value) || 80,
      channel_names: updatedNames,
      custom_main_template: document.getElementById("dvrCustomMain")?.value || null,
      custom_sub_template: document.getElementById("dvrCustomSub")?.value || null,
    };

    try {
      const devId = encodeURIComponent(dvrState.device.id);
      dvrState.config = await _apiFetch(`/api/plugins/dvr/${devId}/config`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      const probe = await _apiFetch(`/api/plugins/dvr/${devId}/probe`, { method: "POST" });
      dvrState.probeResult = probe;
      dvrState.config = await _apiFetch(`/api/plugins/dvr/${devId}/config`);

      if (probe.auth_error) {
        _showToast("DVR rejected credentials (401 Unauthorized) — check username/password.");
      } else if (probe.active_channels > 0) {
        _showToast(`Connected! ${probe.active_channels} active channel(s) found.`);
        dvrState.streaming = true;
        dvrState.setupOpen = false;
      } else {
        _showToast("No active RTSP channels responded. Check profile or port.");
      }
      renderDvrModal();
    } catch (err) {
      _showToast(`DVR probe failed: ${err.message}`);
      btn.disabled = false;
      btn.textContent = "Save & Test Channels";
    }
  };

  renderDvrControlsState();
  renderGrid();
}

function renderDvrControlsState() {
  const streamToggleBtn = document.getElementById("dvrToggleStreamBtn");
  streamToggleBtn.textContent = dvrState.streaming ? "⏹ Stop Live Grid" : "▶ Start Live Grid";
  streamToggleBtn.className = `btn ${dvrState.streaming ? "btn-danger" : "btn-primary"}`;
}

function renderProbeSummaryHtml() {
  const probe = dvrState.probeResult;
  if (!probe) return "";
  const badges = (probe.channels || [])
    .map((c) => {
      const cls = c.active ? "ok" : c.status_code === 401 ? "err" : "off";
      const statusText = c.active ? c.codec || "OK" : c.status_code === 401 ? "401 Auth" : "Empty";
      return `<span class="ch-probe-pill ${cls}">CH${c.channel}: ${esc(statusText)}</span>`;
    })
    .join("");
  return `<div class="dvr-probe-bar">${badges}</div>`;
}

function connectMultiplexSocket(channels, effectiveGrid) {
  const stream = resolveEffectiveStream(effectiveGrid);
  const fps = effectiveGrid === "1x1" ? 15 : effectiveGrid === "2x2" ? 12 : effectiveGrid === "3x2" ? 10 : 7;
  const width = effectiveGrid === "1x1" ? 1280 : effectiveGrid === "2x2" ? 800 : 640;

  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const devId = encodeURIComponent(dvrState.device.id);
  const chCsv = channels.map((c) => c.channel).join(",");
  const wsUrl = `${proto}//${location.host}/api/plugins/dvr/${devId}/ws?channels=${chCsv}&stream=${stream}&fps=${fps}&width=${width}`;

  const ws = new WebSocket(wsUrl);
  ws.binaryType = "arraybuffer";
  dvrState.ws = ws;

  dvrState.fpsTimer = setInterval(() => {
    channels.forEach((c) => {
      const count = dvrState.fpsCounts.get(c.channel) || 0;
      dvrState.fpsCounts.set(c.channel, 0);
      const tile = document.querySelector(`.dvr-tile[data-ch="${c.channel}"]`);
      if (tile) {
        const fpsBadge = tile.querySelector(".dvr-fps-badge");
        const dot = tile.querySelector(".dvr-live-dot");
        if (fpsBadge) fpsBadge.textContent = count > 0 ? `${count} fps` : "…";
        if (dot) dot.classList.toggle("live", count > 0);
      }
    });
  }, 1000);

  ws.onmessage = (event) => {
    if (typeof event.data === "string") {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "channel_error") {
          const tile = document.querySelector(`.dvr-tile[data-ch="${msg.channel}"]`);
          const overlay = tile?.querySelector(".dvr-tile-overlay");
          if (overlay) {
            overlay.textContent = `CH${msg.channel}: ${msg.error}`;
            overlay.classList.remove("hidden");
          }
        }
      } catch {}
      return;
    }

    const buf = new Uint8Array(event.data);
    if (buf.length < 4) return;
    const ch = buf[0];
    const jpegBytes = buf.subarray(1);
    const blob = new Blob([jpegBytes], { type: "image/jpeg" });
    const nextUrl = URL.createObjectURL(blob);

    const tile = document.querySelector(`.dvr-tile[data-ch="${ch}"]`);
    const img = tile?.querySelector("img.dvr-stream-img");
    if (!img) {
      URL.revokeObjectURL(nextUrl);
      return;
    }

    const prevUrl = dvrState.blobUrls.get(ch);
    dvrState.blobUrls.set(ch, nextUrl);
    img.classList.remove("hidden");
    tile.querySelector(".dvr-tile-overlay")?.classList.add("hidden");
    img.onload = () => {
      if (prevUrl && prevUrl !== nextUrl) {
        URL.revokeObjectURL(prevUrl);
      }
    };
    img.src = nextUrl;

    dvrState.fpsCounts.set(ch, (dvrState.fpsCounts.get(ch) || 0) + 1);
  };
}

function renderGrid() {
  stopAllStreams();
  const allChannels = getChannelList();
  const activeOnes = allChannels.filter((c) => c.active);
  const pool = activeOnes.length ? activeOnes : allChannels;
  const effectiveGrid = resolveEffectiveGrid(pool.length);

  const gridEl = document.getElementById("dvrGrid");
  gridEl.className = `dvr-grid grid-${effectiveGrid} fit-${dvrState.fitMode}`;

  let visibleChannels;
  if (effectiveGrid === "1x1") {
    visibleChannels = [allChannels.find((c) => c.channel === dvrState.selectedChannel) || pool[0]];
  } else {
    visibleChannels = pool.slice(0, getGridMaxTiles(effectiveGrid));
  }

  // Channel selector strip
  const selectorStrip = document.getElementById("dvrChannelStrip");
  selectorStrip.innerHTML = allChannels
    .map((c) => {
      const isSelected = effectiveGrid === "1x1" && dvrState.selectedChannel === c.channel;
      return `
        <button
          class="ch-chip ${c.active ? "" : "inactive"} ${isSelected ? "active" : ""}"
          data-pick-ch="${c.channel}"
          title="${esc(c.name)}${c.codec ? " (" + c.codec + ")" : ""}"
        >
          CH${c.channel}: ${esc(c.name)} ${c.probed && !c.active ? "• Off" : ""}
        </button>
      `;
    })
    .join("");

  selectorStrip.querySelectorAll("[data-pick-ch]").forEach((btn) => {
    btn.onclick = () => toggleFocusChannel(Number(btn.dataset.pickCh));
  });

  const effectiveQuality = resolveEffectiveStream(effectiveGrid);

  gridEl.innerHTML = visibleChannels
    .map((c) => {
      const z = getZoomState(c.channel);
      const snapUrl = buildSnapshotUrl(c.channel, effectiveQuality);
      return `
        <div class="dvr-tile" data-ch="${c.channel}">
          <div class="dvr-tile-header">
            <span class="dvr-tile-title">
              <span class="dvr-live-dot"></span>
              <strong>CH ${c.channel}</strong> — ${esc(c.name)}
              ${c.codec ? `<span class="mini-tag">${esc(c.codec)}</span>` : ""}
              <span class="dvr-fps-badge">${dvrState.streaming ? "…" : "Idle"}</span>
            </span>
            <div class="dvr-tile-actions">
              <button class="tile-btn" data-zoom-out="${c.channel}" title="Zoom Out (-)">−</button>
              <span class="dvr-zoom-label mono" style="font-size:0.72rem; min-width:30px; text-align:center;">${z.scale.toFixed(1)}×</span>
              <button class="tile-btn" data-zoom-in="${c.channel}" title="Zoom In (+)">+</button>
              <button class="tile-btn ${z.scale <= 1.01 ? "hidden" : ""}" data-zoom-reset="${c.channel}" title="Reset Zoom (0)">1:1</button>
              <a class="tile-btn" href="${esc(snapUrl)}" download="dvr-ch${c.channel}.jpg" title="Save JPEG Snapshot">📷</a>
              <button class="tile-btn" data-focus-ch="${c.channel}" title="${effectiveGrid === "1x1" ? "Back to Grid" : "Expand 1×1"}">${effectiveGrid === "1x1" ? "⊞" : "⛶"}</button>
            </div>
          </div>
          <div class="dvr-tile-video ${z.scale > 1.01 ? "can-pan" : ""}" data-video-ch="${c.channel}">
            ${
              dvrState.streaming
                ? `<img class="dvr-stream-img" alt="Channel ${c.channel} live stream" />
                   <div class="dvr-tile-overlay">Connecting to CH${c.channel} (${effectiveQuality})…</div>
                   <div class="dvr-tile-hint">${effectiveGrid === "1x1" ? "Double-click: Back to grid • Scroll: Zoom • Drag: Pan" : "Double-click: Expand 1×1 • Scroll: Zoom"}</div>`
                : `<div class="dvr-tile-idle">
                     <div>Channel ${c.channel} (${esc(c.name)})</div>
                     <button class="btn" data-start-one="${c.channel}">▶ Preview Snapshot</button>
                   </div>`
            }
          </div>
        </div>
      `;
    })
    .join("");

  // Bind zoom, pan, double-click, and focus controls
  visibleChannels.forEach((c) => applyZoomTransform(c.channel));

  gridEl.querySelectorAll("[data-zoom-in]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      adjustZoom(Number(btn.dataset.zoomIn), 0.5);
    };
  });
  gridEl.querySelectorAll("[data-zoom-out]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      adjustZoom(Number(btn.dataset.zoomOut), -0.5);
    };
  });
  gridEl.querySelectorAll("[data-zoom-reset]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      resetZoom(Number(btn.dataset.zoomReset));
    };
  });

  gridEl.querySelectorAll("[data-focus-ch]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      toggleFocusChannel(Number(btn.dataset.focusCh));
    };
  });

  gridEl.querySelectorAll("[data-video-ch]").forEach((box) => {
    const ch = Number(box.dataset.videoCh);

    // Double-click to focus 1x1 and back to grid
    box.ondblclick = () => {
      toggleFocusChannel(ch);
    };

    // Mouse wheel zoom
    box.onwheel = (e) => {
      e.preventDefault();
      dvrState.selectedChannel = ch;
      adjustZoom(ch, e.deltaY < 0 ? 0.35 : -0.35);
    };

    // Drag-to-pan when zoomed (delegated to single window listeners in initDvrModule)
    box.onmousedown = (e) => {
      const z = getZoomState(ch);
      if (z.scale <= 1.01 || e.button !== 0) return;
      _activeDrag = {
        ch,
        box,
        startX: e.clientX,
        startY: e.clientY,
        originTx: z.tx,
        originTy: z.ty,
      };
      box.classList.add("panning");
    };
  });

  gridEl.querySelectorAll("[data-start-one]").forEach((btn) => {
    btn.onclick = () => {
      const ch = Number(btn.dataset.startOne);
      const wrap = btn.closest(".dvr-tile-video");
      wrap.innerHTML = `<img class="dvr-stream-img" src="${esc(buildSnapshotUrl(ch, "sub"))}" alt="CH ${ch} snapshot" />`;
    };
  });

  if (dvrState.streaming && visibleChannels.length) {
    connectMultiplexSocket(visibleChannels, effectiveGrid);
  }
}
