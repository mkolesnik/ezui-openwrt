"""Tailscale remote-access service, firewall zone, and status."""

from __future__ import annotations

import ipaddress
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from ezui import config as config_module
from ezui import paths
from ezui.core import application, pending, uci
from ezui.core.application import ApplicationError
from ezui.core.firewall import forwardings, zones
from ezui.core.network import networks
from ezui.core.run import CommandError, run

log = logging.getLogger(__name__)

NAME = "tailscale"
ZONE = "tailscale"
DEVICE = "tailscale0"
INIT = "/etc/init.d/tailscale"

_COMMAND_TIMEOUT = 15
_STATUS_TIMEOUT = 5
_READY_TIMEOUT = 5.0
_UP_TIMEOUT = "3s"
_STATUS_LIMIT = 4 * 1024 * 1024
_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_DNS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_TRUE_VALUES = {"1", "true", "yes", "on", "enabled"}
_EXIT_ROUTES = (ipaddress.IPv4Network((0, 0)), ipaddress.IPv6Network((0, 0)))
_CONSOLE = "https://console.tailscale.com/admin/machines"
_KEY_SOON_DAYS = 7


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in _TRUE_VALUES


def _config_path():
    return paths.uci_config_dir() / "tailscale"


def _config_sections() -> dict:
    if not _config_path().exists():
        return {}
    try:
        return uci.show("tailscale")
    except (CommandError, OSError):
        return {}


def _settings_section(sections: dict) -> str | None:
    for name, body in sections.items():
        if body.get(".type") == "settings":
            return str(name)
    if "settings" in sections:
        return "settings"
    return None


def _settings() -> dict:
    sections = _config_sections()
    section = _settings_section(sections)
    return sections.get(section, {}) if section else {}


def enabled() -> bool:
    return _truthy(_settings().get("enabled"))


def _firewall() -> dict:
    try:
        return uci.show("firewall")
    except (CommandError, OSError):
        return {}


def zone_exists() -> bool:
    return any(
        body.get(".type") == "zone" and body.get("name") == ZONE for body in _firewall().values()
    )


def internet_forwarded() -> bool:
    wan = config_module.load().wan_zone
    try:
        rows = forwardings.list()
    except (CommandError, OSError):
        return False
    return any(body.get("src") == ZONE and body.get("dest") == wan for body in rows.values())


def _internet_setting() -> bool:
    return internet_forwarded() if zone_exists() else True


def _local_zone_names() -> list[str]:
    wan = config_module.load().wan_zone
    names = []
    for body in _firewall().values():
        if body.get(".type") != "zone":
            continue
        name = str(body.get("name") or "")
        if name and name not in {wan, ZONE} and re.fullmatch(r"[A-Za-z0-9_]+", name):
            names.append(name)
    return sorted(dict.fromkeys(names))


def _forwarding_sections(src: str, dest: str) -> list[str]:
    try:
        rows = forwardings.list()
    except (CommandError, OSError):
        return []
    return [
        section
        for section, body in rows.items()
        if body.get("src") == src and body.get("dest") == dest
    ]


def _set_forwarding(src: str, dest: str, present: bool) -> bool:
    existing = _forwarding_sections(src, dest)
    if present:
        if existing:
            return False
        forwardings.write(src, dest, name=forwardings.forwarding_name(src, dest))
        return True
    for section in existing:
        forwardings.delete(section)
    return bool(existing)


def _set_internet(internet: bool) -> bool:
    return _set_forwarding(ZONE, config_module.load().wan_zone, internet)


def _default_forwardings() -> bool:
    changed = False
    for zone in _local_zone_names():
        changed = _set_forwarding(ZONE, zone, True) or changed
        changed = _set_forwarding(zone, ZONE, True) or changed
    return changed


def ensure_network_forwardings(network: str, firewall: dict | None = None) -> bool:
    """Add default Tailscale access for a newly created local network."""
    if not network or network in {NAME, ZONE}:
        return False
    sections = _firewall() if firewall is None else firewall
    if not any(
        body.get(".type") == "zone" and body.get("name") == ZONE for body in sections.values()
    ):
        return False
    changed = _set_forwarding(ZONE, network, True)
    changed = _set_forwarding(network, ZONE, True) or changed
    return changed


