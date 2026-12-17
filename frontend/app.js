import { initCameraModal, openCameraModal } from "/static/camera_modal.js";
import { initDvrModule, openDvrModal } from "/static/dvr.js";
import { enterWallView, initWallModule, leaveWallView, refreshWallCount } from "/static/wall.js";

const CATEGORY_META = {
  all: { label: "All Devices", icon: "🌐" },
  camera: { label: "Cameras", icon: "📷" },
  dvr: { label: "DVRs / NVRs", icon: "📼" },
  router: { label: "Routers", icon: "🛜" },
  extender: { label: "Range Extenders", icon: "📡" },
  set_top_box: { label: "Set-Top Boxes", icon: "📺" },
  smart_tv: { label: "Smart TVs", icon: "🖥️" },
  mobile: { label: "Mobiles", icon: "📱" },
  computer: { label: "PCs / Laptops", icon: "💻" },
  printer: { label: "Printers", icon: "🖨️" },
  nas: { label: "NAS / Servers", icon: "🗄️" },
  iot: { label: "IoT / Smart Home", icon: "💡" },
  unknown: { label: "Unclassified", icon: "❓" },
};

const state = {
  devices: [],
  interfaces: [],
  activeCategory: "all",
  searchQuery: "",
  onlineOnly: false,
  viewMode: "table", // table | grid
  selectedDeviceId: null,
  activeTab: "overview",
  scanning: false,
  probeResult: null,
};

const els = {
  wsStatus: document.getElementById("wsStatus"),
  ifaceSelect: document.getElementById("ifaceSelect"),
  deepScanToggle: document.getElementById("deepScanToggle"),
  scanBtn: document.getElementById("scanBtn"),
  scanSpinner: document.getElementById("scanSpinner"),
  scanBtnLabel: document.getElementById("scanBtnLabel"),
  emptyScanBtn: document.getElementById("emptyScanBtn"),
  progressBanner: document.getElementById("progressBanner"),
  progressPhase: document.getElementById("progressPhase"),
  progressPct: document.getElementById("progressPct"),
  progressFill: document.getElementById("progressFill"),
  kpiTotal: document.getElementById("kpiTotal"),
  kpiSubnet: document.getElementById("kpiSubnet"),
  kpiOnline: document.getElementById("kpiOnline"),
  kpiOfflineSub: document.getElementById("kpiOfflineSub"),
  kpiCameras: document.getElementById("kpiCameras"),
  kpiInfra: document.getElementById("kpiInfra"),
  kpiEndpoints: document.getElementById("kpiEndpoints"),
  categoryPills: document.getElementById("categoryPills"),
  searchInput: document.getElementById("searchInput"),
  onlineOnlyToggle: document.getElementById("onlineOnlyToggle"),
  viewTableBtn: document.getElementById("viewTableBtn"),
  viewGridBtn: document.getElementById("viewGridBtn"),
  emptyState: document.getElementById("emptyState"),
  tableWrapper: document.getElementById("tableWrapper"),
  deviceTableBody: document.getElementById("deviceTableBody"),
  cardGrid: document.getElementById("cardGrid"),
  drawerBackdrop: document.getElementById("drawerBackdrop"),
  deviceDrawer: document.getElementById("deviceDrawer"),
  drawerIcon: document.getElementById("drawerIcon"),
  drawerTitle: document.getElementById("drawerTitle"),
  drawerSub: document.getElementById("drawerSub"),
  drawerStarBtn: document.getElementById("drawerStarBtn"),
  drawerCloseBtn: document.getElementById("drawerCloseBtn"),
  drawerBody: document.getElementById("drawerBody"),
  toast: document.getElementById("toast"),
  navDevicesBtn: document.getElementById("navDevicesBtn"),
  navWallBtn: document.getElementById("navWallBtn"),
  devicesScreen: document.getElementById("devicesScreen"),
  cameraWallScreen: document.getElementById("cameraWallScreen"),
  lanScanControls: document.getElementById("lanScanControls"),
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function effectiveCategory(device) {
  return device.custom_category || device.category || "unknown";
}

function showToast(message) {
  els.toast.textContent = message;
  els.toast.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => els.toast.classList.add("hidden"), 3200);
}

