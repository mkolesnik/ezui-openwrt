from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest
from ezui.core.firewall.forwardings import forwarding_section
from ezui.core.firewall.logic import (
    _sync_redirects,
    save_firewall_zone,
    save_rules,
    sync_rules,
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


def _rule(section, name, src="*", dest="*", target="DROP"):
    return {
        "section": section,
        "name": name,
        "src": src,
        "dest": dest,
        "proto": "tcp udp icmp",
        "target": target,
    }


def test_sync_rules_replaces_only_the_selected_category(monkeypatch):
    state = {
        "global_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "global",
            "name": "old",
            "src": "*",
            "dest": "*",
            "proto": "tcp",
            "target": "DROP",
        },
        "device_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "device",
            "name": "device",
            "src": "lan",
            "dest": "*",
            "src_ip": "10.0.0.2",
            "proto": "tcp",
            "target": "DROP",
        },
        "zone_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "name": "zone",
            "src": "kids",
            "dest": "*",
            "proto": "tcp",
            "target": "DROP",
        },
        "stock": {".type": "rule", "name": "Allow-Ping", "src": "wan"},
    }
    _install(monkeypatch, state)

    sync_rules("global", [dict(_rule("global_rule", "new", target="ACCEPT"), enabled=True)])

    assert state["global_rule"]["name"] == "new"
    assert state["global_rule"]["target"] == "ACCEPT"
    assert state["global_rule"]["ezui_section"] == "global"
    assert state["global_rule"]["enabled"] == "1"
    sync_rules("global", [dict(_rule("global_rule", "new", target="ACCEPT"), enabled="")])
    assert "enabled" not in state["global_rule"]
    assert state["device_rule"]["name"] == "device"
    assert state["zone_rule"]["name"] == "zone"
    assert state["stock"]["name"] == "Allow-Ping"

    sync_rules("global", [])
    assert "global_rule" not in state
    assert "device_rule" in state
    assert "zone_rule" in state
    assert "stock" in state


def test_sync_rules_scopes_zone_cards_by_source(monkeypatch):
    state = {
        "kids_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "name": "kids old",
            "src": "kids",
            "dest": "*",
            "proto": "tcp",
            "target": "DROP",
        },
        "guest_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "name": "guest",
            "src": "guest",
            "dest": "*",
            "proto": "tcp",
            "target": "DROP",
        },
    }
    _install(monkeypatch, state)

    sync_rules("zone", [_rule("kids_rule", "kids new", src="kids")], src="kids")

    assert state["kids_rule"]["name"] == "kids new"
    assert state["guest_rule"]["name"] == "guest"

    sync_rules("zone", [], src="kids")
    assert "kids_rule" not in state
    assert "guest_rule" in state


def test_save_rules_runs_real_sync_inside_transaction(monkeypatch):
    active = False

    @contextmanager
    def transaction():
        nonlocal active
        active = True
        try:
            yield SimpleNamespace(changed=True)
        finally:
            active = False

    def list_rules(_kind, _firewall=None):
        assert active
        return {}

    def write(_section, **fields):
        assert active
        assert fields["ezui_section"] == "global"

    monkeypatch.setattr("ezui.core.firewall.logic.firewall_transaction", transaction)
    monkeypatch.setattr("ezui.core.firewall.logic.rules.list", list_rules)
    monkeypatch.setattr("ezui.core.firewall.logic.rules.write", write)

    save_rules(
        "global",
        [{"name": "rule", "src": "*", "dest": "*", "proto": "tcp", "target": "DROP"}],
    )


def test_save_tailscale_zone_syncs_exit_node_setting(monkeypatch):
    state = {
        "z": {
            ".type": "zone",
            "name": "tailscale",
            "network": "tailscale",
            "input": "ACCEPT",
            "output": "ACCEPT",
            "forward": "REJECT",
            "masq": "1",
        },
        "f": {
            ".type": "forwarding",
            "src": "tailscale",
            "dest": "wan",
            "name": "EZUI tailscale to wan",
        },
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )
    monkeypatch.setattr("ezui.core.discovery.sync_firewall_rules", lambda *_a, **_k: False)
    calls = []
    monkeypatch.setattr("ezui.core.tailscale.sync_if_enabled", lambda: calls.append("sync") or None)

    save_firewall_zone("tailscale", "ACCEPT", "ACCEPT", "REJECT", True, internet=False)

    assert calls == ["sync"]
    assert state["z"]["masq"] == "0"
    assert not any(body.get(".type") == "forwarding" for body in state.values())


