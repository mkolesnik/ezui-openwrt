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


def _enabled(row: dict) -> bool | None:
    return rules.enabled_flag(row.get("enabled"))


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


def _rule_matches(current: dict, fields: dict, enabled: bool | None) -> bool:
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
    have_enabled = None if have_enabled in (None, "") else str(have_enabled)
    want_enabled = None if enabled is None else ("1" if enabled else "0")
    if have_enabled != want_enabled:
        return False
    return not any(key not in _RULE_OPTIONS and key != ".type" for key in current)


def sync_rules(ezui_section: str, rows: list[dict], *, src: str | None = None) -> bool:
    """Replace the managed rule set for one page section. Caller owns the transaction."""
    current = {
        name: body
        for name, body in rules.list(EzuiType.RULE).items()
        if body.get("ezui_section") == ezui_section
        and (src is None or str(body.get("src") or "") == src)
    }
    keep: set[str] = set()
    changed = False
    for row in rows:
        section = str(row.get("section") or "")
        if section not in current or section in keep:
            section = "ezui_rule_" + secrets.token_hex(3)
            changed = True
        keep.add(section)
        marker = str(row.get("ezui_section") or ezui_section)
        fields = {
            "name": str(row.get("name") or "rule"),
            "src": str(row.get("src") or ""),
            "dest": str(row.get("dest") or ""),
            "proto": str(row.get("proto") or "all"),
            "target": str(row.get("target") or ""),
            "src_ip": str(row.get("src_ip") or ""),
            "dest_ip": str(row.get("dest_ip") or ""),
            "src_mac": row.get("src_mac") or (),
            "dest_port": str(row.get("dest_port") or ""),
            "weekdays": str(row.get("weekdays") or ""),
            "start_time": str(row.get("start_time") or ""),
            "stop_time": str(row.get("stop_time") or ""),
            "ezui_section": marker,
        }
        rules.validate_rule(fields)
        enabled = _enabled(row)
        if section in current and _rule_matches(current[section], fields, enabled):
            continue
        rules.write(section, ezui_type=EzuiType.RULE, enabled=enabled, **fields)
        changed = True
    for section in current:
        if section not in keep:
            rules.delete(section)
            changed = True
    return changed


def save_rules(ezui_section: str, rows: list[dict], *, src: str | None = None) -> bool:
    """Complete standalone rule save: one transaction, validation, commit, reload."""
    with firewall_transaction() as change:
        change.changed = sync_rules(ezui_section, rows, src=src)
        return change.changed


_REDIRECT_KEYS = (
    "name",
    "src",
    "dest",
    "dest_ip",
    "src_dport",
    "dest_port",
    "proto",
    "target",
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
        "target": "DNAT",
    }


def _redirect_fields_changed(existing: dict, fields: dict[str, str]) -> bool:
    for key in _REDIRECT_KEYS:
        if str(existing.get(key) or "") != str(fields.get(key) or ""):
            return True
    return False


def _redirect_has_extra_options(existing: dict) -> bool:
    managed = set(_REDIRECT_KEYS) | {"ezui_type", "target"}
    return any(key not in managed and key != ".type" for key in existing)


def _sync_redirects(rows: list[dict], src_zone: str) -> bool:
    from ezui.core.network import logic as network_logic

    if src_zone:
        rules.check_name(src_zone)
    current = {
        name: body
        for name, body in redirects.list().items()
        if str(body.get("src") or "") == src_zone
    }
    zones = {
        str(fact["ip"]): str(fact["network"] or "")
        for fact in network_logic.host_facts()
        if fact.get("ip")
    }
    keep: set[str] = set()
    changed = False
    prepared: list[tuple[str, dict[str, str]]] = []
    for row in rows:
        section = str(row.get("section") or "")
        dest_ip = str(row.get("dest_ip") or "")
        try:
            ipaddress.IPv4Address(dest_ip)
        except ValueError:
            raise ValueError("bad destination address") from None
        existing = current.get(section, {})
        dest = zones.get(dest_ip, "")
        if not dest:
            stored_ip = str(existing.get("dest_ip") or "").strip()
            stored_dest = str(existing.get("dest") or "").strip()
            if stored_ip == dest_ip and stored_dest:
                # Preserve an existing forward whose device is not in the fixed
                # address inventory, such as a router-target management forward.
                dest = stored_dest
            else:
                raise ValueError("device network is unavailable; select the device again")
        prepared.append((section, _redirect_fields_for(row, src_zone, dest, existing)))
    for section, fields in prepared:
        if section in current and section not in keep:
            keep.add(section)
            if _redirect_fields_changed(current[section], fields) or _redirect_has_extra_options(
                current[section]
            ):
                redirects.write(section, **{k: v for k, v in fields.items() if k != "target"})
                changed = True
            continue
        section = "ezui_redir_" + secrets.token_hex(3)
        keep.add(section)
        redirects.write(section, **{k: v for k, v in fields.items() if k != "target"})
        changed = True
    for section in current:
        if section not in keep:
            redirects.delete(section)
            changed = True
    return changed


