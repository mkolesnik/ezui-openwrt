"""Read-only physical port discovery and link facts."""

from __future__ import annotations

from pathlib import Path

from ezui import paths

_ROOT = "/sys/class/net"
_VIRTUAL_TYPES = {"vlan", "bridge", "veth", "bond", "tun", "tap", "macvlan", "macvtap", "ipvlan"}


def _physical(path: Path) -> bool:
    device = path / "device"
    try:
        resolved = device.resolve(strict=True)
    except OSError:
        return False
    if not (device / "subsystem").exists():
        return False
    virtual = paths.p("/sys/devices/virtual").resolve()
    if resolved.is_relative_to(virtual):
        return False
    try:
        uevent = (path / "uevent").read_text(encoding="utf-8", errors="replace")
    except OSError:
        uevent = ""
    types = {line.split("=", 1)[1] for line in uevent.splitlines() if line.startswith("DEVTYPE=")}
    if types & _VIRTUAL_TYPES:
        return False
    marker = path / "phy80211"
    if marker.exists() or marker.is_symlink() or "ieee80211" in resolved.parts:
        return False
    return True


def physical() -> list[str]:
    root = paths.p(_ROOT)
    if not root.exists():
        return []
    return [path.name for path in sorted(root.iterdir()) if _physical(path)]


def has_link(name: str) -> bool:
    try:
        return paths.p(f"/sys/class/net/{name}/carrier").read_text(encoding="utf-8").strip() == "1"
    except OSError:
        return False