def test_tailscale_zone_rule_only_save_does_not_sync(monkeypatch):
    state = {
        "z": {
            ".type": "zone",
            "name": "tailscale",
            "network": "tailscale",
            "input": "ACCEPT",
            "output": "ACCEPT",
            "forward": "REJECT",
        },
        "old_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "name": "old",
            "src": "tailscale",
            "dest": "*",
            "proto": "tcp",
            "target": "DROP",
        },
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )
    monkeypatch.setattr("ezui.core.discovery.sync_firewall_rules", lambda *_a, **_k: False)
    calls = []
    monkeypatch.setattr("ezui.core.tailscale.sync_if_enabled", lambda: calls.append("sync") or None)

    assert (
        save_firewall_zone("tailscale", "ACCEPT", "ACCEPT", "REJECT", False, zone_rules=[]) is True
    )
    assert "old_rule" not in state
    assert calls == []


def test_noop_tailscale_zone_save_does_not_sync(monkeypatch):
    state = {
        "z": {
            ".type": "zone",
            "name": "tailscale",
            "network": "tailscale",
            "input": "ACCEPT",
            "output": "ACCEPT",
            "forward": "REJECT",
        },
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )
    monkeypatch.setattr("ezui.core.discovery.sync_firewall_rules", lambda *_a, **_k: False)
    calls = []
    monkeypatch.setattr("ezui.core.tailscale.sync_if_enabled", lambda: calls.append("sync") or None)

    assert save_firewall_zone("tailscale", "ACCEPT", "ACCEPT", "REJECT", False) is False
    assert calls == []


def test_save_firewall_zone_writes_settings_rules_and_redirects(monkeypatch):
    state = {
        "z": {
            ".type": "zone",
            "name": "kids",
            "network": "kids",
            "input": "REJECT",
            "output": "ACCEPT",
            "forward": "REJECT",
            "masq": "0",
        },
        "old_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "name": "old",
            "src": "kids",
            "dest": "*",
            "proto": "tcp",
            "target": "DROP",
        },
        "old_redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "old",
            "src": "wan",
            "dest": "kids",
            "dest_ip": "10.0.0.2",
            "src_dport": "80",
            "dest_port": "80",
            "proto": "tcp",
            "target": "DNAT",
        },
    }
    _install(monkeypatch, state)
    _patch_host_facts(monkeypatch, {"10.0.0.3": "kids"})
    _patch_transaction(monkeypatch)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )

    save_firewall_zone(
        "kids",
        "REJECT",
        "ACCEPT",
        "REJECT",
        False,
        zone_rules=[
            {
                "section": "old_rule",
                "name": "new",
                "src": "kids",
                "proto": "tcp udp icmp",
                "target": "ACCEPT",
                "ezui_section": "zone",
            }
        ],
        redirects=[
            {
                "section": "old_redirect",
                "name": "new",
                "dest_ip": "10.0.0.3",
                "src_dport": "81",
                "dest_port": "81",
                "proto": "tcp",
            }
        ],
        redirect_src="wan",
    )

    assert state["z"]["input"] == "REJECT"
    assert state["z"]["forward"] == "REJECT"
    assert state["z"]["masq"] == "0"
    assert state["old_rule"]["name"] == "new"
    assert state["old_rule"]["target"] == "ACCEPT"
    assert state["old_rule"]["ezui_section"] == "zone"
    assert state["old_redirect"]["name"] == "new"
    assert state["old_redirect"]["dest_ip"] == "10.0.0.3"
    assert state["old_redirect"]["src_dport"] == "81"


def test_save_firewall_zone_refuses_wan_accept_and_unknown_zone(monkeypatch):
    state = {
        "wan": {
            ".type": "zone",
            "name": "wan",
            "network": "wan",
            "input": "REJECT",
            "output": "ACCEPT",
            "forward": "REJECT",
        }
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )

    try:
        save_firewall_zone("wan", "ACCEPT", "ACCEPT", "", False)
    except ValueError as exc:
        assert "WAN input" in str(exc)
    else:
        raise AssertionError("WAN ACCEPT must be refused")
    try:
        save_firewall_zone("missing", "REJECT", "ACCEPT", "", False)
    except ValueError as exc:
        assert "firewall zone" in str(exc)
    else:
        raise AssertionError("unknown zone must be refused")
    assert state["wan"]["input"] == "REJECT"