def _clean_text(value, limit: int) -> str:
    text = _CONTROL.sub("", str(value or "")).strip()
    return text[:limit]


def _hostname() -> str:
    try:
        system = uci.show("system")
    except (CommandError, OSError):
        system = {}
    for body in system.values():
        if body.get(".type") != "system":
            continue
        name = _clean_text(body.get("hostname"), 63)
        if _HOST.fullmatch(name):
            return name
        break
    return "OpenWrt"


def _routes() -> list[str]:
    try:
        network = uci.show("network")
    except (CommandError, OSError):
        network = {}
    try:
        wan_networks = zones.networks(config_module.load().wan_zone)
    except (CommandError, OSError):
        wan_networks = set()
    blocked = {"loopback", "wan", "wan6", NAME} | wan_networks
    found: set[str] = set()
    for name, body in network.items():
        if body.get(".type") != "interface" or name in blocked:
            continue
        if str(body.get("proto") or "") != "static":
            continue
        address = str(body.get("ipaddr") or "").strip()
        mask = str(body.get("netmask") or "").strip()
        if not address or not mask:
            continue
        try:
            subnet = ipaddress.IPv4Network(f"{address}/{mask}", strict=False)
        except ValueError:
            continue
        found.add(str(subnet))
    return sorted(found)


def _prefixes(values) -> set:
    prefixes = set()
    if not isinstance(values, list):
        return prefixes
    for value in values:
        try:
            prefixes.add(ipaddress.ip_network(str(value), strict=False))
        except ValueError:
            continue
    return prefixes


def _route_warnings(raw: dict) -> list[dict]:
    self_data = raw.get("Self") if isinstance(raw.get("Self"), dict) else {}
    allowed = _prefixes(self_data.get("AllowedIPs"))
    pending = []
    if internet_forwarded() and not all(route in allowed for route in _EXIT_ROUTES):
        pending.append({"kind": "exit_node"})
    for route in _routes():
        try:
            network = ipaddress.ip_network(route, strict=False)
        except ValueError:
            continue
        if network not in allowed:
            pending.append({"kind": "subnet", "route": str(network)})
    return pending


def _key_warnings(self_data: dict, now: datetime | None = None) -> list[dict]:
    if self_data.get("Expired") is True:
        return [{"kind": "key_expired"}]
    raw_expiry = self_data.get("KeyExpiry")
    if not isinstance(raw_expiry, str) or not raw_expiry:
        return []
    try:
        expiry = datetime.fromisoformat(raw_expiry.replace("Z", "+00:00"))
    except ValueError:
        return []
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if expiry.year <= 1:
        return []
    remaining = expiry - (now or datetime.now(timezone.utc))
    if remaining.total_seconds() <= 0:
        return [{"kind": "key_expired"}]
    if remaining <= timedelta(days=_KEY_SOON_DAYS):
        days = max(1, math.ceil(remaining.total_seconds() / 86400))
        return [{"kind": "key_expiring", "days": days}]
    return []


def _admin_url(ip: str) -> str:
    return f"{_CONSOLE}/{ip}" if ip else _CONSOLE


def _up_argv() -> list[str]:
    argv = [
        "tailscale",
        "up",
        f"--hostname={_hostname()}",
        "--accept-dns=false",
        "--accept-routes=false",
        "--ssh=false",
        f"--advertise-routes={','.join(_routes())}",
        f"--advertise-exit-node={'true' if internet_forwarded() else 'false'}",
        f"--timeout={_UP_TIMEOUT}",
    ]
    return argv


def _status_json(timeout: int = _STATUS_TIMEOUT) -> dict | None:
    try:
        text = run(["tailscale", "status", "--json"], timeout=timeout)
    except (CommandError, OSError):
        return None
    if len(text) > _STATUS_LIMIT:
        return None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _run_up() -> None:
    try:
        run(_up_argv(), timeout=_COMMAND_TIMEOUT)
    except (CommandError, OSError) as exc:
        if isinstance(exc, CommandError):
            raw = _status_json()
            backend = str((raw or {}).get("BackendState") or "")
            if backend == "NeedsLogin" or exc.returncode == 124:
                return
        log.warning("config apply failed: Tailscale apply (%s)", type(exc).__name__)
        raise ApplicationError("Tailscale apply", saved=True) from exc


