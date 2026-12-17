"""FastAPI routes for the DVR / NVR plugin (config, channel probing, snapshot, live MJPEG)."""

from __future__ import annotations

from datetime import datetime, timezone
import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from backend import db
from backend.plugins.dvr_service import (
    DVR_PROFILES,
    build_rtsp_url,
    probe_dvr_channels,
    suggest_profile_for_device,
)
from backend.plugins.stream_manager import (
    capture_rtsp_snapshot,
    iter_rtsp_jpeg_frames,
    stream_rtsp_mjpeg,
)

router = APIRouter(prefix="/api/plugins/dvr", tags=["dvr"])


class DvrConfigPayload(BaseModel):
    profile_id: str = "cp_plus_dahua"
    username: str = "admin"
    password: str | None = None
    keep_password: bool = True
    rtsp_port: int = Field(default=554, ge=1, le=65535)
    http_port: int = Field(default=80, ge=1, le=65535)
    channel_count: int = Field(default=8, ge=1, le=32)
    channel_names: dict[str, str] = Field(default_factory=dict)
    custom_main_template: str | None = None
    custom_sub_template: str | None = None


def _get_dvr_device_and_config(device_id: str):
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    saved = db.get_plugin_config(device_id, "dvr")
    ports = [p.port for p in device.open_ports]
    default_profile = suggest_profile_for_device(device.vendor, device.display_name, ports)
    config = {
        "profile_id": saved.get("profile_id") or default_profile,
        "username": saved.get("username", "admin"),
        "password": saved.get("password", ""),
        "rtsp_port": saved.get("rtsp_port") or (8554 if 8554 in ports and 554 not in ports else 554),
        "http_port": saved.get("http_port") or (8080 if 8080 in ports and 80 not in ports else 80),
        "channel_count": saved.get("channel_count") or DVR_PROFILES[default_profile].default_channels,
        "channel_names": saved.get("channel_names") or {},
        "custom_main_template": saved.get("custom_main_template"),
        "custom_sub_template": saved.get("custom_sub_template"),
        "last_probe": saved.get("last_probe"),
    }
    return device, config


def _sanitize_config_for_client(config: dict[str, Any]) -> dict[str, Any]:
    out = dict(config)
    pw = out.pop("password", "")
    out["has_password"] = bool(pw)
    return out


@router.get("/profiles")
async def list_dvr_profiles():
    return [
        {
            "id": p.id,
            "label": p.label,
            "description": p.description,
            "main_template": p.main_template,
            "sub_template": p.sub_template,
            "default_channels": p.default_channels,
        }
        for p in DVR_PROFILES.values()
    ]


@router.get("/{device_id}/config")
async def get_dvr_config(device_id: str):
    _, config = _get_dvr_device_and_config(device_id)
    return _sanitize_config_for_client(config)


@router.put("/{device_id}/config")
async def save_dvr_config(device_id: str, payload: DvrConfigPayload):
    _, existing = _get_dvr_device_and_config(device_id)
    if payload.profile_id not in DVR_PROFILES:
        raise HTTPException(status_code=400, detail="Unsupported DVR profile")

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
        "http_port": payload.http_port,
        "channel_count": payload.channel_count,
        "channel_names": payload.channel_names,
        "custom_main_template": payload.custom_main_template,
        "custom_sub_template": payload.custom_sub_template,
        "last_probe": existing.get("last_probe"),
    }
    db.set_plugin_config(device_id, "dvr", merged, datetime.now(timezone.utc).isoformat())
    return _sanitize_config_for_client(merged)


@router.post("/{device_id}/probe")
async def probe_dvr(device_id: str):
    device, config = _get_dvr_device_and_config(device_id)
    probe_result = await probe_dvr_channels(ip=device.ip, config=config)

    # Auto-save discovered channel titles if user hadn't set custom ones
    channel_names = dict(config.get("channel_names") or {})
    for ch in probe_result["channels"]:
        key = str(ch["channel"])
        if key not in channel_names and ch.get("name"):
            channel_names[key] = ch["name"]

    config["channel_names"] = channel_names
    config["last_probe"] = probe_result
    db.set_plugin_config(device_id, "dvr", config, datetime.now(timezone.utc).isoformat())
    return probe_result


