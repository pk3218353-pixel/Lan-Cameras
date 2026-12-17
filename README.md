# LAN Lens

A modular local-network (LAN) discovery, device command-center, and live camera/DVR viewing web application.

## Features

- **Multi-layer LAN Discovery (no admin rights or Npcap required on Windows):**
  - Concurrent ICMP Echo (`IcmpSendEcho`), Layer-2 `SendARP`, and TCP wake sweep across your active subnet
  - Direct Windows IP Helper (`GetIpNetTable`) ARP table correlation for MAC addresses (including silent mobile/IoT devices)
  - **SSDP / UPnP** multicast discovery + XML device description parsing
  - **mDNS / Zeroconf** browsing (`_googlecast._tcp`, `_airplay._tcp`, `_rtsp._tcp`, `_onvif._tcp`, `_ipp._tcp`, `_smb._tcp`, etc.)
  - **ONVIF WS-Discovery** multicast probe for IP cameras & NVRs/DVRs
  - **Tuya / Ezykam** UDP local beacon discovery (`UDP 6666/6667`)
  - **NetBIOS** (`UDP 137`) + Reverse DNS hostname resolution
  - **HTTP / HTTPS** web portal banner & `<title>` fingerprinting
  - **MAC OUI Vendor Lookup**, randomized/private Wi-Fi MAC (`LAA`) detection, and Proxy-ARP range extender (`MAC@IP`) separation
- **Automatic Device Classification:**
  - IP / Wi-Fi Cameras, DVRs / NVRs, Routers / Gateways, Range Extenders / Mesh APs, Set-Top Boxes, Smart TVs, Mobiles / Tablets, PCs / Laptops, Printers, NAS, and IoT devices.
- **Extensible Device Plugin Architecture (`backend/plugins/`):**
  - Dedicated plugin modules per device type (`camera`, `dvr`, `network_infra`, `media`, `workstation`).
  - **DVR / NVR Live View:** Vendor profiles (CP Plus / Dahua, Hikvision, XMEye, custom), RTSP `DESCRIBE` channel probing (Basic/Digest auth), HTTP CGI/ISAPI metadata, JPEG snapshots, and a multiplexed WebSocket multi-channel grid (`1×1`–`4×4`) with digital zoom/pan.
  - **Wi-Fi / IP Camera Setup:** Presets for TP-Link Tapo, CP Plus Ezykam / Tuya, Hikvision / Ezviz, Dahua / Imou, Reolink, and custom RTSP URLs with auto-path probing and live MJPEG preview.
  - **Unified Camera Wall:** Merge DVR channels, Wi-Fi cameras, and custom RTSP streams onto a single live multi-view screen.
- **Persistent SQLite Inventory (`data/lan_lens.db`):**
  - Remembers custom device names, category overrides, notes, starred devices, plugin configurations, and first/last seen timestamps across scans.

## Quick Start

```powershell
git clone <your-repo-url>
cd lan-lens

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

Then open [http://127.0.0.1:8420](http://127.0.0.1:8420) in your browser and click **Scan Network**.

## Running Tests

```powershell
.\.venv\Scripts\pytest.exe -v
```
