"""DHCP lease parsing and randomized-MAC detection."""

import re
from dataclasses import dataclass

from ezui import paths
from ezui.core.run import CommandError, run
from ezui.core.text import has_control

_MAC = re.compile(r"^[0-9a-f]{2}(?::[0-9a-f]{2}){5}$")


@dataclass
class Lease:
    expires: int
    mac: str
    ip: str
    hostname: str | None


def normalize_mac(value: str) -> str:
    raw = str(value or "")
    if has_control(raw):
        raise ValueError("bad MAC address")
    text = raw.strip().lower().replace("-", ":")
    if not _MAC.fullmatch(text):
        raise ValueError("bad MAC address")
    return text


def is_randomized(mac: str) -> bool:
    try:
        text = normalize_mac(mac)
    except ValueError:
        return False
    return text[1] in "26ae"


def parse_leases(text: str) -> list[Lease]:
    found: list[Lease] = []
    for line in text.splitlines()[:5000]:
        if len(line) > 300:
            continue
        parts = line.split()
        if len(parts) < 4 or not parts[0].isdigit():
            continue
        try:
            mac = normalize_mac(parts[1])
        except ValueError:
            continue
        hostname = None if parts[3] == "*" else parts[3].lower()
        found.append(Lease(int(parts[0]), mac, parts[2], hostname))
    return found


def read_leases() -> list[Lease]:
    path = paths.leases()
    if not path.exists():
        return []
    data = path.read_bytes()[: 1024 * 1024]
    return parse_leases(data.decode("utf-8", errors="replace"))


def neighbors() -> list[tuple[str, str]]:
    try:
        text = run(["ip", "neigh", "show"])
    except CommandError:
        return []
    found = []
    for line in text.splitlines():
        if "lladdr" not in line:
            continue
        parts = line.split()
        if len(parts) < 5:
            continue
        ip, mac = parts[0], parts[parts.index("lladdr") + 1]
        try:
            found.append((ip, normalize_mac(mac)))
        except ValueError:
            continue
    return found
