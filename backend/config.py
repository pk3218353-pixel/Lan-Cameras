"""Application configuration and scan defaults for LAN Lens."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
FRONTEND_DIR = BASE_DIR / "frontend"
DB_PATH = DATA_DIR / "lan_lens.db"

APP_NAME = "LAN Lens"
APP_VERSION = "0.1.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8420

# Discovery tuning
PING_TIMEOUT_MS = 800
TCP_CONNECT_TIMEOUT_S = 0.75
PORT_SCAN_TIMEOUT_S = 0.65
HTTP_PROBE_TIMEOUT_S = 1.8
PASSIVE_DISCOVERY_WAIT_S = 3.2
MAX_CONCURRENT_HOST_PROBES = 256
MAX_CONCURRENT_PORT_PROBES = 64

# Common ports used both for wake-ping (populating Windows ARP cache) and service fingerprinting
WAKE_PORTS = [80, 443, 554, 2020, 6668, 8000, 8080, 22, 445, 62078, 8008, 37777, 9100]

FINGERPRINT_PORTS: dict[int, str] = {
    21: "FTP",
    22: "SSH",
    23: "Telnet",
    53: "DNS",
    80: "HTTP",
    81: "HTTP-Alt",
    139: "NetBIOS-SSN",
    443: "HTTPS",
    445: "SMB",
    515: "LPD-Printer",
    548: "AFP",
    554: "RTSP",
    631: "IPP-Printer",
    1883: "MQTT",
    1900: "UPnP",
    1935: "RTMP",
    2020: "ONVIF-Tapo",
    3389: "RDP",
    34567: "XMEye-DVR",
    37777: "Dahua-DVR",
    5000: "UPnP/NAS",
    5001: "Synology-HTTPS",
    5353: "mDNS",
    5555: "ADB",
    6668: "Tuya/Ezykam",
    7000: "AirPlay",
    8000: "Hikvision/HTTP",
    8008: "Chromecast",
    8009: "Chromecast-TLS",
    8080: "HTTP-Proxy/Web",
    8081: "HTTP-Alt",
    8090: "HTTP-Cam",
    8443: "HTTPS-Alt",
    8554: "RTSP-Alt",
    8899: "ONVIF-Alt",
    9000: "Media/Portainer",
    9100: "JetDirect-Printer",
    32400: "Plex",
    62078: "Apple-iDevice",
}
