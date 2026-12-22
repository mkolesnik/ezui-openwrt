"""Cast and discovery reflection across non-WAN networks."""

from __future__ import annotations

import logging
import select
import socket
import struct
import threading
from contextlib import suppress
from dataclasses import dataclass

from ezui import config as config_module
from ezui import paths
from ezui.core import run as runner
from ezui.core import uci
from ezui.core.application import ApplicationError
from ezui.core.firewall import rules
from ezui.core.firewall.types import EzuiType
from ezui.core.run import CommandError

LOG = logging.getLogger(__name__)

MDNS_INIT = "/etc/init.d/mdns-repeater"
MDNS_CONFIG = "mdns_repeater"
MDNS_MAX_INTERFACES = 5
SSDP_GROUP = "239.255.255.250"
SSDP_PORT = 1900
MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353
_DISCOVERY_DEST = "224.0.0.0/4"
_DISCOVERY_PORTS = "5353 1900"
_SERVICE_TIMEOUT = 20
_MAX_PACKET = 65535
_SO_BINDTODEVICE = getattr(socket, "SO_BINDTODEVICE", 25)

_LOCK = threading.RLock()
_STARTED = False
_OBSERVED: Plan | None = None
_RELAY: MulticastRelay | None = None


@dataclass(frozen=True)
class Plan:
    active: bool
    devices: tuple[tuple[str, str], ...]
    mdns_devices: tuple[str, ...]
    relay_groups: tuple[tuple[str, int], ...]


def enabled() -> bool:
    return bool(getattr(config_module.load(), "cast_discovery", False))


def _device_exists(device: str) -> bool:
    if not device or any(char in device for char in "/\\\0"):
        return False
    return paths.p(f"/sys/class/net/{device}").exists()


def _wan_networks(firewall: dict, wan_zone: str) -> set[str]:
    blocked = {"loopback", "wan", "wan6"}
    for body in firewall.values():
        if body.get(".type") == "zone" and str(body.get("name") or "") == wan_zone:
            blocked.update(str(item) for item in uci.as_list(body.get("network")))
    return blocked


def non_wan_networks(network: dict, firewall: dict, wan_zone: str) -> tuple[tuple[str, str], ...]:
    blocked = _wan_networks(firewall, wan_zone)
    blocked.add("tailscale")
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name, body in network.items():
        if body.get(".type") != "interface" or name in blocked:
            continue
        raw = body.get("device") or body.get("ifname") or ""
        parts = str(raw).split()
        device = parts[0] if parts else ""
        if not device or device in seen or device == "tailscale0" or not _device_exists(device):
            continue
        seen.add(device)
        found.append((str(name), device))
    return tuple(sorted(found))


def plan_for(network: dict, firewall: dict, wan_zone: str) -> Plan:
    active = enabled()
    if not active:
        return Plan(False, (), (), ())
    devices = non_wan_networks(network, firewall, wan_zone)
    names = tuple(device for _name, device in devices)
    if len(names) < 2:
        return Plan(True, devices, (), ())
    if len(names) <= MDNS_MAX_INTERFACES:
        return Plan(True, devices, names, ((SSDP_GROUP, SSDP_PORT),))
    # mdns-repeater accepts at most five interfaces; larger sets use the relay.
    return Plan(
        True,
        devices,
        (),
        ((SSDP_GROUP, SSDP_PORT), (MDNS_GROUP, MDNS_PORT)),
    )


def _discovery_section(firewall: dict, keep: set[str], zone: str) -> str:
    base = f"ezui_cast_{zone}"
    if base not in firewall and base not in keep:
        return base
    index = 2
    while f"{base}_{index}" in firewall or f"{base}_{index}" in keep:
        index += 1
    return f"{base}_{index}"


def _rule_ready(body: dict, zone: str) -> bool:
    expected = {
        ".type": "rule",
        "ezui_type": EzuiType.DISCOVERY.value,
        "name": rules.discovery_rule_name(zone),
        "src": zone,
        "proto": "udp",
        "target": "ACCEPT",
        "dest_ip": _DISCOVERY_DEST,
        "dest_port": _DISCOVERY_PORTS,
        "family": "ipv4",
    }
    if any(str(body.get(key) or "") != value for key, value in expected.items()):
        return False
    return not any(key not in expected for key in body)


