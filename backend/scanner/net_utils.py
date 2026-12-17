"""Low-level network utilities: interface discovery, Windows ARP cache, MAC OUI lookup."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import ipaddress
import re
import socket
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import psutil

from backend.models import NetworkInterfaceInfo

# Curated fast OUI lookup for common LAN routers, cameras, DVRs, STBs, phones, and IoT brands
# Supplements mac-vendor-lookup and ensures instant offline identification.
CURATED_OUI_PREFIXES: dict[str, str] = {
    "00:11:32": "Synology",
    "00:17:88": "Philips Hue",
    "00:18:AE": "TVT / DVR",
    "00:1A:79": "Set-Top Box / Streaming",
    "00:1B:C5": "Converging Systems",
    "00:1E:06": "Wibrain",
    "00:24:E4": "Withings",
    "00:26:5A": "D-Link",
    "00:50:56": "VMware",
    "00:0C:29": "VMware",
    "08:00:27": "VirtualBox",
    "0C:80:63": "TP-Link",
    "10:27:F5": "TP-Link",
    "14:EB:B6": "TP-Link",
    "18:D6:C7": "TP-Link",
    "1C:3B:F3": "TP-Link",
    "24:6F:28": "Espressif (IoT)",
    "28:6C:07": "Xiaomi",
    "2C:F0:5D": "MSI",
    "30:B5:C2": "TP-Link",
    "34:CE:00": "Xiaomi",
    "3C:52:82": "HP",
    "3C:7C:3F": "ASUS",
    "40:31:3C": "Xiaomi",
    "44:19:B6": "Hikvision",
    "4C:11:BF": "Dahua",
    "50:C7:BF": "TP-Link",
    "54:AF:97": "TP-Link",
    "58:D9:D5": "Tenda",
    "60:32:B1": "TP-Link",
    "64:70:02": "TP-Link",
    "68:FF:7B": "TP-Link",
    "70:4F:57": "TP-Link",
    "74:DA:38": "Edimax",
    "78:44:76": "Zioncom / Totolink",
    "7C:8B:CA": "TP-Link",
    "80:2A:A8": "Ubiquiti",
    "84:16:F9": "TP-Link",
    "8C:AB:8E": "Dahua",
    "90:9A:4A": "TP-Link",
    "98:DA:C4": "TP-Link",
    "A0:F3:C1": "TP-Link",
    "A4:2B:B0": "TP-Link",
    "AC:84:C6": "TP-Link",
    "B0:95:75": "TP-Link",
    "B4:B0:24": "TP-Link",
    "BC:AD:28": "Hikvision",
    "C0:25:E9": "TP-Link",
    "C4:6E:1F": "TP-Link",
    "C8:3A:35": "Tenda",
    "CC:32:E5": "TP-Link",
    "D4:6E:0E": "TP-Link",
    "D8:0D:17": "TP-Link",
    "DC:A6:32": "Raspberry Pi",
    "E4:5F:01": "Raspberry Pi",
    "E8:48:B8": "TP-Link",
    "EC:08:6B": "TP-Link",
    "EC:71:DB": "Reolink",
    "F0:9F:C2": "Ubiquiti",
    "F4:F2:6D": "TP-Link",
    "F8:1A:67": "TP-Link",
    "FC:EC:DA": "Ubiquiti",
    "3C:EF:8C": "Dahua",
    "90:02:A9": "Dahua",
    "E0:50:8B": "Dahua",
    "54:C4:15": "Hikvision",
    "C0:56:E3": "Hikvision",
    "44:47:CC": "Hikvision",
    "A4:14:37": "Hikvision",
    "C4:2F:90": "Hikvision",
    "28:57:BE": "Hikvision",
    "00:12:17": "Cisco-Linksys",
    "B8:27:EB": "Raspberry Pi",
    "70:85:C2": "ASRock",
    "A8:5E:45": "ASUS",
    "04:D4:C4": "ASUS",
    "F0:ED:B8": "Reliance Jio / Arcadyan",
}

_OUI_TABLE: dict[str, str] | None = None


def normalize_mac(mac: str | None) -> str | None:
    """Normalize a MAC string to AA:BB:CC:DD:EE:FF, filtering invalid/multicast addresses."""
    if not mac:
        return None
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", mac).upper()
    if len(cleaned) != 12:
        return None
    if cleaned in {"000000000000", "FFFFFFFFFFFF"}:
        return None
    # Filter multicast MACs (LSB of first byte == 1)
    first_byte = int(cleaned[0:2], 16)
    if first_byte & 0x01:
        return None
    return ":".join(cleaned[i : i + 2] for i in range(0, 12, 2))


def is_randomized_mac(mac: str | None) -> bool:
    """Return True if the MAC has the Locally Administered Address (LAA) bit set."""
    norm = normalize_mac(mac)
    if not norm:
        return False
    first_byte = int(norm[0:2], 16)
    return bool(first_byte & 0x02)


def _load_oui_table() -> dict[str, str]:
    """Load mac-vendor-lookup's bundled IEEE OUI file synchronously (safe inside asyncio)."""
    global _OUI_TABLE
    if _OUI_TABLE is not None:
        return _OUI_TABLE

    table: dict[str, str] = {}
    candidates: list[Path] = []
    try:
        from mac_vendor_lookup import BaseMacLookup

        found = BaseMacLookup().find_vendors_list()
        if found:
            candidates.append(Path(found))
    except Exception:
        pass

    candidates.extend(
        [
            Path(sys.prefix) / "cache" / "mac-vendors.txt",
            Path(__file__).resolve().parents[2] / ".venv" / "cache" / "mac-vendors.txt",
            Path.home() / ".cache" / "mac-vendors.txt",
        ]
    )

    for vendors_path in candidates:
        if vendors_path.exists() and vendors_path.stat().st_size > 0:
            with open(vendors_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if ":" in line:
                        prefix, vendor = line.rstrip("\r\n").split(":", 1)
                        if len(prefix) == 6 and vendor:
                            table[prefix.upper()] = vendor.strip()
            if table:
                break

    _OUI_TABLE = table
    return _OUI_TABLE


@lru_cache(maxsize=2048)
def lookup_vendor(mac: str | None) -> str | None:
    """Resolve IEEE OUI vendor name for a MAC address."""
    norm = normalize_mac(mac)
    if not norm:
        return None
    if is_randomized_mac(norm):
        return None

    prefix = norm[:8]
    if prefix in CURATED_OUI_PREFIXES:
        return CURATED_OUI_PREFIXES[prefix]

    hex_prefix = prefix.replace(":", "")
    return _load_oui_table().get(hex_prefix)


def _get_default_gateways_windows() -> dict[str, str]:
    """Return mapping of interface IP -> default gateway IP using `route print -4 0.0.0.0`."""
    gateways: dict[str, str] = {}
    try:
        output = subprocess.check_output(
            ["route", "print", "-4", "0.0.0.0"],
            text=True,
            errors="ignore",
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in output.splitlines():
            parts = line.split()
            # Format: 0.0.0.0   0.0.0.0   <Gateway>   <InterfaceIP>   <Metric>
            if len(parts) >= 5 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                gw_ip = parts[2]
                if_ip = parts[3]
                if _is_valid_ipv4(gw_ip) and _is_valid_ipv4(if_ip):
                    gateways[if_ip] = gw_ip
    except Exception:
        pass
    return gateways


def _is_valid_ipv4(ip: str) -> bool:
    try:
        ipaddress.IPv4Address(ip)
        return True
    except ValueError:
        return False


def get_local_interfaces() -> list[NetworkInterfaceInfo]:
    """Detect active IPv4 LAN interfaces with their subnet CIDR, gateway, and MAC."""
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    gateways = _get_default_gateways_windows()
    interfaces: list[NetworkInterfaceInfo] = []

    for if_name, if_addrs in addrs.items():
        if_stat = stats.get(if_name)
        if if_stat and not if_stat.isup:
            continue

        ipv4_addr = None
        netmask = None
        mac_addr = None

        for addr in if_addrs:
            if addr.family == socket.AF_INET:
                if addr.address.startswith("127.") or addr.address.startswith("169.254."):
                    continue
                ipv4_addr = addr.address
                netmask = addr.netmask or "255.255.255.0"
            elif addr.family == psutil.AF_LINK:
                mac_addr = normalize_mac(addr.address)

        if not ipv4_addr or not netmask:
            continue

        try:
            network = ipaddress.IPv4Network(f"{ipv4_addr}/{netmask}", strict=False)
            # Guard against huge /8 or /16 virtual adapters when scanning; cap display info accurately
            cidr = str(network)
        except ValueError:
            continue

        interfaces.append(
            NetworkInterfaceInfo(
                name=if_name,
                ip=ipv4_addr,
                netmask=netmask,
                cidr=cidr,
                gateway=gateways.get(ipv4_addr),
                mac=mac_addr,
            )
        )

    # Sort interfaces with default gateways first
    interfaces.sort(key=lambda i: (i.gateway is None, i.name.lower()))
    return interfaces


def read_arp_table() -> dict[str, str]:
    """Read the Windows ARP cache using IP Helper API (GetIpNetTable) with `arp -a` fallback."""
    table = _read_arp_winapi()
    if table:
        return table
    return _read_arp_subprocess()


def _read_arp_winapi() -> dict[str, str]:
    """Query Windows iphlpapi.GetIpNetTable directly via ctypes."""
    result: dict[str, str] = {}
    try:
        iphlpapi = ctypes.WinDLL("iphlpapi")

        class MIB_IPNETROW(ctypes.Structure):
            _fields_ = [
                ("dwIndex", ctypes.wintypes.DWORD),
                ("dwPhysAddrLen", ctypes.wintypes.DWORD),
                ("bPhysAddr", ctypes.c_ubyte * 8),
                ("dwAddr", ctypes.wintypes.DWORD),
                ("dwType", ctypes.wintypes.DWORD),
            ]

        size = ctypes.wintypes.ULONG(0)
        # ERROR_INSUFFICIENT_BUFFER = 122
        rc = iphlpapi.GetIpNetTable(None, ctypes.byref(size), False)
        if rc != 122 or size.value == 0:
            return {}

        buf = (ctypes.c_ubyte * size.value)()
        rc = iphlpapi.GetIpNetTable(ctypes.byref(buf), ctypes.byref(size), False)
        if rc != 0:
            return {}

        num_entries = ctypes.c_uint32.from_buffer_copy(bytes(buf[:4])).value
        row_size = ctypes.sizeof(MIB_IPNETROW)
        offset = 4
        for _ in range(num_entries):
            if offset + row_size > size.value:
                break
            row = MIB_IPNETROW.from_buffer_copy(bytes(buf[offset : offset + row_size]))
            offset += row_size

            # dwType: 3 = dynamic, 4 = static (ignore 2 = invalid, 1 = other)
            if row.dwType not in (3, 4):
                continue
            if row.dwPhysAddrLen != 6:
                continue

            ip_str = socket.inet_ntoa(row.dwAddr.to_bytes(4, "little"))
            mac_raw = ":".join(f"{b:02X}" for b in row.bPhysAddr[:6])
            norm_mac = normalize_mac(mac_raw)
            if norm_mac:
                result[ip_str] = norm_mac
    except Exception:
        return {}
    return result


def _read_arp_subprocess() -> dict[str, str]:
    """Parse `arp -a` output as a fallback."""
    result: dict[str, str] = {}
    try:
        output = subprocess.check_output(
            ["arp", "-a"],
            text=True,
            errors="ignore",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        pattern = re.compile(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+(\w+)")
        for match in pattern.finditer(output):
            ip_str, mac_raw, entry_type = match.groups()
            if entry_type.lower() not in {"dynamic", "static"}:
                continue
            norm = normalize_mac(mac_raw)
            if norm:
                result[ip_str] = norm
    except Exception:
        pass
    return result
