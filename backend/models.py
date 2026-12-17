"""Pydantic data models for LAN Lens."""

from __future__ import annotations

from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


class DeviceCategory(str, Enum):
    ROUTER = "router"
    EXTENDER = "extender"
    CAMERA = "camera"
    DVR = "dvr"
    SET_TOP_BOX = "set_top_box"
    SMART_TV = "smart_tv"
    MOBILE = "mobile"
    COMPUTER = "computer"
    PRINTER = "printer"
    IOT = "iot"
    NAS = "nas"
    UNKNOWN = "unknown"


class OpenPort(BaseModel):
    port: int
    protocol: str = "tcp"
    service: str = "unknown"
    banner: str | None = None


class DeviceActionDescriptor(BaseModel):
    """Describes a dedicated feature/action offered by a device plugin."""

    id: str
    label: str
    description: str
    status: str = "ready"  # ready | planned | external
    kind: str = "info"     # link | probe | stream | config | info
    url: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DeviceRecord(BaseModel):
    id: str  # Stable key: MAC if globally unique, "MAC@IP" for shared/randomized MACs, else "ip:IP"
    ip: str
    mac: str | None = None
    mac_is_randomized: bool = False
    via_extender: bool = False
    vendor: str | None = None
    hostname: str | None = None
    custom_name: str | None = None
    display_name: str
    category: DeviceCategory = DeviceCategory.UNKNOWN
    custom_category: DeviceCategory | None = None
    confidence: int = 0  # 0-100
    classification_reasons: list[str] = Field(default_factory=list)
    is_online: bool = True
    is_gateway: bool = False
    is_this_host: bool = False
    latency_ms: float | None = None
    subnet: str | None = None
    interface_name: str | None = None
    open_ports: list[OpenPort] = Field(default_factory=list)
    mdns_services: list[str] = Field(default_factory=list)
    upnp_info: dict[str, Any] = Field(default_factory=dict)
    onvif_info: dict[str, Any] = Field(default_factory=dict)
    http_info: dict[str, Any] = Field(default_factory=dict)
    discovery_sources: list[str] = Field(default_factory=list)
    notes: str = ""
    starred: bool = False
    first_seen: str
    last_seen: str
    plugin_id: str = "generic"
    plugin_summary: dict[str, Any] = Field(default_factory=dict)
    actions: list[DeviceActionDescriptor] = Field(default_factory=list)


class DeviceUpdatePayload(BaseModel):
    custom_name: str | None = None
    custom_category: DeviceCategory | None = None
    notes: str | None = None
    starred: bool | None = None


class NetworkInterfaceInfo(BaseModel):
    name: str
    ip: str
    netmask: str
    cidr: str
    gateway: str | None = None
    mac: str | None = None


class ScanProgress(BaseModel):
    scan_id: str
    status: str  # idle | running | completed | failed
    phase: str = ""
    progress: int = 0  # 0-100
    cidr: str | None = None
    hosts_total: int = 0
    hosts_probed: int = 0
    devices_found: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None


class ScanRequest(BaseModel):
    cidr: str | None = None
    deep_scan: bool = True
