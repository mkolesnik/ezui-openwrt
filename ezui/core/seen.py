"""Devices seen on ARP. A lease names one the router serves. The record lives in /tmp."""

import ipaddress
import json
import threading
import time

from ezui import paths
from ezui.core import files, probes
from ezui.core import leases as lease_store
from ezui.core.leases import Lease
from ezui.core.run import CommandError, run

# FAILED and INCOMPLETE have no confirmed MAC. STALE still means the kernel saw the host.
_STATES = {"REACHABLE", "DELAY", "STALE", "PROBE", "PERMANENT"}
_KEEP_S = 86400
_LINK_LOCAL = ipaddress.IPv4Network("169.254.0.0/16")
_CACHE_LOCK = threading.RLock()
Iface = tuple[str, str, ipaddress.IPv4Network, ipaddress.IPv4Address]


def conntrack_bytes_by_ip(
    text: str,
) -> tuple[dict[str, int], dict[str, int]]:
    upload: dict[str, int] = {}
    download: dict[str, int] = {}
    for line in text.splitlines():
        directions: list[tuple[str, str, int]] = []
        src = None
        dst = None
        for part in line.split():
            if part.startswith("src="):
                src = part.split("=", 1)[1]
            elif part.startswith("dst="):
                dst = part.split("=", 1)[1]
            elif part.startswith("bytes="):
                try:
                    count = int(part.split("=", 1)[1])
                except ValueError:
                    continue
                if src and dst:
                    directions.append((src, dst, count))
                src = None
                dst = None
        if not directions:
            continue
        original_src, original_dst, original_bytes = directions[0]
        reply_src = directions[1][0] if len(directions) > 1 else original_dst
        reply_bytes = directions[1][2] if len(directions) > 1 else 0
        # Attribute the initiator from the original tuple and the responder
        # from the reply source. This preserves both SNAT (reply destination
        # is the WAN address) and DNAT (reply source is the internal device).
        upload[original_src] = upload.get(original_src, 0) + original_bytes
        download[original_src] = download.get(original_src, 0) + reply_bytes
        if reply_src and reply_src != original_src:
            upload[reply_src] = upload.get(reply_src, 0) + reply_bytes
            download[reply_src] = download.get(reply_src, 0) + original_bytes
    return upload, download


def neighbor_rows(text: str) -> list[tuple[str, str, str, str]]:
    """IPv4 neighbors as ip, mac, device, state."""
    rows = []
    for line in text.splitlines():
        if " lladdr " not in line:
            continue
        parts = line.split()
        if len(parts) < 6 or parts[1] != "dev" or ":" in parts[0]:
            continue
        try:
            mac = lease_store.normalize_mac(parts[parts.index("lladdr") + 1])
        except (ValueError, IndexError):
            continue
        rows.append((parts[0], mac, parts[2], parts[-1]))
    return rows


def _iface_for(ip: str, ifaces: list[Iface]) -> str:
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return ""
    for name, _dev, net, _own in ifaces:
        if addr in net:
            return name
    return ""


def _speed(
    row: dict,
    ip: str,
    bytes_by_ip: tuple[dict[str, int], dict[str, int]] | None,
    now: int,
) -> None:
    if bytes_by_ip is None:
        row["up_bps"] = 0
        row["down_bps"] = 0
        return
    upload_by_ip, download_by_ip = bytes_by_ip
    upload = int(upload_by_ip.get(ip, 0))
    download = int(download_by_ip.get(ip, 0))
    prev_at = int(row.get("ct_at") or now)
    prev_up = int(row.get("ct_up_bytes") or 0)
    prev_down = int(row.get("ct_down_bytes") or 0)
    if now > prev_at:
        elapsed = max(1, now - prev_at)
        row["up_bps"] = int((upload - prev_up) / elapsed) if prev_up and upload >= prev_up else 0
        row["down_bps"] = (
            int((download - prev_down) / elapsed) if prev_down and download >= prev_down else 0
        )
    else:
        row["up_bps"] = 0
        row["down_bps"] = 0
    row["ct_up_bytes"] = upload
    row["ct_down_bytes"] = download
    row["ct_at"] = now


