"""Multi-signal heuristic classifier for LAN devices."""

from __future__ import annotations

from collections import defaultdict

from backend.models import DeviceCategory, OpenPort


def classify_device(
    *,
    ip: str,
    mac: str | None,
    vendor: str | None,
    hostname: str | None,
    open_ports: list[OpenPort],
    mdns_services: list[str],
    mdns_names: list[str],
    mdns_props: dict[str, str],
    upnp_info: dict,
    onvif_info: dict,
    http_info: dict,
    tuya_info: dict | None = None,
    is_shared_mac_proxy: bool = False,
    is_gateway: bool,
    is_this_host: bool,
) -> tuple[DeviceCategory, int, list[str]]:
    """Classify a discovered host using ports, OUI vendor, mDNS, UPnP, ONVIF, and HTTP banners."""
    scores: dict[DeviceCategory, int] = defaultdict(int)
    reasons: dict[DeviceCategory, list[str]] = defaultdict(list)

    def add(cat: DeviceCategory, pts: int, reason: str) -> None:
        scores[cat] += pts
        reasons[cat].append(reason)

    port_set = {p.port for p in open_ports}
    mdns_blob = " ".join(mdns_services + mdns_names + list(mdns_props.values())).lower()
    upnp_blob = " ".join(
        str(upnp_info.get(k, ""))
        for k in (
            "friendly_name",
            "manufacturer",
            "model_name",
            "model_number",
            "model_description",
            "device_type",
            "server",
        )
    ).lower()
    http_blob = " ".join(
        str(http_info.get(k, "")) for k in ("title", "server", "www_authenticate")
    ).lower()
    onvif_blob = " ".join(
        str(onvif_info.get(k, "")) for k in ("name", "hardware", "types", "scopes")
    ).lower()
    host_l = (hostname or "").lower()
    vendor_l = (vendor or "").lower()
    combined = " ".join([host_l, vendor_l, upnp_blob, http_blob, mdns_blob, onvif_blob])

    # 1. Gateway / Router
    if is_gateway:
        add(DeviceCategory.ROUTER, 90, "Default network gateway")
    if "internetgatewaydevice" in upnp_blob or "wanconnectiondevice" in upnp_blob:
        add(DeviceCategory.ROUTER, 70, "UPnP InternetGatewayDevice")
    if any(k in combined for k in ("router", "gateway", "openwrt", "mikrotik", "edgeos", "jiofiber", "archer", "asuswrt", "dd-wrt", "fritz!box")):
        add(DeviceCategory.ROUTER, 45, "Router/gateway signature")
    if 53 in port_set and (80 in port_set or 443 in port_set):
        add(DeviceCategory.ROUTER, 25, "DNS + Web admin ports")

    # 2. Range Extender / Access Point / Mesh Node
    if any(
        k in combined
        for k in (
            "extender",
            "repeater",
            "range extender",
            "mesh",
            "deco",
            "unifi ap",
            "access point",
            "re200",
            "re300",
            "re305",
            "re450",
            "tl-wa",
            "wap",
            "orbi satellite",
        )
    ) and not is_gateway:
        add(DeviceCategory.EXTENDER, 75, "Range extender / mesh AP signature")
    if (
        is_shared_mac_proxy
        and not is_gateway
        and (80 in port_set or 443 in port_set or 8080 in port_set)
        and not (554 in port_set or 2020 in port_set or 6668 in port_set or 37777 in port_set or 34567 in port_set or tuya_info)
    ):
        add(DeviceCategory.EXTENDER, 80, "Shares Proxy-ARP MAC with downstream clients & exposes web admin UI")

    # 3. DVR / NVR (check before generic camera because DVRs share RTSP/ONVIF)
    if 37777 in port_set or 34567 in port_set:
        add(DeviceCategory.DVR, 85, f"DVR/NVR proprietary port ({37777 if 37777 in port_set else 34567})")
    if any(k in combined for k in ("nvr", "dvr", "network video recorder", "digital video recorder", "xvr", "xmeye", "tvt")):
        add(DeviceCategory.DVR, 125, "DVR/NVR keyword in banner or metadata")

    # 4. IP / Wi-Fi Camera
    if onvif_info:
        add(DeviceCategory.CAMERA, 70, "Responded to ONVIF WS-Discovery")
    if 2020 in port_set:
        add(DeviceCategory.CAMERA, 85, "TP-Link Tapo ONVIF port (2020) open")
    if 554 in port_set or 8554 in port_set:
        add(DeviceCategory.CAMERA, 55, "RTSP video streaming port open")
    if 8899 in port_set or "_rtsp._tcp" in mdns_blob or "_onvif._tcp" in mdns_blob:
        add(DeviceCategory.CAMERA, 45, "ONVIF/RTSP service advertised")
    if "tp-link" in vendor_l and (554 in port_set or 2020 in port_set or 443 in port_set):
        add(DeviceCategory.CAMERA, 40, "TP-Link device with camera/streaming ports (Tapo)")
    if 6668 in port_set and (554 in port_set or 8000 in port_set or 8090 in port_set or 8899 in port_set):
        add(DeviceCategory.CAMERA, 85, "Tuya / Ezykam camera protocol ports (6668 + stream/HTTP)")
    if any(
        k in combined
        for k in (
            "ipcam",
            "camera",
            "tapo",
            "ezykam",
            "ezycam",
            "hikvision",
            "dahua",
            "cp plus",
            "reolink",
            "ezviz",
            "wyze",
            "amcrest",
            "foscam",
            "axis",
            "vivotek",
            "imou",
            "yi-cam",
            "webcam",
            "netcam",
        )
    ):
        # Slightly boost camera unless DVR explicitly scored higher
        add(DeviceCategory.CAMERA, 60, "Camera vendor or model keyword")

    # 5. Set-Top Box / Streaming Dongle
    if any(
        k in combined
        for k in (
            "set top",
            "set-top",
            "stb",
            "jio stb",
            "jiotv",
            "airtel xstream",
            "xstream",
            "tata play",
            "tatasky",
            "fire tv",
            "firetv",
            "aft",
            "chromecast",
            "android tv",
            "mi box",
            "mibox",
            "shield",
            "apple tv",
            "appletv",
            "roku",
            "mag25",
            "enigma2",
        )
    ):
        add(DeviceCategory.SET_TOP_BOX, 75, "Set-Top Box / streaming device signature")
    if "_androidtvremote2._tcp" in mdns_blob or "_googlecast._tcp" in mdns_blob:
        if any(k in combined for k in ("tv", "bravia", "webos", "tizen", "samsung", "lg", "hisense", "tcl", "sony")):
            add(DeviceCategory.SMART_TV, 65, "Smart TV + Cast/Android TV remote")
        else:
            add(DeviceCategory.SET_TOP_BOX, 45, "Cast / Android TV remote service")
    if 5555 in port_set and (8008 in port_set or 8009 in port_set):
        add(DeviceCategory.SET_TOP_BOX, 45, "Android ADB + Cast ports")

    # 6. Smart TV
    if any(
        k in combined
        for k in (
            "smart tv",
            "smarttv",
            "bravia",
            "webos",
            "tizen",
            "viera",
            "lg tv",
            "samsung tv",
            "sony tv",
            "mi tv",
            "oneplus tv",
        )
    ):
        add(DeviceCategory.SMART_TV, 75, "Smart TV model/OS detected")
    if "mediarenderer" in upnp_blob and any(v in vendor_l for v in ("lg", "samsung", "sony", "tcl", "hisense", "panasonic")):
        add(DeviceCategory.SMART_TV, 65, "UPnP MediaRenderer by TV vendor")

    # 7. Mobile / Tablet
    if 62078 in port_set or "_apple-mobdev2._tcp" in mdns_blob:
        add(DeviceCategory.MOBILE, 85, "Apple iOS device sync port (62078)")
    if any(
        k in combined
        for k in (
            "iphone",
            "ipad",
            "android",
            "galaxy",
            "pixel",
            "oneplus",
            "redmi",
            "poco",
            "xiaomi",
            "realme",
            "vivo",
            "oppo",
            "motorola",
            "moto-",
            "nokia",
            "nothing-phone",
        )
    ):
        add(DeviceCategory.MOBILE, 70, "Mobile device hostname or vendor")
    if not port_set and mac and is_likely_mobile_mac(mac) and not is_gateway and not tuya_info:
        add(DeviceCategory.MOBILE, 20, "Randomized/private Wi-Fi MAC with silent ports")

    # 8. Computer / Laptop / Workstation
    if is_this_host:
        add(DeviceCategory.COMPUTER, 95, "This machine (LAN Lens host)")
    if 3389 in port_set or 445 in port_set or 139 in port_set:
        add(DeviceCategory.COMPUTER, 55, "Windows/SMB/RDP workstation ports")
    if "_workstation._tcp" in mdns_blob or "_smb._tcp" in mdns_blob or 548 in port_set:
        add(DeviceCategory.COMPUTER, 55, "Workstation / SMB / AFP service")
    if 22 in port_set and not (554 in port_set or is_gateway):
        add(DeviceCategory.COMPUTER, 30, "SSH service open")
    if any(
        k in combined
        for k in (
            "desktop-",
            "laptop-",
            "macbook",
            "imac",
            "macmini",
            "thinkpad",
            "inspiron",
            "pavilion",
            "rog",
            "workstation",
            "ubuntu",
            "fedora",
            "windows",
            "dell",
            "lenovo",
            "hp ",
            "hewlett",
            "intel corporate",
            "realtek",
            "micro-star",
            "msi",
            "asrock",
        )
    ):
        add(DeviceCategory.COMPUTER, 50, "PC/Laptop hostname or hardware vendor")

    # 9. Printer / Scanner
    if any(p in port_set for p in (9100, 631, 515)) or "_ipp._tcp" in mdns_blob or "_printer._tcp" in mdns_blob:
        add(DeviceCategory.PRINTER, 85, "Printer port (IPP/JetDirect/LPD) or mDNS printer")
    if any(k in combined for k in ("laserjet", "deskjet", "officejet", "pixma", "epson", "brother", "xerox", "ricoh", "kyocera")):
        add(DeviceCategory.PRINTER, 70, "Printer brand/model detected")

    # 10. NAS / Server
    if 5000 in port_set and 5001 in port_set or any(k in combined for k in ("synology", "qnap", "truenas", "freenas", "openmediavault", "unraid", "diskstation", "plex")):
        add(DeviceCategory.NAS, 80, "NAS / media server signature")

    # 11. IoT / Smart Home
    if tuya_info:
        add(DeviceCategory.IOT, 65, "Tuya / SmartLife UDP beacon (port 6666/6667)")
    if 1883 in port_set or "_hap._tcp" in mdns_blob or "_homekit._tcp" in mdns_blob:
        add(DeviceCategory.IOT, 70, "MQTT or HomeKit smart-home protocol")
    if any(
        k in combined
        for k in (
            "espressif",
            "mxchip",
            "tuya",
            "shelly",
            "sonoff",
            "philips hue",
            "wemo",
            "tasmota",
            "lwip",
            "solis",
            "inverter",
            "smart plug",
            "bulb",
            "thermostat",
            "echo",
            "alexa",
            "google home",
            "nest",
        )
    ):
        add(DeviceCategory.IOT, 65, "IoT / Smart Home vendor or firmware")

    if not scores:
        return DeviceCategory.UNKNOWN, 15, ["No distinctive service or vendor fingerprint yet"]

    best_cat, best_score = max(scores.items(), key=lambda kv: kv[1])
    confidence = min(99, max(25, best_score))
    return best_cat, confidence, reasons[best_cat]


def is_likely_mobile_mac(mac: str) -> bool:
    """Check locally administered MAC bit (commonly used by iOS/Android/Windows Wi-Fi privacy)."""
    try:
        first_octet = int(mac.split(":")[0], 16)
        return bool(first_octet & 0x02)
    except Exception:
        return False
