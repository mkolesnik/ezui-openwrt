"""Fixed WAN connection fields."""

from __future__ import annotations

from ezui.core import uci


def get() -> dict:
    return uci.show_section("network", "wan")


def write(
    *,
    proto: str,
    ipaddr: str = "",
    netmask: str = "",
    gateway: str = "",
    dns: tuple[str, ...] | list[str] = (),
    device: str | None = None,
) -> bool:
    body = get()
    if not body:
        raise ValueError("WAN interface is missing")
    changed = False
    if str(body.get("proto") or "") != proto:
        uci.set_option("network", "wan", "proto", proto)
        changed = True
    if proto == "static":
        for option, value in (
            ("ipaddr", ipaddr),
            ("netmask", netmask),
            ("gateway", gateway),
            ("dns", list(dns)),
        ):
            current = body.get(option)
            if uci.as_list(current) != uci.as_list(value):
                uci.set_option("network", "wan", option, value)
                changed = True
    else:
        for option in ("ipaddr", "netmask", "gateway", "dns"):
            if option in body:
                uci.delete("network", "wan", option)
                changed = True
    if device is not None and str(body.get("device") or "") != device:
        uci.set_option("network", "wan", "device", device)
        changed = True
    return changed
