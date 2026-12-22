"""Logical network interface definitions."""

from __future__ import annotations

from ezui.core import uci


def _address_body(ipaddr: str | None, netmask: str | None) -> dict[str, str]:
    return {
        option: str(value)
        for option, value in (("ipaddr", ipaddr), ("netmask", netmask))
        if value is not None
    }


def write(
    name: str,
    *,
    old_name: str | None = None,
    proto: str | None = None,
    device: str | None = None,
    ipaddr: str | None = None,
    netmask: str | None = None,
    vlan_id: str | int | None = None,
    clear_vlan: bool = False,
    ipv6: bool | None = None,
) -> bool:
    source = old_name or name
    body = uci.show_section("network", name)
    if body and body.get(".type") != "interface":
        raise ValueError("network identity is occupied")
    changed = not body
    if source != name:
        uci.rename("network", source, name)
        changed = True
    if not body:
        uci.write("network", name, "interface")
    for option, value in (
        ("proto", proto),
        ("device", device),
        *_address_body(ipaddr, netmask).items(),
    ):
        if value is None:
            continue
        text = str(value)
        if str(body.get(option) or "") != text:
            uci.set_option("network", name, option, text)
            changed = True
    if vlan_id is not None:
        text = str(vlan_id)
        if str(body.get("ezui_vid") or "") != text:
            uci.set_option("network", name, "ezui_vid", text)
            changed = True
    elif clear_vlan and "ezui_vid" in body:
        uci.delete("network", name, "ezui_vid")
        changed = True
    if ipv6 is not None:
        assigned = str(body.get("ip6assign") or "").strip()
        if ipv6:
            if not (assigned.isdigit() and int(assigned) > 0):
                uci.set_option("network", name, "ip6assign", "60")
                changed = True
        elif "ip6assign" in body:
            uci.delete("network", name, "ip6assign")
            changed = True
    return changed


def _vlan_id(name: str, data: dict) -> str:
    body = data.get(name) or {}
    return str(body.get("ezui_vid") or "").strip()


def vlan_id(name: str) -> str:
    return _vlan_id(name, uci.show("network"))


def delete(name: str) -> None:
    uci.delete("network", name)
