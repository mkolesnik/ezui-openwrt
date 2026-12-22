"""Shared device facts for dashboard, network, and parental views."""

import time

from ezui.core import iot, parental, probes
from ezui.core import leases as lease_store
from ezui.core import seen as seen_store
from ezui.core.dhcp import hosts
from ezui.core.dhcp import vendor as dhcp_vendor
from ezui.core.iot import LABELS, SMART, STREAM

_NEVER_SEEN_AGO = 999_999


def _kid_for(mac: str, hostname: str) -> tuple[str, str]:
    mac_l = mac.lower()
    host_l = (hostname or "").lower()
    with parental.policy_ownership():
        children = list(parental.control.children.values())
    for child in children:
        for device in child.devices:
            if device.match == "mac" and device.mac and device.mac.lower() == mac_l:
                return child.name, child.id
            if (
                device.match == "hostname"
                and device.hostname
                and host_l
                and device.hostname.lower() == host_l
            ):
                return child.name, child.id
    return "", ""


def pinned_ips() -> set[str]:
    """IPs reserved as fixed-address hosts; pin state is a dashboard concern."""
    return {host["ip"] for host in hosts.list()}


def _ago_minutes(seen_row: dict, now: float) -> int:
    last = int(seen_row.get("last_seen") or 0)
    if not last:
        return _NEVER_SEEN_AGO
    return max(0, int((now - last) / 60))


def list_devices() -> list[dict]:
    """ARP sightings. Reservation, lease, or seen/mDNS names supply the display name."""
    now = time.time()
    seen = seen_store.load()
    if not seen:
        return []
    leases = {lease.mac: lease for lease in lease_store.read_leases()}
    reservations = {
        host["mac"].lower(): host["hostname"] for host in hosts.list() if host.get("hostname")
    }
    rows = []
    for mac, seen_row in seen.items():
        if not isinstance(seen_row, dict) or seen_row.get("iface") == "wan":
            continue
        lease = leases.get(mac)
        ip = lease.ip if lease is not None else str(seen_row.get("ip") or "")
        if not ip:
            continue
        lease_name = (lease.hostname or "") if lease is not None else ""
        iface = str(seen_row.get("iface") or "")
        facts = probes.facts(mac, ip, iface)
        hostname = reservations.get(mac.lower()) or lease_name
        if not hostname:
            hostname = str(seen_row.get("hostname") or "")
        name_from_probe = False
        if not hostname:
            hostname = str(facts.cast_name or facts.app_name or "").strip()
            name_from_probe = bool(hostname)
        if not hostname:
            raw_mdns = facts.mdns_host
            if isinstance(raw_mdns, str):
                raw_mdns = raw_mdns.strip()
                if raw_mdns and not raw_mdns.lower().endswith(".local"):
                    raw_mdns += ".local"
                hostname = iot.hostname_label(raw_mdns)
                name_from_probe = bool(hostname)
        in_range = bool(seen_row.get("in_range"))
        category, _source = iot.classify(
            mac,
            "" if name_from_probe else hostname,
            facts.services,
            facts.ports,
            ssdp=facts.ssdp,
            mdns_host=facts.mdns_host,
            dhcp_vendor=dhcp_vendor.read_hint(mac),
        )
        kid_name, kid_id = _kid_for(mac, hostname)
        rows.append(
            {
                "mac": mac,
                "ip": ip,
                "hostname": hostname,
                "name_from_probe": name_from_probe,
                "iface": iface,
                "in_range": in_range,
                "pinnable": in_range,
                "managed": lease is not None,
                "last_seen": int(seen_row.get("last_seen") or 0),
                "ago": _ago_minutes(seen_row, now),
                "category": category,
                "label": LABELS.get(category, ""),
                "iot": category in {SMART, STREAM},
                "randomized": lease_store.is_randomized(mac),
                "kid": kid_name,
                "kid_id": kid_id,
                "down_bps": int(seen_row.get("down_bps") or 0),
                "up_bps": int(seen_row.get("up_bps") or 0),
            }
        )
    rows.sort(key=lambda item: (not item["in_range"], item["ago"]))
    return rows


def pin_service_candidates(name: str, macs: list[str]) -> list[dict]:
    """Fresh scan of visible devices on one network for Pin services drafts."""
    import ipaddress
    import re

    from ezui.core.network import logic as network_logic

    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError("unknown network")
    facts = network_logic.interface_subnet(name)
    if facts is None:
        raise ValueError("unknown network")
    net, router = facts
    iface_spec = next(
        (spec for spec in network_logic.seen_ifaces() if spec[0] == name),
        None,
    )
    ssdp_map: dict[str, tuple[str, ...]] = {}
    if iface_spec is not None:
        _iface, dev, _net, source_ip = iface_spec
        ssdp_map = iot.ssdp_sweep(dev, str(source_ip))
    devices = {str(row["mac"]).lower(): row for row in list_devices()}
    all_ips: dict[str, set[str]] = {}
    for row in devices.values():
        ip = str(row.get("ip") or "")
        mac = str(row.get("mac") or "").lower()
        if row.get("iface") == name and ip and mac:
            all_ips.setdefault(ip, set()).add(mac)
    existing = hosts.list()
    reserved_macs = {str(host["mac"]).lower() for host in existing}
    reserved_ips = {str(host["ip"]) for host in existing}
    requested: list[str] = []
    seen_macs: set[str] = set()
    for raw in macs[:256]:
        try:
            mac = lease_store.normalize_mac(str(raw))
        except ValueError:
            continue
        if mac in seen_macs:
            continue
        seen_macs.add(mac)
        requested.append(mac)
    results: list[dict] = []
    claimed_ips: set[str] = set()
    for mac in requested:
        row = devices.get(mac)
        if not row or not row.get("in_range") or row.get("iface") != name:
            continue
        if row.get("randomized") or mac in reserved_macs:
            continue
        ip = str(row.get("ip") or "").strip()
        try:
            address = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if (
            address not in net
            or address in {net.network_address, net.broadcast_address}
            or str(address) == router
        ):
            continue
        if ip in reserved_ips or ip in claimed_ips or len(all_ips.get(ip, set())) > 1:
            continue
        mdns = iot.mdns_lookup(ip)
        services, mdns_hosts = mdns.services, mdns.hosts
        ports = iot.open_service_ports(ip)
        ssdp = ssdp_map.get(ip, ())
        mdns_host = ""
        for raw_host in mdns_hosts:
            candidate_host = str(raw_host).strip().lower().removesuffix(".local")
            if network_logic.valid_host_name(candidate_host):
                mdns_host = candidate_host
                break
        display_name = str(row.get("hostname") or "").strip()
        name_hint = "" if row.get("name_from_probe") else display_name
        vendor = dhcp_vendor.read_hint(mac)
        category, source = iot.classify(
            mac,
            name_hint,
            services,
            ports,
            ssdp=ssdp,
            mdns_host=mdns_host,
            dhcp_vendor=vendor,
        )
        if category == iot.STREAM:
            continue
        has_service = bool(services or ports or ssdp)
        if category != iot.NETWORK and not has_service:
            continue
        candidate_name = display_name or mdns_host or "device"
        results.append(
            {
                "mac": mac,
                "ip": ip,
                "name": candidate_name,
                "category": category,
                "source": source,
                "services": list(services),
                "ports": list(ports),
                "ssdp": list(ssdp),
            }
        )
        claimed_ips.add(ip)
    return results
