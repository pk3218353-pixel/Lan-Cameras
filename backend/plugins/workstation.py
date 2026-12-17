"""Plugins for Computers, Mobile Devices, Printers, NAS, IoT, and generic hosts."""

from __future__ import annotations

from typing import Any

from backend.models import DeviceActionDescriptor, DeviceCategory, DeviceRecord
from backend.plugins.base import DevicePlugin


class WorkstationPlugin(DevicePlugin):
    plugin_id = "workstation"
    title = "PC / Laptop / Mobile / Peripheral"
    supported_categories = (
        DeviceCategory.COMPUTER,
        DeviceCategory.MOBILE,
        DeviceCategory.PRINTER,
        DeviceCategory.NAS,
        DeviceCategory.IOT,
        DeviceCategory.UNKNOWN,
    )

    def build_summary(self, device: DeviceRecord) -> dict[str, Any]:
        ports = {p.port for p in device.open_ports}
        effective_cat = device.custom_category or device.category
        summary: dict[str, Any] = {
            "category": effective_cat.value,
            "smb_sharing": 445 in ports or 139 in ports,
            "rdp_enabled": 3389 in ports,
            "ssh_enabled": 22 in ports,
        }
        if effective_cat == DeviceCategory.MOBILE:
            summary["apple_idevice_sync"] = 62078 in ports
            summary["adb_over_wifi"] = 5555 in ports
            summary["randomized_mac"] = device.mac_is_randomized
        elif effective_cat == DeviceCategory.PRINTER:
            summary["ipp_airprint"] = 631 in ports
            summary["jetdirect_raw"] = 9100 in ports
        elif effective_cat == DeviceCategory.IOT:
            summary["mqtt"] = 1883 in ports
        return summary

    def build_actions(self, device: DeviceRecord) -> list[DeviceActionDescriptor]:
        effective_cat = device.custom_category or device.category
        actions: list[DeviceActionDescriptor] = []
        if effective_cat == DeviceCategory.COMPUTER:
            actions.append(
                DeviceActionDescriptor(
                    id="wake_on_lan",
                    label="Wake-on-LAN & Resource Monitor",
                    description="Future module: Send magic WoL packet or view shared SMB folders",
                    status="planned",
                    kind="config",
                )
            )
        elif effective_cat == DeviceCategory.MOBILE:
            actions.append(
                DeviceActionDescriptor(
                    id="mobile_presence",
                    label="Presence & Bandwidth Alerts",
                    description="Future module: Track arrival/departure alerts for this mobile device",
                    status="planned",
                    kind="info",
                )
            )
        elif effective_cat == DeviceCategory.IOT:
            actions.append(
                DeviceActionDescriptor(
                    id="iot_controls",
                    label="Smart Device Control",
                    description="Future module: MQTT / local HTTP API toggles and telemetry",
                    status="planned",
                    kind="config",
                )
            )
        return actions
