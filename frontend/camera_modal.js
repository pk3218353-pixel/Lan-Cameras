/**
 * Wi-Fi / IP Camera Setup, RTSP Auto-Probing & Live Preview Modal.
 */

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

const camState = {
  device: null,
  profiles: [],
  config: null,
  probeResult: null,
  previewing: false,
  onAddedToWall: null,
};

let _apiFetch = null;
let _showToast = null;

const modal = document.getElementById("camModal");
const backdrop = document.getElementById("camModalBackdrop");

export function initCameraModal({ apiFetch, showToast, onAddedToWall }) {
  _apiFetch = apiFetch;
  _showToast = showToast;
  camState.onAddedToWall = onAddedToWall || null;
  document.getElementById("camCloseBtn").onclick = closeCameraModal;
  backdrop.onclick = closeCameraModal;
}

export async function openCameraModal(device) {
  camState.device = device;
  camState.previewing = false;

  modal.classList.remove("hidden");
  backdrop.classList.remove("hidden");
  document.getElementById("camModalTitle").textContent = `${device.display_name} — Wi-Fi Camera Setup`;
  document.getElementById("camModalSub").textContent = `${device.ip}${device.vendor ? " • " + device.vendor : ""}`;

  try {
    const [profiles, config] = await Promise.all([
      _apiFetch("/api/plugins/camera/profiles"),
      _apiFetch(`/api/plugins/camera/${encodeURIComponent(device.id)}/config`),
    ]);
    camState.profiles = profiles;
    camState.config = config;
    camState.probeResult = config.last_probe || null;
    if (camState.probeResult?.ok) {
      camState.previewing = true;
    }
    renderCameraModal();
  } catch (err) {
    _showToast(`Failed to load camera config: ${err.message}`);
  }
}

export function closeCameraModal() {
  const img = document.getElementById("camPreviewImg");
  if (img) img.src = "";
  camState.previewing = false;
  modal.classList.add("hidden");
  backdrop.classList.add("hidden");
}

