"""Wi-Fi / IP Camera vendor profiles, RTSP URL builders, and auto-path probing."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from backend.plugins.dvr_service import probe_rtsp_describe, redact_rtsp_url


@dataclass(frozen=True)
class CameraVendorProfile:
    id: str
    label: str
    description: str
    main_paths: tuple[str, ...]
    sub_paths: tuple[str, ...]


CAMERA_PROFILES: dict[str, CameraVendorProfile] = {
    "tapo": CameraVendorProfile(
        id="tapo",
        label="TP-Link Tapo (C100/C200/C310/etc.)",
        description="Uses the Camera Account set in Tapo App -> Device Settings -> Advanced -> Camera Account",
        main_paths=("/stream1",),
        sub_paths=("/stream2", "/stream1"),
    ),
    "ezykam_tuya": CameraVendorProfile(
        id="ezykam_tuya",
        label="CP Plus Ezykam / Tuya Smart Camera",
        description="RTSP over LAN when enabled in Ezykam+/SmartLife settings (port 554 or 8554)",
        main_paths=("/h264_stream", "/live/ch0", "/11", "/stream1", "/ch0_0.h264"),
        sub_paths=("/live/ch1", "/12", "/stream2", "/h264_stream", "/ch0_1.h264"),
    ),
    "hikvision_cam": CameraVendorProfile(
        id="hikvision_cam",
        label="Hikvision / Ezviz IP Camera",
        description="Hikvision / Ezviz RTSP streaming paths",
        main_paths=("/Streaming/Channels/101", "/h264/ch1/main/av_stream"),
        sub_paths=("/Streaming/Channels/102", "/h264/ch1/sub/av_stream"),
    ),
    "dahua_cam": CameraVendorProfile(
        id="dahua_cam",
        label="Dahua / CP Plus IP Camera / Imou",
        description="Dahua / CP Plus / Imou standalone IP camera RTSP paths",
        main_paths=("/cam/realmonitor?channel=1&subtype=0",),
        sub_paths=("/cam/realmonitor?channel=1&subtype=1", "/cam/realmonitor?channel=1&subtype=0"),
    ),
    "reolink": CameraVendorProfile(
        id="reolink",
        label="Reolink IP Camera",
        description="Reolink main & sub RTSP preview paths",
        main_paths=("/h264Preview_01_main",),
        sub_paths=("/h264Preview_01_sub", "/h264Preview_01_main"),
    ),
    "custom": CameraVendorProfile(
        id="custom",
        label="Custom RTSP URL",
        description="Enter exact RTSP URLs or path (e.g. /stream1)",
        main_paths=("/stream1", "/"),
        sub_paths=("/stream2", "/stream1"),
    ),
}


def suggest_camera_profile(vendor: str | None, display_name: str | None, open_ports: list[int], sources: list[str]) -> str:
    blob = f"{vendor or ''} {display_name or ''}".lower()
    if "tp-link" in blob or "tapo" in blob or 2020 in open_ports:
        return "tapo"
    if "ezykam" in blob or "ezycam" in blob or "tuya" in blob or "Tuya-UDP" in sources or 6668 in open_ports:
        return "ezykam_tuya"
    if "hikvision" in blob or "ezviz" in blob:
        return "hikvision_cam"
    if "dahua" in blob or "cp plus" in blob or "imou" in blob:
        return "dahua_cam"
    if "reolink" in blob:
        return "reolink"
    return "tapo" if 554 in open_ports else "custom"


def _format_auth_rtsp(
    ip: str,
    port: int,
    path: str,
    username: str = "",
    password: str = "",
) -> str:
    if path.startswith("rtsp://"):
        return path
    clean_path = path if path.startswith("/") else f"/{path}"
    user_enc = quote(username or "", safe="")
    pass_enc = quote(password or "", safe="")
    if username and password:
        auth = f"{user_enc}:{pass_enc}@"
    elif username:
        auth = f"{user_enc}@"
    else:
        auth = ""
    return f"rtsp://{auth}{ip}:{port}{clean_path}"


def build_camera_rtsp_url(
    *,
    ip: str,
    config: dict[str, Any],
    stream: str = "sub",
) -> str:
    """Resolve the active Main or Sub RTSP URL for a Wi-Fi / IP camera."""
    profile_id = config.get("profile_id") or "tapo"
    username = config.get("username") or ""
    password = config.get("password") or ""
    rtsp_port = int(config.get("rtsp_port") or 554)

    if stream == "main" and config.get("custom_main_url"):
        return _format_auth_rtsp(ip, rtsp_port, config["custom_main_url"], username, password)
    if stream == "sub" and config.get("custom_sub_url"):
        return _format_auth_rtsp(ip, rtsp_port, config["custom_sub_url"], username, password)

    detected_main = config.get("detected_main_path")
    detected_sub = config.get("detected_sub_path")
    if stream == "main" and detected_main:
        return _format_auth_rtsp(ip, rtsp_port, detected_main, username, password)
    if stream == "sub" and detected_sub:
        return _format_auth_rtsp(ip, rtsp_port, detected_sub, username, password)

    profile = CAMERA_PROFILES.get(profile_id, CAMERA_PROFILES["custom"])
    path = profile.main_paths[0] if stream == "main" else profile.sub_paths[0]
    return _format_auth_rtsp(ip, rtsp_port, path, username, password)


async def probe_camera_streams(ip: str, config: dict[str, Any]) -> dict[str, Any]:
    """Probe candidate Main/Sub RTSP paths for a Wi-Fi/IP camera and find working streams."""
    profile_id = config.get("profile_id") or "tapo"
    username = config.get("username") or ""
    password = config.get("password") or ""
    rtsp_port = int(config.get("rtsp_port") or 554)
    profile = CAMERA_PROFILES.get(profile_id, CAMERA_PROFILES["custom"])

    main_candidates = list(profile.main_paths)
    sub_candidates = list(profile.sub_paths)
    if config.get("custom_main_url"):
        main_candidates.insert(0, config["custom_main_url"])
    if config.get("custom_sub_url"):
        sub_candidates.insert(0, config["custom_sub_url"])

    # Also test common fallback paths across brands if primary profile didn't match
    fallback_paths = ["/stream1", "/stream2", "/live/ch0", "/h264_stream", "/Streaming/Channels/101"]
    for fp in fallback_paths:
        if fp not in main_candidates:
            main_candidates.append(fp)

    async def _test_path(path: str) -> tuple[str, dict[str, Any]]:
        url = _format_auth_rtsp(ip, rtsp_port, path, username, password)
        res = await probe_rtsp_describe(url, timeout_s=3.0)
        res["path"] = path
        res["url_redacted"] = redact_rtsp_url(url)
        return path, res

    # Deduplicate while preserving order
    unique_paths = list(dict.fromkeys(main_candidates + sub_candidates))
    results = await asyncio.gather(*(_test_path(p) for p in unique_paths))
    by_path = dict(results)

    working_main = next((p for p in main_candidates if by_path[p]["active"]), None)
    working_sub = next((p for p in sub_candidates if by_path[p]["active"]), None) or working_main

    auth_error = any(r["status_code"] == 401 for _, r in results)
    conn_error = all(r["status_code"] == 0 for _, r in results)

    return {
        "ok": bool(working_main or working_sub),
        "auth_error": auth_error and not bool(working_main or working_sub),
        "unreachable": conn_error,
        "detected_main_path": working_main,
        "detected_sub_path": working_sub,
        "codec": (by_path[working_main]["codec"] if working_main else None),
        "attempts": [by_path[p] for p in unique_paths[:8]],
    }
