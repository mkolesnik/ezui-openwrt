"""Complete firewall use cases composed from typed object modules."""

from __future__ import annotations

import ipaddress
import secrets

from ezui.core import discovery, tailscale, uci
from ezui.core.firewall import forwardings, redirects, rules, zones
from ezui.core.firewall.transaction import firewall_transaction
from ezui.core.firewall.types import EzuiType
from ezui.core.text import has_control


def protects_listen(networks: list[str], listen: list[str], input_: str) -> bool:
    return input_ != "ACCEPT" and bool(set(networks) & set(listen))


def forwarding_plan(sections: dict, src: str, wanted: list[str]) -> tuple[list[str], list[str]]:
    """Sections to delete, and destinations that still need one forwarding."""
    destinations = list(dict.fromkeys(dest for dest in wanted if dest != src))
    groups: dict[str, list[str]] = {}
    for name, body in forwardings._list(sections).items():
        if body.get("src") == src:
            groups.setdefault(str(body.get("dest") or ""), []).append(name)
    delete: list[str] = []
    kept: set[str] = set()
    for dest, names in groups.items():
        if dest not in destinations:
            delete.extend(names)
        else:
            delete.extend(names[1:])
            kept.add(dest)
    add = [dest for dest in destinations if dest not in kept]
    return delete, add