function renderCameraModal() {
  const cfg = camState.config;
  const dev = camState.device;
  if (!cfg || !dev) return;

  const addWallBtn = document.getElementById("camAddToWallBtn");
  addWallBtn.onclick = async () => {
    try {
      const existing = await _apiFetch("/api/plugins/wall/items");
      if (existing.some((i) => i.source_type === "wifi_camera" && i.device_id === dev.id)) {
        _showToast("This camera is already on your Camera Wall.");
        return;
      }
      const next = [
        ...existing,
        {
          source_type: "wifi_camera",
          device_id: dev.id,
          label: dev.display_name,
          enabled: true,
        },
      ];
      await _apiFetch("/api/plugins/wall/items", {
        method: "PUT",
        body: JSON.stringify({ items: next }),
      });
      _showToast(`Added "${dev.display_name}" to Camera Wall!`);
      if (camState.onAddedToWall) await camState.onAddedToWall();
    } catch (err) {
      _showToast(`Could not add to wall: ${err.message}`);
    }
  };

  const body = document.getElementById("camModalBody");
  const profileOpts = camState.profiles
    .map(
      (p) =>
        `<option value="${esc(p.id)}" ${cfg.profile_id === p.id ? "selected" : ""}>${esc(p.label)}</option>`
    )
    .join("");
  const activeProfile = camState.profiles.find((p) => p.id === cfg.profile_id);
  const devId = encodeURIComponent(dev.id);
  const streamUrl = `/api/plugins/camera/${devId}/stream.mjpeg?stream=sub&fps=12&width=960&t=${Date.now()}`;

  const probe = camState.probeResult;
  let probeHtml = "";
  if (probe) {
    if (probe.ok) {
      probeHtml = `<div class="dvr-sysinfo" style="color:#86efac;">
        ✓ Connected! Codec: <code>${esc(probe.codec || "H264")}</code> • Main: <code>${esc(probe.detected_main_path)}</code> • Sub: <code>${esc(probe.detected_sub_path)}</code>
      </div>`;
    } else if (probe.auth_error) {
      probeHtml = `<div class="dvr-sysinfo" style="color:#fca5a5;">
        ✕ 401 Unauthorized — check your Camera Account username &amp; password (for Tapo, set this in Tapo App → Device Settings → Advanced → Camera Account).
      </div>`;
    } else {
      probeHtml = `<div class="dvr-sysinfo" style="color:#fde68a;">
        ⚠ Could not connect to RTSP on port ${esc(cfg.rtsp_port)}. Make sure RTSP/Local Streaming is enabled on this camera (or try port 8554 / custom RTSP URL).
      </div>`;
    }
  }

  body.innerHTML = `
    <form id="camSetupForm">
      <div class="dvr-form-grid">
        <div class="form-field">
          <label for="camProfile">Camera Brand / Preset</label>
          <select id="camProfile" class="select-input">${profileOpts}</select>
        </div>
        <div class="form-field">
          <label for="camUsername">Camera Username</label>
          <input id="camUsername" class="text-input" value="${esc(cfg.username || "")}" placeholder="Tapo Camera Account username" />
        </div>
        <div class="form-field">
          <label for="camPassword">Camera Password</label>
          <input id="camPassword" type="password" class="text-input" placeholder="${cfg.has_password ? "Saved (leave blank to keep)" : "Enter camera password"}" />
        </div>
        <div class="form-field">
          <label for="camRtspPort">RTSP Port</label>
          <input id="camRtspPort" type="number" class="text-input" value="${esc(cfg.rtsp_port || 554)}" />
        </div>
      </div>

      <div class="sub-line" style="margin-bottom:10px;">${esc(activeProfile?.description || "")}</div>

      <div class="dvr-form-grid">
        <div class="form-field">
          <label for="camCustomMain">Custom Main Path / Full URL (optional)</label>
          <input id="camCustomMain" class="text-input mono" value="${esc(cfg.custom_main_url || "")}" placeholder="/stream1 or rtsp://..." />
        </div>
        <div class="form-field">
          <label for="camCustomSub">Custom Sub Path / Full URL (optional)</label>
          <input id="camCustomSub" class="text-input mono" value="${esc(cfg.custom_sub_url || "")}" placeholder="/stream2 or rtsp://..." />
        </div>
      </div>

      <div class="dvr-setup-actions">
        <button type="submit" id="camSaveProbeBtn" class="btn btn-primary">Save &amp; Test RTSP Stream</button>
        <button type="button" id="camPreviewToggleBtn" class="btn">${camState.previewing ? "⏹ Stop Preview" : "▶ Live Preview"}</button>
      </div>
    </form>

    ${probeHtml}

    <div class="cam-preview-box">
      ${
        camState.previewing
          ? `<img id="camPreviewImg" src="${esc(streamUrl)}" alt="Live camera preview" />`
          : `<div class="sub-line">Save credentials and click <strong>Live Preview</strong> to verify the stream before adding to your Camera Wall.</div>`
      }
    </div>
  `;

  document.getElementById("camPreviewToggleBtn").onclick = () => {
    camState.previewing = !camState.previewing;
    renderCameraModal();
  };

  document.getElementById("camSetupForm").onsubmit = async (e) => {
    e.preventDefault();
    const btn = document.getElementById("camSaveProbeBtn");
    btn.disabled = true;
    btn.textContent = "Testing RTSP Paths…";

    const payload = {
      profile_id: document.getElementById("camProfile").value,
      username: document.getElementById("camUsername").value,
      password: document.getElementById("camPassword").value || null,
      keep_password: true,
      rtsp_port: Number(document.getElementById("camRtspPort").value) || 554,
      custom_main_url: document.getElementById("camCustomMain").value || null,
      custom_sub_url: document.getElementById("camCustomSub").value || null,
    };

    try {
      camState.config = await _apiFetch(`/api/plugins/camera/${devId}/config`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      const res = await _apiFetch(`/api/plugins/camera/${devId}/probe`, { method: "POST" });
      camState.probeResult = res;
      camState.config = await _apiFetch(`/api/plugins/camera/${devId}/config`);
      if (res.ok) {
        camState.previewing = true;
        _showToast(`Camera connected (${res.detected_sub_path || res.detected_main_path})!`);
      } else if (res.auth_error) {
        _showToast("Camera rejected credentials (401 Unauthorized).");
      } else {
        _showToast("No RTSP stream responded on this camera.");
      }
      renderCameraModal();
    } catch (err) {
      _showToast(`Probe failed: ${err.message}`);
      btn.disabled = false;
      btn.textContent = "Save & Test RTSP Stream";
    }
  };
}