function formatTime(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

async function apiFetch(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!resp.ok) {
    const errText = await resp.text();
    throw new Error(errText || `HTTP ${resp.status}`);
  }
  return resp.json();
}

async function loadInterfaces() {
  try {
    state.interfaces = await apiFetch("/api/interfaces");
    els.ifaceSelect.innerHTML = "";
    if (!state.interfaces.length) {
      els.ifaceSelect.innerHTML = `<option value="">Auto-detect subnet</option>`;
      return;
    }
    state.interfaces.forEach((iface) => {
      const opt = document.createElement("option");
      opt.value = iface.cidr;
      const gw = iface.gateway ? ` • GW ${iface.gateway}` : "";
      opt.textContent = `${iface.name} — ${iface.cidr}${gw}`;
      els.ifaceSelect.appendChild(opt);
    });
  } catch (err) {
    console.error("Failed to load interfaces", err);
  }
}

async function loadDevices() {
  try {
    state.devices = await apiFetch("/api/devices");
    renderAll();
    if (state.selectedDeviceId) {
      renderDrawer();
    }
  } catch (err) {
    console.error("Failed to load devices", err);
  }
}

function filteredDevices() {
  const q = state.searchQuery.trim().toLowerCase();
  return state.devices.filter((d) => {
    const cat = effectiveCategory(d);
    if (state.activeCategory !== "all" && cat !== state.activeCategory) return false;
    if (state.onlineOnly && !d.is_online) return false;
    if (!q) return true;
    const hay = [
      d.display_name,
      d.ip,
      d.mac || "",
      d.vendor || "",
      d.hostname || "",
      d.notes || "",
      cat,
      ...d.open_ports.map((p) => `${p.port} ${p.service}`),
      ...d.mdns_services,
      d.upnp_info?.friendly_name || "",
      d.upnp_info?.model_name || "",
      d.http_info?.title || "",
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(q);
  });
}

function renderKpis() {
  const total = state.devices.length;
  const online = state.devices.filter((d) => d.is_online).length;
  const offline = total - online;
  const cameras = state.devices.filter((d) => ["camera", "dvr"].includes(effectiveCategory(d))).length;
  const infra = state.devices.filter((d) => ["router", "extender"].includes(effectiveCategory(d))).length;
  const endpoints = state.devices.filter((d) =>
    ["mobile", "computer", "set_top_box", "smart_tv"].includes(effectiveCategory(d))
  ).length;

  els.kpiTotal.textContent = total;
  els.kpiOnline.textContent = online;
  els.kpiOfflineSub.textContent = `${offline} offline`;
  els.kpiCameras.textContent = cameras;
  els.kpiInfra.textContent = infra;
  els.kpiEndpoints.textContent = endpoints;
  const subnets = [...new Set(state.devices.map((d) => d.subnet).filter(Boolean))];
  els.kpiSubnet.textContent = subnets.length ? subnets.join(", ") : els.ifaceSelect.value || "Ready";
}

function renderCategoryPills() {
  const counts = { all: state.devices.length };
  for (const d of state.devices) {
    const cat = effectiveCategory(d);
    counts[cat] = (counts[cat] || 0) + 1;
  }

  els.categoryPills.innerHTML = "";
  Object.entries(CATEGORY_META).forEach(([key, meta]) => {
    const count = counts[key] || 0;
    if (key !== "all" && count === 0 && state.activeCategory !== key) return;
    const btn = document.createElement("button");
    btn.className = `cat-pill ${state.activeCategory === key ? "active" : ""}`;
    btn.innerHTML = `<span>${meta.icon} ${esc(meta.label)}</span><span class="cat-count">${count}</span>`;
    btn.onclick = () => {
      state.activeCategory = key;
      renderAll();
    };
    els.categoryPills.appendChild(btn);
  });
}

function renderDeviceRows(devices) {
  if (!state.devices.length) {
    els.emptyState.classList.remove("hidden");
    els.tableWrapper.classList.add("hidden");
    els.cardGrid.classList.add("hidden");
    return;
  }
  els.emptyState.classList.add("hidden");

  if (state.viewMode === "table") {
    els.tableWrapper.classList.remove("hidden");
    els.cardGrid.classList.add("hidden");
    els.deviceTableBody.innerHTML = devices
      .map((d) => {
        const cat = effectiveCategory(d);
        const meta = CATEGORY_META[cat] || CATEGORY_META.unknown;
        const portsHtml = d.open_ports.slice(0, 5).map((p) => `<span class="port-chip">${p.port}/${esc(p.service)}</span>`).join("");
        const morePorts = d.open_ports.length > 5 ? `<span class="port-chip">+${d.open_ports.length - 5}</span>` : "";
        const macLabel = d.mac ? esc(d.mac) : "Unresolved";
        const vendorLabel = d.mac_is_randomized
          ? `<span class="mini-tag warn">Private / Randomized MAC</span>`
          : esc(d.vendor || "Unknown vendor");
        const modelOrHost =
          d.upnp_info?.model_name ||
          d.onvif_info?.hardware ||
          d.http_info?.title ||
          d.hostname ||
          "—";
        const badges = [
          d.starred ? "⭐" : "",
          d.is_gateway ? `<span class="mini-tag">Gateway</span>` : "",
          d.is_this_host ? `<span class="mini-tag host">This PC</span>` : "",
          d.via_extender ? `<span class="mini-tag warn">Via Extender</span>` : "",
        ].join(" ");

        return `
          <tr class="device-row ${d.is_online ? "" : "offline"}" data-id="${esc(d.id)}">
            <td>
              <div class="device-cell-main">
                <span class="status-dot ${d.is_online ? "online" : "offline"}" title="${d.is_online ? "Online" : "Offline"}"></span>
                <div class="dev-emoji">${meta.icon}</div>
                <div class="dev-name-wrap">
                  <div class="dev-name">${esc(d.display_name)} ${badges}</div>
                  <div class="sub-line">${d.notes ? esc(d.notes.slice(0, 48)) : esc(d.plugin_id + " plugin")}</div>
                </div>
              </div>
            </td>
            <td>
              <span class="badge-cat cat-${esc(cat)}">${meta.icon} ${esc(meta.label)}</span>
              <div class="sub-line">${d.custom_category ? "Manual override" : `${d.confidence}% confidence`}</div>
            </td>
            <td>
              <div class="mono">${esc(d.ip)}</div>
              <div class="sub-line">${d.latency_ms != null ? `${d.latency_ms} ms` : (d.is_online ? "Reachable" : "Offline")}</div>
            </td>
            <td>
              <div class="mono">${macLabel}</div>
              <div class="sub-line">${vendorLabel}</div>
            </td>
            <td>
              <div>${esc(modelOrHost)}</div>
              <div class="sub-line mono">${d.hostname && modelOrHost !== d.hostname ? esc(d.hostname) : ""}</div>
            </td>
            <td>
              <div class="chip-list">${portsHtml || `<span class="sub-line">No open ports</span>`}${morePorts}</div>
            </td>
            <td>
              <div class="chip-list">${d.discovery_sources.map((s) => `<span class="src-chip">${esc(s)}</span>`).join("")}</div>
              ${d.actions.some((a) => a.kind === "dvr_view") ? `<button class="btn" style="margin-top:6px; padding:4px 9px; font-size:0.75rem;" data-open-dvr="${esc(d.id)}">📺 Live View</button>` : ""}
              ${d.actions.some((a) => a.kind === "camera_view") ? `<button class="btn" style="margin-top:6px; padding:4px 9px; font-size:0.75rem;" data-open-cam="${esc(d.id)}">📷 Camera Setup</button>` : ""}
            </td>
          </tr>
        `;
      })
      .join("");

    els.deviceTableBody.querySelectorAll("[data-open-dvr]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const dev = state.devices.find((x) => x.id === btn.dataset.openDvr);
        if (dev) openDvrModal(dev);
      };
    });

    els.deviceTableBody.querySelectorAll("[data-open-cam]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const dev = state.devices.find((x) => x.id === btn.dataset.openCam);
        if (dev) openCameraModal(dev);
      };
    });

    els.deviceTableBody.querySelectorAll(".device-row").forEach((row) => {
      row.onclick = () => openDrawer(row.dataset.id);
    });
  } else {
    els.tableWrapper.classList.add("hidden");
    els.cardGrid.classList.remove("hidden");
    els.cardGrid.innerHTML = devices
      .map((d) => {
        const cat = effectiveCategory(d);
        const meta = CATEGORY_META[cat] || CATEGORY_META.unknown;
        return `
          <article class="device-card ${d.is_online ? "" : "offline"}" data-id="${esc(d.id)}">
            <div class="card-top">
              <div class="device-cell-main">
                <span class="status-dot ${d.is_online ? "online" : "offline"}"></span>
                <div class="dev-emoji">${meta.icon}</div>
                <div>
                  <div class="dev-name">${esc(d.display_name)} ${d.starred ? "⭐" : ""} ${d.via_extender ? `<span class="mini-tag warn">Via Extender</span>` : ""}</div>
                  <div class="sub-line">${esc(d.vendor || (d.mac_is_randomized ? "Private MAC" : "Unknown vendor"))}</div>
                </div>
              </div>
              <span class="badge-cat cat-${esc(cat)}">${esc(meta.label)}</span>
            </div>
            <div class="card-meta-grid">
              <div class="card-meta-item"><label>IP Address</label><span class="mono">${esc(d.ip)}</span></div>
              <div class="card-meta-item"><label>MAC Address</label><span class="mono">${esc(d.mac || "—")}</span></div>
              <div class="card-meta-item"><label>Hostname / Model</label><span>${esc(d.hostname || d.upnp_info?.model_name || "—")}</span></div>
              <div class="card-meta-item"><label>Latency</label><span>${d.latency_ms != null ? `${d.latency_ms} ms` : "—"}</span></div>
            </div>
            <div class="chip-list" style="margin-top: 10px;">
              ${d.open_ports.slice(0, 6).map((p) => `<span class="port-chip">${p.port}/${esc(p.service)}</span>`).join("") || `<span class="sub-line">No open TCP ports detected</span>`}
            </div>
            ${d.actions.some((a) => a.kind === "dvr_view") ? `<div style="margin-top:10px;"><button class="btn btn-primary" style="width:100%; justify-content:center; padding:6px 10px; font-size:0.8rem;" data-open-dvr="${esc(d.id)}">📺 Open DVR Live View</button></div>` : ""}
            ${d.actions.some((a) => a.kind === "camera_view") ? `<div style="margin-top:10px;"><button class="btn btn-primary" style="width:100%; justify-content:center; padding:6px 10px; font-size:0.8rem;" data-open-cam="${esc(d.id)}">📷 Camera Setup &amp; Live View</button></div>` : ""}
          </article>
        `;
      })
      .join("");

    els.cardGrid.querySelectorAll("[data-open-dvr]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const dev = state.devices.find((x) => x.id === btn.dataset.openDvr);
        if (dev) openDvrModal(dev);
      };
    });

    els.cardGrid.querySelectorAll("[data-open-cam]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        const dev = state.devices.find((x) => x.id === btn.dataset.openCam);
        if (dev) openCameraModal(dev);
      };
    });

    els.cardGrid.querySelectorAll(".device-card").forEach((card) => {
      card.onclick = () => openDrawer(card.dataset.id);
    });
  }
}