def _first_ipv4(values) -> str:
    if not isinstance(values, list):
        return ""
    for item in values:
        try:
            return str(ipaddress.IPv4Address(str(item).split("/", 1)[0]))
        except ValueError:
            continue
    return ""


def _dns_name(value) -> str:
    text = _clean_text(value, 253).rstrip(".")
    return text if _DNS.fullmatch(text) else ""


def _auth_url(value) -> str:
    text = _clean_text(value, 2048)
    if not text or "\\" in text or any(char.isspace() for char in text):
        return ""
    try:
        parsed = urlsplit(text)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return ""
    if parsed.username is not None or parsed.password is not None or port not in (None, 443):
        return ""
    if parsed.scheme != "https" or not (host == "tailscale.com" or host.endswith(".tailscale.com")):
        return ""
    return text


def _peer_devices(data: dict) -> list[dict]:
    peers = data.get("Peer") or {}
    rows = list(peers.values()) if isinstance(peers, dict) else []
    devices = []
    for peer in rows:
        if not isinstance(peer, dict):
            continue
        dns_name = _dns_name(peer.get("DNSName"))
        name = _clean_text(peer.get("HostName"), 128)
        ip = _first_ipv4(peer.get("TailscaleIPs"))
        if not name:
            name = dns_name.split(".", 1)[0] if dns_name else ip
        if not name:
            continue
        devices.append(
            {
                "name": name,
                "dns_name": dns_name,
                "ip": ip,
                "online": bool(peer.get("Online")),
            }
        )
    devices.sort(key=lambda row: (not row["online"], row["name"].casefold(), row["ip"]))
    return devices


def status(timeout: int = _STATUS_TIMEOUT) -> dict:
    active = enabled()
    base = {
        "enabled": active,
        "internet": True if not _config_path().exists() else _internet_setting(),
        "state": "disabled",
        "auth_url": "",
        "name": "",
        "dns_name": "",
        "ip": "",
        "devices": [],
        "warnings": [],
        "admin_url": _CONSOLE,
    }
    if not active:
        return base
    raw = _status_json(timeout)
    if raw is None:
        base["name"] = _hostname()
        base["state"] = "starting"
        return base
    self_data = raw.get("Self") if isinstance(raw.get("Self"), dict) else {}
    backend = str(raw.get("BackendState") or "")
    auth_url = _auth_url(raw.get("AuthURL"))
    base["name"] = _clean_text(self_data.get("HostName"), 128) or _hostname()
    base["dns_name"] = _dns_name(self_data.get("DNSName"))
    base["ip"] = _first_ipv4(self_data.get("TailscaleIPs"))
    base["admin_url"] = _admin_url(base["ip"])
    base["auth_url"] = auth_url
    warnings = _key_warnings(self_data)
    if backend == "NeedsMachineAuth":
        warnings.append({"kind": "machine_approval"})
    if backend == "Running" and self_data.get("Online") is not False:
        base["state"] = "connected"
        base["devices"] = _peer_devices(raw)
        warnings = _route_warnings(raw) + warnings
    elif backend in {"Running", "Stopped", "NeedsMachineAuth"}:
        base["state"] = "disconnected"
    elif backend == "NeedsLogin" or auth_url:
        base["state"] = "waiting"
    else:
        base["state"] = "starting"
    base["warnings"] = warnings
    return base


def _write_config(enabled_value: bool) -> bool:
    sections = _config_sections()
    section = _settings_section(sections)
    changed = False
    if section is None:
        section = "settings"
        uci.write("tailscale", section, "settings")
        changed = True
    current_raw = str((sections.get(section) or {}).get("enabled") or "").strip()
    wanted = "1" if enabled_value else "0"
    if not current_raw or _truthy(current_raw) != enabled_value:
        uci.set_option("tailscale", section, "enabled", wanted)
        changed = True
    return changed


def _ensure_interface() -> bool:
    return networks.write(NAME, proto="none", device=DEVICE)