@router.get("/{device_id}/channels/{channel}/snapshot.jpg")
async def get_channel_snapshot(
    device_id: str,
    channel: int,
    stream: str = Query(default="sub", pattern="^(main|sub)$"),
):
    if channel < 1 or channel > 64:
        raise HTTPException(status_code=400, detail="Channel must be between 1 and 64")
    device, config = _get_dvr_device_and_config(device_id)
    rtsp_url = build_rtsp_url(
        ip=device.ip,
        profile_id=config["profile_id"],
        channel=channel,
        stream=stream,
        username=config.get("username", ""),
        password=config.get("password", ""),
        rtsp_port=int(config.get("rtsp_port", 554)),
        custom_main_template=config.get("custom_main_template"),
        custom_sub_template=config.get("custom_sub_template"),
    )
    try:
        jpg = await capture_rtsp_snapshot(rtsp_url)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Snapshot failed: {exc}")
    return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/{device_id}/channels/{channel}/stream.mjpeg")
async def stream_channel_mjpeg(
    device_id: str,
    channel: int,
    stream: str = Query(default="sub", pattern="^(main|sub)$"),
    fps: int = Query(default=10, ge=1, le=25),
    width: int = Query(default=960, ge=320, le=1920),
):
    if channel < 1 or channel > 64:
        raise HTTPException(status_code=400, detail="Channel must be between 1 and 64")
    device, config = _get_dvr_device_and_config(device_id)
    rtsp_url = build_rtsp_url(
        ip=device.ip,
        profile_id=config["profile_id"],
        channel=channel,
        stream=stream,
        username=config.get("username", ""),
        password=config.get("password", ""),
        rtsp_port=int(config.get("rtsp_port", 554)),
        custom_main_template=config.get("custom_main_template"),
        custom_sub_template=config.get("custom_sub_template"),
    )
    return StreamingResponse(
        stream_rtsp_mjpeg(rtsp_url, fps=fps, max_width=width),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store"},
    )


@router.websocket("/{device_id}/ws")
async def stream_dvr_multiplex_ws(
    websocket: WebSocket,
    device_id: str,
    channels: str = "1,2,3,4",
    stream: str = "sub",
    fps: int = 10,
    width: int = 720,
):
    """
    Multiplex live JPEG frames for many DVR channels over a single WebSocket connection.
    Binary frame layout: [1-byte channel_id][raw JPEG bytes].
    Avoids the browser HTTP/1.1 6-connection-per-origin limit for 5..16 simultaneous cameras.
    """
    await websocket.accept()
    try:
        device, config = _get_dvr_device_and_config(device_id)
    except HTTPException:
        await websocket.close(code=1008)
        return

    parsed_channels: list[int] = []
    for part in channels.split(","):
        part = part.strip()
        if part.isdigit():
            ch = int(part)
            if 1 <= ch <= 64 and ch not in parsed_channels:
                parsed_channels.append(ch)
    if not parsed_channels:
        parsed_channels = [1]

    safe_stream = "main" if stream == "main" else "sub"
    send_lock = asyncio.Lock()

    async def _pump_channel(ch: int) -> None:
        rtsp_url = build_rtsp_url(
            ip=device.ip,
            profile_id=config["profile_id"],
            channel=ch,
            stream=safe_stream,
            username=config.get("username", ""),
            password=config.get("password", ""),
            rtsp_port=int(config.get("rtsp_port", 554)),
            custom_main_template=config.get("custom_main_template"),
            custom_sub_template=config.get("custom_sub_template"),
        )
        ch_byte = bytes([ch])
        sent_any = False
        try:
            async for frame in iter_rtsp_jpeg_frames(
                rtsp_url, fps=fps, max_width=width, quality=5 if safe_stream == "sub" else 3
            ):
                sent_any = True
                async with send_lock:
                    await websocket.send_bytes(ch_byte + frame)
        except WebSocketDisconnect:
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            try:
                async with send_lock:
                    await websocket.send_json({"type": "channel_error", "channel": ch, "error": str(exc)})
            except Exception:
                pass
            return

        if not sent_any:
            try:
                async with send_lock:
                    await websocket.send_json(
                        {"type": "channel_error", "channel": ch, "error": "Stream ended or could not decode frames"}
                    )
            except Exception:
                pass

    tasks = [asyncio.create_task(_pump_channel(ch)) for ch in parsed_channels]
    try:
        while True:
            # Keep reading client pings/disconnects
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