function renderAll() {
  renderKpis();
  renderCategoryPills();
  renderDeviceRows(filteredDevices());
}

function openDrawer(deviceId) {
  state.selectedDeviceId = deviceId;
  state.probeResult = null;
  els.drawerBackdrop.classList.remove("hidden");
  els.deviceDrawer.classList.remove("hidden");
  renderDrawer();
}

function closeDrawer() {
  state.selectedDeviceId = null;
  els.drawerBackdrop.classList.add("hidden");
  els.deviceDrawer.classList.add("hidden");
}

function renderDrawer() {
  const device = state.devices.find((d) => d.id === state.selectedDeviceId);
  if (!device) {
    closeDrawer();
    return;
  }
  const cat = effectiveCategory(device);
  const meta = CATEGORY_META[cat] || CATEGORY_META.unknown;
  els.drawerIcon.textContent = meta.icon;
  els.drawerTitle.textContent = device.display_name;
  els.drawerSub.textContent = `${device.ip}${device.mac ? " • " + device.mac : ""} • ${device.is_online ? "Online" : "Offline"}`;
  els.drawerStarBtn.textContent = device.starred ? "★" : "☆";

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === state.activeTab);
  });

  if (state.activeTab === "overview") {
    els.drawerBody.innerHTML = `
      <div class="detail-section">
        <h3>Identity &amp; Network</h3>
        <div class="kv-grid">
          <div class="kv-key">Display Name</div><div class="kv-val">${esc(device.display_name)}</div>
          <div class="kv-key">Category</div><div class="kv-val">${meta.icon} ${esc(meta.label)} (${device.custom_category ? "Manual override" : `${device.confidence}% confidence`})</div>
          <div class="kv-key">IP Address</div><div class="kv-val mono">${esc(device.ip)}</div>
          <div class="kv-key">MAC Address</div><div class="kv-val mono">${esc(device.mac || "Not in ARP cache")} ${device.mac_is_randomized ? '<span class="mini-tag warn">Randomized</span>' : ""}</div>
          <div class="kv-key">Vendor / OUI</div><div class="kv-val">${esc(device.vendor || (device.mac_is_randomized ? "Private / Randomized MAC" : "Unknown"))}</div>
          <div class="kv-key">Hostname</div><div class="kv-val mono">${esc(device.hostname || "—")}</div>
          <div class="kv-key">Subnet / NIC</div><div class="kv-val">${esc(device.subnet || "—")} (${esc(device.interface_name || "—")})</div>
          <div class="kv-key">Latency</div><div class="kv-val">${device.latency_ms != null ? `${device.latency_ms} ms` : "—"}</div>
          <div class="kv-key">First Seen</div><div class="kv-val">${esc(formatTime(device.first_seen))}</div>
          <div class="kv-key">Last Seen</div><div class="kv-val">${esc(formatTime(device.last_seen))}</div>
        </div>
      </div>

      <div class="detail-section">
        <h3>Classification Signals</h3>
        <ul style="margin:0; padding-left:18px; color: var(--text-muted); font-size:0.85rem; line-height:1.6;">
          ${device.classification_reasons.map((r) => `<li>${esc(r)}</li>`).join("")}
        </ul>
      </div>
    `;
  } else if (state.activeTab === "network") {
    const upnpEntries = Object.entries(device.upnp_info || {});
    const httpEntries = Object.entries(device.http_info || {});
    const onvifEntries = Object.entries(device.onvif_info || {});
    els.drawerBody.innerHTML = `
      <div class="detail-section">
        <h3>Open TCP Ports (${device.open_ports.length})</h3>
        ${
          device.open_ports.length
            ? `<div class="chip-list">${device.open_ports.map((p) => `<span class="port-chip">${p.port} / ${esc(p.service)}</span>`).join("")}</div>`
            : `<div class="sub-line">No open ports among scanned common ports.</div>`
        }
      </div>

      <div class="detail-section">
        <h3>HTTP / Web Portal Banner</h3>
        ${
          httpEntries.length
            ? `<div class="kv-grid">${httpEntries.map(([k, v]) => `<div class="kv-key">${esc(k)}</div><div class="kv-val mono">${esc(v)}</div>`).join("")}</div>`
            : `<div class="sub-line">No HTTP banner retrieved.</div>`
        }
      </div>

      <div class="detail-section">
        <h3>UPnP / SSDP Metadata</h3>
        ${
          upnpEntries.length
            ? `<div class="kv-grid">${upnpEntries.map(([k, v]) => `<div class="kv-key">${esc(k)}</div><div class="kv-val">${esc(Array.isArray(v) ? v.join(", ") : v)}</div>`).join("")}</div>`
            : `<div class="sub-line">No UPnP / SSDP advertisement received.</div>`
        }
      </div>

      <div class="detail-section">
        <h3>ONVIF / WS-Discovery</h3>
        ${
          onvifEntries.length
            ? `<div class="kv-grid">${onvifEntries.map(([k, v]) => `<div class="kv-key">${esc(k)}</div><div class="kv-val mono">${esc(Array.isArray(v) ? v.join(", ") : v)}</div>`).join("")}</div>`
            : `<div class="sub-line">No ONVIF WS-Discovery response.</div>`
        }
      </div>

      <div class="detail-section">
        <h3>mDNS / Bonjour Services (${device.mdns_services.length})</h3>
        ${
          device.mdns_services.length
            ? `<div class="chip-list">${device.mdns_services.map((s) => `<span class="port-chip">${esc(s)}</span>`).join("")}</div>`
            : `<div class="sub-line">No mDNS services advertised.</div>`
        }
      </div>
    `;
  } else if (state.activeTab === "features") {
    const summaryEntries = Object.entries(device.plugin_summary || {});
    els.drawerBody.innerHTML = `
      <div class="detail-section">
        <h3>Active Plugin: ${esc(device.plugin_id)}</h3>
        ${
          summaryEntries.length
            ? `<div class="kv-grid">${summaryEntries
                .map(([k, v]) => `<div class="kv-key">${esc(k)}</div><div class="kv-val mono">${esc(Array.isArray(v) ? v.join(", ") : v ?? "—")}</div>`)
                .join("")}</div>`
            : `<div class="sub-line">No extra plugin properties.</div>`
        }
      </div>

      <div class="detail-section">
        <h3>Device Actions &amp; Roadmap</h3>
        ${device.actions
          .map((act) => {
            const isPlanned = act.status === "planned";
            let btnHtml = "";
            if (act.kind === "link" && act.url) {
              btnHtml = `<a class="btn btn-primary" href="${esc(act.url)}" target="_blank" rel="noopener noreferrer">Open ↗</a>`;
            } else if (act.kind === "dvr_view") {
              btnHtml = `<button class="btn btn-primary" data-open-dvr-drawer="1">Open Live View</button>`;
            } else if (act.kind === "camera_view") {
              btnHtml = `<button class="btn btn-primary" data-open-cam-drawer="1">Open Camera Setup</button>`;
            } else if (!isPlanned && act.kind === "probe") {
              btnHtml = `<button class="btn" data-action-id="${esc(act.id)}">Run</button>`;
            } else {
              btnHtml = `<span class="mini-tag">${isPlanned ? "Planned Step 2" : "Info"}</span>`;
            }
            return `
              <div class="action-card ${isPlanned ? "planned" : ""}">
                <div>
                  <div class="action-title">${esc(act.label)}</div>
                  <div class="action-desc">${esc(act.description)}</div>
                </div>
                <div>${btnHtml}</div>
              </div>
            `;
          })
          .join("")}
        ${
          state.probeResult
            ? `<pre class="detail-section mono" style="font-size:0.78rem; overflow:auto; margin-top:10px;">${esc(JSON.stringify(state.probeResult, null, 2))}</pre>`
            : ""
        }
      </div>
    `;

    els.drawerBody.querySelectorAll("[data-open-dvr-drawer]").forEach((btn) => {
      btn.onclick = () => openDvrModal(device);
    });

    els.drawerBody.querySelectorAll("[data-open-cam-drawer]").forEach((btn) => {
      btn.onclick = () => openCameraModal(device);
    });

    els.drawerBody.querySelectorAll("[data-action-id]").forEach((btn) => {
      btn.onclick = async () => {
        const actionId = btn.dataset.actionId;
        btn.disabled = true;
        btn.textContent = "Running…";
        try {
          const res = await apiFetch(
            `/api/devices/${encodeURIComponent(device.id)}/actions/${encodeURIComponent(actionId)}`,
            { method: "POST" }
          );
          state.probeResult = res;
          if (res.device) {
            await loadDevices();
          } else {
            renderDrawer();
          }
          showToast(res.message || `Action '${actionId}' finished`);
        } catch (err) {
          showToast(`Action failed: ${err.message}`);
        } finally {
          btn.disabled = false;
        }
      };
    });
  } else if (state.activeTab === "edit") {
    const catOptions = Object.entries(CATEGORY_META)
      .filter(([k]) => k !== "all")
      .map(
        ([k, m]) =>
          `<option value="${k}" ${device.custom_category === k ? "selected" : ""}>${m.icon} ${esc(m.label)}</option>`
      )
      .join("");

    els.drawerBody.innerHTML = `
      <form id="editDeviceForm" class="detail-section">
        <h3>Device Overrides</h3>
        <div class="form-field">
          <label for="editCustomName">Custom Device Name / Label</label>
          <input id="editCustomName" class="text-input" value="${esc(device.custom_name || "")}" placeholder="e.g. Front Gate Wi-Fi Camera" />
        </div>
        <div class="form-field">
          <label for="editCustomCategory">Override Device Category (switches active plugin)</label>
          <select id="editCustomCategory" class="select-input">
            <option value="">Auto-detect (${esc(CATEGORY_META[device.category]?.label || device.category)})</option>
            ${catOptions}
          </select>
        </div>
        <div class="form-field">
          <label for="editNotes">Notes (location, login hint, channel mapping, etc.)</label>
          <textarea id="editNotes" class="text-input" rows="4" placeholder="Add notes about this device…">${esc(device.notes || "")}</textarea>
        </div>
        <div style="display:flex; justify-content:space-between; gap:10px;">
          <button type="submit" class="btn btn-primary">Save Changes</button>
          <button type="button" id="deleteDeviceBtn" class="btn btn-danger">Remove Device</button>
        </div>
      </form>
    `;

    document.getElementById("editDeviceForm").onsubmit = async (e) => {
      e.preventDefault();
      const custom_name = document.getElementById("editCustomName").value;
      const rawCat = document.getElementById("editCustomCategory").value;
      const notes = document.getElementById("editNotes").value;
      try {
        await apiFetch(`/api/devices/${encodeURIComponent(device.id)}`, {
          method: "PATCH",
          body: JSON.stringify({
            custom_name,
            custom_category: rawCat || null,
            notes,
          }),
        });
        await loadDevices();
        showToast("Device updated");
      } catch (err) {
        showToast(`Save failed: ${err.message}`);
      }
    };

    document.getElementById("deleteDeviceBtn").onclick = async () => {
      try {
        await apiFetch(`/api/devices/${encodeURIComponent(device.id)}`, { method: "DELETE" });
        closeDrawer();
        await loadDevices();
        showToast("Device removed from inventory");
      } catch (err) {
        showToast(`Delete failed: ${err.message}`);
      }
    };
  }
}

