"""Device category. Cheap checks first. A confident hit stops the ladder."""

from __future__ import annotations

import html
import http.client
import ipaddress
import json
import re
import socket
import ssl
import struct
import time
from typing import NamedTuple
from urllib.parse import urlsplit

from ezui.core import iot_oui
from ezui.core import leases as lease_store
from ezui.core.text import has_control

GENERAL = "general"
SMART = "smart-home"
STREAM = "streaming"
NETWORK = "network"
CONTAINER = "container"
VM = "vm"

LABELS = {
    SMART: "Smart home",
    STREAM: "Streaming",
    NETWORK: "Network",
    CONTAINER: "Container",
    VM: "VM",
}


class MdnsResult(NamedTuple):
    services: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()
    cast_name: str = ""
    answered: bool = False


# Curated prefixes, not an IEEE dump. Ambiguous phone/laptop makers are omitted.
_SMART_OUI = frozenset(iot_oui.SMART)
_STREAM_OUI = frozenset(iot_oui.STREAM)
_NETWORK_OUI = frozenset(iot_oui.NETWORK)
_CONTAINER_PREFIXES = tuple(iot_oui.CONTAINER)
_VM_OUI = frozenset(iot_oui.VM)
_NAME_STEMS = (
    (
        SMART,
        (
            "shelly",
            "tasmota",
            "tuya",
            "espressif",
            "aqara",
            "lumi",
            "meross",
            "broadlink",
            "ecobee",
            "roborock",
            "daikin",
            "gree",
            "midea",
            "dyson",
        ),
    ),
    (
        STREAM,
        (
            "roku",
            "chromecast",
            "googlecast",
            "androidtv",
            "googletv",
            "firetv",
            "appletv",
            "sonos",
        ),
    ),
    (
        NETWORK,
        (
            "unifi",
            "ubiquiti",
            "ubnt",
            "mikrotik",
            "routeros",
        ),
    ),
)
_SMART_SERVICES = ("_shelly._tcp", "_matter._tcp", "_hap._tcp", "_rtsp._tcp")
_STREAM_SERVICES = ("_googlecast._tcp", "_androidtvremote2._tcp")
_NETWORK_SERVICES = ("_ubnt._tcp", "_googlezone._tcp")
_SMART_PORTS = (554, 1883, 8883, 5683)
_SERVICE_PORTS = (22, 80, 443, 445, 554, 1883, 3389, 5683, 8080, 8123, 8883, 9000)
_QUERY_NAMES = (
    "_services._dns-sd._udp.local",
    "_googlecast._tcp.local",
    "_androidtvremote2._tcp.local",
    "_shelly._tcp.local",
    "_hap._tcp.local",
    "_matter._tcp.local",
    "_rtsp._tcp.local",
    "_ubnt._tcp.local",
    "_googlezone._tcp.local",
)
_SSDP_ADDR = "239.255.255.250"
_SSDP_PORT = 1900
_SSDP_TARGETS = (
    "urn:dial-multiscreen-org:service:dial:1",
    "urn:schemas-upnp-org:device:MediaRenderer:1",
    "roku:ecp",
)
_SSDP_TIMEOUT_S = 1.0
_SSDP_MAX_PACKETS = 64
_DHCP_STREAM_HINTS = (
    "roku",
    "androidtv",
    "android tv",
    "googletv",
    "google tv",
    "chromecast",
    "googlecast",
    "firetv",
    "fire tv",
    "appletv",
    "apple tv",
    "sonos",
    "nvidia shield",
    "webos",
    "tizen",
)
_DHCP_NETWORK_HINTS = (
    "unifi",
    "ubiquiti",
    "ubnt",
    "mikrotik",
    "routeros",
    "ruckus",
    "aruba",
    "meraki",
)
_DHCP_SMART_HINTS = (
    "tuya",
    "smartlife",
    "ewelink",
    "sonoff",
    "shelly",
    "tasmota",
    "espressif",
    "esp32",
    "esp8266",
    "aqara",
    "lumi",
    "meross",
    "broadlink",
    "ecobee",
    "nest",
    "philips hue",
    "hue",
    "signify",
    "daikin",
    "midea",
    "gree",
    "haier",
    "roborock",
    "dyson",
    "matter",
    "zigbee",
)
_HOSTNAME = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)
_MDNS_MAX_PACKETS = 64
_MAX_PROBE_LABEL = 64
_HTTP_MAX_BODY = 65536
_HTTP_TIMEOUT_S = 0.5
_LINK_TAG = re.compile(rb"<link\b[^>]*>", re.I | re.S)
_LINK_ATTR = re.compile(
    rb"""([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))"""
)