def sections_referencing(ref: str, data: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for section, body in data.items():
        kind = body.get(".type")
        if kind == "zone":
            if body.get("name") == ref or ref in uci.as_list(body.get("network")):
                found[section] = body
        elif kind in {"rule", "redirect", "forwarding"}:
            if ref in uci.as_list(body.get("src")) or ref in uci.as_list(body.get("dest")):
                found[section] = body
    return found


def _any_zone(value: str) -> str:
    """`<any network>` is UCI `*`. An empty side is the same choice."""
    raw = str(value or "")
    if has_control(raw):
        raise ValueError("bad zone")
    text = raw.strip()
    return text or "*"


def global_rule_fields(row: dict) -> dict:
    """Either side, or both, may be any network. Any network is stored as `*`."""
    fields = {
        "name": str(row.get("name") or "rule"),
        "src": _any_zone(str(row.get("src") or "")),
        "dest": _any_zone(str(row.get("dest") or "")),
        "dest_port": str(row.get("dest_port") or ""),
        "target": str(row.get("target") or ""),
    }
    return rules.with_port_proto(fields)


def device_rule_fields(row: dict, existing: dict | None = None) -> dict:
    """The network is the device's network. Any device on a side is any network (`*`)."""
    existing = existing or {}
    src = str(row.get("src") or "")
    dest = str(row.get("dest") or "")
    src_ip = str(row.get("src_ip") or "")
    dest_ip = str(row.get("dest_ip") or "")
    raw_mac = row.get("src_mac") or existing.get("src_mac") or ()
    src_mac = [raw_mac] if isinstance(raw_mac, str) else list(raw_mac)
    src_mac = [str(item) for item in src_mac if str(item)]
    if any(has_control(item) for item in src_mac):
        raise ValueError("bad device address")
    has_device = bool(src_ip or dest_ip or src_mac)
    if not has_device:
        raise ValueError("a device rule needs a device")
    fields = {
        "name": str(row.get("name") or "rule"),
        "src_ip": src_ip,
        "dest_ip": dest_ip,
        "dest_port": str(row.get("dest_port") or ""),
        "target": str(row.get("target") or ""),
    }
    src_side = bool(src_ip or src_mac)
    dest_side = bool(dest_ip)
    if (src_side and not src) or (dest_side and not dest):
        raise ValueError("device network required")
    fields["src"] = src if src_side else "*"
    fields["dest"] = dest if dest_side else "*"
    if src_mac:
        fields["src_mac"] = src_mac
    return rules.with_port_proto(fields)


def zone_rule_fields(src_zone: str, row: dict) -> dict:
    """A zone-card rule. No dest is the router. '*' is every device the router forwards to."""
    dest_ip = str(row.get("dest_ip") or "")
    dest = "*" if dest_ip else str(row.get("dest") or "")
    if dest not in {"", "*"}:
        raise ValueError("bad destination")
    fields = rules.with_port_proto(
        {
            "name": str(row.get("name") or "rule"),
            "src": src_zone,
            "src_ip": str(row.get("src_ip") or ""),
            "dest_ip": dest_ip,
            "dest_port": str(row.get("dest_port") or ""),
            "target": str(row.get("target") or ""),
        }
    )
    if dest:
        fields["dest"] = dest
    return fields


_RULE_OPTIONS = {
    "ezui_type",
    "name",
    "src",
    "dest",
    "proto",
    "target",
    "src_ip",
    "dest_ip",
    "src_mac",
    "dest_port",
    "weekdays",
    "start_time",
    "stop_time",
    "ezui_section",
    "enabled",
}


def _rule_matches(current: dict, fields: dict) -> bool:
    if str(current.get("ezui_type") or "") != EzuiType.RULE.value:
        return False
    for key in _RULE_OPTIONS - {"ezui_type", "src_mac", "enabled"}:
        if str(current.get(key) or "") != str(fields.get(key) or ""):
            return False
    have_macs = [str(item) for item in uci.as_list(current.get("src_mac")) if str(item)]
    want_macs = [str(item) for item in (fields.get("src_mac") or ()) if str(item)]
    if have_macs != want_macs:
        return False
    have_enabled = current.get("enabled")
    if have_enabled not in (None, ""):
        return False
    return not any(key not in _RULE_OPTIONS and key != ".type" for key in current)


_REDIRECT_KEYS = (
    "name",
    "src",
    "dest",
    "dest_ip",
    "src_dport",
    "dest_port",
    "proto",
)


def _redirect_fields_for(
    row: dict, src_zone: str, dest: str, existing: dict | None = None
) -> dict[str, str]:
    existing = existing or {}
    if "name" in row:
        name = str(row.get("name") or "")
    else:
        name = str(existing.get("name") or "")
    if not name.strip():
        raise ValueError("name required")
    name = rules.check_display_name(name)
    if "proto" in row:
        proto = str(row.get("proto") or "")
    else:
        proto = str(existing.get("proto") or "")
    if has_control(proto):
        raise ValueError("bad protocol")
    proto = proto.strip()
    if proto not in {"tcp", "udp", "tcp udp"}:
        raise ValueError("bad protocol")
    if not dest or (dest != "*" and not rules.valid_rule_name(dest)):
        raise ValueError("device network is unavailable; select the device again")
    dest_ip = str(row.get("dest_ip") or "")
    if has_control(dest_ip):
        raise ValueError("bad destination address")
    dest_ip = dest_ip.strip()
    try:
        ipaddress.IPv4Address(dest_ip)
    except ValueError:
        raise ValueError("bad destination address") from None
    return {
        "name": name,
        "src": src_zone,
        "dest": dest,
        "dest_ip": dest_ip,
        "src_dport": rules.normalize_port_list(str(row.get("src_dport") or ""), required=True),
        "dest_port": rules.normalize_port_list(str(row.get("dest_port") or ""), required=True),
        "proto": proto,
    }


def _redirect_fields_changed(existing: dict, fields: dict[str, str]) -> bool:
    for key in _REDIRECT_KEYS:
        if str(existing.get(key) or "") != str(fields.get(key) or ""):
            return True
    return False


def _redirect_has_extra_options(existing: dict) -> bool:
    if str(existing.get("target") or "") != "DNAT":
        return True
    managed = set(_REDIRECT_KEYS) | {"ezui_type", "target"}
    return any(key not in managed and key != ".type" for key in existing)


def _discovery_after_firewall(rules_changed: bool) -> None:
    if rules_changed:
        discovery.sync()


def _run_firewall_change(sync_rules: bool, mutate) -> bool:
    rules_changed = False

    def run() -> bool:
        nonlocal rules_changed
        changed = mutate()
        if sync_rules:
            from ezui import config as config_module

            if discovery.sync_firewall_rules(uci.show("firewall"), config_module.load().wan_zone):
                changed = True
                rules_changed = True
        return changed

    with firewall_transaction() as change:
        change.changed = run()
        changed = change.changed
    _discovery_after_firewall(rules_changed)
    return changed


def _zone_transaction(zone_id: str, mutate) -> bool:
    """Run one targeted zone action, apply discovery, and sync Tailscale when needed."""
    settings_changed = False

    def update() -> bool:
        nonlocal settings_changed
        from ezui import config as config_module

        changed, settings_changed = mutate(config_module.load())
        return changed

    changed = _run_firewall_change(True, update)
    if zone_id == tailscale.ZONE and settings_changed:
        tailscale.sync_if_enabled()
    return changed


def save_zone_policy(zone_id: str, field: str, value: str) -> bool:
    """Set one zone access switch from explicit desired state."""
    rules.check_name(zone_id)
    if field not in {"input", "output"}:
        raise ValueError("unknown zone setting")
    if not rules.valid_target(value):
        raise ValueError("bad policy")

    def mutate(cfg):
        section, current = zones.find(zone_id)
        if field == "input" and protects_listen(
            uci.as_list(current.get("network")), list(cfg.listen_interfaces), value
        ):
            raise ValueError("this zone is used to reach EZUI")
        if str(current.get(field) or "") == value:
            return False, False
        if field == "input":
            zones.update(section, input_=value)
        else:
            zones.update(section, output=value)
        return True, True

    return _zone_transaction(zone_id, mutate)


def save_zone_masq(zone_id: str, enabled: bool) -> bool:
    """Set zone masquerade from explicit desired state; Tailscale never masquerades."""
    rules.check_name(zone_id)
    if not isinstance(enabled, bool):
        raise ValueError("bad masquerade setting")
    effective = False if zone_id == tailscale.ZONE else enabled

    def mutate(_cfg):
        section, current = zones.find(zone_id)
        current_on = str(current.get("masq") or "0").lower() in {"1", "true", "yes"}
        if current_on == effective:
            return False, False
        zones.update(section, masq=effective)
        return True, True

    return _zone_transaction(zone_id, mutate)


def save_zone_reach(zone_id: str, destination: str, enabled: bool) -> bool:
    """Set one forwarding between this zone and another zone."""
    rules.check_name(zone_id)
    rules.check_name(destination)
    if not isinstance(enabled, bool):
        raise ValueError("bad reach setting")
    if destination == zone_id:
        raise ValueError("a zone cannot forward to itself")

    def mutate(cfg):
        if zone_id == cfg.wan_zone:
            raise ValueError("the WAN zone has no reach settings")
        zones.find(zone_id)
        firewall = uci.show("firewall")
        if not any(
            body.get(".type") == "zone" and body.get("name") == destination
            for body in firewall.values()
        ):
            raise ValueError("unknown firewall zone")
        current = [
            str(body.get("dest") or "")
            for body in forwardings._list(firewall).values()
            if str(body.get("src") or "") == zone_id
        ]
        wanted = list(current)
        if enabled:
            if destination not in wanted:
                wanted.append(destination)
        else:
            wanted = [dest for dest in wanted if dest != destination]
        delete, add = forwarding_plan(firewall, zone_id, wanted)
        changed = False
        for name in delete:
            forwardings.delete(name)
            changed = True
        for dest in add:
            forwardings.write(
                zone_id,
                dest,
                name=forwardings.forwarding_name(zone_id, dest),
            )
            changed = True
        return changed, changed

    return _zone_transaction(zone_id, mutate)


def _rule_fields_for(kind: str, row: dict, src_zone: str, wan_zone: str) -> dict:
    if kind == "global":
        fields = global_rule_fields(row)
        marker = "global"
    elif kind == "device":
        fields = device_rule_fields(row)
        marker = "device"
    elif kind == "zone":
        rules.check_name(src_zone)
        fields = zone_rule_fields(src_zone, row)
        marker = (
            "global"
            if src_zone == wan_zone and fields.get("dest") == "*" and not fields.get("dest_ip")
            else "zone"
        )
    else:
        raise ValueError("unknown rule kind")
    fields["ezui_section"] = marker
    rules.validate_rule(fields)
    return fields


def _owned_rule(section: str, kind: str, src_zone: str = "") -> dict | None:
    """Return an owned rule matching the card kind, or None when already absent."""
    body = uci.show("firewall").get(section)
    if body is None:
        return None
    if body.get(".type") != "rule" or body.get("ezui_type") != EzuiType.RULE.value:
        raise ValueError("unknown firewall rule")
    marker = str(body.get("ezui_section") or "")
    if kind == "global":
        if marker != "global":
            raise ValueError("unknown firewall rule")
    elif kind == "device":
        if marker != "device":
            raise ValueError("unknown firewall rule")
    elif kind == "zone":
        rules.check_name(src_zone)
        if marker != "zone" or str(body.get("src") or "") != src_zone:
            raise ValueError("unknown firewall rule")
    else:
        raise ValueError("unknown rule kind")
    return body


def _rule_section(firewall: dict) -> str:
    section = "ezui_rule_" + secrets.token_hex(3)
    while section in firewall:
        section = "ezui_rule_" + secrets.token_hex(3)
    return section


def save_rule_add(kind: str, row: dict, *, src_zone: str = "") -> bool:
    """Add one rule row with explicit values."""
    from ezui import config as config_module

    fields = _rule_fields_for(kind, row, src_zone, config_module.load().wan_zone)

    def mutate() -> bool:
        section = _rule_section(uci.show("firewall"))
        rules.write(section, ezui_type=EzuiType.RULE, **fields)
        return True

    return _run_firewall_change(kind == "zone", mutate)


def save_rule_update(section: str, kind: str, row: dict, *, src_zone: str = "") -> bool:
    """Update one owned rule row with explicit values."""
    from ezui import config as config_module

    fields = _rule_fields_for(kind, row, src_zone, config_module.load().wan_zone)

    def mutate() -> bool:
        current = _owned_rule(section, kind, src_zone)
        if current is None:
            return False
        if _rule_matches(current, fields):
            return False
        rules.write(section, ezui_type=EzuiType.RULE, **fields)
        return True

    return _run_firewall_change(kind == "zone", mutate)


def save_rule_allow(section: str, target: str, *, kind: str, src_zone: str = "") -> bool:
    """Toggle one owned rule's Allow state from explicit desired target."""
    if not rules.valid_target(target):
        raise ValueError("bad target")

    def mutate() -> bool:
        current = _owned_rule(section, kind, src_zone)
        if current is None:
            return False
        fields = {
            "name": str(current.get("name") or "rule"),
            "src": str(current.get("src") or ""),
            "dest": str(current.get("dest") or ""),
            "proto": str(current.get("proto") or "all"),
            "target": target,
            "src_ip": str(current.get("src_ip") or ""),
            "dest_ip": str(current.get("dest_ip") or ""),
            "src_mac": [str(item) for item in uci.as_list(current.get("src_mac"))],
            "dest_port": str(current.get("dest_port") or ""),
            "weekdays": str(current.get("weekdays") or ""),
            "start_time": str(current.get("start_time") or ""),
            "stop_time": str(current.get("stop_time") or ""),
            "ezui_section": str(current.get("ezui_section") or ""),
        }
        rules.validate_rule(fields)
        if _rule_matches(current, fields):
            return False
        rules.write(section, ezui_type=EzuiType.RULE, **fields)
        return True

    return _run_firewall_change(kind == "zone", mutate)


def save_rule_delete(section: str, *, kind: str, src_zone: str = "") -> bool:
    """Delete one owned rule; repeating the same delete is a no-op."""

    def mutate() -> bool:
        current = _owned_rule(section, kind, src_zone)
        if current is None:
            return False
        rules.delete(section)
        return True

    return _run_firewall_change(kind == "zone", mutate)


def _forward_zone_dest(dest_ip: str, existing: dict | None) -> str:
    from ezui.core.network import logic as network_logic

    zones_by_ip = {
        str(fact["ip"]): str(fact["network"] or "")
        for fact in network_logic.host_facts()
        if fact.get("ip")
    }
    dest = zones_by_ip.get(dest_ip, "")
    if dest:
        return dest
    existing = existing or {}
    stored_ip = str(existing.get("dest_ip") or "").strip()
    stored_dest = str(existing.get("dest") or "").strip()
    if stored_ip == dest_ip and stored_dest:
        return stored_dest
    raise ValueError("device network is unavailable; select the device again")


def _forward_fields(row: dict, src_zone: str, existing: dict | None = None) -> dict[str, str]:
    dest_ip = str(row.get("dest_ip") or "").strip()
    try:
        ipaddress.IPv4Address(dest_ip)
    except ValueError:
        raise ValueError("bad destination address") from None
    dest = _forward_zone_dest(dest_ip, existing)
    return _redirect_fields_for(row, src_zone, dest, existing)


def _forward_section(firewall: dict) -> str:
    section = "ezui_redir_" + secrets.token_hex(3)
    while section in firewall:
        section = "ezui_redir_" + secrets.token_hex(3)
    return section


def _redirect_owned(section: str) -> dict | None:
    body = redirects.list().get(section)
    if body is not None:
        return body
    raw = uci.show("firewall").get(section)
    if raw is not None:
        raise ValueError("unknown port forward")
    return None


def save_forward_add(row: dict) -> bool:
    """Add one port forward with explicit values."""
    from ezui import config as config_module

    src_zone = config_module.load().wan_zone
    fields = _forward_fields(row, src_zone)

    def mutate() -> bool:
        section = _forward_section(uci.show("firewall"))
        redirects.write(section, **fields)
        return True

    return _run_firewall_change(True, mutate)


def save_forward_update(section: str, row: dict) -> bool:
    """Update one owned port forward with explicit values."""
    from ezui import config as config_module

    src_zone = config_module.load().wan_zone

    def mutate() -> bool:
        existing = _redirect_owned(section)
        if existing is None:
            return False
        fields = _forward_fields(row, src_zone, existing)
        if not _redirect_fields_changed(existing, fields) and not _redirect_has_extra_options(
            existing
        ):
            return False
        redirects.write(section, **fields)
        return True

    return _run_firewall_change(True, mutate)


def save_forward_protocol(section: str, proto: str) -> bool:
    """Set one owned port forward's protocol from explicit desired state."""
    if proto not in {"tcp", "udp", "tcp udp"}:
        raise ValueError("bad protocol")

    def mutate() -> bool:
        existing = _redirect_owned(section)
        if existing is None:
            return False
        fields = _redirect_fields_for(
            {
                "name": existing.get("name") or "",
                "proto": proto,
                "dest_ip": existing.get("dest_ip") or "",
                "src_dport": existing.get("src_dport") or "",
                "dest_port": existing.get("dest_port") or "",
            },
            str(existing.get("src") or ""),
            str(existing.get("dest") or ""),
            existing,
        )
        if not _redirect_fields_changed(existing, fields) and not _redirect_has_extra_options(
            existing
        ):
            return False
        redirects.write(section, **fields)
        return True

    return _run_firewall_change(True, mutate)


def save_forward_delete(section: str) -> bool:
    """Delete one owned port forward; repeating the same delete is a no-op."""

    def mutate() -> bool:
        existing = _redirect_owned(section)
        if existing is None:
            return False
        redirects.delete(section)
        return True

    return _run_firewall_change(True, mutate)
