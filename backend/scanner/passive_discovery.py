"""Passive & multicast LAN discovery: SSDP/UPnP, mDNS/Zeroconf, WS-Discovery (ONVIF), NetBIOS."""

from __future__ import annotations

import asyncio
import re
import socket
import struct
import time
import uuid
import xml.etree.ElementTree as ET
from collections import defaultdict

import httpx
from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

from backend.config import HTTP_PROBE_TIMEOUT_S, PASSIVE_DISCOVERY_WAIT_S

SSDP_ADDR = ("239.255.255.250", 1900)
WSD_ADDR = ("239.255.255.250", 3702)

MDNS_SERVICE_TYPES = [
    "_http._tcp.local.",
    "_https._tcp.local.",
    "_rtsp._tcp.local.",
    "_onvif._tcp.local.",
    "_googlecast._tcp.local.",
    "_airplay._tcp.local.",
    "_raop._tcp.local.",
    "_companion-link._tcp.local.",
    "_apple-mobdev2._tcp.local.",
    "_hap._tcp.local.",
    "_ipp._tcp.local.",
    "_printer._tcp.local.",
    "_pdl-datastream._tcp.local.",
    "_smb._tcp.local.",
    "_ssh._tcp.local.",
    "_sftp-ssh._tcp.local.",
    "_workstation._tcp.local.",
    "_device-info._tcp.local.",
    "_androidtvremote2._tcp.local.",
    "_spotify-connect._tcp.local.",
    "_sonos._tcp.local.",
    "_homekit._tcp.local.",
]


def _send_ssdp_sync(wait_s: float) -> dict[str, dict]:
    """Send SSDP M-SEARCH multicast probes and collect responses keyed by source IP."""
    msg = (
        "M-SEARCH * HTTP/1.1\r\n"
        "HOST: 239.255.255.250:1900\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 2\r\n"
        "ST: ssdp:all\r\n"
        "\r\n"
    ).encode("ascii")

    responders: dict[str, dict] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(0.35)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        for _ in range(2):
            try:
                sock.sendto(msg, SSDP_ADDR)
            except OSError:
                pass

        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            try:
                data, (src_ip, _) = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break

            text = data.decode("utf-8", errors="ignore")
            headers: dict[str, str] = {}
            for line in text.splitlines()[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            entry = responders.setdefault(src_ip, {"locations": set(), "servers": set(), "sts": set()})
            if "location" in headers:
                entry["locations"].add(headers["location"])
            if "server" in headers:
                entry["servers"].add(headers["server"])
            if "st" in headers:
                entry["sts"].add(headers["st"])
    finally:
        sock.close()

    return {
        ip: {
            "locations": sorted(info["locations"]),
            "servers": sorted(info["servers"]),
            "sts": sorted(info["sts"]),
        }
        for ip, info in responders.items()
    }


async def discover_ssdp(wait_s: float = PASSIVE_DISCOVERY_WAIT_S) -> dict[str, dict]:
    """Run SSDP discovery and fetch UPnP XML device descriptions."""
    raw = await asyncio.to_thread(_send_ssdp_sync, wait_s)
    if not raw:
        return {}

    enriched: dict[str, dict] = {}
    async with httpx.AsyncClient(verify=False, timeout=HTTP_PROBE_TIMEOUT_S) as client:
        async def _fetch_xml(ip: str, info: dict) -> None:
            record = {
                "server": info["servers"][0] if info["servers"] else None,
                "service_types": info["sts"][:8],
                "locations": info["locations"][:3],
            }
            for loc in info["locations"][:2]:
                if not loc.startswith("http"):
                    continue
                try:
                    resp = await client.get(loc)
                    if resp.status_code == 200 and "<" in resp.text:
                        parsed = _parse_upnp_xml(resp.text)
                        record.update(parsed)
                        break
                except Exception:
                    continue
            enriched[ip] = record

        await asyncio.gather(*(_fetch_xml(ip, info) for ip, info in raw.items()))

    return enriched


def _parse_upnp_xml(xml_text: str) -> dict:
    """Extract key UPnP <device> metadata ignoring XML namespaces."""
    result: dict = {}
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return result

    wanted = {
        "friendlyName": "friendly_name",
        "manufacturer": "manufacturer",
        "modelName": "model_name",
        "modelNumber": "model_number",
        "modelDescription": "model_description",
        "deviceType": "device_type",
        "serialNumber": "serial_number",
        "presentationURL": "presentation_url",
    }
    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag in wanted and elem.text and elem.text.strip():
            key = wanted[tag]
            if key not in result:
                result[key] = elem.text.strip()
    return result


def _send_ws_discovery_sync(wait_s: float) -> dict[str, dict]:
    """Send WS-Discovery multicast probes targeting ONVIF NetworkVideoTransmitters & devices."""
    probe_id = uuid.uuid4()
    onvif_probe = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        "<e:Header>"
        f"<w:MessageID>uuid:{probe_id}</w:MessageID>"
        "<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>"
        "<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>"
        "</e:Header>"
        "<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>"
        "</e:Envelope>"
    ).encode("utf-8")

    generic_id = uuid.uuid4()
    generic_probe = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">'
        "<e:Header>"
        f"<w:MessageID>uuid:{generic_id}</w:MessageID>"
        "<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>"
        "<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>"
        "</e:Header>"
        "<e:Body><d:Probe/></e:Body>"
        "</e:Envelope>"
    ).encode("utf-8")

    responders: dict[str, dict] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.settimeout(0.35)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        for pkt in (onvif_probe, generic_probe):
            try:
                sock.sendto(pkt, WSD_ADDR)
            except OSError:
                pass

        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            try:
                data, (src_ip, _) = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break

            text = data.decode("utf-8", errors="ignore")
            parsed = _parse_wsd_xml(text)
            if parsed:
                responders[src_ip] = parsed
    finally:
        sock.close()

    return responders


