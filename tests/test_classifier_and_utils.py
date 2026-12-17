"""Unit and integration tests for LAN Lens scanner utils, classifier, plugins, and API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend import db
from backend.main import app
from backend.models import DeviceCategory, DeviceRecord, OpenPort
from backend.plugins.registry import plugin_registry
from backend.scanner.classifier import classify_device
from backend.scanner.net_utils import is_randomized_mac, lookup_vendor, normalize_mac


def test_mac_normalization_and_randomization():
    assert normalize_mac("f0-ed-b8-50-94-c3") == "F0:ED:B8:50:94:C3"
    assert normalize_mac("ff-ff-ff-ff-ff-ff") is None
    assert normalize_mac("01-00-5e-00-00-16") is None  # multicast
    assert is_randomized_mac("2A:EE:52:01:DE:43") is True
    assert is_randomized_mac("F0:ED:B8:50:94:C3") is False
    assert lookup_vendor("F0:ED:B8:50:94:C3") == "Reliance Jio / Arcadyan"
    assert lookup_vendor("2A:EE:52:01:DE:43") is None
    # Verify bundled OUI table resolves real vendors synchronously
    assert lookup_vendor("B0:A7:B9:38:98:E4") is not None
    assert lookup_vendor("14:07:08:A5:35:F8") is not None


def test_classifier_identifies_camera_dvr_stb_extender_mobile():
    cat, conf, _ = classify_device(
        ip="192.168.1.55",
        mac="44:19:B6:11:22:33",
        vendor="Hikvision",
        hostname=None,
        open_ports=[OpenPort(port=80, service="HTTP"), OpenPort(port=554, service="RTSP")],
        mdns_services=[],
        mdns_names=[],
        mdns_props={},
        upnp_info={},
        onvif_info={"xaddrs": ["http://192.168.1.55/onvif/device_service"]},
        http_info={"title": "IP Camera Web"},
        is_gateway=False,
        is_this_host=False,
    )
    assert cat == DeviceCategory.CAMERA
    assert conf >= 70

    cat_dvr, _, _ = classify_device(
        ip="192.168.1.60",
        mac="4C:11:BF:AA:BB:CC",
        vendor="Dahua",
        hostname=None,
        open_ports=[OpenPort(port=37777, service="Dahua-DVR"), OpenPort(port=554, service="RTSP")],
        mdns_services=[],
        mdns_names=[],
        mdns_props={},
        upnp_info={},
        onvif_info={},
        http_info={"title": "NVR Web"},
        is_gateway=False,
        is_this_host=False,
    )
    assert cat_dvr == DeviceCategory.DVR

    cat_cp_dvr, _, _ = classify_device(
        ip="192.168.29.191",
        mac="14:07:08:A5:35:F8",
        vendor="CP PLUS GMBH & CO. KG",
        hostname=None,
        open_ports=[OpenPort(port=80, service="HTTP"), OpenPort(port=554, service="RTSP")],
        mdns_services=[],
        mdns_names=[],
        mdns_props={},
        upnp_info={},
        onvif_info={},
        http_info={"title": "CPPLUS DVR – Web View"},
        is_gateway=False,
        is_this_host=False,
    )
    assert cat_cp_dvr == DeviceCategory.DVR

    cat_ezykam, _, _ = classify_device(
        ip="192.168.29.118",
        mac="2A:EE:52:01:DE:43",
        vendor=None,
        hostname=None,
        open_ports=[OpenPort(port=6668, service="Tuya/Ezykam"), OpenPort(port=8000, service="Hikvision/HTTP")],
        mdns_services=[],
        mdns_names=[],
        mdns_props={},
        upnp_info={},
        onvif_info={},
        http_info={"title": "401 Unauthorized"},
        is_gateway=False,
        is_this_host=False,
    )
    assert cat_ezykam == DeviceCategory.CAMERA

    cat_proxy_ext, _, _ = classify_device(
        ip="192.168.29.13",
        mac="2A:EE:52:01:DE:43",
        vendor=None,
        hostname=None,
        open_ports=[OpenPort(port=80, service="HTTP")],
        mdns_services=[],
        mdns_names=[],
        mdns_props={},
        upnp_info={},
        onvif_info={},
        http_info={"status_code": 200},
        is_shared_mac_proxy=True,
        is_gateway=False,
        is_this_host=False,
    )
    assert cat_proxy_ext == DeviceCategory.EXTENDER

    cat_stb, _, _ = classify_device(
        ip="192.168.1.70",
        mac="AA:BB:CC:11:22:33",
        vendor="Generic",
        hostname="JioSTB-1234",
        open_ports=[OpenPort(port=8008, service="Chromecast"), OpenPort(port=5555, service="ADB")],
        mdns_services=["_androidtvremote2._tcp"],
        mdns_names=["JioSTB"],
        mdns_props={},
        upnp_info={},
        onvif_info={},
        http_info={},
        is_gateway=False,
        is_this_host=False,
    )
    assert cat_stb == DeviceCategory.SET_TOP_BOX

    cat_ext, _, _ = classify_device(
        ip="192.168.1.2",
        mac="50:C7:BF:11:22:33",
        vendor="TP-Link",
        hostname="TL-RE300",
        open_ports=[OpenPort(port=80, service="HTTP")],
        mdns_services=[],
        mdns_names=[],
        mdns_props={},
        upnp_info={"friendly_name": "TP-Link Range Extender RE300"},
        onvif_info={},
        http_info={},
        is_gateway=False,
        is_this_host=False,
    )
    assert cat_ext == DeviceCategory.EXTENDER

    cat_mob, _, _ = classify_device(
        ip="192.168.1.88",
        mac="2A:EE:52:01:DE:43",
        vendor=None,
        hostname="iPhone-Praveen",
        open_ports=[OpenPort(port=62078, service="Apple-iDevice")],
        mdns_services=["_companion-link._tcp"],
        mdns_names=["iPhone"],
        mdns_props={},
        upnp_info={},
        onvif_info={},
        http_info={},
        is_gateway=False,
        is_this_host=False,
    )
    assert cat_mob == DeviceCategory.MOBILE


def test_plugin_enrichment_and_api_crud(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test_lan.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    db.init_db()

    device = DeviceRecord(
        id="44:19:B6:11:22:33",
        ip="192.168.1.55",
        mac="44:19:B6:11:22:33",
        vendor="Hikvision",
        display_name="Front Gate Cam",
        category=DeviceCategory.CAMERA,
        confidence=90,
        open_ports=[OpenPort(port=80, service="HTTP"), OpenPort(port=554, service="RTSP")],
        http_info={"base_url": "http://192.168.1.55"},
        first_seen="2026-12-11T00:00:00Z",
        last_seen="2026-12-11T00:00:00Z",
    )
    plugin_registry.enrich_device(device)
    assert device.plugin_id == "camera"
    assert any(a.id == "probe_rtsp" for a in device.actions)
    assert any(a.id == "camera_live_view" and a.status == "ready" for a in device.actions)

    with TestClient(app) as client:
        db.upsert_scan_devices([device], mark_missing_offline=False)
        resp = client.get("/api/devices")
        assert resp.status_code == 200
        assert len(resp.json()) == 1

        patch_resp = client.patch(
            "/api/devices/44:19:B6:11:22:33",
            json={"custom_name": "Driveway Cam", "starred": True, "notes": "Mounted on pole"},
        )
        assert patch_resp.status_code == 200
        body = patch_resp.json()
        assert body["display_name"] == "Driveway Cam"
        assert body["starred"] is True

        ifaces_resp = client.get("/api/interfaces")
        assert ifaces_resp.status_code == 200
        assert isinstance(ifaces_resp.json(), list)


def test_dhcp_ip_change_preserves_bare_mac_id_and_cleans_duplicate(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test_dhcp.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    db.init_db()

    dvr_old = DeviceRecord(
        id="14:07:08:A5:35:F8",
        ip="192.168.29.191",
        mac="14:07:08:A5:35:F8",
        vendor="CP PLUS GMBH & CO. KG",
        display_name="CPPLUS DVR",
        category=DeviceCategory.DVR,
        confidence=95,
        custom_name="Office DVR",
        first_seen="2026-12-11T00:00:00Z",
        last_seen="2026-12-11T00:00:00Z",
    )
    dup_proxy = DeviceRecord(
        id="14:07:08:A5:35:F8@192.168.29.190",
        ip="192.168.29.190",
        mac="14:07:08:A5:35:F8",
        vendor="CP PLUS GMBH & CO. KG",
        display_name="CPPLUS DVR",
        category=DeviceCategory.DVR,
        confidence=95,
        first_seen="2026-12-15T00:00:00Z",
        last_seen="2026-12-15T00:00:00Z",
    )
    db.upsert_scan_devices([dvr_old, dup_proxy], mark_missing_offline=False)

    dvr_moved = dvr_old.model_copy(update={"ip": "192.168.29.190", "last_seen": "2026-12-15T12:00:00Z"})
    db.upsert_scan_devices([dvr_moved], mark_missing_offline=True)

    devices = db.list_devices()
    assert len(devices) == 1
    assert devices[0].id == "14:07:08:A5:35:F8"
    assert devices[0].ip == "192.168.29.190"
    assert devices[0].custom_name == "Office DVR"
    assert devices[0].is_online is True