def _mac_kind(mac: str) -> str:
    text = str(mac or "").lower()
    if any(text.startswith(prefix) for prefix in _CONTAINER_PREFIXES):
        return CONTAINER
    if text[:8] in _VM_OUI:
        return VM
    return ""


def _oui(mac: str) -> str:
    prefix = mac.lower()[:8]
    if prefix in _SMART_OUI:
        return SMART
    if prefix in _STREAM_OUI:
        return STREAM
    if prefix in _NETWORK_OUI:
        return NETWORK
    return ""


def _stem(hostname: str | None) -> str:
    label = ""
    for char in str(hostname or "").lower():
        if char.isalnum():
            label += char
            continue
        if label:
            break
    if not label:
        return ""
    for category, stems in _NAME_STEMS:
        if any(label.startswith(stem) for stem in stems):
            return category
    return ""


def _from_services(services: tuple[str, ...] | list[str]) -> str:
    text = " ".join(services).lower()
    if any(token in text for token in _STREAM_SERVICES):
        return STREAM
    if any(token in text for token in _NETWORK_SERVICES):
        return NETWORK
    if any(token in text for token in _SMART_SERVICES):
        return SMART
    return ""


def _from_ssdp(services: tuple[str, ...] | list[str]) -> str:
    text = " ".join(services).lower()
    if any(token.lower() in text for token in _SSDP_TARGETS):
        return STREAM
    return ""


def _dhcp_category(vendor: str | None) -> str:
    words = " ".join(re.split(r"[^a-z0-9]+", str(vendor or "").lower())).strip()
    if not words:
        return ""
    padded = f" {words} "
    for category, tokens in (
        (STREAM, _DHCP_STREAM_HINTS),
        (NETWORK, _DHCP_NETWORK_HINTS),
        (SMART, _DHCP_SMART_HINTS),
    ):
        if any(f" {token} " in padded for token in tokens):
            return category
    return ""


def _from_ports(ports: tuple[int, ...] | list[int]) -> str:
    if any(port in _SMART_PORTS for port in ports):
        return SMART
    return ""


def classify(
    mac: str,
    hostname: str | None = None,
    services: tuple[str, ...] | list[str] = (),
    ports: tuple[int, ...] | list[int] = (),
    *,
    ssdp: tuple[str, ...] | list[str] = (),
    mdns_host: str | None = None,
    dhcp_vendor: str | None = None,
) -> tuple[str, str]:
    """Category and which check decided it. `none` means probes may still run."""
    hardware = _mac_kind(mac)
    if hardware:
        return hardware, "oui"
    explicit = _stem(hostname)
    if lease_store.is_randomized(mac):
        if explicit:
            return explicit, "name"
        return GENERAL, "mac"
    vendor = _oui(mac)
    if vendor:
        return vendor, "oui"
    if explicit:
        return explicit, "name"
    found = _from_services(services)
    if found:
        return found, "mdns"
    found = _from_ssdp(ssdp)
    if found:
        return found, "ssdp"
    if _from_ports(ports):
        return SMART, "port"
    fallback = "" if hostname else _stem(mdns_host)
    if fallback:
        return fallback, "mdns"
    found = _dhcp_category(dhcp_vendor)
    if found:
        return found, "dhcp"
    return GENERAL, "none"


def _read_name(data: bytes, offset: int) -> str:
    labels: list[str] = []
    hops = 0
    while hops < 12 and offset < len(data):
        length = data[offset]
        if length == 0:
            break
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(data):
                break
            offset = ((length & 0x3F) << 8) | data[offset + 1]
            hops += 1
            continue
        if length > 63 or offset + 1 + length > len(data):
            break
        labels.append(data[offset + 1 : offset + 1 + length].decode("ascii", "replace"))
        offset += 1 + length
        hops += 1
    return ".".join(labels).lower()


def service_hits(blob: bytes) -> tuple[str, ...]:
    """Service types present as DNS names. The wire form has no dots."""
    names: list[str] = []
    for offset, byte in enumerate(blob):
        if byte == 0 or byte > 63:
            continue
        name = _read_name(blob, offset)
        if name:
            names.append(name)
    text = " ".join(names)
    tokens = _STREAM_SERVICES + _NETWORK_SERVICES + _SMART_SERVICES
    return tuple(token for token in tokens if token in text)


def hostname_label(value: str | None) -> str:
    """Plain host label from a valid `.local` mDNS name, or empty."""
    raw = str(value or "").strip().lower()
    if not raw.endswith(".local"):
        return ""
    stem = raw[:-6]
    if not stem or len(stem) > 253 or "_" in stem or not _HOSTNAME.fullmatch(stem):
        return ""
    return stem