def _zone_fields_changed(current: dict, input_: str, output: str, forward: str, masq: bool) -> bool:
    wanted = {
        "input": input_,
        "output": output,
        "forward": forward or None,
    }
    for option, value in wanted.items():
        if value is None:
            continue
        if str(current.get(option) or "") != str(value):
            return True
    current_masq = str(current.get("masq") or "0").lower() in {"1", "true", "yes"}
    return current_masq != bool(masq)


def _apply_zone_settings(
    section: str,
    zone_name: str,
    input_: str,
    output: str,
    forward: str,
    masq: bool,
    *,
    current: dict,
    reach: list[str] | None = None,
    internet: bool | None = None,
) -> bool:
    from ezui import config as config_module

    changed = _zone_fields_changed(current, input_, output, forward, masq)
    if changed:
        zones.update(
            section,
            input_=input_,
            output=output,
            forward=forward or None,
            masq=masq,
        )
    wan = config_module.load().wan_zone
    if zone_name and zone_name != wan and (reach is not None or internet is not None):
        firewall = uci.show("firewall")
        wanted = [
            str(body.get("dest") or "")
            for body in forwardings._list(firewall).values()
            if body.get("src") == zone_name
        ]
        if reach is not None:
            wanted = [dest for dest in wanted if dest == wan]
            wanted.extend(reach)
        if internet is not None:
            wanted = [dest for dest in wanted if dest != wan]
            if internet:
                wanted.append(wan)
        delete, add = forwarding_plan(firewall, zone_name, wanted)
        for name in delete:
            forwardings.delete(name)
            changed = True
        for dest in add:
            forwardings.write(
                zone_name,
                dest,
                name=forwardings.forwarding_name(zone_name, dest),
            )
            changed = True
    return changed


def save_firewall_zone(
    zone_id: str,
    input_: str,
    output: str,
    forward: str,
    masq: bool,
    *,
    reach: list[str] | None = None,
    internet: bool | None = None,
    zone_rules: list[dict] | None = None,
    redirects: list[dict] | None = None,
    redirect_src: str = "",
) -> bool:
    """Complete zone-card save for one canonical network ID."""
    rules.check_name(zone_id)
    if not rules.valid_target(input_) or not rules.valid_target(output):
        raise ValueError("bad policy")
    if forward and not rules.valid_target(forward):
        raise ValueError("bad policy")
    rules_changed = False
    settings_changed = False

    def mutate() -> bool:
        nonlocal rules_changed, settings_changed
        from ezui import config as config_module

        section, current = zones.find(zone_id)
        cfg = config_module.load()
        if zone_id == cfg.wan_zone and input_ == "ACCEPT":
            raise ValueError("WAN input is reject or drop")
        if protects_listen(
            uci.as_list(current.get("network")), list(cfg.listen_interfaces), input_
        ):
            raise ValueError("this zone is used to reach EZUI")
        effective_masq = False if zone_id == tailscale.ZONE else masq
        settings_changed = _apply_zone_settings(
            section,
            zone_id,
            input_,
            output,
            forward,
            effective_masq,
            current=current,
            reach=reach,
            internet=internet,
        )
        changed = settings_changed
        if zone_rules is not None:
            changed = sync_rules("zone", zone_rules, src=zone_id) or changed
        if redirects is not None:
            changed = _sync_redirects(redirects, redirect_src) or changed
        if discovery.sync_firewall_rules(uci.show("firewall"), cfg.wan_zone):
            changed = True
            rules_changed = True
        return changed

    with firewall_transaction() as change:
        change.changed = mutate()
        changed = change.changed
    if rules_changed:
        discovery.sync()
    if zone_id == tailscale.ZONE and settings_changed:
        tailscale.sync_if_enabled()
    return changed