def test_save_firewall_zone_reach_and_internet_share_forwarding_writer(monkeypatch):
    state = {
        "z": {
            ".type": "zone",
            "name": "kids",
            "network": "kids",
            "input": "REJECT",
            "output": "ACCEPT",
            "forward": "REJECT",
        },
        "kids_guest": {".type": "forwarding", "src": "kids", "dest": "guest"},
    }
    _install(monkeypatch, state)
    _patch_transaction(monkeypatch)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )

    save_firewall_zone("kids", "REJECT", "ACCEPT", "REJECT", False, internet=True)
    wan_section = forwarding_section("kids", "wan")
    assert state[wan_section]["dest"] == "wan"
    assert state["kids_guest"]["dest"] == "guest"

    save_firewall_zone("kids", "REJECT", "ACCEPT", "REJECT", False, reach=["kids2"])
    assert state[wan_section]["dest"] == "wan"
    assert "kids_guest" not in state
    assert state[forwarding_section("kids", "kids2")]["dest"] == "kids2"


def test_save_firewall_zone_runs_mutations_inside_transaction(monkeypatch):
    active = False

    @contextmanager
    def transaction():
        nonlocal active
        active = True
        try:
            yield SimpleNamespace(changed=True)
        finally:
            active = False

    calls: list[tuple[str, bool]] = []

    def apply(*args, **kwargs):
        calls.append(("apply", active))

    def sync(*args, **kwargs):
        calls.append(("sync", active))

    def redirects(*args):
        calls.append(("redirects", active))

    state = {
        "z": {
            ".type": "zone",
            "name": "kids",
            "network": "kids",
            "input": "REJECT",
            "output": "ACCEPT",
            "forward": "REJECT",
        }
    }
    _install(monkeypatch, state)
    monkeypatch.setattr("ezui.core.firewall.logic.firewall_transaction", transaction)
    monkeypatch.setattr("ezui.core.firewall.logic._apply_zone_settings", apply)
    monkeypatch.setattr("ezui.core.firewall.logic.sync_rules", sync)
    monkeypatch.setattr("ezui.core.firewall.logic._sync_redirects", redirects)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )

    save_firewall_zone(
        "kids",
        "REJECT",
        "ACCEPT",
        "REJECT",
        False,
        zone_rules=[],
        redirects=[],
        redirect_src="wan",
    )
    assert calls == [("apply", True), ("sync", True), ("redirects", True)]


def test_sync_redirects_keeps_unchanged_body_and_scopes_source(monkeypatch):
    state = {
        "wan_redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "ssh",
            "src": "wan",
            "dest": "lan",
            "dest_ip": "10.0.0.2",
            "src_dport": "2222",
            "dest_port": "22",
            "proto": "tcp",
            "target": "DNAT",
        },
        "lan_redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "lan",
            "src": "lan",
            "dest": "wan",
            "dest_ip": "10.0.0.3",
            "src_dport": "80",
            "dest_port": "80",
            "proto": "tcp",
            "target": "DNAT",
        },
    }
    _install(monkeypatch, state)
    _patch_host_facts(monkeypatch, {"10.0.0.2": "lan", "10.0.0.3": "lan"})
    before = {name: dict(body) for name, body in state.items()}

    _sync_redirects(
        [
            {
                "section": "wan_redirect",
                "dest_ip": "10.0.0.2",
                "src_dport": "2222",
                "dest_port": "22",
            }
        ],
        "wan",
    )
    assert state == before

    _sync_redirects([], "wan")
    assert "wan_redirect" not in state
    assert "lan_redirect" in state


def test_sync_rules_unchanged_is_noop(monkeypatch):
    state = {
        "global_rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "global",
            "name": "rule",
            "src": "*",
            "dest": "*",
            "proto": "tcp udp icmp",
            "target": "DROP",
        }
    }
    _install(monkeypatch, state)
    monkeypatch.setattr(
        "ezui.core.firewall.logic.rules.write",
        lambda *args, **kwargs: pytest.fail("rewrote an unchanged rule"),
    )
    monkeypatch.setattr(
        "ezui.core.firewall.logic.rules.delete",
        lambda *args, **kwargs: pytest.fail("deleted an unchanged rule"),
    )

    assert sync_rules("global", [_rule("global_rule", "rule")]) is False


def test_sync_redirects_unchanged_is_noop(monkeypatch):
    state = {
        "wan_redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "ssh",
            "src": "wan",
            "dest": "lan",
            "dest_ip": "10.0.0.2",
            "src_dport": "2222",
            "dest_port": "22",
            "proto": "tcp",
            "target": "DNAT",
        }
    }
    _install(monkeypatch, state)
    _patch_host_facts(monkeypatch, {"10.0.0.2": "lan"})
    monkeypatch.setattr(
        "ezui.core.firewall.logic.redirects.write",
        lambda *args, **kwargs: pytest.fail("rewrote an unchanged redirect"),
    )
    monkeypatch.setattr(
        "ezui.core.firewall.logic.redirects.delete",
        lambda *args, **kwargs: pytest.fail("deleted an unchanged redirect"),
    )

    assert (
        _sync_redirects(
            [
                {
                    "section": "wan_redirect",
                    "dest_ip": "10.0.0.2",
                    "src_dport": "2222",
                    "dest_port": "22",
                }
            ],
            "wan",
        )
        is False
    )


