"""FastAPI server, REST API, and WebSocket hub for LAN Lens."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend import db
from backend.config import APP_NAME, APP_VERSION, FRONTEND_DIR
from backend.models import DeviceRecord, DeviceUpdatePayload, ScanRequest
from backend.plugins.camera_routes import router as camera_router
from backend.plugins.dvr_routes import router as dvr_router
from backend.plugins.registry import plugin_registry
from backend.plugins.wall_routes import router as wall_router
from backend.scanner.engine import scan_engine
from backend.scanner.net_utils import get_local_interfaces


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
app.include_router(dvr_router)
app.include_router(camera_router)
app.include_router(wall_router)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def index():
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="Frontend assets missing")
    return FileResponse(str(index_file))


@app.get("/api/health")
async def health():
    return {"status": "ok", "app": APP_NAME, "version": APP_VERSION}


@app.get("/api/interfaces")
async def list_interfaces():
    return [iface.model_dump() for iface in get_local_interfaces()]


@app.get("/api/plugins")
async def list_plugins():
    return plugin_registry.list_plugins_catalog()


@app.get("/api/devices", response_model=list[DeviceRecord])
async def get_devices(
    category: str | None = None,
    online_only: bool = False,
    q: str | None = None,
):
    devices = db.list_devices()
    if online_only:
        devices = [d for d in devices if d.is_online]
    if category and category != "all":
        devices = [d for d in devices if (d.custom_category or d.category).value == category]
    if q:
        needle = q.strip().lower()
        devices = [
            d
            for d in devices
            if needle in d.display_name.lower()
            or needle in d.ip.lower()
            or (d.mac and needle in d.mac.lower())
            or (d.vendor and needle in d.vendor.lower())
            or (d.hostname and needle in d.hostname.lower())
            or any(needle in s.lower() for s in d.mdns_services)
        ]
    return devices


@app.get("/api/devices/{device_id:path}", response_model=DeviceRecord)
async def get_device_detail(device_id: str):
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


@app.patch("/api/devices/{device_id:path}", response_model=DeviceRecord)
async def patch_device(device_id: str, payload: DeviceUpdatePayload):
    updated = db.update_device_overrides(device_id, payload)
    if not updated:
        raise HTTPException(status_code=404, detail="Device not found")
    plugin_registry.enrich_device(updated)
    db.save_device_record(updated)
    return updated


@app.delete("/api/devices/{device_id:path}")
async def remove_device(device_id: str):
    deleted = db.delete_device(device_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Device not found")
    return {"deleted": True, "id": device_id}


@app.post("/api/devices/{device_id:path}/actions/{action_id}")
async def run_device_action(device_id: str, action_id: str):
    device = db.get_device(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return await plugin_registry.execute_action(device, action_id)


@app.post("/api/scan")
async def trigger_scan(req: ScanRequest | None = None):
    req = req or ScanRequest()
    progress = await scan_engine.start_scan(requested_cidr=req.cidr, deep_scan=req.deep_scan)
    return progress.model_dump()


@app.get("/api/scan/status")
async def get_scan_status():
    return scan_engine.current_progress.model_dump()


@app.get("/api/scan/history")
async def get_scan_history():
    return [s.model_dump() for s in db.list_scan_history()]


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    queue = scan_engine.subscribe()
    try:
        await websocket.send_json(
            {"type": "scan_progress", "data": scan_engine.current_progress.model_dump()}
        )
        while True:
            event = await queue.get()
            await websocket.send_json(event)
    except WebSocketDisconnect:
        pass
    finally:
        scan_engine.unsubscribe(queue)
