"""Active LAN probing: ICMP + TCP wake sweep, port fingerprinting, HTTP banner & rDNS."""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import ctypes.wintypes
import html
import re
import socket
import subprocess
import time
from typing import Callable

import httpx

from backend.config import (
    FINGERPRINT_PORTS,
    HTTP_PROBE_TIMEOUT_S,
    MAX_CONCURRENT_HOST_PROBES,
    MAX_CONCURRENT_PORT_PROBES,
    PING_TIMEOUT_MS,
    PORT_SCAN_TIMEOUT_S,
    TCP_CONNECT_TIMEOUT_S,
    WAKE_PORTS,
)
from backend.models import OpenPort

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_PING_TIME_RE = re.compile(r"time[=<]\s*(\d+(?:\.\d+)?)\s*ms", re.IGNORECASE)


_WIN_IPHLPAPI = None
try:
    _WIN_IPHLPAPI = ctypes.WinDLL("iphlpapi")
    _WIN_IPHLPAPI.IcmpCreateFile.argtypes = []
    _WIN_IPHLPAPI.IcmpCreateFile.restype = ctypes.wintypes.HANDLE
    _WIN_IPHLPAPI.IcmpCloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    _WIN_IPHLPAPI.IcmpCloseHandle.restype = ctypes.wintypes.BOOL
    _WIN_IPHLPAPI.IcmpSendEcho.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.wintypes.WORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
    ]
    _WIN_IPHLPAPI.IcmpSendEcho.restype = ctypes.wintypes.DWORD
    _WIN_IPHLPAPI.SendARP.argtypes = [
        ctypes.wintypes.ULONG,
        ctypes.wintypes.ULONG,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.wintypes.ULONG),
    ]
    _WIN_IPHLPAPI.SendARP.restype = ctypes.wintypes.DWORD
except Exception:
    _WIN_IPHLPAPI = None


class _IP_OPTION_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Ttl", ctypes.c_ubyte),
        ("Tos", ctypes.c_ubyte),
        ("Flags", ctypes.c_ubyte),
        ("OptionsSize", ctypes.c_ubyte),
        ("OptionsData", ctypes.c_void_p),
    ]


class _ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [
        ("Address", ctypes.wintypes.ULONG),
        ("Status", ctypes.wintypes.ULONG),
        ("RoundTripTime", ctypes.wintypes.ULONG),
        ("DataSize", ctypes.wintypes.USHORT),
        ("Reserved", ctypes.wintypes.USHORT),
        ("Data", ctypes.c_void_p),
        ("Options", _IP_OPTION_INFORMATION),
    ]


def _win_icmp_echo(ip: str, timeout_ms: int) -> tuple[bool, float | None]:
    """Send a fast native Windows ICMP Echo via iphlpapi.IcmpSendEcho (no subprocess)."""
    if _WIN_IPHLPAPI is None:
        return False, None
    handle = _WIN_IPHLPAPI.IcmpCreateFile()
    invalid_handle = ctypes.wintypes.HANDLE(-1).value
    if not handle or handle == invalid_handle:
        return False, None
    try:
        dest_addr = int.from_bytes(socket.inet_aton(ip), "little")
        payload = ctypes.create_string_buffer(b"lanlens")
        payload_len = len(b"lanlens")
        reply_size = ctypes.sizeof(_ICMP_ECHO_REPLY) + payload_len + 32
        reply_buf = (ctypes.c_ubyte * reply_size)()
        count = _WIN_IPHLPAPI.IcmpSendEcho(
            handle,
            ctypes.wintypes.ULONG(dest_addr),
            ctypes.byref(payload),
            ctypes.wintypes.WORD(payload_len),
            None,
            ctypes.byref(reply_buf),
            ctypes.wintypes.DWORD(reply_size),
            ctypes.wintypes.DWORD(timeout_ms),
        )
        if count > 0:
            reply = _ICMP_ECHO_REPLY.from_buffer_copy(bytes(reply_buf[: ctypes.sizeof(_ICMP_ECHO_REPLY)]))
            if reply.Status == 0:
                return True, float(reply.RoundTripTime)
        return False, None
    except Exception:
        return False, None
    finally:
        _WIN_IPHLPAPI.IcmpCloseHandle(handle)


