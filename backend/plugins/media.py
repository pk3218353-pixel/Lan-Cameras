"""Dedicated plugins for Set-Top Boxes and Smart TVs."""

from __future__ import annotations

from typing import Any

from backend.models import DeviceActionDescriptor, DeviceCategory, DeviceRecord
from backend.plugins.base import DevicePlugin


class MediaDevicePlugin(DevicePlugin):
    plugin_id = "media"
    title = "Set-Top Box / Smart TV"
    supported_categories = (DeviceCategory.SET_TOP_BOX, DeviceCategory.SMART_TV)

    def build_summary(self, device: DeviceRecord) -> dict[str, Any]:
        ports = {p.port for p in device.open_ports}
        return {
            "cast_supported": 8008 in ports or 8009 in ports or "_googlecast._tcp" in " ".join(device.mdns_services),
            "adb_debugging": 5555 in ports,
            "airplay_supported": 7000 in ports or "_airplay._tcp" in " ".join(device.mdns_services),
            "upnp_friendly_name": device.upnp_info.get("friendly_name"),
            "model": device.upnp_info.get("model_name"),
        }

    def build_actions(self, device: DeviceRecord) -> list[DeviceActionDescriptor]:
        ports = {p.port for p in device.open_ports}
        actions: list[DeviceActionDescriptor] = []
        if 8008 in ports or 8009 in ports:
            actions.append(
                DeviceActionDescriptor(
                    id="cast_info",
                    label="Google Cast / Android TV Detected",
                    description="Cast receiver ports (8008/8009) active on this device",
                    status="ready",
                    kind="info",
                )
            )
        actions.append(
            DeviceActionDescriptor(
                id="remote_control",
                label="Virtual Remote & Media Cast",
                description="Future module: Send D-pad remote commands, launch apps, or cast URLs",
                status="planned",
                kind="config",
            )
        )
        return actions