def _parse_wsd_xml(xml_text: str) -> dict:
    """Extract Types, Scopes, and XAddrs from a WS-Discovery ProbeMatch response."""
    info: dict = {}
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return info

    for elem in root.iter():
        tag = elem.tag.split("}")[-1]
        if tag in ("Types", "Scopes", "XAddrs") and elem.text:
            val = elem.text.strip()
            if tag == "Types":
                info["types"] = val.split()
            elif tag == "XAddrs":
                info["xaddrs"] = val.split()
            elif tag == "Scopes":
                scopes = val.split()
                info["scopes"] = scopes
                for s in scopes:
                    if "/name/" in s:
                        info["name"] = s.split("/name/")[-1].replace("%20", " ")
                    elif "/hardware/" in s:
                        info["hardware"] = s.split("/hardware/")[-1].replace("%20", " ")
    return info


async def discover_ws_discovery(wait_s: float = 2.0) -> dict[str, dict]:
    """Run WS-Discovery asynchronously (catches ONVIF cameras, NVRs, and WSD devices)."""
    return await asyncio.to_thread(_send_ws_discovery_sync, wait_s)


def _discover_mdns_sync(wait_s: float) -> dict[str, dict]:
    """Browse common mDNS / Bonjour services on the LAN using zeroconf."""
    by_ip: dict[str, dict] = defaultdict(lambda: {"services": set(), "names": set(), "props": {}})

    class _Listener(ServiceListener):
        def __init__(self, zc: Zeroconf) -> None:
            self.zc = zc

        def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
            self._handle(zc, type_, name)

        def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
            self._handle(zc, type_, name)

        def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
            pass

        def _handle(self, zc: Zeroconf, type_: str, name: str) -> None:
            try:
                info = zc.get_service_info(type_, name, timeout=800)
                if not info:
                    return
                for addr in info.parsed_addresses():
                    if ":" in addr:
                        continue  # Focus on IPv4 correlation
                    rec = by_ip[addr]
                    rec["services"].add(type_.rstrip("."))
                    short_name = name.replace(f".{type_}", "").strip(".")
                    if short_name:
                        rec["names"].add(short_name)
                    if info.server:
                        rec["names"].add(info.server.rstrip("."))
                    if info.properties:
                        for k, v in info.properties.items():
                            try:
                                ks = k.decode("utf-8", errors="ignore") if isinstance(k, bytes) else str(k)
                                vs = v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v)
                                if ks in ("md", "fn", "model", "manufacturer", "ty", "am") and vs:
                                    rec["props"][ks] = vs
                            except Exception:
                                pass
            except Exception:
                pass

    zc = None
    try:
        zc = Zeroconf()
        listener = _Listener(zc)
        browsers = [ServiceBrowser(zc, stype, listener) for stype in MDNS_SERVICE_TYPES]
        time.sleep(wait_s)
        _ = browsers
    except Exception:
        pass
    finally:
        if zc is not None:
            try:
                zc.close()
            except Exception:
                pass

    return {
        ip: {
            "services": sorted(rec["services"]),
            "names": sorted(rec["names"]),
            "props": rec["props"],
        }
        for ip, rec in by_ip.items()
    }