function applyScanProgress(progress) {
  const isRunning = progress.status === "running";
  state.scanning = isRunning;
  els.scanBtn.disabled = isRunning;
  els.scanSpinner.classList.toggle("hidden", !isRunning);
  els.scanBtnLabel.textContent = isRunning ? "Scanning…" : "Scan Network";

  if (isRunning) {
    els.progressBanner.classList.remove("hidden");
    els.progressPhase.textContent = progress.phase || "Scanning…";
    els.progressPct.textContent = `${progress.progress || 0}%`;
    els.progressFill.style.width = `${progress.progress || 0}%`;
  } else if (progress.status === "completed") {
    els.progressPhase.textContent = progress.phase;
    els.progressPct.textContent = "100%";
    els.progressFill.style.width = "100%";
    setTimeout(() => {
      if (!state.scanning) els.progressBanner.classList.add("hidden");
    }, 3500);
  } else if (progress.status === "failed") {
    els.progressBanner.classList.remove("hidden");
    els.progressPhase.textContent = `Scan error: ${progress.error || "Unknown error"}`;
    els.progressPct.textContent = "!";
  }
}

async function triggerScan() {
  try {
    const cidr = els.ifaceSelect.value || null;
    const deep_scan = els.deepScanToggle.checked;
    const progress = await apiFetch("/api/scan", {
      method: "POST",
      body: JSON.stringify({ cidr, deep_scan }),
    });
    applyScanProgress(progress);
  } catch (err) {
    showToast(`Could not start scan: ${err.message}`);
  }
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => {
    els.wsStatus.textContent = "Live";
    els.wsStatus.classList.add("connected");
  };
  ws.onclose = () => {
    els.wsStatus.textContent = "Reconnecting…";
    els.wsStatus.classList.remove("connected");
    setTimeout(connectWebSocket, 2500);
  };
  ws.onmessage = async (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "scan_progress") {
        applyScanProgress(msg.data);
      } else if (msg.type === "devices_updated") {
        await loadDevices();
        showToast(`Scan finished: ${msg.data.count} active device(s) on ${msg.data.cidr}`);
      }
    } catch (err) {
      console.error("WS parse error", err);
    }
  };
}

