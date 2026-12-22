"""Cast and discovery planning, firewall rules, and helper reconciliation."""

from __future__ import annotations

import socket
import struct
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from ezui.core import discovery


def _firewall(*names: str) -> dict:
    return {name: {".type": "zone", "name": name, "network": name} for name in names}


def _cast_config(monkeypatch, state: dict[str, bool]) -> None:
    monkeypatch.setattr(
        discovery.config_module,
        "load",
        lambda: SimpleNamespace(cast_discovery=state["on"], wan_zone="wan"),
    )


def _network(*pairs: tuple[str, str]) -> dict:
    return {
        name: {".type": "interface", "proto": "static", "device": device, "ipaddr": "10.0.0.1"}
        for name, device in pairs
    }


def test_plan_enabled_reflects_all_non_wan_networks(monkeypatch):
    state = {"on": True}
    _cast_config(monkeypatch, state)
    monkeypatch.setattr(discovery, "_device_exists", lambda device: True)
    network = _network(
        ("lan", "br-lan"),
        ("guest", "br_guest"),
        ("tailscale", "tailscale0"),
        ("wan", "eth1"),
        ("wan6", "eth1"),
        ("loopback", "lo"),
        ("wan_extra", "br_wan_extra"),
    )
    firewall = _firewall("wan", "lan", "guest", "tailscale")
    firewall["wan"]["network"] = ["wan", "wan6", "wan_extra"]

    plan = discovery.plan_for(network, firewall, "wan")

    assert plan.active is True
    assert plan.devices == (("guest", "br_guest"), ("lan", "br-lan"))
    assert plan.mdns_devices == ("br_guest", "br-lan")
    assert plan.relay_groups == ((discovery.SSDP_GROUP, discovery.SSDP_PORT),)

    state["on"] = False
    plan = discovery.plan_for(network, firewall, "wan")
    assert plan.active is False and plan.devices == ()


def test_plan_requires_two_existing_networks(monkeypatch):
    state = {"on": True}
    _cast_config(monkeypatch, state)
    present = {"br-lan"}
    monkeypatch.setattr(discovery, "_device_exists", lambda device: device in present)
    network = _network(("lan", "br-lan"), ("guest", "br_guest"), ("wan", "eth1"))
    firewall = _firewall("wan", "lan", "guest")
    plan = discovery.plan_for(network, firewall, "wan")
    assert plan.active is True
    assert plan.devices == (("lan", "br-lan"),)
    assert plan.mdns_devices == () and plan.relay_groups == ()

    present.add("br_guest")
    plan = discovery.plan_for(network, firewall, "wan")
    assert plan.devices == (("guest", "br_guest"), ("lan", "br-lan"))


def test_plan_large_interface_set_uses_bundled_relay_for_mdns(monkeypatch):
    _cast_config(monkeypatch, {"on": True})
    monkeypatch.setattr(discovery, "_device_exists", lambda device: True)
    pairs = [(f"net{index}", f"br_{index}") for index in range(6)]
    network = _network(*pairs)
    firewall = _firewall(*(f"net{index}" for index in range(6)))
    plan = discovery.plan_for(network, firewall, "wan")
    assert plan.active is True
    assert len(plan.devices) == 6
    assert plan.mdns_devices == ()
    assert set(plan.relay_groups) == {
        (discovery.SSDP_GROUP, discovery.SSDP_PORT),
        (discovery.MDNS_GROUP, discovery.MDNS_PORT),
    }


def _uci_state(monkeypatch, firewall: dict):
    def write(_config, section, type_):
        firewall.setdefault(section, {})[".type"] = type_

    def set_opt(_config, section, option, value):
        firewall[section][option] = value

    def delete(_config, section, option=None):
        if option is None:
            firewall.pop(section, None)
        else:
            firewall[section].pop(option, None)

    def show(_config):
        return {name: dict(body) for name, body in firewall.items()}

    def show_section(_config, section):
        return dict(firewall.get(section, {}))

    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.uci.show_section", show_section)
    monkeypatch.setattr("ezui.core.uci.write", write)
    monkeypatch.setattr("ezui.core.uci.set_option", set_opt)
    monkeypatch.setattr("ezui.core.uci.delete", delete)


def test_sync_firewall_rules_adds_all_zones_and_removes_stale_rules(monkeypatch):
    state = {"on": True}
    _cast_config(monkeypatch, state)
    firewall = _firewall("wan", "lan", "guest", "tailscale")
    firewall["unrelated"] = {".type": "rule", "name": "Keep", "src": "lan", "dest": "wan"}
    firewall["stale"] = {
        ".type": "rule",
        "ezui_type": discovery.EzuiType.DISCOVERY.value,
        "name": "old",
        "src": "oldnet",
    }
    _uci_state(monkeypatch, firewall)

    assert discovery.sync_firewall_rules(firewall, "wan") is True
    assert "stale" not in firewall
    assert firewall["unrelated"]["name"] == "Keep"
    for zone in ("lan", "guest"):
        rule = firewall[f"ezui_cast_{zone}"]
        assert rule[".type"] == "rule"
        assert rule["ezui_type"] == "discovery"
        assert rule["src"] == zone
        assert rule["name"] == f"EZUI {zone} cast and discovery"
        assert rule["proto"] == "udp"
        assert rule["target"] == "ACCEPT"
        assert rule["dest_ip"] == "224.0.0.0/4"
        assert rule["dest_port"] == "5353 1900"
        assert rule["family"] == "ipv4"
    assert "ezui_cast_tailscale" not in firewall
    assert discovery.sync_firewall_rules(firewall, "wan") is False

    state["on"] = False
    assert discovery.sync_firewall_rules(firewall, "wan") is True
    assert "ezui_cast_lan" not in firewall and "ezui_cast_guest" not in firewall
    assert "unrelated" in firewall


