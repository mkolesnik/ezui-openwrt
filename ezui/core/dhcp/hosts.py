"""Fixed-address reservation sections with private storage identity."""

from __future__ import annotations

import builtins
import secrets

from ezui.core import leases as lease_store
from ezui.core import uci


def _mac(value) -> str:
    try:
        return lease_store.normalize_mac(str(value or ""))
    except ValueError:
        return str(value or "").lower()


def _body(mac: str, ip: str, hostname: str) -> dict:
    return {".type": "host", "mac": _mac(mac), "ip": ip, "name": hostname, "dns": "1"}


def _facts(body: dict) -> dict:
    return {
        "mac": _mac(body.get("mac")),
        "ip": str(body.get("ip") or "").split("/", 1)[0],
        "hostname": str(body.get("name") or ""),
    }


def _facts_from(data: dict) -> list[dict]:
    return [
        _facts(body) for body in data.values() if body.get(".type") == "host" and body.get("ip")
    ]


def list() -> list[dict]:
    return _facts_from(uci.show("dhcp"))


def _find_in(data: dict, mac: str, ip: str | None = None) -> str | None:
    wanted = _mac(mac)
    for section, body in data.items():
        if body.get(".type") != "host":
            continue
        if _mac(body.get("mac")) != wanted:
            continue
        if ip is not None and str(body.get("ip") or "").split("/", 1)[0] != ip:
            continue
        return section
    return None


def _allocate(data: dict) -> str:
    section = "ezui_h_" + secrets.token_hex(3)
    while section in data:
        section = "ezui_h_" + secrets.token_hex(3)
    return section


def _write_section(section: str, body: dict, *, create: bool, current: dict | None = None) -> bool:
    changed = create
    if create:
        uci.write("dhcp", section, "host")
    current = current or {}
    for option, value in body.items():
        if option == ".type":
            continue
        text = str(value or "")
        if str(current.get(option) or "") != text:
            uci.set_option("dhcp", section, option, text)
            changed = True
    return changed


def write(mac: str, *, ip: str, hostname: str, interface: str | None = None) -> bool:
    """Create or update one reservation; return whether storage changed."""
    data = uci.show("dhcp")
    section = _find_in(data, mac)
    create = section is None
    if section is None:
        section = _allocate(data)
    old = {} if create else data.get(section, {})
    changed = _write_section(section, _body(mac, ip, hostname), create=create, current=old)
    if interface is not None:
        old_interface = str(old.get("interface") or "")
        if old_interface != interface:
            uci.set_option("dhcp", section, "interface", interface)
            changed = True
        original = old.get("network")
        if original is not None:
            values = uci.as_list(original)
            if old_interface and old_interface in values:
                updated = [interface if item == old_interface else item for item in values]
            elif not old_interface and values:
                updated = [interface, *values[1:]]
            else:
                updated = values
            if updated != values:
                uci.set_option(
                    "dhcp",
                    section,
                    "network",
                    updated if isinstance(original, builtins.list) else updated[0],
                )
                changed = True
    return changed


def delete(mac: str, *, ip: str) -> bool:
    section = _find_in(uci.show("dhcp"), mac, ip)
    if section is None:
        return False
    uci.delete("dhcp", section)
    return True


def _same_reservations(current: list[dict], desired: list[tuple[str, str, str]]) -> bool:
    current_facts = {(_mac(host["mac"]), host["ip"], host["hostname"]) for host in current}
    return current_facts == set(desired)


def _replacement_plan(
    current: list[dict], desired: list[tuple[str, str, str]], data: dict
) -> tuple[list[str], dict[str, dict]]:
    delete = []
    for host in current:
        section = _find_in(data, host["mac"], host["ip"])
        if section is not None:
            delete.append(section)
    planned: dict[str, dict] = {}
    for mac, ip, hostname in desired:
        section = _allocate({**data, **planned})
        planned[section] = _body(mac, ip, hostname)
    return delete, planned


def replace(current: list[dict], desired: list[tuple[str, str, str]]) -> bool:
    """Delete the captured old set and recreate the desired set in one inventory."""
    if _same_reservations(current, desired):
        return False
    data = uci.show("dhcp")
    delete, planned = _replacement_plan(current, desired, data)
    for section in delete:
        uci.delete("dhcp", section)
        data.pop(section, None)
    for section, body in planned.items():
        _write_section(section, body, create=True)
        data[section] = body
    return bool(delete or planned)


def rewrite_network_refs(old: str, new: str) -> None:
    for section, body in uci.show("dhcp").items():
        if body.get(".type") != "host":
            continue
        for option in ("interface", "network"):
            original = body.get(option)
            values = uci.as_list(original)
            if old not in values:
                continue
            updated = [new if item == old else item for item in values]
            uci.set_option(
                "dhcp", section, option, updated if isinstance(original, builtins.list) else new
            )
