from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from ezui.core.firewall.forwardings import forwarding_section
from ezui.core.firewall.logic import (
    save_forward_add,
    save_forward_delete,
    save_forward_protocol,
    save_forward_update,
    save_rule_add,
    save_rule_allow,
    save_rule_delete,
    save_rule_update,
    save_zone_masq,
    save_zone_policy,
    save_zone_reach,
)


def _install(monkeypatch, state):
    def write(_config, section, type_):
        state.setdefault(section, {})[".type"] = type_

    def set_opt(_config, section, option, value):
        state[section][option] = value

    def delete(_config, section, option=None):
        if option is None:
            state.pop(section, None)
        else:
            state[section].pop(option, None)

    def show(_config):
        return {name: dict(body) for name, body in state.items()}

    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda _config, section: dict(state.get(section, {})),
    )
    monkeypatch.setattr("ezui.core.uci.write", write)
    monkeypatch.setattr("ezui.core.uci.set_option", set_opt)
    monkeypatch.setattr("ezui.core.uci.delete", delete)


def _patch_host_facts(monkeypatch, mapping):
    monkeypatch.setattr(
        "ezui.core.network.logic.host_facts",
        lambda: [{"ip": ip, "network": zone} for ip, zone in mapping.items()],
    )


def _patch_transaction(monkeypatch):
    @contextmanager
    def transaction():
        yield SimpleNamespace(changed=True)

    monkeypatch.setattr("ezui.core.firewall.logic.firewall_transaction", transaction)


def _config(monkeypatch, *, wan="wan", listen=("lan",)):
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone=wan, listen_interfaces=list(listen)),
    )
    monkeypatch.setattr("ezui.core.discovery.sync_firewall_rules", lambda *_a, **_k: False)
    monkeypatch.setattr("ezui.core.discovery.sync", lambda *_a, **_k: False)


def _zone(name="kids", **extra):
    return {
        ".type": "zone",
        "name": name,
        "network": name,
        "input": "REJECT",
        "output": "ACCEPT",
        "forward": "REJECT",
        **extra,
    }


def _rule(section, name, *, src="*", dest="*", target="REJECT", **extra):
    return {
        ".type": "rule",
        "ezui_type": "rule",
        "ezui_section": "global",
        "name": name,
        "src": src,
        "dest": dest,
        "proto": "tcp udp icmp",
        "target": target,
        **extra,
    }


def _forward(section="fwd", **extra):
    return {
        ".type": "redirect",
        "ezui_type": "forward",
        "name": "web",
        "src": "wan",
        "dest": "kids",
        "dest_ip": "10.0.0.2",
        "src_dport": "80",
        "dest_port": "8080",
        "proto": "tcp",
        "target": "DNAT",
        **extra,
    }


def test_zone_policy_protects_listener_and_updates_explicit_value(monkeypatch):
    state = {"lan_z": _zone("lan", network="lan", input="ACCEPT")}
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    _config(monkeypatch)

    with pytest.raises(ValueError, match="EZUI"):
        save_zone_policy("lan", "input", "REJECT")
    assert state["lan_z"]["input"] == "ACCEPT"

    assert save_zone_policy("lan", "output", "REJECT") is True
    assert state["lan_z"]["output"] == "REJECT"
    assert save_zone_policy("lan", "output", "REJECT") is False
    with pytest.raises(ValueError, match="firewall zone"):
        save_zone_policy("missing", "input", "REJECT")