def test_sync_redirects_preserves_existing_forward_without_fixed_host_device(monkeypatch):
    state = {
        "wan_redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "management",
            "src": "wan",
            "dest": "lan",
            "dest_ip": "10.99.0.1",
            "src_dport": "22",
            "dest_port": "22",
            "proto": "tcp",
            "target": "DNAT",
        }
    }
    _install(monkeypatch, state)
    _patch_host_facts(monkeypatch, {})
    before = {name: dict(body) for name, body in state.items()}

    assert (
        _sync_redirects(
            [
                {
                    "section": "wan_redirect",
                    "name": "management",
                    "dest_ip": "10.99.0.1",
                    "src_dport": "22",
                    "dest_port": "22",
                    "proto": "tcp",
                }
            ],
            "wan",
        )
        is False
    )
    assert state == before


def test_sync_redirects_rejects_device_without_a_network(monkeypatch):
    state = {
        "wan_redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "ssh",
            "src": "wan",
            "dest": "lan",
            "dest_ip": "10.0.0.2",
            "src_dport": "2222",
            "dest_port": "22",
            "proto": "tcp",
            "target": "DNAT",
        }
    }
    _install(monkeypatch, state)
    _patch_host_facts(monkeypatch, {})
    before = {name: dict(body) for name, body in state.items()}

    with pytest.raises(ValueError, match="select the device again"):
        _sync_redirects(
            [
                {
                    "section": "",
                    "dest_ip": "10.0.0.2",
                    "src_dport": "2222",
                    "dest_port": "22",
                }
            ],
            "wan",
        )

    assert state == before


def test_unchanged_firewall_transaction_skips_application(monkeypatch):
    from ezui.core.firewall import transaction as firewall_transaction_module

    applied = []
    monkeypatch.setattr(
        "ezui.core.uci.transaction",
        lambda _configs: nullcontext(),
    )
    monkeypatch.setattr(
        firewall_transaction_module,
        "run",
        lambda argv: applied.append(argv),
    )
    monkeypatch.setattr(
        "ezui.core.uci.commit",
        lambda config: applied.append(("commit", config)),
    )

    with firewall_transaction_module.firewall_transaction() as change:
        change.changed = False

    assert applied == []


def test_unchanged_firewall_zone_save_is_noop(monkeypatch):
    state = {
        "z": {
            ".type": "zone",
            "name": "kids",
            "network": "kids",
            "input": "REJECT",
            "output": "ACCEPT",
            "forward": "REJECT",
        },
        "rule": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "name": "rule",
            "src": "kids",
            "dest": "*",
            "proto": "tcp udp icmp",
            "target": "DROP",
        },
        "redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "ssh",
            "src": "wan",
            "dest": "kids",
            "dest_ip": "10.0.0.2",
            "src_dport": "2222",
            "dest_port": "22",
            "proto": "tcp",
            "target": "DNAT",
        },
    }
    _install(monkeypatch, state)
    _patch_host_facts(monkeypatch, {"10.0.0.2": "kids"})
    _patch_transaction(monkeypatch)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(wan_zone="wan", listen_interfaces=["lan"]),
    )
    for target in (
        "ezui.core.firewall.logic.zones.update",
        "ezui.core.firewall.logic.rules.write",
        "ezui.core.firewall.logic.rules.delete",
        "ezui.core.firewall.logic.redirects.write",
        "ezui.core.firewall.logic.redirects.delete",
        "ezui.core.firewall.logic.forwardings.write",
        "ezui.core.firewall.logic.forwardings.delete",
    ):
        monkeypatch.setattr(target, lambda *args, **kwargs: pytest.fail(f"wrote {target}"))

    assert (
        save_firewall_zone(
            "kids",
            "REJECT",
            "ACCEPT",
            "REJECT",
            False,
            zone_rules=[_rule("rule", "rule", src="kids")],
            redirects=[
                {
                    "section": "redirect",
                    "dest_ip": "10.0.0.2",
                    "src_dport": "2222",
                    "dest_port": "22",
                }
            ],
            redirect_src="wan",
        )
        is False
    )
