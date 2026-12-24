"""DHCP pool sections and their positive enabled contract."""

from __future__ import annotations

import secrets

from ezui.core import uci


def _section_from(data: dict, network: str) -> tuple[str, dict] | None:
    for section, body in data.items():
        if body.get(".type") != "dhcp":
            continue
        if network in uci.as_list(body.get("interface")):
            return section, body
    return None


def _associated(data: dict, network: str) -> str | None:
    found = _section_from(data, network)
    if found is None:
        return None
    section, body = found
    interfaces = uci.as_list(body.get("interface"))
    if len(interfaces) != 1 or interfaces[0] != network:
        raise ValueError(f"DHCP section {section} is not owned by network {network}")
    return section


def _single(data: dict, network: str) -> None:
    matches = [
        section
        for section, body in data.items()
        if body.get(".type") == "dhcp" and network in uci.as_list(body.get("interface"))
    ]
    if len(matches) > 1:
        raise ValueError(f"multiple DHCP pools are associated with network {network}")


def _section(network: str) -> tuple[str, dict] | None:
    return _section_from(uci.show("dhcp"), network)


def _facts(network: str, body: dict) -> dict:
    return {
        "network": network,
        "start": int(body.get("start") or 100),
        "limit": int(body.get("limit") or 150),
        "leasetime": str(body.get("leasetime") or "12h"),
        "enabled": str(body.get("dhcpv4") or "server") != "disabled"
        and str(body.get("ignore") or "0").lower() not in {"1", "true", "yes"},
        "dynamic": str(body.get("dynamicdhcpv4", body.get("dynamicdhcp", "1"))).lower() != "0",
    }


def encode(network: str, *, start: int, limit: int, leasetime: str, enabled: bool) -> dict:
    """Pure UCI body for one pool; callers own policy."""
    return {
        ".type": "dhcp",
        "interface": network,
        "start": str(start),
        "limit": str(limit),
        "leasetime": leasetime,
        "dhcpv4": "server" if enabled else "disabled",
    }


def plan_section(dhcp: dict, network: str) -> str:
    """Allocate a free private section for a new pool."""
    section = network
    while section in dhcp:
        section = f"ezui_p_{secrets.token_hex(4)}"
    return section


def get(network: str) -> dict | None:
    found = _section(network)
    return _facts(network, found[1]) if found else None


def list() -> list[dict]:
    pools = []
    for section, body in uci.show("dhcp").items():
        if body.get(".type") != "dhcp":
            continue
        interfaces = uci.as_list(body.get("interface"))
        pools.append(_facts(interfaces[0] if interfaces else section, body))
    return pools


def ipv6_changes(body: dict, enabled: bool) -> dict[str, str | list[str] | None]:
    changes: dict[str, str | list[str] | None] = {}
    if enabled:
        for option, value in (("ra", "server"), ("dhcpv6", "server"), ("ra_slaac", "1")):
            if str(body.get(option) or "") != value:
                changes[option] = value
        flags = ["managed-config", "other-config"]
        if uci.as_list(body.get("ra_flags")) != flags:
            changes["ra_flags"] = flags
    else:
        for option in ("ra", "dhcpv6"):
            if str(body.get(option) or "") != "disabled":
                changes[option] = "disabled"
        for option in ("ra_slaac", "ra_flags"):
            if option in body:
                changes[option] = None
    return changes


def write(
    network: str,
    *,
    old_name: str | None = None,
    start: int | None = None,
    limit: int | None = None,
    leasetime: str | None = None,
    enabled: bool | None = None,
    ipv6: bool | None = None,
) -> bool:
    """Write one pool. Omitted fields stay unchanged; enabled maps to UCI once."""
    data = uci.show("dhcp")
    found = _section_from(data, old_name or network)
    renamed = False
    if found is not None and old_name is not None and old_name != network:
        section, body = found
        uci.set_option("dhcp", section, "interface", network)
        body["interface"] = network
        found = (section, body)
        renamed = True
    if found is None:
        section = plan_section(data, network)
        uci.write("dhcp", section, "dhcp")
        uci.set_option("dhcp", section, "interface", network)
        current = {}
    else:
        section, current = found
    changed = found is None or renamed
    facts = (
        _facts(network, current)
        if current
        else {
            "start": 100,
            "limit": 150,
            "leasetime": "12h",
            "enabled": True,
        }
    )
    desired = encode(
        network,
        start=facts["start"] if start is None else start,
        limit=facts["limit"] if limit is None else limit,
        leasetime=facts["leasetime"] if leasetime is None else leasetime,
        enabled=facts["enabled"] if enabled is None else enabled,
    )
    fields = {"start": start, "limit": limit, "leasetime": leasetime}
    for option, value in fields.items():
        if value is None and found is not None:
            continue
        text = str(desired[option])
        if str(current.get(option) or "") != text:
            uci.set_option("dhcp", section, option, text)
            changed = True
    if enabled is not None or found is None:
        text = str(desired["dhcpv4"])
        if str(current.get("dhcpv4") or "") != text:
            uci.set_option("dhcp", section, "dhcpv4", text)
            changed = True
    if enabled is not None and "ignore" in current:
        uci.delete("dhcp", section, "ignore")
        changed = True
    if ipv6 is not None:
        for option, value in ipv6_changes(current, ipv6).items():
            if value is None:
                uci.delete("dhcp", section, option)
            else:
                uci.set_option("dhcp", section, option, value)
            changed = True
    return changed


def delete(network: str) -> bool:
    found = _section(network)
    if found is None:
        return False
    uci.delete("dhcp", found[0])
    return True
