"""FastAPI routes for Wi-Fi / IP Camera configuration, RTSP probing, snapshot, and streaming."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from backend import db
from backend.plugins.camera_service import (
    CAMERA_PROFILES,
    build_camera_rtsp_url,
    probe_camera_streams,
    suggest_camera_profile,
)
from backend.plugins.stream_manager import capture_rtsp_snapshot, stream_rtsp_mjpeg

router = APIRouter(prefix="/api/plugins/camera", tags=["camera"])


class CameraConfigPayload(BaseModel):
    profile_id: str = "tapo"
    username: str = ""
    password: str | None = None
    keep_password: bool = True
    rtsp_port: int = Field(default=554, ge=1, le=65535)
    custom_main_url: str | None = None
    custom_sub_url: str | None = None


def get_camera_device_and_config(device_id: str):
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    saved = db.get_plugin_config(device_id, "camera")
    ports = [p.port for p in device.open_ports]
    default_profile = suggest_camera_profile(
        device.vendor, device.display_name, ports, device.discovery_sources
    )
    config = {
        "profile_id": saved.get("profile_id") or default_profile,
        "username": saved.get("username", ""),
        "password": saved.get("password", ""),
        "rtsp_port": saved.get("rtsp_port") or (8554 if 8554 in ports and 554 not in ports else 554),
        "custom_main_url": saved.get("custom_main_url"),
        "custom_sub_url": saved.get("custom_sub_url"),
        "detected_main_path": saved.get("detected_main_path"),
        "detected_sub_path": saved.get("detected_sub_path"),
        "last_probe": saved.get("last_probe"),
    }
    return device, config


def _sanitize_camera_config(config: dict[str, Any]) -> dict[str, Any]:
    out = dict(config)
    pw = out.pop("password", "")
    out["has_password"] = bool(pw)
    return out


@router.get("/profiles")
async def list_camera_profiles():
    return [
        {
            "id": p.id,
            "label": p.label,
            "description": p.description,
            "main_paths": list(p.main_paths),
            "sub_paths": list(p.sub_paths),
        }
        for p in CAMERA_PROFILES.values()
    ]


@router.get("/{device_id}/config")
async def get_camera_config(device_id: str):
    _, config = get_camera_device_and_config(device_id)
    return _sanitize_camera_config(config)


@router.put("/{device_id}/config")
async def save_camera_config(device_id: str, payload: CameraConfigPayload):
    _, existing = get_camera_device_and_config(device_id)
    if payload.profile_id not in CAMERA_PROFILES:
        raise HTTPException(status_code=400, detail="Unsupported camera profile")

    password = existing.get("password", "")
    if payload.password is not None and payload.password != "":
        password = payload.password
    elif not payload.keep_password:
        password = ""

    merged = {
        "profile_id": payload.profile_id,
        "username": payload.username.strip(),
        "password": password,
        "rtsp_port": payload.rtsp_port,
        "custom_main_url": (payload.custom_main_url or "").strip() or None,
        "custom_sub_url": (payload.custom_sub_url or "").strip() or None,
        "detected_main_path": existing.get("detected_main_path"),
        "detected_sub_path": existing.get("detected_sub_path"),
        "last_probe": existing.get("last_probe"),
    }
    db.set_plugin_config(device_id, "camera", merged, datetime.now(timezone.utc).isoformat())
    return _sanitize_camera_config(merged)


@router.post("/{device_id}/probe")
async def probe_camera(device_id: str):
    device, config = get_camera_device_and_config(device_id)
    probe = await probe_camera_streams(device.ip, config)
    if probe.get("detected_main_path"):
        config["detected_main_path"] = probe["detected_main_path"]
    if probe.get("detected_sub_path"):
        config["detected_sub_path"] = probe["detected_sub_path"]
    config["last_probe"] = probe
    db.set_plugin_config(device_id, "camera", config, datetime.now(timezone.utc).isoformat())
    return probe


@router.get("/{device_id}/snapshot.jpg")
async def get_camera_snapshot(
    device_id: str,
    stream: str = Query(default="sub", pattern="^(main|sub)$"),
):
    device, config = get_camera_device_and_config(device_id)
    rtsp_url = build_camera_rtsp_url(ip=device.ip, config=config, stream=stream)
    try:
        jpg = await capture_rtsp_snapshot(rtsp_url)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Snapshot failed: {exc}")
    return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{device_id}/stream.mjpeg")
async def stream_camera_mjpeg(
    device_id: str,
    stream: str = Query(default="sub", pattern="^(main|sub)$"),
    fps: int = Query(default=10, ge=1, le=25),
    width: int = Query(default=960, ge=320, le=1920),
):
    device, config = get_camera_device_and_config(device_id)
    rtsp_url = build_camera_rtsp_url(ip=device.ip, config=config, stream=stream)
    return StreamingResponse(
        stream_rtsp_mjpeg(rtsp_url, fps=fps, max_width=width),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"},
    )
