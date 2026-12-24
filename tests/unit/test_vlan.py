from types import SimpleNamespace

import pytest
from ezui.core.network.logic import (
    _validate_editable_network,
    create_bridge_network,
    create_vlan_network,
    is_ezui_bridge,
    is_ezui_vlan,
    vlan_port_roles,
    vlan_taken,
)
from ezui.core.uci import write


@pytest.fixture(autouse=True)
def _physical_ports(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.network.ports.physical",
        lambda: ["eth0", "eth1", "eth2"],
    )


def _capture_create(monkeypatch, reads=None, firewall=None):
    calls = {}
    snapshots = {
        "network": {"wan": {".type": "interface", "proto": "dhcp", "device": "eth1"}},
        "dhcp": {},
        "firewall": firewall or {},
    }

    def show(config):
        if reads is not None:
            reads.append(config)
        return snapshots[config]

    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda *args: None)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: "")
    monkeypatch.setattr("ezui.core.network.logic._detach_ports", lambda *args: None)
    for module in ("vlan_devices", "bridges", "networks", "pools", "zones", "forwardings"):
        monkeypatch.setattr(
            f"ezui.core.network.logic.{module}.write",
            lambda *args, _module=module, **kwargs: (
                calls.setdefault(_module, []).append((args, kwargs)) or True
            ),
        )
    monkeypatch.setattr(
        "ezui.core.network.logic.zones.write",
        lambda *args, **kwargs: calls.setdefault("zones", []).append((args, kwargs)),
    )
    monkeypatch.setattr(
        "ezui.core.network.logic.rules.write_service",
        lambda *args, **kwargs: calls.setdefault("rules", []).append((args, kwargs)),
    )
    monkeypatch.setattr(
        "ezui.core.network.logic.forwardings.write",
        lambda *args, **kwargs: calls.setdefault("forwardings", []).append((args, kwargs)),
    )
    monkeypatch.setattr("ezui.core.network.logic.tailscale.sync_if_enabled", lambda: None)
    return calls


def test_bridge_creation_composes_typed_writers():
    monkeypatch = pytest.MonkeyPatch()
    try:
        calls = _capture_create(monkeypatch)
        create_bridge_network(
            "lab",
            ports=["eth2"],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=True,
            internet=False,
        )
        assert calls["bridges"][0][1]["ports"] == ["eth2"]
        assert calls["networks"][0][1]["device"] == "br_lab"
        assert calls["pools"][0][1]["enabled"] is True
        assert "forwardings" not in calls

        calls.clear()
        create_bridge_network(
            "lab",
            ports=["eth2"],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=False,
            internet=True,
        )
        assert calls["forwardings"][0][0] == ("lab", "wan")
        assert calls["forwardings"][0][1]["name"] == "EZUI lab to wan"
    finally:
        monkeypatch.undo()


def test_bridge_creation_adds_tailscale_forwardings_when_zone_exists():
    monkeypatch = pytest.MonkeyPatch()
    try:
        firewall = {"ts": {".type": "zone", "name": "tailscale", "network": "tailscale"}}
        calls = _capture_create(monkeypatch, firewall=firewall)
        create_bridge_network(
            "lab",
            ports=["eth2"],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=True,
            internet=False,
        )
        pairs = [args for args, _kwargs in calls["forwardings"]]
        assert ("tailscale", "lab") in pairs
        assert ("lab", "tailscale") in pairs
    finally:
        monkeypatch.undo()


def test_private_network_creation_reads_each_package_once(monkeypatch: pytest.MonkeyPatch):
    reads = []
    _capture_create(monkeypatch, reads)

    create_bridge_network(
        "lab",
        ports=["eth2"],
        ipaddr="10.20.0.1",
        prefix=24,
        dhcp_enabled=True,
        internet=True,
    )

    assert sorted(reads) == ["dhcp", "firewall", "network"]


def test_vlan_creation_without_ports_keeps_vlan_identity():
    monkeypatch = pytest.MonkeyPatch()
    try:
        calls = _capture_create(monkeypatch)
        create_vlan_network(
            "zzvlantest1",
            vlan_id=42,
            untagged=[],
            tagged=[],
            ipaddr="10.77.43.1",
            prefix=24,
            dhcp_enabled=True,
            internet=False,
        )
        assert "vlan_devices" not in calls
        assert calls["bridges"][0][0] == ("br_zzvlantest1",)
        assert calls["bridges"][0][1]["ports"] == []
        assert calls["networks"][0][1]["device"] == "br_zzvlantest1"
        assert calls["networks"][0][1]["vlan_id"] == 42
    finally:
        monkeypatch.undo()


def test_vlan_creation_composes_typed_writers():
    monkeypatch = pytest.MonkeyPatch()
    try:
        calls = _capture_create(monkeypatch)
        create_vlan_network(
            "kids",
            vlan_id=10,
            untagged=["eth2"],
            tagged=["eth0"],
            ipaddr="10.10.0.1",
            prefix=24,
            dhcp_enabled=True,
            internet=False,
        )
        assert calls["vlan_devices"][0][0] == ("eth0.10",)
        assert calls["vlan_devices"][0][1] == {"parent": "eth0", "vlan_id": 10}
        assert calls["bridges"][0][0] == ("br_kids",)
        assert calls["bridges"][0][1]["ports"] == ["eth2", "eth0.10"]
        assert calls["networks"][0][1]["device"] == "br_kids"
        assert calls["networks"][0][1]["vlan_id"] == 10
        assert calls["pools"][0][1]["enabled"] is True
        assert calls["zones"][0][0] == ("kids",)
        assert calls["rules"][0][0] == ("kids",)
        assert calls["rules"][0][1]["name"] == "EZUI kids DNS and DHCP"
        assert "forwardings" not in calls
    finally:
        monkeypatch.undo()