def _win_send_arp(ip: str) -> str | None:
    """Send a genuine Layer-2 ARP Who-Has request via iphlpapi.SendARP (no admin required)."""
    if _WIN_IPHLPAPI is None:
        return None
    try:
        dest_addr = int.from_bytes(socket.inet_aton(ip), "little")
        mac_buf = (ctypes.c_ubyte * 8)()
        mac_len = ctypes.wintypes.ULONG(6)
        rc = _WIN_IPHLPAPI.SendARP(
            ctypes.wintypes.ULONG(dest_addr),
            ctypes.wintypes.ULONG(0),
            ctypes.byref(mac_buf),
            ctypes.byref(mac_len),
        )
        if rc == 0 and mac_len.value == 6:
            mac_str = ":".join(f"{b:02X}" for b in mac_buf[:6])
            if mac_str not in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
                return mac_str
    except Exception:
        pass
    return None


_PROBE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=256, thread_name_prefix="lan-probe")


async def _arp_probe(ip: str) -> str | None:
    """Resolve MAC via SendARP in a dedicated high-concurrency worker pool."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_PROBE_EXECUTOR, _win_send_arp, ip)


async def _icmp_ping(ip: str) -> tuple[bool, float | None]:
    """Run native Windows ICMP Echo asynchronously (falling back to ping.exe if unavailable)."""
    def _run_ping() -> tuple[bool, float | None]:
        if _WIN_IPHLPAPI is not None:
            return _win_icmp_echo(ip, PING_TIMEOUT_MS)
        try:
            proc = subprocess.run(
                ["ping", "-n", "1", "-w", str(PING_TIMEOUT_MS), ip],
                capture_output=True,
                text=True,
                errors="ignore",
                timeout=max(2.0, PING_TIMEOUT_MS / 1000.0 + 1.0),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and "TTL=" in proc.stdout.upper():
                match = _PING_TIME_RE.search(proc.stdout)
                latency = float(match.group(1)) if match else 1.0
                return True, latency
            return False, None
        except Exception:
            return False, None

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_PROBE_EXECUTOR, _run_ping)


async def _tcp_probe_once(ip: str, port: int, timeout_s: float) -> str:
    """Attempt TCP connect. Returns 'open', 'rst' (host alive, port closed), or 'timeout'."""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=timeout_s)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return "open"
    except ConnectionRefusedError:
        return "rst"
    except OSError as exc:
        # Windows WSAECONNREFUSED (10061)
        if getattr(exc, "winerror", None) == 10061:
            return "rst"
        return "timeout"
    except asyncio.TimeoutError:
        return "timeout"


async def probe_subnet_hosts(
    ips: list[str],
    progress_cb: Callable[[int, int], None] | None = None,
) -> dict[str, dict]:
    """
    Sweep all IPs using ICMP + TCP wake probes.
    Even when ICMP is blocked, TCP probes trigger Windows ARP resolution and catch RST/open responses.
    """
    sem = asyncio.Semaphore(MAX_CONCURRENT_HOST_PROBES)
    results: dict[str, dict] = {}
    probed = 0
    total = len(ips)

    async def _probe_one(ip: str) -> None:
        nonlocal probed
        async with sem:
            t0 = time.perf_counter()
            # Layer-2 ARP probe catches sleeping Wi-Fi cameras/phones even when ICMP & TCP are blocked
            arp_mac, (icmp_alive, latency) = await asyncio.gather(_arp_probe(ip), _icmp_ping(ip))
            tcp_alive = False
            open_wake_ports: list[int] = []

            if not icmp_alive:
                # Fire wake probes on common device & camera ports (80, 443, 554, 2020, 62078)
                wake = (80, 443, 554, 2020, 62078)
                tasks = [_tcp_probe_once(ip, port, TCP_CONNECT_TIMEOUT_S) for port in wake]
                outcomes = await asyncio.gather(*tasks)
                for port, status in zip(wake, outcomes):
                    if status == "open":
                        tcp_alive = True
                        open_wake_ports.append(port)
                    elif status == "rst":
                        tcp_alive = True
                if (tcp_alive or arp_mac) and latency is None:
                    latency = round((time.perf_counter() - t0) * 1000.0, 1)

            if not arp_mac and (icmp_alive or tcp_alive):
                arp_mac = await _arp_probe(ip)

            if icmp_alive or tcp_alive or arp_mac:
                results[ip] = {
                    "alive": True,
                    "latency_ms": latency,
                    "icmp": icmp_alive,
                    "arp_mac": arp_mac,
                    "tcp_wake_open": open_wake_ports,
                }

            probed += 1
            if progress_cb and (probed % 10 == 0 or probed == total):
                progress_cb(probed, total)

    await asyncio.gather(*(_probe_one(ip) for ip in ips))
    return results


async def scan_ports_for_host(ip: str, ports: list[int] | None = None) -> list[OpenPort]:
    """Scan common service ports on a single live host."""
    target_ports = ports or list(FINGERPRINT_PORTS.keys())
    sem = asyncio.Semaphore(MAX_CONCURRENT_PORT_PROBES)
    open_ports: list[OpenPort] = []

    async def _check(port: int) -> None:
        async with sem:
            status = await _tcp_probe_once(ip, port, PORT_SCAN_TIMEOUT_S)
            if status == "open":
                open_ports.append(
                    OpenPort(
                        port=port,
                        protocol="tcp",
                        service=FINGERPRINT_PORTS.get(port, f"tcp/{port}"),
                    )
                )

    await asyncio.gather(*(_check(p) for p in target_ports))
    open_ports.sort(key=lambda p: p.port)
    return open_ports


async def reverse_dns_lookup(ip: str) -> str | None:
    """Resolve PTR hostname for an IP."""
    def _lookup() -> str | None:
        try:
            host, _, _ = socket.gethostbyaddr(ip)
            host = host.strip().rstrip(".")
            if host and host != ip:
                return host
        except Exception:
            pass
        return None

    try:
        return await asyncio.wait_for(asyncio.to_thread(_lookup), timeout=1.2)
    except Exception:
        return None


async def probe_http_metadata(ip: str, open_ports: list[OpenPort]) -> dict:
    """Fetch HTTP/HTTPS title, Server header, and auth realm from open web ports."""
    port_nums = {p.port for p in open_ports}
    candidates: list[tuple[str, int]] = []
    for p in (80, 8080, 8000, 81, 8081, 5000, 9000):
        if p in port_nums:
            candidates.append(("http", p))
    for p in (443, 8443, 5001):
        if p in port_nums:
            candidates.append(("https", p))

    if not candidates:
        return {}

    async with httpx.AsyncClient(
        verify=False,
        follow_redirects=True,
        timeout=HTTP_PROBE_TIMEOUT_S,
        headers={"User-Agent": "LAN-Lens/0.1"},
    ) as client:
        for scheme, port in candidates[:3]:
            url = f"{scheme}://{ip}" if (scheme == "http" and port == 80) or (scheme == "https" and port == 443) else f"{scheme}://{ip}:{port}"
            try:
                resp = await client.get(url)
                server = resp.headers.get("server", "").strip()
                auth = resp.headers.get("www-authenticate", "").strip()
                title = None
                if "html" in resp.headers.get("content-type", "").lower() or "<title" in resp.text[:4096].lower():
                    match = _TITLE_RE.search(resp.text[:8192])
                    if match:
                        raw_title = html.unescape(match.group(1))
                        title = re.sub(r"\s+", " ", raw_title).strip()[:120]

                return {
                    "url": str(resp.url),
                    "base_url": url,
                    "status_code": resp.status_code,
                    "server": server or None,
                    "www_authenticate": auth or None,
                    "title": title or None,
                }
            except Exception:
                continue
    return {}
