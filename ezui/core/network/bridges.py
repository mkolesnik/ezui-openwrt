"""Bridge device sections and membership."""

from __future__ import annotations

import builtins
import secrets

from ezui.core import uci
from ezui.core.network import ports


def _find(name: str) -> tuple[str, dict] | None:
    for section, body in uci.show("network").items():
        if (
            body.get(".type") == "device"
            and body.get("type") == "bridge"
            and body.get("name") == name
        ):
            return section, body
    return None


def get(name: str) -> dict:
    found = _find(name)
    return found[1] if found else {}


def _first_token(value) -> str:
    if isinstance(value, builtins.list):
        value = value[0] if value else ""
    parts = str(value or "").split()
    return parts[0] if parts else ""


def _members(device: str | list | None, data: dict) -> list[str]:
    device = _first_token(device)
    if not device:
        return []
    available = set(ports.physical())
    for body in data.values():
        if body.get(".type") != "device" or body.get("name") != device:
            continue
        if body.get("type") == "8021q":
            parent = _first_token(body.get("ifname"))
            return [parent] if parent and parent in available else []
        if body.get("type") == "bridge":
            found: list[str] = []
            for raw in uci.as_list(body.get("ports")):
                base = str(raw).split(":", 1)[0].split("@", 1)[0]
                if base and base in available and base not in found:
                    found.append(base)
            return found
    if device in available:
        return [device]
    return []


def members(device: str | list | None) -> list[str]:
    return _members(device, uci.show("network"))


def write(name: str, *, old_name: str | None = None, ports: list[str] | None = None) -> bool:
    source = old_name or name
    found = _find(source)
    changed = found is None
    if found is None:
        section = "ezui_bd_" + name.removeprefix("br_")
        while uci.show_section("network", section):
            section = "ezui_bd_" + secrets.token_hex(4)
        uci.write("network", section, "device")
        body = {}
    else:
        section, body = found
    if body.get("type") != "bridge":
        uci.set_option("network", section, "type", "bridge")
        changed = True
    if str(body.get("name") or "") != name:
        uci.set_option("network", section, "name", name)
        changed = True
    if ports is not None and uci.as_list(body.get("ports")) != builtins.list(ports):
        uci.set_option("network", section, "ports", builtins.list(ports))
        changed = True
    return changed


def delete(name: str) -> None:
    found = _find(name)
    if found is not None:
        uci.delete("network", found[0])