def hostname_hits(blob: bytes) -> tuple[str, ...]:
    """Valid `.local` hostnames from one mDNS packet; service labels are ignored."""
    found: list[str] = []
    for offset, byte in enumerate(blob):
        if byte == 0 or byte > 63:
            continue
        stem = hostname_label(_read_name(blob, offset))
        if stem and stem not in found:
            found.append(stem)
    return tuple(found)


def hostnames_in(packets: list[bytes]) -> tuple[str, ...]:
    found: list[str] = []
    for packet in packets:
        for name in hostname_hits(packet):
            if name not in found:
                found.append(name)
    return tuple(found)


def probe_label(value: str | None) -> str:
    """Bounded single-line display label from probe metadata, or empty."""
    text = str(value or "").strip()
    if not text or len(text) > _MAX_PROBE_LABEL or has_control(text):
        return ""
    return text


def _name_end(data: bytes, offset: int) -> int:
    while offset < len(data):
        length = data[offset]
        if length == 0:
            return offset + 1
        if length & 0xC0 == 0xC0:
            return offset + 2 if offset + 1 < len(data) else len(data)
        if length > 63 or offset + 1 + length > len(data):
            return len(data)
        offset += 1 + length
    return len(data)


def _cast_names_in(blob: bytes) -> tuple[str, ...]:
    if len(blob) < 12:
        return ()
    qd, an, ns, ar = struct.unpack("!HHHH", blob[4:12])
    offset = 12
    for _ in range(qd):
        offset = _name_end(blob, offset)
        if offset + 4 > len(blob):
            return ()
        offset += 4
    found: list[str] = []
    for _ in range(an + ns + ar):
        if offset >= len(blob):
            break
        owner = _read_name(blob, offset)
        offset = _name_end(blob, offset)
        if offset + 10 > len(blob):
            break
        rtype, _cls, _ttl, rdlen = struct.unpack("!HHIH", blob[offset : offset + 10])
        offset += 10
        end = offset + rdlen
        if end > len(blob):
            break
        if rtype == 16 and "_googlecast._tcp" in owner:
            pos = offset
            while pos < end:
                length = blob[pos]
                pos += 1
                if pos + length > end:
                    break
                chunk = blob[pos : pos + length]
                pos += length
                try:
                    text = chunk.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if text.startswith("fn="):
                    label = probe_label(text[3:])
                    if label and label not in found:
                        found.append(label)
        offset = end
    return tuple(found)


def cast_names_in(packets: list[bytes]) -> tuple[str, ...]:
    found: list[str] = []
    for packet in packets:
        for name in _cast_names_in(packet):
            if name not in found:
                found.append(name)
    return tuple(found)


def hits_in(packets: list[bytes]) -> tuple[str, ...]:
    """Union of service types. Each datagram has its own pointer base."""
    found: list[str] = []
    for packet in packets:
        for token in service_hits(packet):
            if token not in found:
                found.append(token)
    return tuple(found)


def _qname(name: str) -> bytes:
    encoded = b"".join(bytes([len(label)]) + label.encode() for label in name.split("."))
    return encoded + b"\x00"


def _query(name: str) -> bytes:
    return b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00" + _qname(name) + b"\x00\x0c\x80\x01"