def test_vlan_guards():
    ours = {
        "kids": {
            ".type": "interface",
            "device": "br_kids",
            "ezui_vid": "10",
        },
        "ezui_bd_kids": {
            ".type": "device",
            "type": "bridge",
            "name": "br_kids",
            "ports": ["eth2", "eth0.10"],
        },
        "ezui_vd_kids_eth0": {
            ".type": "device",
            "type": "8021q",
            "ifname": "eth0",
            "vid": "10",
            "name": "eth0.10",
        },
        "lan": {".type": "interface", "device": "br-lan"},
    }
    assert is_ezui_vlan("kids", ours)
    assert not is_ezui_vlan("lan", ours)
    assert not is_ezui_bridge("kids", ours)
    assert vlan_port_roles("kids", ours) == (["eth2"], ["eth0"])
    bridges = {
        "ezui_bd_lab": {".type": "device", "type": "bridge", "name": "br_lab"},
        "lab": {".type": "interface", "device": "br_lab"},
    }
    assert is_ezui_bridge("lab", bridges)
    assert not is_ezui_bridge("lan", bridges)
    assert vlan_taken("lan", ["eth0"], 10, ours, {})
    assert vlan_taken("other", [], 10, ours, {})
    assert vlan_taken(
        "kids",
        ["eth0"],
        10,
        {"cfg": {".type": "device", "type": "8021q", "name": "eth0.10"}},
        {},
    )
    assert not vlan_taken("kids", ["eth0"], 11, {}, {})


def test_private_network_validation_rejects_one_boundary_per_invalid_class(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: "")
    network = {"wan": {".type": "interface", "proto": "dhcp", "device": "eth1"}}
    with pytest.raises(ValueError, match="private"):
        _validate_editable_network(
            "8.8.8.1", "255.255.255.0", 100, 150, "12h", False, network, set()
        )
    with pytest.raises(ValueError, match="at least 1"):
        _validate_editable_network(
            "10.10.0.1", "255.255.255.0", 0, 10, "12h", False, network, set()
        )
    with pytest.raises(ValueError, match="outside the LAN"):
        _validate_editable_network(
            "10.10.0.1", "255.255.255.240", 11, 5, "12h", True, network, set()
        )
    with pytest.raises(ValueError, match="overlaps"):
        _validate_editable_network(
            "10.10.0.1",
            "255.255.255.0",
            100,
            150,
            "12h",
            True,
            {
                "other": {
                    ".type": "interface",
                    "ipaddr": "10.10.0.1",
                    "netmask": "255.255.255.0",
                }
            },
            set(),
        )
    _validate_editable_network(
        "10.10.0.1", "255.255.255.240", 100, 150, "12h", False, network, set()
    )


def _vlan_network(*specs):
    network = {}
    for name, vid, parent, ip in specs:
        network[f"ezui_vd_{name}_{parent}"] = {
            ".type": "device",
            "type": "8021q",
            "ifname": parent,
            "vid": str(vid),
            "name": f"{parent}.{vid}",
        }
        network[f"ezui_bd_{name}"] = {
            ".type": "device",
            "type": "bridge",
            "name": f"br_{name}",
            "ports": [f"{parent}.{vid}"],
        }
        network[name] = {
            ".type": "interface",
            "device": f"br_{name}",
            "ipaddr": ip,
            "netmask": "255.255.255.0",
            "ezui_vid": str(vid),
        }
    return network


def test_vlan_device_ownership_uses_ezui_sections_and_ignores_external_devices():
    network = _vlan_network(
        ("a", 10, "eth0", "10.10.0.1"),
        ("a_b", 20, "eth1", "10.20.0.1"),
    )
    network["external_vlan"] = {
        ".type": "device",
        "type": "8021q",
        "ifname": "eth2",
        "vid": "30",
        "name": "eth2.30",
    }
    network["ezui_bd_a"]["ports"] = ["eth0.10", "eth2.30"]
    assert vlan_port_roles("a", network) == ([], ["eth0"])
    assert vlan_port_roles("a_b", network) == ([], ["eth1"])


def test_vlan_creation_orders_allow_prefixed_sibling_names():
    a_only = _vlan_network(("a", 10, "eth0", "10.10.0.1"))
    assert not vlan_taken("a_b", ["eth1"], 20, a_only, {})
    a_b_only = _vlan_network(("a_b", 20, "eth1", "10.20.0.1"))
    assert not vlan_taken("a", ["eth0"], 10, a_b_only, {})


def test_create_vlan_rejects_overlap_and_wan(monkeypatch: pytest.MonkeyPatch):
    network = {
        "wan": {".type": "interface", "device": "eth1"},
        "lan": {".type": "interface", "device": "br-lan"},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda cfg: network if cfg == "network" else {})
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    with pytest.raises(ValueError, match="both tagged and untagged"):
        create_vlan_network(
            "kids",
            vlan_id=10,
            untagged=["eth0"],
            tagged=["eth0"],
            ipaddr="10.10.0.1",
            prefix=24,
            dhcp_enabled=True,
        )
    with pytest.raises(ValueError, match="WAN port"):
        create_vlan_network(
            "kids",
            vlan_id=10,
            untagged=[],
            tagged=["eth1"],
            ipaddr="10.10.0.1",
            prefix=24,
            dhcp_enabled=True,
        )


def test_bridge_vlan_type_is_allowed():
    with pytest.raises(RuntimeError):
        write("network", "ezui_bv_br_lan_1", "bridge-vlan")
    with pytest.raises(ValueError):
        write("network", "bad-name", "bridge-vlan")
