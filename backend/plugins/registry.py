"""Central registry mapping device categories to dedicated plugin modules."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from backend import db
from backend.models import DeviceCategory, DeviceRecord
from backend.plugins.base import DevicePlugin
from backend.plugins.camera import CameraPlugin, DvrPlugin
from backend.plugins.media import MediaDevicePlugin
from backend.plugins.network import NetworkInfraPlugin
from backend.plugins.workstation import WorkstationPlugin
from backend.scanner.active_probe import (
    _icmp_ping,
    probe_http_metadata,
    scan_ports_for_host,
)


class PluginRegistry:
    """Resolves the active plugin for any DeviceRecord and executes plugin actions."""

    def __init__(self) -> None:
        self._plugins: list[DevicePlugin] = [
            CameraPlugin(),
            DvrPlugin(),
            NetworkInfraPlugin(),
            MediaDevicePlugin(),
            WorkstationPlugin(),
        ]
        self._by_category: dict[DeviceCategory, DevicePlugin] = {}
        for plugin in self._plugins:
            for cat in plugin.supported_categories:
                self._by_category[cat] = plugin

    def get_plugin(self, device: DeviceRecord) -> DevicePlugin:
        effective = device.custom_category or device.category
        return self._by_category.get(effective, self._plugins[-1])

    def enrich_device(self, device: DeviceRecord) -> DeviceRecord:
        plugin = self.get_plugin(device)
        plugin.enrich(device)
        return device

    def list_plugins_catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "plugin_id": p.plugin_id,
                "title": p.title,
                "categories": [c.value for c in p.supported_categories],
            }
            for p in self._plugins
        ]

    async def execute_action(self, device: DeviceRecord, action_id: str) -> dict[str, Any]:
        if action_id == "deep_probe":
            (alive, latency), open_ports = await asyncio.gather(
                _icmp_ping(device.ip),
                scan_ports_for_host(device.ip),
            )
            http_info = await probe_http_metadata(device.ip, open_ports)
            device.is_online = alive or bool(open_ports)
            if latency is not None:
                device.latency_ms = latency
            device.open_ports = open_ports
            if http_info:
                device.http_info = http_info
            device.last_seen = datetime.now(timezone.utc).isoformat()
            self.enrich_device(device)
            db.save_device_record(device)
            return {
                "ok": True,
                "action": action_id,
                "message": f"Probed {device.ip}: {len(open_ports)} open port(s) detected.",
                "device": device.model_dump(),
            }

        if action_id == "probe_rtsp":
            ports = {p.port for p in device.open_ports}
            port = 554 if 554 in ports else (8554 if 8554 in ports else 554)
            rtsp_resp = await _probe_rtsp_options(device.ip, port)
            return {
                "ok": rtsp_resp.get("reachable", False),
                "action": action_id,
                "result": rtsp_resp,
            }

        return {
            "ok": False,
            "action": action_id,
            "message": f"Action '{action_id}' is either a client-side link or planned for the next phase.",
        }


async def _probe_rtsp_options(ip: str, port: int) -> dict[str, Any]:
    """Send an unauthenticated RTSP OPTIONS request to inspect camera/DVR stream readiness."""
    req = (
        f"OPTIONS rtsp://{ip}:{port}/ RTSP/1.0\r\n"
        "CSeq: 1\r\n"
        "User-Agent: LAN-Lens/0.1\r\n\r\n"
    ).encode("ascii")
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=2.0)
        writer.write(req)
        await writer.drain()
        data = await asyncio.wait_for(reader.read(1024), timeout=2.0)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        text = data.decode("utf-8", errors="ignore")
        first_line = text.splitlines()[0] if text else ""
        headers = {}
        for line in text.splitlines()[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        return {
            "reachable": True,
            "port": port,
            "status_line": first_line,
            "public_methods": headers.get("public"),
            "server": headers.get("server"),
        }
    except Exception as exc:
        return {"reachable": False, "port": port, "error": str(exc)}


plugin_registry = PluginRegistry()