def test_sync_writes_mdns_config_and_starts_stops_helper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr(discovery, "_device_exists", lambda device: True)
    monkeypatch.setattr(discovery, "_STARTED", False)
    monkeypatch.setattr(discovery, "_OBSERVED", None)
    monkeypatch.setattr(discovery, "_RELAY", None)
    init = tmp_path / "etc/init.d/mdns-repeater"
    init.parent.mkdir(parents=True)
    init.write_text("#!/bin/sh\n", encoding="utf-8")
    config = tmp_path / "etc/config/mdns_repeater"
    config.parent.mkdir(parents=True)
    config.write_text("", encoding="utf-8")
    mdns = {"main": {".type": "mdns_repeater", "interface": ["br-old"]}}
    state = {"on": True}
    _cast_config(monkeypatch, state)
    firewall = _firewall("wan", "lan", "guest")
    network = _network(("lan", "br-lan"), ("guest", "br_guest"), ("wan", "eth1"))

    def show(config):
        if config == "mdns_repeater":
            return {name: dict(body) for name, body in mdns.items()}
        raise AssertionError(config)

    def set_opt(_config, section, option, value):
        mdns[section][option] = value

    def delete(_config, section, option=None):
        if option is None:
            mdns.pop(section, None)
        else:
            mdns[section].pop(option, None)

    def write(_config, section, type_):
        mdns.setdefault(section, {})[".type"] = type_

    monkeypatch.setattr(discovery.uci, "show", show)
    monkeypatch.setattr(discovery.uci, "set_option", set_opt)
    monkeypatch.setattr(discovery.uci, "delete", delete)
    monkeypatch.setattr(discovery.uci, "write", write)
    monkeypatch.setattr(discovery.uci, "transaction", lambda _configs: nullcontext())
    commits = []
    monkeypatch.setattr(discovery.uci, "commit", lambda config: commits.append(config))
    commands = []
    monkeypatch.setattr(
        discovery.runner, "run", lambda argv, **kwargs: commands.append((argv, kwargs))
    )

    assert discovery.sync(network, firewall, wan_zone="wan") is True
    assert mdns["main"]["interface"] == ["br_guest", "br-lan"]
    assert commands == [
        (["/etc/init.d/mdns-repeater", "enable"], {"timeout": 20}),
        (["/etc/init.d/mdns-repeater", "restart"], {"timeout": 20}),
    ]
    assert commits == ["mdns_repeater"]
    assert discovery.sync(network, firewall, wan_zone="wan") is False
    assert commands == [
        (["/etc/init.d/mdns-repeater", "enable"], {"timeout": 20}),
        (["/etc/init.d/mdns-repeater", "restart"], {"timeout": 20}),
    ]

    state["on"] = False
    commands.clear()
    assert discovery.sync(network, firewall, wan_zone="wan") is True
    assert "interface" not in mdns["main"]
    assert commands == [
        (["/etc/init.d/mdns-repeater", "stop"], {"check": False, "timeout": 20}),
        (["/etc/init.d/mdns-repeater", "disable"], {"check": False, "timeout": 20}),
    ]


def test_set_enabled_persists_config_and_syncs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from ezui import config

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    applied: list[bool] = []
    rules: list[str] = []
    monkeypatch.setattr(discovery, "_sync_rules", lambda: rules.append("rules") or True)
    monkeypatch.setattr(discovery, "sync", lambda *, force=False: applied.append(force) or True)

    assert discovery.set_enabled(True) is True
    assert config.load().cast_discovery is True
    assert rules == ["rules"] and applied == [True]
    assert discovery.set_enabled(True) is False
    assert rules == ["rules"] and applied == [True]
    assert discovery.set_enabled(False) is True
    assert config.load().cast_discovery is False
    assert rules == ["rules", "rules"] and applied == [True, True]


def test_packet_destination_reads_pktinfo():
    payload = struct.pack("=i4s4s", 1, b"\0\0\0\0", socket.inet_aton("239.255.255.250"))
    assert (
        discovery._pkt_destination([(socket.IPPROTO_IP, getattr(socket, "IP_PKTINFO", 8), payload)])
        == "239.255.255.250"
    )
    assert discovery._pkt_destination([]) == ""


def test_setup_installs_mdns_helper_and_keeps_it_off_until_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from ezui import setup
    from ezui.core import adblock
    from ezui.core.run import CommandError

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    init = tmp_path / "etc/init.d/mdns-repeater"
    init.parent.mkdir(parents=True)
    init.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        setup,
        "Path",
        lambda value: init if str(value) == "/etc/init.d/mdns-repeater" else Path(value),
    )
    monkeypatch.setattr(adblock, "sync_wan_target", lambda: None)
    calls = []

    def command(argv, **kwargs):
        calls.append((argv, kwargs))
        if argv[:2] == ["apk", "info"] and argv[-1] in {"mdns-repeater", "openssl-util"}:
            raise CommandError("apk", 1, "not installed")
        return ""

    monkeypatch.setattr(setup, "run", command)
    setup._ensure_apk_packages()

    assert (["apk", "add", "mdns-repeater"], {"timeout": 180}) in calls
    assert (["apk", "add", "openssl-util"], {"timeout": 180}) in calls
    assert (
        ["/etc/init.d/mdns-repeater", "stop"],
        {"check": False},
    ) in calls
    assert (
        ["/etc/init.d/mdns-repeater", "disable"],
        {"check": False},
    ) in calls