async def discover_mdns(wait_s: float = PASSIVE_DISCOVERY_WAIT_S) -> dict[str, dict]:
    """Browse mDNS / Bonjour services asynchronously."""
    return await asyncio.to_thread(_discover_mdns_sync, wait_s)


def _query_netbios_sync(ip: str) -> str | None:
    """Send a UDP NetBIOS Node Status Request (port 137) to retrieve NetBIOS computer name."""
    # Standard NBSTAT query packet for wildcard '*'
    tx_id = b"\xa2\x48"
    header = tx_id + b"\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00"
    # Encoded '*' (0x2A followed by 15 0x00) -> 'CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'
    question = b"\x20CKAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\x00\x00\x21\x00\x01"
    packet = header + question

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.45)
    try:
        sock.sendto(packet, (ip, 137))
        data, _ = sock.recvfrom(1024)
        if len(data) < 57:
            return None
        num_names = data[56]
        offset = 57
        for _ in range(min(num_names, 16)):
            if offset + 18 > len(data):
                break
            raw_name = data[offset : offset + 15].decode("ascii", errors="ignore").strip()
            suffix = data[offset + 15]
            flags = struct.unpack(">H", data[offset + 16 : offset + 18])[0]
            is_group = bool(flags & 0x8000)
            offset += 18
            if not is_group and suffix == 0x00 and raw_name and re.match(r"^[A-Za-z0-9._-]+$", raw_name):
                return raw_name
    except Exception:
        return None
    finally:
        sock.close()
    return None


async def query_netbios_name(ip: str) -> str | None:
    """Query NetBIOS name asynchronously."""
    return await asyncio.to_thread(_query_netbios_sync, ip)


def _discover_tuya_udp_sync(wait_s: float) -> dict[str, dict]:
    """Listen on UDP 6666 & 6667 for Tuya / CP Plus Ezykam local discovery broadcasts."""
    hits: dict[str, dict] = {}
    sockets: list[tuple[int, socket.socket]] = []
    for port in (6666, 6667):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", port))
            s.setblocking(False)
            sockets.append((port, s))
        except OSError:
            s.close()

    if not sockets:
        return hits

    import select

    deadline = time.monotonic() + wait_s
    try:
        while time.monotonic() < deadline:
            rlist, _, _ = select.select([s for _, s in sockets], [], [], 0.25)
            for sock in rlist:
                try:
                    data, (src_ip, _) = sock.recvfrom(2048)
                    hits[src_ip] = {
                        "protocol": "tuya_udp",
                        "encrypted": b"{" not in data,
                        "packet_bytes": len(data),
                    }
                except OSError:
                    pass
    finally:
        for _, s in sockets:
            s.close()
    return hits


async def discover_tuya_udp(wait_s: float = 3.5) -> dict[str, dict]:
    """Listen asynchronously for Tuya / Ezykam UDP discovery beacons."""
    return await asyncio.to_thread(_discover_tuya_udp_sync, wait_s)