// Event bindings
els.scanBtn.onclick = triggerScan;
els.emptyScanBtn.onclick = triggerScan;
els.searchInput.oninput = (e) => {
  state.searchQuery = e.target.value;
  renderDeviceRows(filteredDevices());
};
els.onlineOnlyToggle.onchange = (e) => {
  state.onlineOnly = e.target.checked;
  renderDeviceRows(filteredDevices());
};
els.viewTableBtn.onclick = () => {
  state.viewMode = "table";
  els.viewTableBtn.classList.add("active");
  els.viewGridBtn.classList.remove("active");
  renderDeviceRows(filteredDevices());
};
els.viewGridBtn.onclick = () => {
  state.viewMode = "grid";
  els.viewGridBtn.classList.add("active");
  els.viewTableBtn.classList.remove("active");
  renderDeviceRows(filteredDevices());
};
els.drawerCloseBtn.onclick = closeDrawer;
els.drawerBackdrop.onclick = closeDrawer;
els.drawerStarBtn.onclick = async () => {
  const device = state.devices.find((d) => d.id === state.selectedDeviceId);
  if (!device) return;
  await apiFetch(`/api/devices/${encodeURIComponent(device.id)}`, {
    method: "PATCH",
    body: JSON.stringify({ starred: !device.starred }),
  });
  await loadDevices();
};
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.onclick = () => {
    state.activeTab = btn.dataset.tab;
    renderDrawer();
  };
});

function switchMainView(view) {
  const isWall = view === "wall";
  els.navDevicesBtn.classList.toggle("active", !isWall);
  els.navWallBtn.classList.toggle("active", isWall);
  els.devicesScreen.classList.toggle("hidden", isWall);
  els.lanScanControls.classList.toggle("hidden", isWall);
  els.cameraWallScreen.classList.toggle("hidden", !isWall);
  if (isWall) {
    closeDrawer();
    enterWallView();
  } else {
    leaveWallView();
  }
}

els.navDevicesBtn.onclick = () => switchMainView("devices");
els.navWallBtn.onclick = () => switchMainView("wall");

// Boot
initDvrModule({ apiFetch, showToast });
initCameraModal({
  apiFetch,
  showToast,
  onAddedToWall: async () => {
    await refreshWallCount();
  },
});
initWallModule({
  apiFetch,
  showToast,
  openCameraById: (deviceId) => {
    const dev = state.devices.find((d) => d.id === deviceId);
    if (dev) openCameraModal(dev);
  },
});
await loadInterfaces();
await loadDevices();
await refreshWallCount();
connectWebSocket();
