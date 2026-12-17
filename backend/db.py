"""SQLite persistence layer for discovered LAN devices and scan history."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from typing import Iterator

from backend.config import DATA_DIR, DB_PATH
from backend.models import DeviceCategory, DeviceRecord, DeviceUpdatePayload, ScanProgress

_DB_LOCK = threading.Lock()


def init_db() -> None:
    """Create database tables if they do not exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY,
                ip TEXT NOT NULL,
                mac TEXT,
                custom_name TEXT,
                custom_category TEXT,
                notes TEXT NOT NULL DEFAULT '',
                starred INTEGER NOT NULL DEFAULT 0,
                is_online INTEGER NOT NULL DEFAULT 1,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_devices_ip ON devices(ip);
            CREATE INDEX IF NOT EXISTS idx_devices_mac ON devices(mac);
            CREATE INDEX IF NOT EXISTS idx_devices_last_seen ON devices(last_seen);

            CREATE TABLE IF NOT EXISTS scans (
                scan_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                cidr TEXT,
                devices_found INTEGER NOT NULL DEFAULT 0,
                started_at TEXT,
                finished_at TEXT,
                payload_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS plugin_configs (
                device_id TEXT NOT NULL,
                plugin_id TEXT NOT NULL,
                config_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (device_id, plugin_id)
            );
            """
        )


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    with _DB_LOCK:
        conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def list_devices() -> list[DeviceRecord]:
    """Return all known devices ordered by online status, starred, gateway, and IP."""
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM devices").fetchall()

    devices: list[DeviceRecord] = []
    for row in rows:
        data = json.loads(row["payload_json"])
        # Ensure persisted user overrides remain authoritative
        data["custom_name"] = row["custom_name"]
        data["custom_category"] = row["custom_category"]
        data["notes"] = row["notes"] or ""
        data["starred"] = bool(row["starred"])
        data["is_online"] = bool(row["is_online"])
        data["first_seen"] = row["first_seen"]
        data["last_seen"] = row["last_seen"]
        devices.append(DeviceRecord.model_validate(data))

    def _ip_tuple(ip_str: str) -> tuple[int, ...]:
        try:
            return tuple(int(p) for p in ip_str.split("."))
        except ValueError:
            return (999, 999, 999, 999)

    devices.sort(
        key=lambda d: (
            not d.is_online,
            not d.starred,
            not d.is_gateway,
            _ip_tuple(d.ip),
        )
    )
    return devices


def get_device(device_id: str) -> DeviceRecord | None:
    """Fetch a single device by ID."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
    if not row:
        return None
    data = json.loads(row["payload_json"])
    data["custom_name"] = row["custom_name"]
    data["custom_category"] = row["custom_category"]
    data["notes"] = row["notes"] or ""
    data["starred"] = bool(row["starred"])
    data["is_online"] = bool(row["is_online"])
    data["first_seen"] = row["first_seen"]
    data["last_seen"] = row["last_seen"]
    return DeviceRecord.model_validate(data)


def get_existing_overrides() -> dict[str, dict]:
    """Return user overrides keyed by device id and also indexed by IP for fallback matching."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, ip, mac, custom_name, custom_category, notes, starred, first_seen FROM devices"
        ).fetchall()
    return {
        row["id"]: {
            "id": row["id"],
            "ip": row["ip"],
            "mac": row["mac"],
            "custom_name": row["custom_name"],
            "custom_category": row["custom_category"],
            "notes": row["notes"] or "",
            "starred": bool(row["starred"]),
            "first_seen": row["first_seen"],
        }
        for row in rows
    }


def upsert_scan_devices(devices: list[DeviceRecord], mark_missing_offline: bool = True) -> None:
    """Persist devices from a completed scan, optionally marking unseen devices offline."""
    seen_ids = {d.id for d in devices}
    with _connect() as conn:
        if mark_missing_offline:
            existing_rows = conn.execute("SELECT id, payload_json FROM devices").fetchall()
            for row in existing_rows:
                if row["id"] not in seen_ids:
                    payload = json.loads(row["payload_json"])
                    payload["is_online"] = False
                    conn.execute(
                        "UPDATE devices SET is_online = 0, payload_json = ? WHERE id = ?",
                        (json.dumps(payload), row["id"]),
                    )

        for device in devices:
            # Remove any stale IP-keyed row or duplicate MAC@IP row when ID resolves to bare MAC
            if device.mac and device.id == device.mac:
                conn.execute("DELETE FROM devices WHERE id = ?", (f"ip:{device.ip}",))
                conn.execute("DELETE FROM devices WHERE id = ?", (f"{device.mac}@{device.ip}",))
            elif device.mac and "@" in device.id:
                conn.execute("DELETE FROM devices WHERE id = ? AND ip = ?", (device.mac, device.ip))
                conn.execute("DELETE FROM devices WHERE id = ?", (f"ip:{device.ip}",))

            conn.execute(
                """
                INSERT INTO devices (
                    id, ip, mac, custom_name, custom_category, notes,
                    starred, is_online, first_seen, last_seen, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    ip = excluded.ip,
                    mac = excluded.mac,
                    custom_name = COALESCE(devices.custom_name, excluded.custom_name),
                    custom_category = COALESCE(devices.custom_category, excluded.custom_category),
                    notes = CASE WHEN devices.notes != '' THEN devices.notes ELSE excluded.notes END,
                    starred = MAX(devices.starred, excluded.starred),
                    is_online = excluded.is_online,
                    first_seen = devices.first_seen,
                    last_seen = excluded.last_seen,
                    payload_json = excluded.payload_json
                """,
                (
                    device.id,
                    device.ip,
                    device.mac,
                    device.custom_name,
                    device.custom_category.value if device.custom_category else None,
                    device.notes,
                    1 if device.starred else 0,
                    1 if device.is_online else 0,
                    device.first_seen,
                    device.last_seen,
                    device.model_dump_json(),
                ),
            )


def update_device_overrides(device_id: str, patch: DeviceUpdatePayload) -> DeviceRecord | None:
    """Apply user edits (custom name, category override, notes, starred) to a stored device."""
    device = get_device(device_id)
    if not device:
        return None

    fields_set = patch.model_fields_set
    if "custom_name" in fields_set:
        cleaned = (patch.custom_name or "").strip()
        device.custom_name = cleaned or None
    if "custom_category" in fields_set:
        device.custom_category = patch.custom_category
    if "notes" in fields_set and patch.notes is not None:
        device.notes = patch.notes
    if "starred" in fields_set and patch.starred is not None:
        device.starred = patch.starred

    # Refresh display_name
    device.display_name = (
        device.custom_name
        or device.upnp_info.get("friendly_name")
        or device.hostname
        or device.http_info.get("title")
        or (f"{device.vendor} ({device.ip})" if device.vendor else device.ip)
    )

    with _connect() as conn:
        conn.execute(
            """
            UPDATE devices
            SET custom_name = ?, custom_category = ?, notes = ?, starred = ?, payload_json = ?
            WHERE id = ?
            """,
            (
                device.custom_name,
                device.custom_category.value if device.custom_category else None,
                device.notes,
                1 if device.starred else 0,
                device.model_dump_json(),
                device_id,
            ),
        )
    return device


def save_device_record(device: DeviceRecord) -> None:
    """Save a full refreshed DeviceRecord back into SQLite."""
    with _connect() as conn:
        conn.execute(
            "UPDATE devices SET payload_json = ?, is_online = ?, last_seen = ? WHERE id = ?",
            (device.model_dump_json(), 1 if device.is_online else 0, device.last_seen, device.id),
        )


def delete_device(device_id: str) -> bool:
    """Remove a device from local inventory."""
    with _connect() as conn:
        cur = conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
    return cur.rowcount > 0


def save_scan_history(progress: ScanProgress) -> None:
    """Persist scan summary record."""
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO scans (scan_id, status, cidr, devices_found, started_at, finished_at, payload_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scan_id) DO UPDATE SET
                status = excluded.status,
                cidr = excluded.cidr,
                devices_found = excluded.devices_found,
                started_at = excluded.started_at,
                finished_at = excluded.finished_at,
                payload_json = excluded.payload_json
            """,
            (
                progress.scan_id,
                progress.status,
                progress.cidr,
                progress.devices_found,
                progress.started_at,
                progress.finished_at,
                progress.model_dump_json(),
            ),
        )


def list_scan_history(limit: int = 15) -> list[ScanProgress]:
    """Return most recent scans."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT payload_json FROM scans ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [ScanProgress.model_validate_json(row["payload_json"]) for row in rows]


def get_plugin_config(device_id: str, plugin_id: str) -> dict:
    """Return saved per-device plugin configuration dictionary."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT config_json FROM plugin_configs WHERE device_id = ? AND plugin_id = ?",
            (device_id, plugin_id),
        ).fetchone()
    if not row:
        return {}
    return json.loads(row["config_json"])


def set_plugin_config(device_id: str, plugin_id: str, config: dict, updated_at: str) -> dict:
    """Persist per-device plugin configuration."""
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO plugin_configs (device_id, plugin_id, config_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(device_id, plugin_id) DO UPDATE SET
                config_json = excluded.config_json,
                updated_at = excluded.updated_at
            """,
            (device_id, plugin_id, json.dumps(config), updated_at),
        )
    return config
