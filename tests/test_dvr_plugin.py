"""Tests for DVR plugin URL building, Digest auth, FFmpeg detection, and API routes."""

from __future__ import annotations

import os

from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.models import DeviceCategory, DeviceRecord, OpenPort
from backend.plugins.dvr_service import (
    _compute_digest_header,
    build_rtsp_url,
    redact_rtsp_url,
    suggest_profile_for_device,
)
from backend.plugins.registry import plugin_registry
from backend.plugins.stream_manager import get_ffmpeg_executable


def test_dvr_rtsp_url_builder_and_redaction():
    url = build_rtsp_url(
        ip="192.168.29.191",
        profile_id="cp_plus_dahua",
        channel=2,
        stream="sub",
        username="admin",
        password="p@ss#word",
        rtsp_port=554,
    )
    assert url == "rtsp://admin:p%40ss%23word@192.168.29.191:554/cam/realmonitor?channel=2&subtype=1"
    redacted = redact_rtsp_url(url)
    assert "***" in redacted
    assert "p%40ss" not in redacted

    hik_url = build_rtsp_url(
        ip="192.168.1.50",
        profile_id="hikvision",
        channel=3,
        stream="main",
        username="admin",
        password="secret",
    )
    assert hik_url.endswith("/Streaming/Channels/301")

    assert suggest_profile_for_device("CP PLUS GMBH & CO. KG", "CPPLUS DVR", [80, 554]) == "cp_plus_dahua"
    assert suggest_profile_for_device("Hikvision", "NVR", [8000, 554]) == "hikvision"
    assert suggest_profile_for_device(None, "DVR", [34567, 554]) == "xmeye"


def test_digest_auth_and_ffmpeg_available():
    hdr = _compute_digest_header(
        "DESCRIBE",
        "rtsp://192.168.29.191:554/cam/realmonitor?channel=1&subtype=1",
        "admin",
        "1234",
        'Digest realm="Login to DVR", nonce="abcdef", qop=auth',
    )
    assert hdr.startswith('Digest username="admin"')
    assert 'realm="Login to DVR"' in hdr
    assert "qop=auth" in hdr
    assert 'response="' in hdr

    ffmpeg_path = get_ffmpeg_executable()
    assert os.path.exists(ffmpeg_path)


def test_dvr_config_api_sanitizes_password(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test_dvr.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    db.init_db()

    dvr = DeviceRecord(
        id="14:07:08:A5:35:F8",
        ip="192.168.29.191",
        mac="14:07:08:A5:35:F8",
        vendor="CP PLUS GMBH & CO. KG",
        display_name="CPPLUS DVR – Web View",
        category=DeviceCategory.DVR,
        confidence=95,
        open_ports=[OpenPort(port=80, service="HTTP"), OpenPort(port=554, service="RTSP")],
        first_seen="2026-12-11T00:00:00Z",
        last_seen="2026-12-11T00:00:00Z",
    )
    plugin_registry.enrich_device(dvr)
    assert any(a.id == "dvr_multiview" and a.status == "ready" for a in dvr.actions)

    with TestClient(app) as client:
        db.upsert_scan_devices([dvr], mark_missing_offline=False)

        profiles = client.get("/api/plugins/dvr/profiles")
        assert profiles.status_code == 200
        assert any(p["id"] == "cp_plus_dahua" for p in profiles.json())

        put_resp = client.put(
            "/api/plugins/dvr/14:07:08:A5:35:F8/config",
            json={
                "profile_id": "cp_plus_dahua",
                "username": "admin",
                "password": "my-secret-password",
                "channel_count": 8,
            },
        )
        assert put_resp.status_code == 200
        body = put_resp.json()
        assert body["has_password"] is True
        assert "password" not in body

        # Blank password with keep_password=true retains saved password
        put_keep = client.put(
            "/api/plugins/dvr/14:07:08:A5:35:F8/config",
            json={
                "profile_id": "cp_plus_dahua",
                "username": "admin",
                "password": None,
                "keep_password": True,
                "channel_count": 16,
            },
        )
        assert put_keep.status_code == 200
        assert put_keep.json()["has_password"] is True
        assert put_keep.json()["channel_count"] == 16
        saved = db.get_plugin_config("14:07:08:A5:35:F8", "dvr")
        assert saved["password"] == "my-secret-password"
