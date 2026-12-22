from pathlib import Path

import pytest
from ezui.core.network import ports


def _attach(
    root: Path, name: str, target: str, *, wireless: bool = False, device_type: str = ""
) -> None:
    path = root / "sys/class/net" / name
    path.mkdir(parents=True)
    device = root / target
    device.mkdir(parents=True, exist_ok=True)
    (device / "subsystem").mkdir(exist_ok=True)
    (path / "device").symlink_to(device, target_is_directory=True)
    if wireless:
        (path / "phy80211").mkdir()
    if device_type:
        (path / "uevent").write_text(f"DEVTYPE={device_type}\n", encoding="utf-8")


def test_physical_ports_follow_sysfs_device_class(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _attach(tmp_path, "eth0", "sys/devices/pci0000:00/0000:00:01.0/virtio0")
    _attach(tmp_path, "lan1", "sys/devices/platform/mdio_bus/switch0")
    _attach(tmp_path, "wlan0", "sys/devices/pci0000:00/0000:00:02.0/net/wlan0", wireless=True)
    _attach(tmp_path, "wlan1", "sys/devices/pci0000:00/0000:00:02.1/net/wlan1")
    (tmp_path / "sys/class/net/wlan1/phy80211").symlink_to(tmp_path / "missing")
    _attach(
        tmp_path,
        "eth0.10",
        "sys/devices/pci0000:00/0000:00:01.0/virtio0",
        device_type="vlan",
    )
    for name in ("lo", "br-lan", "veth0"):
        (tmp_path / "sys/class/net" / name).mkdir(parents=True, exist_ok=True)

    virtual = tmp_path / "sys/devices/virtual/net/ezui-br/device"
    virtual.mkdir(parents=True)
    (virtual / "subsystem").mkdir()
    (tmp_path / "sys/class/net/ezui-br").mkdir()
    (tmp_path / "sys/class/net/ezui-br/device").symlink_to(virtual, target_is_directory=True)

    assert ports.physical() == ["eth0", "lan1"]
