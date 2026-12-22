"""Rolling in-memory probe cache for local devices."""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from dataclasses import dataclass, field

from ezui.core import iot

log = logging.getLogger(__name__)

Key = tuple[str, str, str]
IfaceSpec = tuple[str, ipaddress.IPv4Network, str]

_BASE_INTERVAL_S = 60.0
_MAX_INTERVAL_S = 900.0
_SSDP_TTL_S = 60.0
_LOCK = threading.RLock()
_CACHE: dict[Key, "_Entry"] = {}
_IFACES: dict[str, IfaceSpec] = {}
_SSDP_CACHE: dict[tuple[str, str, str], tuple[float, dict[str, tuple[str, ...]]]] = {}
_WAKE = threading.Event()


@dataclass(frozen=True)
class Facts:
    services: tuple[str, ...] = ()
    mdns_host: str = ""
    cast_name: str = ""
    app_name: str = ""
    ports: tuple[int, ...] = ()
    ssdp: tuple[str, ...] = ()


@dataclass
class _Entry:
    facts: Facts = field(default_factory=Facts)
    failures: int = 0
    next_at: float = 0.0


def _key(mac: str, ip: str, iface: str) -> Key:
    return (str(mac or "").lower(), str(ip or ""), str(iface or ""))


def sync(rows: dict, ifaces: list[tuple] = (), *, now: float | None = None) -> None:
    """Register current device keys and drop entries whose key disappeared."""
    stamp = time.monotonic() if now is None else float(now)
    current: set[Key] = set()
    for mac, row in rows.items():
        if not isinstance(row, dict):
            continue
        iface = str(row.get("iface") or "")
        if iface == "wan":
            continue
        ip = str(row.get("ip") or "")
        if ip:
            current.add(_key(mac, ip, iface))
    specs: dict[str, IfaceSpec] = {}
    for name, dev, net, addr in ifaces:
        specs[str(name)] = (str(dev), net, str(addr))
    added = False
    with _LOCK:
        old_ifaces = dict(_IFACES)
        _IFACES.clear()
        _IFACES.update(specs)
        for name, spec in specs.items():
            if old_ifaces.get(name) == spec:
                continue
            for ssdp_key in list(_SSDP_CACHE):
                if ssdp_key[0] == name:
                    del _SSDP_CACHE[ssdp_key]
        for cache_key in list(_CACHE):
            if cache_key not in current:
                del _CACHE[cache_key]
        for cache_key in current:
            if cache_key not in _CACHE:
                _CACHE[cache_key] = _Entry(next_at=stamp)
                added = True
        for ssdp_key in list(_SSDP_CACHE):
            if ssdp_key[0] not in specs:
                del _SSDP_CACHE[ssdp_key]
    if added:
        _WAKE.set()


def facts(mac: str, ip: str, iface: str) -> Facts:
    """Cached probe facts for one current device key, or empty facts."""
    with _LOCK:
        entry = _CACHE.get(_key(mac, ip, iface))
        return entry.facts if entry is not None else Facts()


def _ssdp_for(iface: str, ip: str, now: float) -> tuple[str, ...]:
    with _LOCK:
        spec = _IFACES.get(iface)
    if spec is None:
        return ()
    dev, net, source_ip = spec
    try:
        address = ipaddress.IPv4Address(ip)
    except ValueError:
        return ()
    if address not in net:
        return ()
    cache_key = (iface, dev, source_ip)
    with _LOCK:
        cached = _SSDP_CACHE.get(cache_key)
        if cached is not None and now - cached[0] < _SSDP_TTL_S:
            return cached[1].get(ip, ())
    results = iot.ssdp_sweep(dev, source_ip)
    with _LOCK:
        _SSDP_CACHE[cache_key] = (now, results)
    return results.get(ip, ())


def _probe(key: Key, now: float) -> tuple[Facts, bool]:
    _mac, ip, iface = key
    mdns = iot.mdns_lookup(ip)
    ports = iot.open_ports(ip)
    app_name, http_answered = iot.http_app_name(ip)
    ssdp = _ssdp_for(iface, ip, now)
    found = Facts(
        services=mdns.services,
        mdns_host=mdns.hosts[0] if mdns.hosts else "",
        cast_name=mdns.cast_name,
        app_name=app_name,
        ports=ports,
        ssdp=ssdp,
    )
    responsive = bool(
        mdns.answered
        or mdns.services
        or mdns.hosts
        or mdns.cast_name
        or ports
        or http_answered
        or app_name
        or ssdp
    )
    return found, responsive


def probe_due(now: float | None = None) -> bool:
    """Probe one due cache entry and reschedule it; return whether one ran."""
    stamp = time.monotonic() if now is None else float(now)
    with _LOCK:
        due: tuple[Key, _Entry] | None = None
        for key, entry in _CACHE.items():
            if entry.next_at <= stamp:
                due = (key, entry)
                break
        if due is None:
            return False
    key, entry = due
    try:
        found, responsive = _probe(key, stamp)
    except Exception as exc:
        log.warning("device probe failed for %s: %s", key[1], exc)
        found, responsive = Facts(), False
    with _LOCK:
        if _CACHE.get(key) is not entry:
            return True
        entry.facts = found
        if responsive:
            entry.failures = 0
            entry.next_at = stamp + _BASE_INTERVAL_S
        else:
            entry.failures += 1
            delay = min(_MAX_INTERVAL_S, _BASE_INTERVAL_S * (2**entry.failures))
            entry.next_at = stamp + delay
    return True


def loop() -> None:
    """Background worker: probe due local devices forever."""
    while True:
        try:
            if probe_due():
                continue
            _WAKE.wait(1.0)
            _WAKE.clear()
        except Exception as exc:
            log.warning("device probe loop failed: %s", exc)
            time.sleep(1.0)
