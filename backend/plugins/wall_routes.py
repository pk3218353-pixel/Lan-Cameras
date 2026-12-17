"""Unified Camera Wall API: merge DVR channels, Wi-Fi cameras, and custom RTSP streams onto one screen."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from backend import db
from backend.models import DeviceCategory
from backend.plugins.camera_routes import get_camera_device_and_config
from backend.plugins.camera_service import build_camera_rtsp_url
from backend.plugins.dvr_routes import _get_dvr_device_and_config
from backend.plugins.dvr_service import build_rtsp_url as build_dvr_rtsp_url
from backend.plugins.dvr_service import redact_rtsp_url
from backend.plugins.stream_manager import capture_rtsp_snapshot, iter_rtsp_jpeg_frames

router = APIRouter(prefix="/api/plugins/wall", tags=["camera_wall"])

WALL_GLOBAL_ID = "__global__"
WALL_PLUGIN_ID = "camera_wall"


class WallCameraItem(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    source_type: Literal["dvr_channel", "wifi_camera", "custom_rtsp"]
    label: str
    device_id: str | None = None
    channel: int | None = None
    main_url: str | None = None
    sub_url: str | None = None
    enabled: bool = True


class WallItemsPayload(BaseModel):
    items: list[WallCameraItem]


def load_wall_items() -> list[WallCameraItem]:
    saved = db.get_plugin_config(WALL_GLOBAL_ID, WALL_PLUGIN_ID)
    raw_items = saved.get("items", [])
    return [WallCameraItem.model_validate(item) for item in raw_items]


def save_wall_items(items: list[WallCameraItem]) -> list[WallCameraItem]:
    payload = {"items": [item.model_dump() for item in items]}
    db.set_plugin_config(
        WALL_GLOBAL_ID, WALL_PLUGIN_ID, payload, datetime.now(timezone.utc).isoformat()
    )
    return items


def _resolve_wall_item_rtsp(item: WallCameraItem, stream: str = "sub") -> tuple[str, str]:
    """Resolve (rtsp_url, source_badge) for any WallCameraItem."""
    if item.source_type == "dvr_channel":
        if not item.device_id or not item.channel:
            raise ValueError("DVR channel item missing device_id or channel")
        device, cfg = _get_dvr_device_and_config(item.device_id)
        url = build_dvr_rtsp_url(
            ip=device.ip,
            profile_id=cfg["profile_id"],
            channel=item.channel,
            stream=stream,
            username=cfg.get("username", ""),
            password=cfg.get("password", ""),
            rtsp_port=int(cfg.get("rtsp_port", 554)),
            custom_main_template=cfg.get("custom_main_template"),
            custom_sub_template=cfg.get("custom_sub_template"),
        )
        return url, f"DVR CH{item.channel} ({device.ip})"

    if item.source_type == "wifi_camera":
        if not item.device_id:
            raise ValueError("Wi-Fi camera item missing device_id")
        device, cfg = get_camera_device_and_config(item.device_id)
        url = build_camera_rtsp_url(ip=device.ip, config=cfg, stream=stream)
        return url, f"Wi-Fi ({device.ip})"

    # custom_rtsp
    url = (item.main_url if stream == "main" else item.sub_url) or item.main_url or item.sub_url or ""
    if not url.startswith("rtsp://"):
        raise ValueError("Custom RTSP URL must start with rtsp://")
    return url, "Custom RTSP"


def _sanitize_wall_item_for_client(item: WallCameraItem) -> dict[str, Any]:
    data = item.model_dump()
    if data.get("main_url"):
        data["main_url_redacted"] = redact_rtsp_url(data["main_url"])
        data.pop("main_url", None)
    if data.get("sub_url"):
        data["sub_url_redacted"] = redact_rtsp_url(data["sub_url"])
        data.pop("sub_url", None)
    return data


@router.get("/sources")
async def list_available_wall_sources():
    """Return all LAN DVRs (with their channels) and Wi-Fi/IP cameras available to merge on the Wall."""
    devices = db.list_devices()
    dvrs: list[dict[str, Any]] = []
    cameras: list[dict[str, Any]] = []

    for d in devices:
        cat = d.custom_category or d.category
        ports = {p.port for p in d.open_ports}
        is_tuya_or_rtsp = "Tuya-UDP" in d.discovery_sources or 554 in ports or 2020 in ports or 6668 in ports

        if cat == DeviceCategory.DVR:
            _, cfg = _get_dvr_device_and_config(d.id)
            last_probe = cfg.get("last_probe") or {}
            probed_map = {c["channel"]: c for c in last_probe.get("channels", [])}
            ch_count = int(cfg.get("channel_count") or 8)
            names = cfg.get("channel_names") or {}
            channels = []
            for ch in range(1, ch_count + 1):
                p = probed_map.get(ch)
                channels.append(
                    {
                        "channel": ch,
                        "name": names.get(str(ch)) or (p.get("name") if p else None) or f"Camera {ch}",
                        "active": p.get("active") if p else None,
                        "codec": p.get("codec") if p else None,
                    }
                )
            dvrs.append(
                {
                    "device_id": d.id,
                    "display_name": d.display_name,
                    "ip": d.ip,
                    "vendor": d.vendor,
                    "is_online": d.is_online,
                    "configured": bool(cfg.get("password") or cfg.get("username")),
                    "channels": channels,
                }
            )
        elif cat == DeviceCategory.CAMERA or is_tuya_or_rtsp:
            if cat == DeviceCategory.ROUTER:
                continue
            _, cfg = get_camera_device_and_config(d.id)
            last_probe = cfg.get("last_probe") or {}
            cameras.append(
                {
                    "device_id": d.id,
                    "display_name": d.display_name,
                    "ip": d.ip,
                    "vendor": d.vendor,
                    "category": cat.value,
                    "is_online": d.is_online,
                    "profile_id": cfg.get("profile_id"),
                    "configured": bool(cfg.get("username") or cfg.get("custom_main_url") or last_probe.get("ok")),
                    "probe_ok": bool(last_probe.get("ok")),
                    "ports": sorted(ports),
                }
            )

    return {"dvrs": dvrs, "cameras": cameras}


@router.get("/items")
async def get_wall_items():
    items = load_wall_items()
    return [_sanitize_wall_item_for_client(i) for i in items]


@router.put("/items")
async def put_wall_items(payload: WallItemsPayload):
    # Preserve existing custom_rtsp URLs if client sent back redacted items without raw URLs
    existing_by_id = {i.id: i for i in load_wall_items()}
    merged: list[WallCameraItem] = []
    for item in payload.items:
        if item.source_type == "custom_rtsp" and not item.main_url and item.id in existing_by_id:
            prev = existing_by_id[item.id]
            item.main_url = prev.main_url
            item.sub_url = item.sub_url or prev.sub_url
        merged.append(item)
    save_wall_items(merged)
    return [_sanitize_wall_item_for_client(i) for i in merged]


@router.get("/items/{item_id}/snapshot.jpg")
async def get_wall_item_snapshot(
    item_id: str,
    stream: str = Query(default="sub", pattern="^(main|sub)$"),
):
    items = load_wall_items()
    item = next((i for i in items if i.id == item_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Wall camera item not found")
    try:
        rtsp_url, _ = _resolve_wall_item_rtsp(item, stream=stream)
        jpg = await capture_rtsp_snapshot(rtsp_url)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Snapshot failed: {exc}")
    return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.websocket("/ws")
async def stream_wall_multiplex_ws(
    websocket: WebSocket,
    item_ids: str = "",
    stream: str = "sub",
    fps: int = 10,
    width: int = 720,
):
    """
    Stream ALL merged cameras (DVR channels + Wi-Fi cameras + custom RTSP) over one WebSocket.
    Binary frame layout: [1-byte slot_index (0..N-1)][raw JPEG bytes].
    """
    await websocket.accept()
    all_items = {i.id: i for i in load_wall_items()}
    requested_ids = [x.strip() for x in item_ids.split(",") if x.strip()]
    selected_items = [all_items[iid] for iid in requested_ids if iid in all_items]

    if not selected_items:
        await websocket.close(code=1008)
        return

    safe_stream = "main" if stream == "main" else "sub"
    send_lock = asyncio.Lock()

    async def _pump_slot(slot_idx: int, item: WallCameraItem) -> None:
        slot_byte = bytes([slot_idx])
        try:
            rtsp_url, _ = _resolve_wall_item_rtsp(item, stream=safe_stream)
        except Exception as exc:
            try:
                async with send_lock:
                    await websocket.send_json({"type": "slot_error", "slot": slot_idx, "item_id": item.id, "error": str(exc)})
            except Exception:
                pass
            return

        sent_any = False
        try:
            async for frame in iter_rtsp_jpeg_frames(
                rtsp_url, fps=fps, max_width=width, quality=5 if safe_stream == "sub" else 3
            ):
                sent_any = True
                async with send_lock:
                    await websocket.send_bytes(slot_byte + frame)
        except WebSocketDisconnect:
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            try:
                async with send_lock:
                    await websocket.send_json({"type": "slot_error", "slot": slot_idx, "item_id": item.id, "error": str(exc)})
            except Exception:
                pass
            return

        if not sent_any:
            try:
                async with send_lock:
                    await websocket.send_json(
                        {"type": "slot_error", "slot": slot_idx, "item_id": item.id, "error": "No video frames received (check credentials/RTSP path)"}
                    )
            except Exception:
                pass

    tasks = [asyncio.create_task(_pump_slot(idx, item)) for idx, item in enumerate(selected_items[:64])]
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