def sync_firewall_rules(firewall: dict, wan_zone: str) -> bool:
    """Keep discovery input rules in the caller's firewall transaction."""
    active = enabled()
    wanted: list[str] = []
    if active:
        for body in firewall.values():
            if body.get(".type") != "zone":
                continue
            name = str(body.get("name") or "")
            if name and name not in {wan_zone, "tailscale"} and name not in wanted:
                wanted.append(name)
    wanted.sort()
    existing = {
        section: dict(body)
        for section, body in firewall.items()
        if body.get(".type") == "rule" and body.get("ezui_type") == EzuiType.DISCOVERY.value
    }
    keep: set[str] = set()
    changed = False
    for zone in wanted:
        match = next(
            (
                section
                for section, body in existing.items()
                if section not in keep and str(body.get("src") or "") == zone
            ),
            None,
        )
        if match is not None and _rule_ready(existing[match], zone):
            keep.add(match)
            continue
        section = match or _discovery_section(firewall, keep, zone)
        rules.write(
            section,
            name=rules.discovery_rule_name(zone),
            ezui_type=EzuiType.DISCOVERY,
            src=zone,
            dest="",
            proto="udp",
            target="ACCEPT",
            dest_ip=_DISCOVERY_DEST,
            dest_port=_DISCOVERY_PORTS,
            family="ipv4",
        )
        keep.add(section)
        changed = True
    for section in existing:
        if section not in keep:
            rules.delete(section)
            changed = True
    return changed


def _mdns_sections() -> dict[str, dict]:
    try:
        return uci.show(MDNS_CONFIG)
    except CommandError:
        if not paths.p(f"/etc/config/{MDNS_CONFIG}").exists():
            return {}
        raise


def _mdns_section(sections: dict) -> str:
    if sections.get("main"):
        return "main"
    for name, body in sections.items():
        if body.get(".type") == MDNS_CONFIG:
            return str(name)
    return ""


def _mdns_config_needs_update(sections: dict, section: str, wanted: list[str]) -> bool:
    if not section:
        return bool(wanted)
    body = sections.get(section, {})
    have = [str(item) for item in uci.as_list(body.get("interface"))]
    return have != wanted


def _write_mdns_config(interfaces: tuple[str, ...]) -> bool:
    wanted = [str(item) for item in interfaces]
    if not wanted and not paths.p(f"/etc/config/{MDNS_CONFIG}").exists():
        return False
    sections = _mdns_sections()
    section = _mdns_section(sections)
    if not _mdns_config_needs_update(sections, section, wanted):
        return False
    with uci.transaction([MDNS_CONFIG]):
        current = _mdns_sections()
        section = _mdns_section(current)
        if not section:
            if not wanted:
                return False
            section = "main"
            uci.write(MDNS_CONFIG, section, MDNS_CONFIG)
        if wanted:
            uci.set_option(MDNS_CONFIG, section, "interface", wanted)
        else:
            uci.delete(MDNS_CONFIG, section, "interface")
        uci.commit(MDNS_CONFIG)
    return True


def _manage_mdns_service(active: bool) -> None:
    if not paths.p(MDNS_INIT).is_file():
        if active:
            raise ApplicationError("cast and discovery helper is not installed", saved=True)
        return
    if active:
        runner.run([MDNS_INIT, "enable"], timeout=_SERVICE_TIMEOUT)
        runner.run([MDNS_INIT, "restart"], timeout=_SERVICE_TIMEOUT)
    else:
        runner.run([MDNS_INIT, "stop"], check=False, timeout=_SERVICE_TIMEOUT)
        runner.run([MDNS_INIT, "disable"], check=False, timeout=_SERVICE_TIMEOUT)


def _pkt_destination(ancillary) -> str:
    for level, kind, payload in ancillary:
        if level == socket.IPPROTO_IP and kind == getattr(socket, "IP_PKTINFO", 8):
            if len(payload) >= 12:
                _index, _address, destination = struct.unpack("=i4s4s", payload[:12])
                return socket.inet_ntoa(destination)
    return ""