def test_zone_masq_tailscale_is_forced_off_and_syncs(monkeypatch):
    state = {
        "z": _zone("tailscale", network="tailscale", masq="1"),
        "f": {".type": "forwarding", "src": "tailscale", "dest": "wan"},
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    _config(monkeypatch)
    calls = []
    monkeypatch.setattr("ezui.core.tailscale.sync_if_enabled", lambda: calls.append("sync"))

    assert save_zone_masq("tailscale", True) is True
    assert state["z"]["masq"] == "0"
    assert calls == ["sync"]
    calls.clear()
    assert save_zone_masq("tailscale", True) is False
    assert calls == []


def test_zone_reach_changes_one_forwarding_and_preserves_others(monkeypatch):
    state = {
        "z": _zone("kids"),
        "w": _zone("wan", network="wan"),
        "g": _zone("guest"),
        "kids_guest": {".type": "forwarding", "src": "kids", "dest": "guest"},
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    _config(monkeypatch)

    assert save_zone_reach("kids", "wan", True) is True
    wan_section = forwarding_section("kids", "wan")
    assert state[wan_section]["dest"] == "wan"
    assert state["kids_guest"]["dest"] == "guest"
    assert save_zone_reach("kids", "wan", True) is False

    assert save_zone_reach("kids", "guest", False) is True
    assert "kids_guest" not in state
    assert state[wan_section]["dest"] == "wan"
    with pytest.raises(ValueError, match="WAN zone"):
        save_zone_reach("wan", "kids", True)


def test_rule_add_update_allow_delete_is_scoped_and_idempotent(monkeypatch):
    state = {
        "z": _zone("kids"),
        "stock": {".type": "rule", "name": "Allow-Ping", "src": "wan"},
        "other": _rule("other", "other", ezui_section="zone", src="guest"),
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    _config(monkeypatch)

    assert save_rule_add(
        "zone",
        {"name": "kids allow", "dest": "*", "dest_port": "443", "target": "ACCEPT"},
        src_zone="kids",
    )
    added = next(name for name in state if name.startswith("ezui_rule_"))
    assert state[added]["ezui_section"] == "zone"
    assert state[added]["src"] == "kids"
    assert state[added]["target"] == "ACCEPT"
    assert state[added]["dest"] == "*"
    assert state["stock"]["name"] == "Allow-Ping"

    with pytest.raises(ValueError, match="unknown firewall rule"):
        save_rule_update("other", "zone", {"name": "x", "target": "ACCEPT"}, src_zone="kids")

    assert save_rule_update(
        added,
        "zone",
        {
            "name": "renamed",
            "dest": "*",
            "dest_ip": "10.0.0.5",
            "dest_port": "",
            "target": "REJECT",
        },
        src_zone="kids",
    )
    assert state[added]["name"] == "renamed"
    assert state[added]["dest"] == "*"
    assert state[added]["dest_ip"] == "10.0.0.5"
    assert (
        save_rule_update(
            added,
            "zone",
            {
                "name": "renamed",
                "dest": "*",
                "dest_ip": "10.0.0.5",
                "dest_port": "",
                "target": "REJECT",
            },
            src_zone="kids",
        )
        is False
    )

    assert save_rule_allow(added, "ACCEPT", kind="zone", src_zone="kids") is True
    assert state[added]["target"] == "ACCEPT"
    assert save_rule_allow(added, "ACCEPT", kind="zone", src_zone="kids") is False

    assert save_rule_delete(added, kind="zone", src_zone="kids") is True
    assert added not in state
    assert save_rule_delete(added, kind="zone", src_zone="kids") is False
    assert "other" in state and "stock" in state


def test_wan_zone_rule_any_destination_is_global_marker(monkeypatch):
    state = {"z": _zone("wan", network="wan")}
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    _config(monkeypatch)

    save_rule_add(
        "zone",
        {"name": "wan any", "dest": "*", "dest_port": "53", "target": "REJECT"},
        src_zone="wan",
    )
    added = next(name for name in state if name.startswith("ezui_rule_"))
    assert state[added]["ezui_section"] == "global"


def test_forward_add_update_protocol_delete_and_preserves_missing_device(monkeypatch):
    state = {
        "z": _zone("kids"),
        "fwd": _forward(),
        "stock": {".type": "redirect", "name": "expert", "src": "wan", "dest": "lan"},
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    _config(monkeypatch)
    _patch_host_facts(monkeypatch, {"10.0.0.3": "kids"})

    assert save_forward_add(
        {
            "name": "ssh",
            "dest_ip": "10.0.0.3",
            "src_dport": "2222",
            "dest_port": "22",
            "proto": "tcp",
        }
    )
    added = next(name for name in state if name.startswith("ezui_redir_"))
    assert state[added]["src"] == "wan"
    assert state[added]["dest"] == "kids"
    assert state[added]["dest_ip"] == "10.0.0.3"
    assert state["stock"]["name"] == "expert"

    with pytest.raises(ValueError, match="device network"):
        save_forward_add(
            {
                "name": "ghost",
                "dest_ip": "10.9.9.9",
                "src_dport": "80",
                "dest_port": "80",
                "proto": "tcp",
            }
        )

    assert save_forward_protocol("fwd", "tcp udp") is True
    assert state["fwd"]["proto"] == "tcp udp"
    assert save_forward_protocol("fwd", "tcp udp") is False
    with pytest.raises(ValueError, match="bad protocol"):
        save_forward_protocol("fwd", "")
    state["fwd"]["target"] = "SNAT"
    assert save_forward_protocol("fwd", "tcp udp") is True
    assert state["fwd"]["target"] == "DNAT"
    assert save_forward_protocol("fwd", "tcp udp") is False

    # An existing forward whose device is no longer in inventory can still be updated in place.
    state["fwd"]["dest_ip"] = "10.200.0.9"
    assert save_forward_update(
        "fwd",
        {
            "name": "web2",
            "dest_ip": "10.200.0.9",
            "src_dport": "80",
            "dest_port": "8081",
            "proto": "tcp",
        },
    )
    assert state["fwd"]["name"] == "web2"
    assert state["fwd"]["dest_port"] == "8081"

    assert save_forward_delete(added) is True
    assert added not in state
    assert save_forward_delete(added) is False
    assert "stock" in state
