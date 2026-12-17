"""DVR / NVR vendor profiles, RTSP DESCRIBE probing (Basic/Digest), and HTTP CGI discovery."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx


@dataclass(frozen=True)
class DvrVendorProfile:
    id: str
    label: str
    description: str
    main_template: str
    sub_template: str
    default_channels: int = 4


DVR_PROFILES: dict[str, DvrVendorProfile] = {
    "cp_plus_dahua": DvrVendorProfile(
        id="cp_plus_dahua",
        label="CP Plus / Dahua DVR & NVR",
        description="Standard CP Plus, Dahua, Amcrest, and OEM XVR/NVR RTSP & CGI protocol",
        main_template="rtsp://{auth}{ip}:{rtsp_port}/cam/realmonitor?channel={ch}&subtype=0",
        sub_template="rtsp://{auth}{ip}:{rtsp_port}/cam/realmonitor?channel={ch}&subtype=1",
        default_channels=8,
    ),
    "hikvision": DvrVendorProfile(
        id="hikvision",
        label="Hikvision / HiLook NVR & DVR",
        description="Hikvision ISAPI and /Streaming/Channels/{ch}01 RTSP streams",
        main_template="rtsp://{auth}{ip}:{rtsp_port}/Streaming/Channels/{ch}01",
        sub_template="rtsp://{auth}{ip}:{rtsp_port}/Streaming/Channels/{ch}02",
        default_channels=8,
    ),
    "xmeye": DvrVendorProfile(
        id="xmeye",
        label="XMEye / NetSurveillance DVR",
        description="Xiongmai / NetSurveillance DVR & NVR (TCP 34567 / RTSP 554)",
        main_template="rtsp://{ip}:{rtsp_port}/user={user_enc}&password={pass_enc}&channel={ch}&stream=0.sdp",
        sub_template="rtsp://{ip}:{rtsp_port}/user={user_enc}&password={pass_enc}&channel={ch}&stream=1.sdp",
        default_channels=8,
    ),
    "custom": DvrVendorProfile(
        id="custom",
        label="Custom RTSP URL Template",
        description="Specify custom main/sub RTSP path with {ip}, {rtsp_port}, {ch}, {auth}",
        main_template="rtsp://{auth}{ip}:{rtsp_port}/stream{ch}",
        sub_template="rtsp://{auth}{ip}:{rtsp_port}/stream{ch}_sub",
        default_channels=4,
    ),
}


def suggest_profile_for_device(vendor: str | None, display_name: str | None, open_ports: list[int]) -> str:
    """Pick the most likely DVR profile from vendor/title/ports."""
    blob = f"{vendor or ''} {display_name or ''}".lower()
    if "hikvision" in blob or "hilook" in blob:
        return "hikvision"
    if "xmeye" in blob or 34567 in open_ports:
        return "xmeye"
    return "cp_plus_dahua"


def build_rtsp_url(
    *,
    ip: str,
    profile_id: str,
    channel: int,
    stream: str = "sub",
    username: str = "",
    password: str = "",
    rtsp_port: int = 554,
    custom_main_template: str | None = None,
    custom_sub_template: str | None = None,
) -> str:
    """Construct a safe URL-encoded RTSP URL for a DVR channel."""
    profile = DVR_PROFILES.get(profile_id, DVR_PROFILES["cp_plus_dahua"])
    user_enc = quote(username or "", safe="")
    pass_enc = quote(password or "", safe="")
    if username and password:
        auth = f"{user_enc}:{pass_enc}@"
    elif username:
        auth = f"{user_enc}@"
    else:
        auth = ""

    if profile_id == "custom":
        template = (
            (custom_main_template if stream == "main" else custom_sub_template)
            or (custom_main_template or profile.main_template)
        )
    else:
        template = profile.main_template if stream == "main" else profile.sub_template

    return template.format(
        auth=auth,
        ip=ip,
        rtsp_port=rtsp_port,
        ch=channel,
        user=username or "",
        password=password or "",
        user_enc=user_enc,
        pass_enc=pass_enc,
        subtype=0 if stream == "main" else 1,
    )


def redact_rtsp_url(url: str) -> str:
    """Mask password in RTSP URL for safe UI display/logs."""
    parsed = urlparse(url)
    if parsed.password:
        netloc = f"{parsed.username or ''}:***@{parsed.hostname}"
        if parsed.port:
            netloc += f":{parsed.port}"
        return parsed._replace(netloc=netloc).geturl()
    return re.sub(r"(password=)[^&]+", r"\1***", url)


def _compute_digest_header(
    method: str,
    uri: str,
    username: str,
    password: str,
    challenge: str,
) -> str:
    """Compute an RTSP/HTTP Digest Authorization header (MD5)."""
    params: dict[str, str] = {}
    for key, quoted_val, bare_val in re.findall(r'(\w+)=(?:"([^"]*)"|([^\s,]+))', challenge):
        params[key.lower()] = quoted_val if quoted_val != "" or bare_val == "" else bare_val

    realm = params.get("realm", "")
    nonce = params.get("nonce", "")
    qop = params.get("qop", "")
    opaque = params.get("opaque")

    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode("utf-8")).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode("utf-8")).hexdigest()
    parts = [f'Digest username="{username}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"']
    if "auth" in [q.strip() for q in qop.split(",") if q.strip()]:
        nc = "00000001"
        cnonce = "0a4f113b"
        resp = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}".encode("utf-8")).hexdigest()
        parts.extend([f"qop=auth", f"nc={nc}", f'cnonce="{cnonce}"', f'response="{resp}"'])
    else:
        resp = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode("utf-8")).hexdigest()
        parts.append(f'response="{resp}"')
    if opaque is not None:
        parts.append(f'opaque="{opaque}"')
    return ", ".join(parts)


async def _send_rtsp_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    method: str,
    uri: str,
    cseq: int,
    auth_header: str | None = None,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, list[str]], str]:
    lines = [f"{method} {uri} RTSP/1.0", f"CSeq: {cseq}", "User-Agent: LAN-Lens-DVR/0.1"]
    if auth_header:
        lines.append(f"Authorization: {auth_header}")
    if extra_headers:
        for k, v in extra_headers.items():
            lines.append(f"{k}: {v}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    writer.write(raw_req)
    await writer.drain()

    header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=2.5)
    header_text = header_bytes.decode("utf-8", errors="ignore")
    header_lines = header_text.splitlines()
    status_code = 0
    if header_lines:
        m = re.match(r"RTSP/\d\.\d\s+(\d{3})", header_lines[0])
        if m:
            status_code = int(m.group(1))

    headers: dict[str, list[str]] = {}
    for line in header_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers.setdefault(k.strip().lower(), []).append(v.strip())

    body = ""
    content_len_list = headers.get("content-length") or ["0"]
    content_len = int(content_len_list[0] or 0)
    if content_len > 0:
        body_bytes = await asyncio.wait_for(reader.readexactly(min(content_len, 16384)), timeout=2.5)
        body = body_bytes.decode("utf-8", errors="ignore")
    return status_code, headers, body


async def probe_rtsp_describe(rtsp_url: str, timeout_s: float = 3.0) -> dict[str, Any]:
    """Send RTSP DESCRIBE (handling Basic/Digest auth) to check if a channel is active and inspect its codec."""
    parsed = urlparse(rtsp_url)
    host = parsed.hostname
    port = parsed.port or 554
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    clean_uri = parsed._replace(netloc=f"{host}:{port}" if parsed.port else host).geturl()
    if not host:
        return {"active": False, "status_code": 0, "error": "Invalid RTSP URL"}

    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout_s)
    except asyncio.TimeoutError:
        return {"active": False, "status_code": 0, "error": f"Connection timed out ({host}:{port})"}
    except Exception as exc:
        return {"active": False, "status_code": 0, "error": str(exc) or exc.__class__.__name__}

    try:
        status, headers, body = await _send_rtsp_request(
            reader, writer, "DESCRIBE", clean_uri, 1, extra_headers={"Accept": "application/sdp"}
        )
        if status == 401 and (username or password):
            challenges = headers.get("www-authenticate", [])
            digest_ch = next((c for c in challenges if c.lower().startswith("digest")), None)
            if digest_ch:
                auth = _compute_digest_header("DESCRIBE", clean_uri, username, password, digest_ch)
            else:
                token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
                auth = f"Basic {token}"
            status, headers, body = await _send_rtsp_request(
                reader,
                writer,
                "DESCRIBE",
                clean_uri,
                2,
                auth_header=auth,
                extra_headers={"Accept": "application/sdp"},
            )

        if status == 200:
            codecs = re.findall(r"a=rtpmap:\d+\s+([A-Za-z0-9_-]+)/", body)
            video_codec = next((c for c in codecs if c.upper() in ("H264", "H265", "HEVC", "MP4V-ES", "JPEG")), codecs[0] if codecs else None)
            return {
                "active": True,
                "status_code": 200,
                "codec": video_codec,
                "error": None,
            }
        err = "Authentication failed (401)" if status == 401 else f"RTSP status {status}"
        return {"active": False, "status_code": status, "codec": None, "error": err}
    except asyncio.TimeoutError:
        return {"active": False, "status_code": 0, "codec": None, "error": f"RTSP response timed out ({host}:{port})"}
    except Exception as exc:
        return {"active": False, "status_code": 0, "codec": None, "error": str(exc) or exc.__class__.__name__}
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def _http_get_with_auth(
    client: httpx.AsyncClient,
    url: str,
    username: str,
    password: str,
) -> httpx.Response | None:
    """Perform HTTP GET with DigestAuth then BasicAuth fallback."""
    if username or password:
        try:
            resp = await client.get(url, auth=httpx.DigestAuth(username, password))
            if resp.status_code != 401:
                return resp
        except Exception:
            pass
        try:
            return await client.get(url, auth=(username, password))
        except Exception:
            return None
    try:
        return await client.get(url)
    except Exception:
        return None


async def probe_http_dvr_metadata(
    ip: str,
    http_port: int,
    profile_id: str,
    username: str,
    password: str,
) -> dict[str, Any]:
    """Fetch DVR system info & configured channel names over HTTP CGI / ISAPI when available."""
    base = f"http://{ip}" if http_port == 80 else f"http://{ip}:{http_port}"
    info: dict[str, Any] = {"channel_names": {}}

    async with httpx.AsyncClient(verify=False, timeout=2.5) as client:
        if profile_id == "cp_plus_dahua":
            sys_resp = await _http_get_with_auth(
                client, f"{base}/cgi-bin/magicBox.cgi?action=getSystemInfo", username, password
            )
            if sys_resp and sys_resp.status_code == 200:
                for line in sys_resp.text.splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        info[k.strip()] = v.strip()

            ch_resp = await _http_get_with_auth(
                client, f"{base}/cgi-bin/configManager.cgi?action=getConfig&name=ChannelTitle", username, password
            )
            if ch_resp and ch_resp.status_code == 200:
                # Format: table.ChannelTitle[0].Name=Gate
                for match in re.finditer(r"ChannelTitle\[(\d+)\]\.Name=(.+)", ch_resp.text):
                    ch_num = int(match.group(1)) + 1
                    title = match.group(2).strip()
                    if title:
                        info["channel_names"][ch_num] = title

        elif profile_id == "hikvision":
            dev_resp = await _http_get_with_auth(client, f"{base}/ISAPI/System/deviceInfo", username, password)
            if dev_resp and dev_resp.status_code == 200 and "<" in dev_resp.text:
                try:
                    root = ET.fromstring(dev_resp.text)
                    for elem in root.iter():
                        tag = elem.tag.split("}")[-1]
                        if tag in ("deviceName", "model", "serialNumber", "firmwareVersion") and elem.text:
                            info[tag] = elem.text.strip()
                except ET.ParseError:
                    pass

    return info


async def probe_dvr_channels(
    *,
    ip: str,
    config: dict[str, Any],
) -> dict[str, Any]:
    """Probe DVR HTTP metadata and RTSP channels 1..N concurrently."""
    profile_id = config.get("profile_id") or "cp_plus_dahua"
    username = config.get("username") or ""
    password = config.get("password") or ""
    rtsp_port = int(config.get("rtsp_port") or 554)
    http_port = int(config.get("http_port") or 80)
    channel_count = max(1, min(32, int(config.get("channel_count") or 8)))
    saved_names: dict[str, str] = config.get("channel_names") or {}
    custom_main = config.get("custom_main_template")
    custom_sub = config.get("custom_sub_template")

    http_meta_task = probe_http_dvr_metadata(ip, http_port, profile_id, username, password)

    async def _probe_ch(ch: int) -> dict[str, Any]:
        sub_url = build_rtsp_url(
            ip=ip,
            profile_id=profile_id,
            channel=ch,
            stream="sub",
            username=username,
            password=password,
            rtsp_port=rtsp_port,
            custom_main_template=custom_main,
            custom_sub_template=custom_sub,
        )
        main_url = build_rtsp_url(
            ip=ip,
            profile_id=profile_id,
            channel=ch,
            stream="main",
            username=username,
            password=password,
            rtsp_port=rtsp_port,
            custom_main_template=custom_main,
            custom_sub_template=custom_sub,
        )
        res = await probe_rtsp_describe(sub_url)
        # Fallback: try main stream if sub stream failed with 404/non-401
        if not res["active"] and res["status_code"] not in (401, 0):
            main_res = await probe_rtsp_describe(main_url)
            if main_res["active"]:
                res = main_res

        return {
            "channel": ch,
            "active": res["active"],
            "status_code": res["status_code"],
            "codec": res.get("codec"),
            "error": res.get("error"),
            "sub_url_redacted": redact_rtsp_url(sub_url),
            "main_url_redacted": redact_rtsp_url(main_url),
        }

    http_meta, channel_results = await asyncio.gather(
        http_meta_task,
        asyncio.gather(*(_probe_ch(ch) for ch in range(1, channel_count + 1))),
    )

    cgi_names: dict[int, str] = http_meta.pop("channel_names", {})
    merged_channels: list[dict[str, Any]] = []
    for ch_res in channel_results:
        ch_num = ch_res["channel"]
        name = saved_names.get(str(ch_num)) or cgi_names.get(ch_num) or f"Camera {ch_num}"
        ch_res["name"] = name
        merged_channels.append(ch_res)

    active_count = sum(1 for c in merged_channels if c["active"])
    auth_error = any(c["status_code"] == 401 for c in merged_channels)
    return {
        "ok": active_count > 0,
        "auth_error": auth_error,
        "active_channels": active_count,
        "total_probed": len(merged_channels),
        "system_info": http_meta,
        "channels": merged_channels,
    }
