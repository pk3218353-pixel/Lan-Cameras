"""Dedicated plugins for IP Cameras and DVRs / NVRs."""

from __future__ import annotations

from typing import Any

from backend import db
from backend.models import DeviceActionDescriptor, DeviceCategory, DeviceRecord
from backend.plugins.base import DevicePlugin
from backend.plugins.camera_service import suggest_camera_profile
from backend.plugins.dvr_service import suggest_profile_for_device


class CameraPlugin(DevicePlugin):
    plugin_id = "camera"
    title = "Wi-Fi / IP Camera"
    supported_categories = (DeviceCategory.CAMERA,)

    def build_summary(self, device: DeviceRecord) -> dict[str, Any]:
        ports = {p.port for p in device.open_ports}
        saved = db.get_plugin_config(device.id, "camera")
        profile_id = saved.get("profile_id") or suggest_camera_profile(
            device.vendor, device.display_name, list(ports), device.discovery_sources
        )
        rtsp_port = saved.get("rtsp_port") or (554 if 554 in ports else (8554 if 8554 in ports else None))
        onvif_urls = device.onvif_info.get("xaddrs", [])
        return {
            "profile_id": profile_id,
            "configured": bool(saved.get("username") or saved.get("custom_main_url") or saved.get("last_probe", {}).get("ok")),
            "rtsp_port": rtsp_port,
            "rtsp_url_template": f"rtsp://{device.ip}:{rtsp_port}/" if rtsp_port else None,
            "onvif_supported": bool(onvif_urls or 8899 in ports or 2020 in ports),
            "onvif_xaddrs": onvif_urls,
            "hardware_model": device.onvif_info.get("hardware") or device.upnp_info.get("model_name"),
            "web_portal": device.http_info.get("base_url"),
        }

    def build_actions(self, device: DeviceRecord) -> list[DeviceActionDescriptor]:
        ports = {p.port for p in device.open_ports}
        actions: list[DeviceActionDescriptor] = [
            DeviceActionDescriptor(
                id="camera_live_view",
                label="Open Camera Setup & Live View",
                description="Configure camera account, auto-detect RTSP stream, preview live, or add to Camera Wall",
                status="ready",
                kind="camera_view",
            )
        ]
        if 554 in ports or 8554 in ports:
            actions.append(
                DeviceActionDescriptor(
                    id="probe_rtsp",
                    label="Probe RTSP Stream",
                    description="Check RTSP OPTIONS handshake and media server headers",
                    status="ready",
                    kind="probe",
                    metadata={"port": 554 if 554 in ports else 8554},
                )
            )
        return actions


class DvrPlugin(DevicePlugin):
    plugin_id = "dvr"
    title = "DVR / NVR Recorder"
    supported_categories = (DeviceCategory.DVR,)

    def build_summary(self, device: DeviceRecord) -> dict[str, Any]:
        ports = {p.port for p in device.open_ports}
        saved = db.get_plugin_config(device.id, "dvr")
        profile_id = saved.get("profile_id") or suggest_profile_for_device(
            device.vendor, device.display_name, list(ports)
        )
        protocol_family = "Generic ONVIF/RTSP"
        if 37777 in ports or profile_id == "cp_plus_dahua":
            protocol_family = "CP Plus / Dahua (CGI + RTSP)"
        elif 34567 in ports or profile_id == "xmeye":
            protocol_family = "XMEye / NetSurveillance (TCP 34567)"
        elif (8000 in ports and 554 in ports) or profile_id == "hikvision":
            protocol_family = "Hikvision / OEM (ISAPI + RTSP)"

        last_probe = saved.get("last_probe") or {}
        return {
            "recorder_protocol": protocol_family,
            "profile_id": profile_id,
            "configured": bool(saved.get("username") and saved.get("password")),
            "channel_count": saved.get("channel_count") or 8,
            "active_channels": last_probe.get("active_channels"),
            "rtsp_port": saved.get("rtsp_port") or (554 if 554 in ports else (8554 if 8554 in ports else None)),
            "onvif_xaddrs": device.onvif_info.get("xaddrs", []),
            "web_portal": device.http_info.get("base_url"),
        }

    def build_actions(self, device: DeviceRecord) -> list[DeviceActionDescriptor]:
        ports = {p.port for p in device.open_ports}
        actions: list[DeviceActionDescriptor] = [
            DeviceActionDescriptor(
                id="dvr_multiview",
                label="Open DVR Live View & Setup",
                description="Configure DVR credentials, auto-detect channels, and watch live multi-channel streams",
                status="ready",
                kind="dvr_view",
            )
        ]
        if 554 in ports or 8554 in ports:
            actions.append(
                DeviceActionDescriptor(
                    id="probe_rtsp",
                    label="Quick RTSP Check",
                    description="Check RTSP OPTIONS response on DVR/NVR",
                    status="ready",
                    kind="probe",
                    metadata={"port": 554 if 554 in ports else 8554},
                )
            )
        return actions
