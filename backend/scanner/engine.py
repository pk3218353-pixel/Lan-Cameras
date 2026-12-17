"""LAN discovery scan orchestrator with live WebSocket progress updates."""

from __future__ import annotations

import asyncio
from collections import Counter
import ipaddress
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

from backend import db
from backend.models import DeviceCategory, DeviceRecord, NetworkInterfaceInfo, ScanProgress
from backend.plugins.registry import plugin_registry
from backend.scanner.active_probe import (
    probe_http_metadata,
    probe_subnet_hosts,
    reverse_dns_lookup,
    scan_ports_for_host,
)
from backend.scanner.classifier import classify_device
from backend.scanner.net_utils import (
    get_local_interfaces,
    is_randomized_mac,
    lookup_vendor,
    normalize_mac,
    read_arp_table,
)
from backend.scanner.passive_discovery import (
    discover_mdns,
    discover_ssdp,
    discover_tuya_udp,
    discover_ws_discovery,
    query_netbios_name,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ScanEngine:
    """Coordinates full LAN scans and broadcasts status to WebSocket subscribers."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self.current_progress = ScanProgress(
            scan_id="idle",
            status="idle",
            phase="Ready to scan your local network",
            progress=0,
        )

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    async def _broadcast(self, event_type: str, data: Any) -> None:
        payload = {"type": event_type, "data": data}
        stale: list[asyncio.Queue] = []
        for q in list(self._subscribers):
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(payload)
            except Exception:
                stale.append(q)
        for q in stale:
            self._subscribers.discard(q)

    async def _update_progress(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            setattr(self.current_progress, k, v)
        await self._broadcast("scan_progress", self.current_progress.model_dump())

    def pick_target_interface(self, requested_cidr: str | None = None) -> tuple[str, NetworkInterfaceInfo | None]:
        """Select the primary LAN CIDR and matching local interface."""
        interfaces = get_local_interfaces()
        if requested_cidr:
            net = ipaddress.IPv4Network(requested_cidr, strict=False)
            matching_if = next(
                (iface for iface in interfaces if ipaddress.IPv4Address(iface.ip) in net),
                interfaces[0] if interfaces else None,
            )
            return str(net), matching_if

        if not interfaces:
            raise RuntimeError("No active IPv4 network interface detected.")

        primary = interfaces[0]
        net = ipaddress.IPv4Network(primary.cidr, strict=False)
        # Safety cap: if someone is on a huge /16 or /8 corporate/VPN subnet, scan the /24 around the local IP
        if net.prefixlen < 22:
            net = ipaddress.IPv4Network(f"{primary.ip}/24", strict=False)
        return str(net), primary

    async def start_scan(self, requested_cidr: str | None = None, deep_scan: bool = True) -> ScanProgress:
        """Start a scan if not already running; returns current ScanProgress."""
        if self._lock.locked():
            return self.current_progress

        scan_id = uuid.uuid4().hex[:10]
        self.current_progress = ScanProgress(
            scan_id=scan_id,
            status="running",
            phase="Detecting local network interfaces...",
            progress=3,
            started_at=_utc_now_iso(),
        )
        asyncio.create_task(self._run_scan_task(scan_id, requested_cidr, deep_scan))
        return self.current_progress

    async def _run_scan_task(self, scan_id: str, requested_cidr: str | None, deep_scan: bool) -> None:
        async with self._lock:
            try:
                cidr, primary_iface = self.pick_target_interface(requested_cidr)
                net = ipaddress.IPv4Network(cidr, strict=False)
                all_hosts = [str(ip) for ip in net.hosts()]
                if len(all_hosts) > 1024:
                    # Cap large sweeps to /22 (1022 hosts) to avoid multi-minute hangs
                    all_hosts = all_hosts[:1024]

                await self._update_progress(
                    cidr=cidr,
                    hosts_total=len(all_hosts),
                    hosts_probed=0,
                    phase=f"Sweeping {cidr} ({len(all_hosts)} addresses) + SSDP/mDNS/ONVIF...",
                    progress=8,
                )

                loop = asyncio.get_running_loop()

                def _sweep_progress(probed: int, total: int) -> None:
                    pct = 10 + int((probed / max(1, total)) * 40)
                    loop.call_soon_threadsafe(
                        lambda: asyncio.create_task(
                            self._update_progress(
                                hosts_probed=probed,
                                progress=pct,
                                phase=f"Probing LAN hosts ({probed}/{total}) & listening for multicast services...",
                            )
                        )
                    )

                # Phase 1: Run active sweep and passive discovery concurrently!
                sweep_task = probe_subnet_hosts(all_hosts, progress_cb=_sweep_progress)
                ssdp_task = discover_ssdp()
                wsd_task = discover_ws_discovery()
                mdns_task = discover_mdns()
                tuya_task = discover_tuya_udp()

                active_hits, ssdp_hits, wsd_hits, mdns_hits, tuya_hits = await asyncio.gather(
                    sweep_task, ssdp_task, wsd_task, mdns_task, tuya_task
                )

                await self._update_progress(
                    phase="Reading OS ARP cache & correlating MAC addresses...",
                    progress=55,
                )
                arp_table = read_arp_table()

                # Gather all candidate IPs inside the target subnet (or discovered via ARP/multicast)
                candidate_ips: set[str] = set(active_hits.keys())
                for ip_str in arp_table:
                    try:
                        if ipaddress.IPv4Address(ip_str) in net:
                            candidate_ips.add(ip_str)
                    except ValueError:
                        pass
                for source_dict in (ssdp_hits, wsd_hits, mdns_hits, tuya_hits):
                    for ip_str in source_dict:
                        try:
                            if ipaddress.IPv4Address(ip_str) in net:
                                candidate_ips.add(ip_str)
                        except ValueError:
                            pass

                if primary_iface and ipaddress.IPv4Address(primary_iface.ip) in net:
                    candidate_ips.add(primary_iface.ip)

                sorted_ips = sorted(
                    candidate_ips,
                    key=lambda s: tuple(int(p) for p in s.split(".")),
                )

                await self._update_progress(
                    devices_found=len(sorted_ips),
                    phase=f"Fingerprinting {len(sorted_ips)} discovered devices...",
                    progress=62,
                )

                existing_overrides = db.get_existing_overrides()
                by_ip_override = {v["ip"]: v for v in existing_overrides.values()}
                now_iso = _utc_now_iso()

                # Pre-resolve MAC per IP so Proxy-ARP Range Extenders sharing 1 MAC across multiple IPs
                # are detected and never overwrite each other in SQLite.
                mac_by_ip: dict[str, str | None] = {}
                for ip_str in sorted_ips:
                    is_this_host = bool(primary_iface and ip_str == primary_iface.ip)
                    mac_by_ip[ip_str] = (
                        primary_iface.mac
                        if is_this_host and primary_iface and primary_iface.mac
                        else normalize_mac(
                            active_hits.get(ip_str, {}).get("arp_mac") or arp_table.get(ip_str)
                        )
                    )

                mac_counts = Counter(m for m in mac_by_ip.values() if m)
                db_proxy_counts: Counter[str] = Counter()
                for ov in existing_overrides.values():
                    if ov.get("mac") and "@" in ov["id"]:
                        db_proxy_counts[ov["mac"]] += 1

                devices: list[DeviceRecord] = []
                enrichment_sem = asyncio.Semaphore(24)
                enriched_count = 0

                async def _enrich_host(ip_str: str) -> DeviceRecord:
                    nonlocal enriched_count
                    async with enrichment_sem:
                        is_this_host = bool(primary_iface and ip_str == primary_iface.ip)
                        is_gateway = bool(primary_iface and primary_iface.gateway == ip_str)

                        mac = mac_by_ip.get(ip_str)
                        randomized = is_randomized_mac(mac) if mac else False
                        is_shared_mac = bool(
                            mac and (mac_counts.get(mac, 0) > 1 or db_proxy_counts.get(mac, 0) > 1)
                        )
                        vendor = lookup_vendor(mac) if mac else None

                        open_ports = await scan_ports_for_host(ip_str) if deep_scan else []
                        rdns_name, netbios_name, http_info = await asyncio.gather(
                            reverse_dns_lookup(ip_str),
                            query_netbios_name(ip_str),
                            probe_http_metadata(ip_str, open_ports) if deep_scan else asyncio.sleep(0, result={}),
                        )

                        ssdp_info = ssdp_hits.get(ip_str, {})
                        onvif_info = wsd_hits.get(ip_str, {})
                        tuya_info = tuya_hits.get(ip_str, {})
                        mdns_data = mdns_hits.get(ip_str, {})
                        mdns_services = mdns_data.get("services", [])
                        mdns_names = mdns_data.get("names", [])
                        mdns_props = mdns_data.get("props", {})

                        # Pick best hostname
                        hostname = (
                            rdns_name
                            or netbios_name
                            or (mdns_names[0] if mdns_names else None)
                            or onvif_info.get("name")
                        )

                        # Track discovery sources
                        sources: list[str] = []
                        if ip_str in active_hits:
                            if active_hits[ip_str].get("icmp"):
                                sources.append("ICMP")
                            if active_hits[ip_str].get("arp_mac"):
                                sources.append("SendARP")
                            if not active_hits[ip_str].get("icmp") and not active_hits[ip_str].get("arp_mac"):
                                sources.append("TCP")
                        if (ip_str in arp_table or is_this_host) and "SendARP" not in sources:
                            sources.append("ARP")
                        if ssdp_info:
                            sources.append("UPnP/SSDP")
                        if mdns_data:
                            sources.append("mDNS")
                        if onvif_info:
                            sources.append("ONVIF/WSD")
                        if tuya_info:
                            sources.append("Tuya-UDP")
                        if http_info:
                            sources.append("HTTP")

                        category, confidence, reasons = classify_device(
                            ip=ip_str,
                            mac=mac,
                            vendor=vendor,
                            hostname=hostname,
                            open_ports=open_ports,
                            mdns_services=mdns_services,
                            mdns_names=mdns_names,
                            mdns_props=mdns_props,
                            upnp_info=ssdp_info,
                            onvif_info=onvif_info,
                            http_info=http_info,
                            tuya_info=tuya_info,
                            is_shared_mac_proxy=is_shared_mac,
                            is_gateway=is_gateway,
                            is_this_host=is_this_host,
                        )
                        via_extender = is_shared_mac and category != DeviceCategory.EXTENDER
                        if via_extender:
                            reasons.append(f"Connected behind Proxy-ARP extender (shared MAC {mac})")

                        # Use MAC@IP whenever MAC is shared across multiple IPs or locally administered (LAA)
                        if mac and (is_shared_mac or randomized):
                            device_id = f"{mac}@{ip_str}"
                        elif mac:
                            device_id = mac
                        else:
                            device_id = f"ip:{ip_str}"

                        # Match legacy bare-MAC override ONLY if it belonged to this exact IP
                        legacy_mac_ov = existing_overrides.get(mac) if (mac and existing_overrides.get(mac, {}).get("ip") == ip_str) else None
                        prev = existing_overrides.get(device_id) or legacy_mac_ov or by_ip_override.get(ip_str) or {}
                        custom_name = prev.get("custom_name")
                        raw_custom_cat = prev.get("custom_category")
                        custom_category = DeviceCategory(raw_custom_cat) if raw_custom_cat else None

                        http_realm = None
                        auth_hdr = http_info.get("www_authenticate") or ""
                        if 'realm="' in auth_hdr:
                            http_realm = auth_hdr.split('realm="', 1)[1].split('"', 1)[0].strip()

                        raw_title = http_info.get("title") or ""
                        clean_title = (
                            None
                            if raw_title.lower() in ("401 unauthorized", "403 forbidden", "404 not found", "503 service unavailable")
                            else (raw_title or None)
                        )

                        display_name = (
                            custom_name
                            or ssdp_info.get("friendly_name")
                            or (mdns_names[0] if mdns_names else None)
                            or hostname
                            or clean_title
                            or (f"{http_realm} ({vendor})" if http_realm and vendor else http_realm)
                            or (f"{vendor} ({ip_str})" if vendor else ip_str)
                        )

                        device = DeviceRecord(
                            id=device_id,
                            ip=ip_str,
                            mac=mac,
                            mac_is_randomized=randomized,
                            via_extender=via_extender,
                            vendor=vendor,
                            hostname=hostname,
                            custom_name=custom_name,
                            display_name=display_name,
                            category=category,
                            custom_category=custom_category,
                            confidence=confidence,
                            classification_reasons=reasons,
                            is_online=True,
                            is_gateway=is_gateway,
                            is_this_host=is_this_host,
                            latency_ms=active_hits.get(ip_str, {}).get("latency_ms"),
                            subnet=cidr,
                            interface_name=primary_iface.name if primary_iface else None,
                            open_ports=open_ports,
                            mdns_services=mdns_services,
                            upnp_info=ssdp_info,
                            onvif_info=onvif_info,
                            http_info=http_info,
                            discovery_sources=sources,
                            notes=prev.get("notes", ""),
                            starred=bool(prev.get("starred", False)),
                            first_seen=prev.get("first_seen") or now_iso,
                            last_seen=now_iso,
                        )
                        plugin_registry.enrich_device(device)

                        enriched_count += 1
                        pct = 62 + int((enriched_count / max(1, len(sorted_ips))) * 34)
                        await self._update_progress(
                            progress=min(96, pct),
                            phase=f"Fingerprinted {enriched_count}/{len(sorted_ips)} devices...",
                        )
                        return device

                devices = list(await asyncio.gather(*(_enrich_host(ip) for ip in sorted_ips)))

                db.upsert_scan_devices(devices, mark_missing_offline=True)
                await self._update_progress(
                    status="completed",
                    phase=f"Scan complete: {len(devices)} active devices found on {cidr}",
                    progress=100,
                    devices_found=len(devices),
                    finished_at=_utc_now_iso(),
                )
                db.save_scan_history(self.current_progress)
                await self._broadcast("devices_updated", {"count": len(devices), "cidr": cidr})

            except Exception as exc:
                logger.exception("LAN scan %s failed", scan_id)
                await self._update_progress(
                    status="failed",
                    phase="Scan failed",
                    error=str(exc),
                    finished_at=_utc_now_iso(),
                )
                db.save_scan_history(self.current_progress)
            return self.current_progress


scan_engine = ScanEngine()
