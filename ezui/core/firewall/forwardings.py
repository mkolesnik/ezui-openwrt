"""Forwarding sections: one UCI forwarding per source/destination pair."""

from __future__ import annotations

import re
import secrets

from ezui.core import uci
from ezui.core.firewall import rules

_NAME = re.compile(r"^[A-Za-z0-9_]+$")


def forwarding_name(src: str, dest: str) -> str:
    return f"EZUI {src} to {dest}"


def forwarding_section(src: str, dest: str) -> str:
    """Unambiguous UCI identity for one forwarding relationship.

    The source length separates the two names, so underscores inside a name
    cannot be confused with the concatenation boundary.
    """
    src, dest = str(src), str(dest)
    if not _NAME.fullmatch(src) or not _NAME.fullmatch(dest):
        raise ValueError("bad forwarding identity")
    return f"ezui_f_{len(src)}_{src}_{dest}"


def _list(data: dict) -> dict[str, dict]:
    return {name: body for name, body in data.items() if body.get(".type") == "forwarding"}


def list() -> dict[str, dict]:
    return _list(uci.show("firewall"))


def _section_from(data: dict, src: str, dest: str) -> str:
    for section, body in data.items():
        if (
            body.get(".type") == "forwarding"
            and str(body.get("src") or "") == src
            and str(body.get("dest") or "") == dest
        ):
            return section
    section = forwarding_section(src, dest)
    while section in data:
        section = f"ezui_f_{secrets.token_hex(4)}"
    return section


def _plan(data: dict, src: str, dest: str, name: str) -> tuple[str, dict]:
    display = rules.check_display_name(name)
    return _section_from(data, src, dest), {
        ".type": "forwarding",
        "name": display,
        "src": src,
        "dest": dest,
    }


def write(src: str, dest: str, *, name: str) -> None:
    """Replace one forwarding relationship, resolving its section privately."""
    data = uci.show("firewall")
    section, desired = _plan(data, src, dest, name)
    current = data.get(section, {})
    uci.write("firewall", section, "forwarding")
    for option in tuple(current):
        if option != ".type":
            uci.delete("firewall", section, option)
    for option, value in desired.items():
        if option != ".type":
            uci.set_option("firewall", section, option, value)


def update(
    section: str,
    *,
    name: str | None = None,
    src: str | None = None,
    dest: str | None = None,
) -> None:
    if name is not None:
        uci.set_option("firewall", section, "name", rules.check_display_name(name))
    if src is not None:
        uci.set_option("firewall", section, "src", src)
    if dest is not None:
        uci.set_option("firewall", section, "dest", dest)


def delete(section: str) -> None:
    uci.delete("firewall", section)


def _enabled(zone: str, wan: str, data: dict) -> bool:
    if not zone or zone == wan:
        return False
    return any(body.get("src") == zone and body.get("dest") == wan for body in _list(data).values())


def enabled(zone: str, wan: str) -> bool:
    return _enabled(zone, wan, uci.show("firewall"))