class MulticastRelay:
    """Small userspace multicast relay for SSDP and large mDNS interface sets."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._signature: tuple | None = None
        self._thread: threading.Thread | None = None
        self._stop: threading.Event | None = None
        self._receivers: list[socket.socket] = []
        self._senders: dict[str, socket.socket] = {}

    def configure(
        self,
        devices: tuple[str, ...],
        groups: tuple[tuple[str, int], ...],
    ) -> None:
        signature = (tuple(devices), tuple(groups))
        with self._lock:
            if (
                signature == self._signature
                and self._thread is not None
                and self._thread.is_alive()
            ):
                return
            if signature == self._signature and self._thread is None and not devices:
                return
            self._close()
            self._signature = signature
            if len(devices) < 2 or not groups:
                return
            try:
                receivers = self._open_receivers(devices, groups)
                senders = self._open_senders(devices)
            except OSError:
                self._close()
                self._signature = None
                raise
            stop = threading.Event()
            thread = threading.Thread(
                target=self._loop,
                args=(receivers, senders, groups, stop),
                name="ezui-discovery-relay",
                daemon=True,
            )
            self._receivers = list(receivers)
            self._senders = senders
            self._stop = stop
            self._thread = thread
            thread.start()

    def _open_receivers(
        self,
        devices: tuple[str, ...],
        groups: tuple[tuple[str, int], ...],
    ) -> dict[socket.socket, tuple[str, str, int]]:
        opened: dict[socket.socket, tuple[str, str, int]] = {}
        try:
            for device in devices:
                index = socket.if_nametoindex(device)
                for group, port in groups:
                    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                    try:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                        if hasattr(socket, "SO_REUSEPORT"):
                            with suppress(OSError):
                                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                        sock.setsockopt(
                            socket.SOL_SOCKET,
                            _SO_BINDTODEVICE,
                            device.encode("ascii") + b"\0",
                        )
                        sock.setsockopt(socket.IPPROTO_IP, socket.IP_PKTINFO, 1)
                        request = struct.pack(
                            "=4s4si",
                            socket.inet_aton(group),
                            b"\0\0\0\0",
                            index,
                        )
                        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, request)
                        sock.bind(("", port))
                        sock.setblocking(False)
                    except BaseException:
                        sock.close()
                        raise
                    opened[sock] = (device, group, port)
        except BaseException:
            for sock in opened:
                sock.close()
            raise
        return opened

    def _open_senders(self, devices: tuple[str, ...]) -> dict[str, socket.socket]:
        opened: dict[str, socket.socket] = {}
        try:
            for device in devices:
                index = socket.if_nametoindex(device)
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                try:
                    sock.setsockopt(
                        socket.SOL_SOCKET,
                        _SO_BINDTODEVICE,
                        device.encode("ascii") + b"\0",
                    )
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 0)
                    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        socket.IP_MULTICAST_IF,
                        struct.pack("=4s4si", b"\0\0\0\0", b"\0\0\0\0", index),
                    )
                except BaseException:
                    sock.close()
                    raise
                opened[device] = sock
        except BaseException:
            for sock in opened.values():
                sock.close()
            raise
        return opened

    def _close(self) -> None:
        stop = self._stop
        if stop is not None:
            stop.set()
        for sock in self._receivers:
            with suppress(OSError):
                sock.close()
        for sock in self._senders.values():
            with suppress(OSError):
                sock.close()
        thread = self._thread
        self._receivers = []
        self._senders = {}
        self._stop = None
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._signature = None

    def close(self) -> None:
        with self._lock:
            self._close()

    def _loop(
        self,
        receivers: dict[socket.socket, tuple[str, str, int]],
        senders: dict[str, socket.socket],
        groups: tuple[tuple[str, int], ...],
        stop: threading.Event,
    ) -> None:
        ports = set(groups)
        sockets = list(receivers)
        while not stop.is_set():
            try:
                readable, _, _ = select.select(sockets, [], [], 0.2)
            except (OSError, ValueError):
                if stop.is_set():
                    return
                continue
            for sock in readable:
                if stop.is_set():
                    return
                device, group, port = receivers[sock]
                try:
                    data, ancillary, flags, _addr = sock.recvmsg(_MAX_PACKET, 256)
                except BlockingIOError:
                    continue
                except OSError:
                    if stop.is_set():
                        return
                    continue
                if flags & getattr(socket, "MSG_TRUNC", 0):
                    continue
                if _pkt_destination(ancillary) != group:
                    continue
                destination = (group, port)
                if destination not in ports:
                    continue
                for other, sender in senders.items():
                    if other == device:
                        continue
                    try:
                        sender.sendto(data, destination)
                    except OSError:
                        if stop.is_set():
                            return
                        continue


def _apply_plan(plan: Plan) -> None:
    global _RELAY
    _write_mdns_config(plan.mdns_devices)
    _manage_mdns_service(bool(plan.mdns_devices))
    if _STARTED:
        relay = _RELAY
        if relay is None:
            relay = MulticastRelay()
            _RELAY = relay
        relay.configure(
            tuple(device for _name, device in plan.devices),
            plan.relay_groups,
        )


def _sync_rules() -> bool:
    from ezui.core.firewall.transaction import firewall_transaction

    with firewall_transaction() as change:
        change.changed = sync_firewall_rules(uci.show("firewall"), config_module.load().wan_zone)
    return change.changed


def apply_saved() -> None:
    _sync_rules()
    sync(force=True)


def set_enabled(value: bool) -> bool:
    with config_module.ownership():
        cfg = config_module.load()
        if bool(cfg.cast_discovery) == bool(value):
            return False
        cfg.cast_discovery = bool(value)
        config_module.save(cfg)
    try:
        apply_saved()
    except ApplicationError as exc:
        if exc.saved:
            raise
        failure = ApplicationError("cast and discovery application", saved=True)
        failure.add_context("Setting saved, but cast and discovery could not be applied")
        raise failure from exc
    except Exception as exc:
        failure = ApplicationError("cast and discovery application", saved=True)
        failure.add_context("Setting saved, but cast and discovery could not be applied")
        raise failure from exc
    return True


def sync(
    network: dict | None = None,
    firewall: dict | None = None,
    *,
    wan_zone: str | None = None,
    force: bool = False,
) -> bool:
    global _OBSERVED
    with _LOCK:
        if network is None:
            network = uci.show("network")
        if firewall is None:
            firewall = uci.show("firewall")
        if wan_zone is None:
            wan_zone = config_module.load().wan_zone
        plan = plan_for(network, firewall, wan_zone)
        if not force and plan == _OBSERVED:
            return False
        _OBSERVED = plan
        try:
            _apply_plan(plan)
        except ApplicationError as exc:
            LOG.warning("config apply failed: cast and discovery (%s)", type(exc).__name__)
            raise
        except Exception as exc:
            LOG.warning("config apply failed: cast and discovery (%s)", type(exc).__name__)
            raise ApplicationError("cast and discovery application", saved=True) from exc
        LOG.info("config applied: cast and discovery")
        return True


def start() -> bool:
    global _STARTED
    with _LOCK:
        _sync_rules()
        _STARTED = True
        return sync(force=True)


def stop() -> None:
    global _STARTED, _OBSERVED, _RELAY
    with _LOCK:
        _STARTED = False
        if _RELAY is not None:
            _RELAY.close()
            _RELAY = None
        _OBSERVED = None


def refresh(
    network: dict | None = None,
    firewall: dict | None = None,
    *,
    wan_zone: str | None = None,
) -> None:
    """Best-effort sync used by the server listener watcher."""
    try:
        sync(network, firewall, wan_zone=wan_zone)
    except Exception as exc:
        LOG.warning("cast and discovery reconciliation failed (%s)", type(exc).__name__)


__all__ = [
    "MDNS_INIT",
    "MDNS_CONFIG",
    "MulticastRelay",
    "Plan",
    "apply_saved",
    "enabled",
    "non_wan_networks",
    "plan_for",
    "refresh",
    "set_enabled",
    "start",
    "stop",
    "sync",
    "sync_firewall_rules",
]
