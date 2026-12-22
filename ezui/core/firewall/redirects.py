"""EZUI-owned port forwards. Expert redirects without the marker stay hidden."""

from __future__ import annotations

from ezui.core import uci
from ezui.core.firewall import rules
from ezui.core.firewall.types import EzuiType


def _list(data: dict) -> dict[str, dict]:
    return {
        name: body
        for name, body in data.items()
        if body.get(".type") == "redirect" and body.get("ezui_type") == EzuiType.FORWARD.value
    }


def list() -> dict[str, dict]:
    return _list(uci.show("firewall"))


def write(
    section: str,
    *,
    name: str,
    src: str,
    dest: str,
    dest_ip: str,
    src_dport: str = "",
    dest_port: str = "",
    proto: str = "tcp",
) -> None:
    display = rules.check_display_name(name)
    body = uci.show_section("firewall", section)
    uci.write("firewall", section, "redirect")
    for option in body:
        if option != ".type":
            uci.delete("firewall", section, option)
    uci.set_option("firewall", section, "ezui_type", EzuiType.FORWARD.value)
    uci.set_option("firewall", section, "name", display)
    uci.set_option("firewall", section, "src", src)
    uci.set_option("firewall", section, "dest", dest)
    uci.set_option("firewall", section, "target", "DNAT")
    for key, value in (
        ("dest_ip", dest_ip),
        ("src_dport", src_dport),
        ("dest_port", dest_port),
        ("proto", proto),
    ):
        text = str(value or "")
        if text:
            uci.set_option("firewall", section, key, text)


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