def _ensure_zone() -> tuple[bool, bool]:
    firewall = _firewall()
    for section, body in firewall.items():
        if body.get(".type") != "zone" or body.get("name") != ZONE:
            continue
        updates: dict = {}
        current = uci.as_list(body.get("network"))
        if NAME not in current:
            updates["networks"] = [*current, NAME]
        if _truthy(body.get("masq")):
            updates["masq"] = False
        if not updates:
            return False, False
        zones.update(section, **updates)
        return True, False
    zones.write(
        ZONE,
        networks=NAME,
        input_="ACCEPT",
        output="ACCEPT",
        forward="REJECT",
    )
    return True, True


def _service_control(enabled_value: bool, *, restart: bool = False) -> None:
    if not paths.p(INIT).is_file():
        if enabled_value:
            raise ApplicationError("Tailscale package is not installed", saved=True)
        return
    if enabled_value:
        application.apply_command([INIT, "enable"], "Tailscale service enable")
        action = "restart" if restart else "start"
        application.apply_command(
            [INIT, action],
            f"Tailscale service {action}",
        )
    else:
        application.apply_command([INIT, "stop"], "Tailscale service stop")
        application.apply_command([INIT, "disable"], "Tailscale service disable")


def _wait_ready() -> None:
    deadline = time.monotonic() + _READY_TIMEOUT
    while time.monotonic() < deadline:
        if _status_json(timeout=1) is not None:
            return
        time.sleep(0.1)


def _apply_service(enabled_value: bool) -> None:
    _service_control(enabled_value)
    if enabled_value:
        _wait_ready()
        _run_up()


def apply_current() -> None:
    if not _config_path().exists():
        return
    _apply_service(enabled())


def sync_if_enabled() -> None:
    if not _config_path().exists() or not enabled():
        return
    if not paths.p(INIT).is_file():
        raise ApplicationError("Tailscale package is not installed", saved=True)
    if _status_json(timeout=1) is None:
        _service_control(True)
        _wait_ready()
    _run_up()


def save(enabled_value: bool, internet: bool) -> None:
    if not isinstance(enabled_value, bool) or not isinstance(internet, bool):
        raise ValueError("bad Tailscale settings")
    if not paths.p(INIT).is_file():
        raise ApplicationError("Tailscale package is not installed", saved=False)

    changed = False

    def mutate() -> bool | set[str]:
        nonlocal changed
        touched: set[str] = set()
        if _write_config(enabled_value):
            touched.add("tailscale")
        if enabled_value:
            if _ensure_interface():
                touched.add("network")
            zone_changed, new_zone = _ensure_zone()
            if zone_changed:
                touched.add("firewall")
            if new_zone and _default_forwardings():
                touched.add("firewall")
            if _set_internet(internet):
                touched.add("firewall")
        changed = bool(touched)
        if not changed:
            return False
        for config in sorted(touched):
            uci.commit(config)
        if "firewall" in touched:
            run(["fw4", "check"])
        return touched

    pending.commit_now(["network", "firewall", "tailscale"], mutate)
    if not changed:
        if enabled_value and _status_json(timeout=1) is None:
            _apply_service(True)
        return
    _apply_service(enabled_value)
    log.info("config applied: Tailscale %s", "enabled" if enabled_value else "disabled")


def set_enabled(enabled_value: bool) -> None:
    """Apply only the enable switch from explicit desired state."""
    if not isinstance(enabled_value, bool):
        raise ValueError("bad Tailscale settings")
    save(enabled_value, _internet_setting())


def set_internet(internet: bool) -> None:
    """Apply only the internet-access switch from explicit desired state."""
    if not isinstance(internet, bool):
        raise ValueError("bad Tailscale settings")
    if not enabled():
        raise ValueError("Tailscale is disabled")
    save(True, internet)


def restart_service() -> None:
    if not _config_path().exists() or not enabled():
        raise ValueError("Tailscale is disabled")
    if not paths.p(INIT).is_file():
        raise ApplicationError("Tailscale package is not installed", saved=False)
    application.apply_command([INIT, "restart"], "Tailscale service restart", saved=False)


def apply_restored() -> None:
    if not _config_path().exists():
        return
    _service_control(enabled(), restart=True)
