"""DHCP option-60 vendor-class metadata from the dnsmasq hook."""

from __future__ import annotations

import os
import re
import stat

from ezui import paths
from ezui.core import leases as lease_store

HOOK_PATH = "/usr/lib/ezui/ezui/dhcp_hook.sh"
HINT_DIR = "/tmp/run/dnsmasq"
HINT_PREFIX = "ezui-dhcp-vendor."
_MAX_HINT_BYTES = 256
_MAX_HINT_CHARS = 120
_VALID_HINT = re.compile(r"^[A-Za-z0-9 ._:/+,-]{1,120}$")


def hint_path(mac: str) -> str | None:
    try:
        normalized = lease_store.normalize_mac(mac)
    except ValueError:
        return None
    return f"{HINT_DIR}/{HINT_PREFIX}{normalized.replace(':', '')}"


def read_hint(mac: str) -> str:
    """Bounded sanitized vendor class for one MAC; empty when absent or invalid."""
    relative = hint_path(mac)
    if relative is None:
        return ""
    path = paths.p(relative)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return ""
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = -1
            raw = handle.read(_MAX_HINT_BYTES + 1)
    except OSError:
        return ""
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    if len(raw) > _MAX_HINT_BYTES:
        return ""
    try:
        value = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return ""
    if not _VALID_HINT.fullmatch(value):
        return ""
    return value


def reconcile_hook() -> bool:
    """Install the option-60 hook only when no custom dhcpscript is configured."""
    from ezui.core import application, service_restart, uci

    if not paths.p(HOOK_PATH).is_file():
        return False
    with service_restart.mutation_guard(), uci.transaction(["dhcp"]):
        sections = uci.show("dhcp")
        dnsmasq = [
            (name, body) for name, body in sections.items() if body.get(".type") == "dnsmasq"
        ]
        if not dnsmasq or any("dhcpscript" in body for _name, body in dnsmasq):
            return False
        section, _body = dnsmasq[0]
        uci.set_option("dhcp", section, "dhcpscript", HOOK_PATH)
        uci.commit("dhcp")
    application.apply_command(
        ["/etc/init.d/dnsmasq", "restart"], "DHCP vendor hint hook application"
    )
    return True
