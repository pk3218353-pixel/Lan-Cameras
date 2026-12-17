"""Dedicated plugins for Routers/Gateways and Range Extenders/Mesh APs."""

from __future__ import annotations

from typing import Any

from backend.models import DeviceActionDescriptor, DeviceCategory, DeviceRecord
from backend.plugins.base import DevicePlugin


class NetworkInfraPlugin(DevicePlugin):
    plugin_id = "network_infra"
    title = "Router / Range Extender"
    supported_categories = (DeviceCategory.ROUTER, DeviceCategory.EXTENDER)

    def build_summary(self, device: DeviceRecord) -> dict[str, Any]:
        ports = {p.port for p in device.open_ports}
        return {
            "role": "Primary Gateway" if device.is_gateway else "Range Extender / AP",
            "dns_service": 53 in ports,
            "ssh_enabled": 22 in ports,
            "telnet_warning": 23 in ports,
            "upnp_model": device.upnp_info.get("model_name") or device.upnp_info.get("friendly_name"),
            "admin_url": device.http_info.get("base_url") or (f"http://{device.ip}" if 80 in ports else None),
        }

    def build_actions(self, device: DeviceRecord) -> list[DeviceActionDescriptor]:
        actions: list[DeviceActionDescriptor] = []
        admin_url = device.http_info.get("base_url") or (f"http://{device.ip}" if any(p.port == 80 for p in device.open_ports) else None)
        if admin_url:
            actions.append(
                DeviceActionDescriptor(
                    id="open_web_ui",
                    label="Open Admin Console",
                    description=f"Open router/extender management interface at {admin_url}",
                    status="ready",
                    kind="link",
                    url=admin_url,
                )
            )
        actions.append(
            DeviceActionDescriptor(
                id="wifi_topology",
                label="Wi-Fi / Mesh Diagnostics",
                description="Future module: Uplink link quality, connected client mapping, and WAN health",
                status="planned",
                kind="config",
            )
        )
        return actions
