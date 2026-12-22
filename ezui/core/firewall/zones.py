"""Firewall zone sections and membership queries."""

from __future__ import annotations

import secrets

from ezui.core import uci


def _networks(zone: str, data: dict) -> set[str]:
    names: set[str] = set()
    for section in data.values():
        if section.get(".type") == "zone" and section.get("name") == zone:
            names.update(uci.as_list(section.get("network")))
    return names


def networks(zone: str) -> set[str]:
    """Logical networks that belong to a firewall zone."""
    return _networks(zone, uci.show("firewall"))


def find(zone_id: str) -> tuple[str, dict]:
    """Resolve the single supported zone for one canonical network ID."""
    matches = [
        (section, body)
        for section, body in uci.show("firewall").items()
        if body.get(".type") == "zone" and body.get("name") == zone_id
    ]
    if not matches:
        raise ValueError("unknown firewall zone")
    if len(matches) != 1:
        raise ValueError("firewall zone identity is ambiguous")
    return matches[0]


def _section(zone_id: str) -> str:
    for section, body in uci.show("firewall").items():
        if body.get(".type") == "zone" and body.get("name") == zone_id:
            return section
    section = f"ezui_z_{zone_id}"
    while uci.show_section("firewall", section):
        section = f"ezui_z_{zone_id}_{secrets.token_hex(3)}"
    return section


def write(
    zone_id: str,
    *,
    networks: str | list[str],
    input_: str = "REJECT",
    output: str = "ACCEPT",
    forward: str = "REJECT",
    masq: bool | None = None,
) -> None:
    section = _section(zone_id)
    body = uci.show_section("firewall", section)
    uci.write("firewall", section, "zone")
    for option in body:
        if option != ".type":
            uci.delete("firewall", section, option)
    uci.set_option("firewall", section, "name", zone_id)
    uci.set_option("firewall", section, "network", uci.as_list(networks))
    uci.set_option("firewall", section, "input", input_)
    uci.set_option("firewall", section, "output", output)
    uci.set_option("firewall", section, "forward", forward)
    if masq is not None:
        uci.set_option("firewall", section, "masq", "1" if masq else "0")


def update(
    section: str,
    *,
    name: str | None = None,
    networks: str | list[str] | None = None,
    input_: str | None = None,
    output: str | None = None,
    forward: str | None = None,
    masq: bool | None = None,
) -> None:
    if name is not None:
        uci.set_option("firewall", section, "name", name)
    if networks is not None:
        uci.set_option("firewall", section, "network", uci.as_list(networks))
    if input_ is not None:
        uci.set_option("firewall", section, "input", input_)
    if output is not None:
        uci.set_option("firewall", section, "output", output)
    if forward is not None:
        uci.set_option("firewall", section, "forward", forward)
    if masq is not None:
        uci.set_option("firewall", section, "masq", "1" if masq else "0")


def delete(section: str) -> None:
    uci.delete("firewall", section)
