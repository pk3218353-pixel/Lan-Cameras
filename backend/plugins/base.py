"""Base interface for device-type plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from backend.models import DeviceActionDescriptor, DeviceCategory, DeviceRecord


class DevicePlugin(ABC):
    """Base class for dedicated per-device-type capabilities and future feature modules."""

    plugin_id: str = "generic"
    title: str = "Generic Device"
    supported_categories: tuple[DeviceCategory, ...] = ()

    @abstractmethod
    def build_summary(self, device: DeviceRecord) -> dict[str, Any]:
        """Return structured plugin-specific summary fields for the device."""

    @abstractmethod
    def build_actions(self, device: DeviceRecord) -> list[DeviceActionDescriptor]:
        """Return available & upcoming dedicated actions for this device."""

    def enrich(self, device: DeviceRecord) -> None:
        """Attach plugin metadata and action descriptors to a DeviceRecord."""
        device.plugin_id = self.plugin_id
        device.plugin_summary = self.build_summary(device)
        actions = self.build_actions(device)

        # Universal web portal link if HTTP/HTTPS is open and not already added
        web_url = device.http_info.get("base_url") or device.upnp_info.get("presentation_url")
        if web_url and not any(a.id == "open_web_ui" for a in actions):
            actions.insert(
                0,
                DeviceActionDescriptor(
                    id="open_web_ui",
                    label="Open Web Interface",
                    description=f"Open device web portal at {web_url}",
                    status="ready",
                    kind="link",
                    url=web_url,
                ),
            )

        # Universal live diagnostics
        actions.append(
            DeviceActionDescriptor(
                id="deep_probe",
                label="Refresh Ports & Banners",
                description="Re-scan ports, latency, and HTTP banners on this host",
                status="ready",
                kind="probe",
            )
        )
        device.actions = actions