def mdns_lookup(ip: str) -> MdnsResult:
    """Service types, hostnames, Cast friendly name, and response presence."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    chunks: list[bytes] = []
    timeout = 0.4
    try:
        sock.settimeout(timeout)
        queries = list(_QUERY_NAMES)
        try:
            queries.append(ipaddress.ip_address(ip).reverse_pointer)
        except ValueError:
            pass
        for name in queries:
            sock.sendto(_query(name), (ip, 5353))
        deadline = time.monotonic() + timeout
        while len(chunks) < _MDNS_MAX_PACKETS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                data, _addr = sock.recvfrom(4096)
            except TimeoutError:
                break
            chunks.append(data)
    except OSError:
        return MdnsResult()
    finally:
        sock.close()
    cast_names = cast_names_in(chunks)
    return MdnsResult(
        services=hits_in(chunks),
        hosts=hostnames_in(chunks),
        cast_name=cast_names[0] if cast_names else "",
        answered=bool(chunks),
    )


def _http_get(ip: str, port: int, path: str, *, tls: bool = False) -> tuple[int | None, bytes]:
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        connection = http.client.HTTPSConnection(ip, port, timeout=_HTTP_TIMEOUT_S, context=context)
    else:
        connection = http.client.HTTPConnection(ip, port, timeout=_HTTP_TIMEOUT_S)
    try:
        connection.request("GET", path, headers={"User-Agent": "EZUI", "Connection": "close"})
        response = connection.getresponse()
        return response.status, response.read(_HTTP_MAX_BODY)
    except (OSError, http.client.HTTPException, ssl.SSLError):
        return None, b""
    finally:
        connection.close()


def _link_attrs(tag: bytes) -> dict[str, str]:
    attrs = {}
    for match in _LINK_ATTR.finditer(tag):
        key = match.group(1).decode("ascii", "ignore").lower()
        raw = next((value for value in match.groups()[1:] if value is not None), b"")
        attrs[key] = html.unescape(raw.decode("utf-8", "replace"))
    return attrs


def _manifest_path(body: bytes, ip: str) -> str:
    for tag in _LINK_TAG.findall(body):
        attrs = _link_attrs(tag)
        rels = attrs.get("rel", "").lower().split()
        href = attrs.get("href", "").strip()
        if "manifest" not in rels or not href:
            continue
        try:
            parsed = urlsplit(href)
            hostname = parsed.hostname
        except ValueError:
            continue
        if parsed.scheme and parsed.scheme not in {"http", "https"}:
            continue
        if parsed.netloc and hostname != ip:
            continue
        path = parsed.path or "/"
        if not path.startswith("/"):
            path = "/" + path
        if parsed.query:
            path += "?" + parsed.query
        return path
    return ""


def _manifest_short_name(body: bytes) -> str:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    value = data.get("short_name")
    return probe_label(value) if isinstance(value, str) else ""


def http_app_name(ip: str) -> tuple[str, bool]:
    """Web app manifest short_name and whether the device answered HTTP."""
    for port, tls in ((80, False), (443, True)):
        status, body = _http_get(ip, port, "/", tls=tls)
        if status is None:
            continue
        path = _manifest_path(body, ip)
        if path:
            manifest_status, manifest_body = _http_get(ip, port, path, tls=tls)
            if manifest_status is not None:
                name = _manifest_short_name(manifest_body)
                if name:
                    return name, True
        return "", True
    return "", False


def _ssdp_query(target: str) -> bytes:
    return (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {_SSDP_ADDR}:{_SSDP_PORT}\r\n"
        'MAN: "ssdp:discover"\r\n'
        "MX: 1\r\n"
        f"ST: {target}\r\n"
        "USER-AGENT: EZUI\r\n"
        "\r\n"
    ).encode("ascii")


def ssdp_hits(packet: bytes) -> tuple[str, ...]:
    text = bytes(packet).lower()
    return tuple(target for target in _SSDP_TARGETS if target.lower().encode("ascii") in text)


def ssdp_sweep(dev: str, source_ip: str) -> dict[str, tuple[str, ...]]:
    """Send targeted M-SEARCH on one bridge and map response source IPs to hits."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    responses: dict[str, tuple[str, ...]] = {}
    try:
        try:
            bind_device = getattr(socket, "SO_BINDTODEVICE", 25)
            sock.setsockopt(socket.SOL_SOCKET, bind_device, dev.encode("ascii") + b"\0")
        except (AttributeError, OSError):
            pass
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(source_ip))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
        sock.bind((source_ip, 0))
        for target in _SSDP_TARGETS:
            sock.sendto(_ssdp_query(target), (_SSDP_ADDR, _SSDP_PORT))
        deadline = time.monotonic() + _SSDP_TIMEOUT_S
        packets = 0
        while packets < _SSDP_MAX_PACKETS:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                data, addr = sock.recvfrom(4096)
            except TimeoutError:
                break
            packets += 1
            hits = ssdp_hits(data)
            if not hits:
                continue
            source = str(addr[0])
            existing = responses.get(source, ())
            responses[source] = existing + tuple(hit for hit in hits if hit not in existing)
    except OSError:
        return responses
    finally:
        sock.close()
    return responses


def open_ports(ip: str) -> tuple[int, ...]:
    found: list[int] = []
    for port in _SMART_PORTS:
        try:
            with socket.create_connection((ip, port), 0.25):
                found.append(port)
        except OSError:
            continue
    return tuple(found)


def open_service_ports(ip: str) -> tuple[int, ...]:
    """Probe bounded common service ports for the Pin services scan."""
    found: list[int] = []
    for port in _SERVICE_PORTS:
        try:
            with socket.create_connection((ip, port), 0.2):
                found.append(port)
        except OSError:
            continue
    return tuple(found)
