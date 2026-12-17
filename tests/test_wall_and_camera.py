"""Tests for Wi-Fi camera plugin and Unified Camera Wall routes."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.models import DeviceCategory, DeviceRecord, OpenPort
from backend.plugins.camera_service import build_camera_rtsp_url, suggest_camera_profile
from backend.plugins.registry import plugin_registry
from backend.plugins.wall_routes import WallCameraItem, _resolve_wall_item_rtsp


def test_camera_profiles_and_url_builder():
    assert suggest_camera_profile("TP-Link Systems Inc", "Tapo", [443, 554, 2020], ["ICMP"]) == "tapo"
    assert suggest_camera_profile(None, "Ezykam", [], ["SendARP", "Tuya-UDP"]) == "ezykam_tuya"

    url = build_camera_rtsp_url(
        ip="192.168.29.137",
        config={"profile_id": "tapo", "username": "tapouser", "password": "pw@123", "rtsp_port": 554},
        stream="main",
    )
    assert url == "rtsp://tapouser:pw%40123@192.168.29.137:554/stream1"


def test_wall_merges_dvr_wifi_and_custom_sources(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test_wall.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    db.init_db()

    dvr = DeviceRecord(
        id="14:07:08:A5:35:F8",
        ip="192.168.29.191",
        mac="14:07:08:A5:35:F8",
        vendor="CP PLUS GMBH & CO. KG",
        display_name="CPPLUS DVR",
        category=DeviceCategory.DVR,
        confidence=95,
        open_ports=[OpenPort(port=80, service="HTTP"), OpenPort(port=554, service="RTSP")],
        first_seen="2026-12-11T00:00:00Z",
        last_seen="2026-12-11T00:00:00Z",
    )
    tapo = DeviceRecord(
        id="B0:A7:B9:38:98:E4",
        ip="192.168.29.137",
        mac="B0:A7:B9:38:98:E4",
        vendor="TP-Link Systems Inc",
        display_name="Tapo C200",
        category=DeviceCategory.CAMERA,
        confidence=95,
        open_ports=[OpenPort(port=554, service="RTSP"), OpenPort(port=2020, service="ONVIF-Tapo")],
        first_seen="2026-12-11T00:00:00Z",
        last_seen="2026-12-11T00:00:00Z",
    )
    plugin_registry.enrich_device(dvr)
    plugin_registry.enrich_device(tapo)
    assert any(a.kind == "camera_view" and a.status == "ready" for a in tapo.actions)

    with TestClient(app) as client:
        db.upsert_scan_devices([dvr, tapo], mark_missing_offline=False)

        # Save DVR and Tapo auth
        assert client.put(
            "/api/plugins/dvr/14:07:08:A5:35:F8/config",
            json={"profile_id": "cp_plus_dahua", "username": "admin", "password": "dvrpw", "channel_count": 4},
        ).status_code == 200
        cam_cfg = client.put(
            "/api/plugins/camera/B0:A7:B9:38:98:E4/config",
            json={"profile_id": "tapo", "username": "camuser", "password": "campw"},
        )
        assert cam_cfg.status_code == 200
        assert cam_cfg.json()["has_password"] is True
        assert "password" not in cam_cfg.json()

        sources_resp = client.get("/api/plugins/wall/sources")
        assert sources_resp.status_code == 200
        sources = sources_resp.json()
        assert len(sources["dvrs"]) == 1
        assert len(sources["cameras"]) == 1

        wall_put = client.put(
            "/api/plugins/wall/items",
            json={
                "items": [
                    {"id": "w1", "source_type": "dvr_channel", "device_id": "14:07:08:A5:35:F8", "channel": 1, "label": "Gate"},
                    {"id": "w2", "source_type": "wifi_camera", "device_id": "B0:A7:B9:38:98:E4", "label": "Tapo Porch"},
                    {"id": "w3", "source_type": "custom_rtsp", "label": "Extra Cam", "main_url": "rtsp://u:secret@192.168.29.200:554/stream1"},
                ]
            },
        )
        assert wall_put.status_code == 200
        body = wall_put.json()
        assert len(body) == 3
        assert "secret" not in str(body[2])
        assert "***" in body[2]["main_url_redacted"]

        # Verify all 3 source types resolve to RTSP URLs server-side
        u1, _ = _resolve_wall_item_rtsp(WallCameraItem(id="w1", source_type="dvr_channel", device_id="14:07:08:A5:35:F8", channel=1, label="Gate"), "sub")
        u2, _ = _resolve_wall_item_rtsp(WallCameraItem(id="w2", source_type="wifi_camera", device_id="B0:A7:B9:38:98:E4", label="Tapo Porch"), "main")
        u3, _ = _resolve_wall_item_rtsp(WallCameraItem(id="w3", source_type="custom_rtsp", label="Extra Cam", main_url="rtsp://u:secret@192.168.29.200:554/stream1"), "sub")
        assert "channel=1&subtype=1" in u1
        assert "192.168.29.137:554/stream1" in u2
        assert "192.168.29.200:554/stream1" in u3
