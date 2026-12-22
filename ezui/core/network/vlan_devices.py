"""802.1Q device sections."""

from __future__ import annotations

import secrets

from ezui.core import uci


def _find(name: str) -> tuple[str, dict] | None:
    for section, body in uci.show("network").items():
        if (
            body.get(".type") == "device"
            and body.get("type") == "8021q"
            and body.get("name") == name
        ):
            return section, body
    return None


def write(name: str, *, parent: str, vlan_id: int) -> bool:
    found = _find(name)
    changed = found is None
    if found is None:
        section = "ezui_vd_" + name.replace(".", "_")
        if uci.show_section("network", section):
            section = "ezui_vd_" + secrets.token_hex(4)
        uci.write("network", section, "device")
        body = {}
    else:
        section, body = found
    for option, value in (
        ("type", "8021q"),
        ("ifname", parent),
        ("vid", str(vlan_id)),
        ("name", name),
    ):
        if str(body.get(option) or "") != value:
            uci.set_option("network", section, option, value)
            changed = True
    return changed


def delete(name: str) -> None:
    found = _find(name)
    if found is not None:
        uci.delete("network", found[0])