def observe(
    entries: dict,
    leases: list[Lease],
    neighbors: list[tuple[str, str, str, str]],
    ifaces: list[Iface],
    now: int,
    bytes_by_ip: tuple[dict[str, int], dict[str, int]] | None = None,
) -> dict:
    """Refresh last_seen from ARP. Leases supply the name and address. Keep rows for 24h."""
    by_mac = {lease.mac: lease for lease in leases}
    by_dev: dict[str, tuple[str, ipaddress.IPv4Network]] = {}
    own: set[ipaddress.IPv4Address] = set()
    for name, dev, net, addr in ifaces:
        by_dev.setdefault(dev, (name, net))
        own.add(addr)
    sampled: set[str] = set()
    for ip_text, mac, dev, state in neighbors:
        if state not in _STATES:
            continue
        try:
            ip = ipaddress.IPv4Address(ip_text)
        except ValueError:
            continue
        if ip in own or ip in _LINK_LOCAL:
            continue
        found = by_dev.get(dev)
        if found is None:
            continue
        iface, net = found
        sampled.add(mac)
        row = dict(entries.get(mac) or {})
        row["last_seen"] = now
        lease = by_mac.get(mac)
        if lease is not None:
            row["ip"] = lease.ip
            row["hostname"] = lease.hostname or ""
            row["managed"] = True
            home = _iface_for(lease.ip, ifaces)
            row["iface"] = home or iface
            row["in_range"] = bool(home)
            _speed(row, lease.ip, bytes_by_ip, now)
        else:
            row["ip"] = str(ip)
            row["hostname"] = ""
            row["managed"] = False
            row["in_range"] = ip in net
            row["iface"] = iface
            _speed(row, str(ip), bytes_by_ip, now)
        entries[mac] = row
    for mac, lease in by_mac.items():
        row = entries.get(mac)
        if not isinstance(row, dict):
            continue
        row["ip"] = lease.ip
        row["hostname"] = lease.hostname or ""
        row["managed"] = True
        home = _iface_for(lease.ip, ifaces)
        row["in_range"] = bool(home)
        if home:
            row["iface"] = home
    for mac, row in entries.items():
        if mac in by_mac or not isinstance(row, dict):
            continue
        row["hostname"] = ""
        row["managed"] = False
    for mac, row in entries.items():
        if mac in sampled or not isinstance(row, dict):
            continue
        row["up_bps"] = 0
        row["down_bps"] = 0
        row.pop("ct_up_bytes", None)
        row.pop("ct_down_bytes", None)
        row.pop("ct_at", None)
    cutoff = now - _KEEP_S
    return {
        mac: row
        for mac, row in entries.items()
        if isinstance(row, dict) and int(row.get("last_seen") or 0) >= cutoff
    }


def load() -> dict:
    with _CACHE_LOCK:
        path = paths.seen_cache()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}


def sample(now: int | None = None) -> dict:
    from ezui.core import leases as lease_store
    from ezui.core.network import logic as network_logic

    ifaces = network_logic.seen_ifaces()
    with _CACHE_LOCK:
        try:
            track = run(["conntrack", "-L"], check=False)
        except CommandError:
            track = ""
        try:
            neigh = run(["ip", "neigh", "show"], check=False)
        except CommandError:
            neigh = ""
        stamped = now if now is not None else int(time.time())
        data = observe(
            load(),
            lease_store.read_leases(),
            neighbor_rows(neigh),
            ifaces,
            stamped,
            conntrack_bytes_by_ip(track) if track else ({}, {}),
        )
        probes.sync(data, ifaces)
        files.write_atomic(paths.seen_cache(), json.dumps(data), mode=0o644)
        return data
