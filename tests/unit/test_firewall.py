import pytest
from ezui.core.firewall import forwardings, redirects, rules, zones
from ezui.core.firewall.forwardings import forwarding_name, forwarding_section
from ezui.core.firewall.logic import (
    _redirect_fields_for,
    _sync_redirects,
    device_rule_fields,
    forwarding_plan,
    global_rule_fields,
    protects_listen,
    sections_referencing,
    zone_rule_fields,
)
from ezui.core.firewall.rules import service_rule_name, validate_rule
from ezui.core.firewall.types import EzuiType


def test_generated_firewall_names_fit_an_nft_comment():
    network = "n" * 12
    assert len(service_rule_name(network).encode()) <= rules.MAX_DISPLAY_BYTES
    assert len(forwarding_name(network, network).encode()) <= rules.MAX_DISPLAY_BYTES
    assert service_rule_name("kids") == "EZUI kids DNS and DHCP"
    assert forwarding_name("kids", "wan") == "EZUI kids to wan"


def test_display_names_use_the_nft_comment_byte_budget():
    assert rules.check_display_name("a" * 122) == "a" * 122
    with pytest.raises(ValueError, match="bad name"):
        rules.check_display_name("a" * 123)
    assert rules.check_display_name("é" * 61) == "é" * 61
    with pytest.raises(ValueError, match="bad name"):
        rules.check_display_name("é" * 62)
    with pytest.raises(ValueError, match="bad name"):
        rules.check_display_name("family\nname")
    with pytest.raises(ValueError, match="bad name"):
        rules.check_display_name("family\x85name")
    with pytest.raises(ValueError, match="bad name"):
        rules.check_display_name("\nfamily")
    with pytest.raises(ValueError, match="bad name"):
        rules.check_name("zone\n")


def test_fit_display_name_truncates_on_a_utf8_boundary():
    fitted = rules.fit_display_name("👨‍👩‍👧‍👦" * 32, prefix="EZUI ", suffix=" block")
    assert fitted.startswith("EZUI ")
    assert fitted.endswith(" block")
    assert len(fitted.encode()) <= rules.MAX_DISPLAY_BYTES
    assert fitted.encode().decode() == fitted


def _owned(kind: str, **extra: str) -> dict:
    return {".type": "rule", "ezui_type": kind, **extra}


def test_forwarding_plan_keeps_one_per_destination():
    sections = {
        "wanward": {".type": "forwarding", "src": "wan", "dest": "lan"},
        "a": {".type": "forwarding", "src": "lan", "dest": "kids"},
        "b": {".type": "forwarding", "src": "lan", "dest": "kids"},
        "c": {".type": "forwarding", "src": "lan", "dest": "wan"},
    }
    delete, add = forwarding_plan(sections, "lan", ["kids", "wan"])
    assert delete == ["b"]
    assert add == []
    assert "wanward" not in delete
    delete, add = forwarding_plan(sections, "lan", ["wan", "wan", "lan"])
    assert set(delete) == {"a", "b"}
    assert add == []
    delete, add = forwarding_plan(sections, "lan", ["wan", "kids", "guest"])
    assert delete == ["b"]
    assert add == ["guest"]


def test_zone_rule_dest_is_router_or_every_device():
    router = zone_rule_fields("wan", {"name": "ping", "target": "ACCEPT", "proto": "icmp"})
    assert "dest" not in router
    every = zone_rule_fields(
        "wan", {"name": "block", "dest": "*", "target": "REJECT", "proto": "tcp"}
    )
    assert every["dest"] == "*"
    assert every["dest_ip"] == ""
    one = zone_rule_fields("lan", {"name": "host", "dest_ip": "10.0.0.5", "target": "REJECT"})
    assert one["dest"] == "*"
    assert one["dest_ip"] == "10.0.0.5"
    with pytest.raises(ValueError):
        zone_rule_fields("lan", {"dest": "wan", "target": "REJECT"})


def test_rule_validation():
    validate_rule({"proto": "tcp", "target": "REJECT", "dest_port": "22 80"})
    validate_rule({"proto": "tcp", "target": "REJECT", "dest_ip": "10.0.0.2"})
    validate_rule({"proto": "tcp udp", "target": "REJECT", "dest_port": "8000-8010"})
    validate_rule({"proto": "tcp", "target": "REJECT", "enabled": True})
    validate_rule({"proto": "tcp", "target": "REJECT", "enabled": False})
    with pytest.raises(ValueError):
        validate_rule({"proto": "sctp", "target": "REJECT"})
    with pytest.raises(ValueError):
        validate_rule({"proto": "tcp", "target": "DROP"})
    with pytest.raises(ValueError):
        validate_rule({"proto": "tcp", "target": "REJECT", "enabled": "yes"})
    with pytest.raises(ValueError):
        validate_rule({"proto": "tcp", "target": "REJECT", "src_ip": "10.0.0.2"})
    with pytest.raises(ValueError):
        validate_rule({"proto": "tcp", "target": "REJECT", "src_ip": "not-an-ip"})
    with pytest.raises(ValueError, match="bad address"):
        validate_rule({"proto": "tcp", "target": "REJECT", "src_ip": "10.0.0.2\n"})


def test_firewall_fields_reject_controls_before_stripping():
    with pytest.raises(ValueError, match="bad zone"):
        global_rule_fields({"name": "wide", "src": "lan\n", "target": "REJECT"})
    with pytest.raises(ValueError, match="bad port"):
        zone_rule_fields("lan", {"name": "bad", "dest_port": "80\n", "target": "ACCEPT"})
    with pytest.raises(ValueError, match="bad protocol"):
        _redirect_fields_for(
            {"name": "forward", "proto": "tcp\n"},
            "wan",
            "lan",
        )
    with pytest.raises(ValueError, match="bad destination address"):
        _redirect_fields_for(
            {"name": "forward", "proto": "tcp", "dest_ip": "10.0.0.2\n"},
            "wan",
            "lan",
        )
    with pytest.raises(ValueError, match="bad device address"):
        device_rule_fields(
            {
                "name": "device",
                "src": "lan",
                "src_ip": "10.0.0.2",
                "src_mac": "02:00:00:00:00:01\n",
                "target": "REJECT",
            },
            None,
        )
    with pytest.raises(ValueError, match="bad device address"):
        validate_rule(
            {
                "proto": "tcp",
                "target": "REJECT",
                "src_mac": "02:00:00:00:00:01\n",
            }
        )
    with pytest.raises(ValueError, match="bad name"):
        _sync_redirects([], "wan\n")


def test_port_list_and_proto():
    filled = zone_rule_fields("lan", {"name": "share", "dest_port": "445, 139", "target": "ACCEPT"})
    assert filled["dest_port"] == "445 139"
    assert filled["proto"] == "tcp udp"
    ranged = zone_rule_fields("lan", {"name": "span", "dest_port": "8000-8010", "target": "REJECT"})
    assert ranged["dest_port"] == "8000-8010"
    assert ranged["proto"] == "tcp udp"
    empty = zone_rule_fields("lan", {"name": "all", "target": "REJECT"})
    assert empty["dest_port"] == ""
    assert empty["proto"] == "tcp udp icmp"
    for bad in ("0", "65536", "10-5", "445,,139", "abc", "   "):
        with pytest.raises(ValueError, match="bad port"):
            zone_rule_fields("lan", {"name": "n", "dest_port": bad, "target": "REJECT"})


def test_device_rule_uses_device_networks_and_a_real_port(monkeypatch):
    writes: list[tuple] = []
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: writes.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: writes.append(("delete", *args)))
    monkeypatch.setattr("ezui.core.uci.write", lambda *args: writes.append(("add", *args)))
    good = {
        "name": "cross",
        "src": "btestnet",
        "dest": "lan",
        "src_ip": "10.77.7.2",
        "dest_ip": "10.0.0.50",
        "dest_port": "59998",
        "target": "REJECT",
    }
    stored = device_rule_fields(good, None)
    assert stored["src"] == "btestnet"
    assert stored["dest"] == "lan"
    assert stored["proto"] == "tcp udp"
    any_side = device_rule_fields(dict(good, dest="", dest_ip=""), None)
    assert any_side["dest"] == "*"
    assert any_side["src"] == "btestnet"
    mac_rule = device_rule_fields(
        {"name": "mac", "src": "btestnet", "dest": "", "src_mac": "02:00:00:00:00:01"},
        None,
    )
    assert mac_rule["src"] == "btestnet"
    assert mac_rule["dest"] == "*"
    assert mac_rule["src_mac"] == ["02:00:00:00:00:01"]
    with pytest.raises(ValueError, match="device network required"):
        device_rule_fields(dict(good, dest=""), None)
    with pytest.raises(ValueError, match="needs a device"):
        device_rule_fields(dict(good, src_ip="", dest_ip=""), None)
    with pytest.raises(ValueError, match="bad port"):
        device_rule_fields(dict(good, dest_port="10-5"), None)
    assert writes == []


def test_global_any_network_is_star(monkeypatch):
    writes: list[tuple] = []
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: writes.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: writes.append(("delete", *args)))
    monkeypatch.setattr("ezui.core.uci.write", lambda *args: writes.append(("add", *args)))
    aimed = global_rule_fields({"name": "wide", "src": "lan", "dest": "", "target": "REJECT"})
    assert aimed["src"] == "lan"
    assert aimed["dest"] == "*"
    both = global_rule_fields({"name": "wide", "src": "", "dest": "", "target": "REJECT"})
    assert both["src"] == "*"
    assert both["dest"] == "*"
    kept = global_rule_fields({"name": "out", "src": "", "dest": "wan", "target": "REJECT"})
    assert kept["dest"] == "wan"
    assert kept["src"] == "*"
    star_src = global_rule_fields({"name": "any", "src": "*", "dest": "wan", "target": "REJECT"})
    assert star_src["src"] == "*"
    assert star_src["dest"] == "wan"
    assert writes == []


def test_rule_write_replaces_the_owned_body(monkeypatch):
    state = {
        "old": {
            ".type": "rule",
            "ezui_type": "rule",
            "name": "old",
            "src": "wan",
            "target": "REJECT",
            "comment": "remove me",
        }
    }

    def write(_config, section, type_):
        state.setdefault(section, {})[".type"] = type_

    def set_opt(_config, section, option, value):
        state[section][option] = value

    def delete(_config, section, option=None):
        if option is None:
            state.pop(section, None)
        else:
            state[section].pop(option, None)

    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda _config, section: dict(state.get(section, {})),
    )
    monkeypatch.setattr("ezui.core.uci.write", write)
    monkeypatch.setattr("ezui.core.uci.set_option", set_opt)
    monkeypatch.setattr("ezui.core.uci.delete", delete)

    rules.write(
        "old",
        name="new",
        ezui_type=EzuiType.RULE,
        src="wan",
        dest="*",
        proto="tcp",
        target="ACCEPT",
        ezui_section="global",
    )
    assert state["old"] == {
        ".type": "rule",
        "ezui_type": "rule",
        "name": "new",
        "src": "wan",
        "dest": "*",
        "proto": "tcp",
        "target": "ACCEPT",
        "ezui_section": "global",
    }


def test_service_rule_write_marks_service(monkeypatch):
    captured = {}
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {})
    monkeypatch.setattr("ezui.core.uci.show_section", lambda *args: {})
    monkeypatch.setattr(
        "ezui.core.firewall.rules.write",
        lambda _section, **fields: captured.update(fields),
    )

    rules.write_service("kids", name="EZUI kids DNS and DHCP")

    assert captured["ezui_type"] == EzuiType.SERVICE
    assert captured["src"] == "kids"
    assert captured["dest_port"] == "53 67"


def test_service_rule_write_uses_a_free_identity_when_occupied(monkeypatch):
    captured = {}
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {})
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda _config, section: (
            {".type": "rule", "name": "stock"} if section == "ezui_r_kids_svc" else {}
        ),
    )
    monkeypatch.setattr(
        "ezui.core.firewall.rules.write",
        lambda section, **fields: captured.update(section=section, **fields),
    )

    rules.write_service("kids", name="EZUI kids DNS and DHCP")

    assert captured["section"] != "ezui_r_kids_svc"
    assert captured["src"] == "kids"


def test_rule_list_filters_by_ezui_type(monkeypatch):
    state = {
        "mine": {".type": "rule", "ezui_type": "rule"},
        "pc": {".type": "rule", "ezui_type": "parental"},
        "stock": {".type": "rule", "name": "Allow-Ping"},
        "redirect": {".type": "redirect", "ezui_type": "forward"},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    assert set(rules.list(EzuiType.RULE)) == {"mine"}
    assert set(rules.list(EzuiType.PARENTAL)) == {"pc"}
    assert set(rules.list(EzuiType.SERVICE)) == set()


def test_forwarding_write_replaces_owned_options(monkeypatch):
    section = forwarding_section("kids", "wan")
    state = {
        section: {
            ".type": "forwarding",
            "name": "old",
            "src": "kids",
            "dest": "wan",
            "enabled": "0",
        }
    }

    def add(_config, name, type_):
        state[name][".type"] = type_

    def set_opt(_config, name, option, value):
        state[name][option] = value

    def delete(_config, name, option=None):
        if option is None:
            state.pop(name, None)
        else:
            state[name].pop(option, None)

    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr("ezui.core.uci.write", add)
    monkeypatch.setattr("ezui.core.uci.set_option", set_opt)
    monkeypatch.setattr("ezui.core.uci.delete", delete)

    forwardings.write("kids", "wan", name="EZUI kids to wan")
    assert state[section] == {
        ".type": "forwarding",
        "name": "EZUI kids to wan",
        "src": "kids",
        "dest": "wan",
    }


def test_forwardings_enabled_requires_the_wan_destination(monkeypatch):
    sections = {
        "a": {".type": "forwarding", "src": "kids", "dest": "wan"},
        "b": {".type": "forwarding", "src": "kids", "dest": "guest"},
        "c": {".type": "rule", "src": "kids", "dest": "wan"},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: sections)
    assert forwardings.enabled("kids", "wan")
    assert not forwardings.enabled("wan", "wan")
    assert not forwardings.enabled("guest", "wan")
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"c": sections["c"]})
    assert not forwardings.enabled("kids", "wan")


def test_firewall_primitive_updates_and_reference_query(monkeypatch):
    state = {
        "z": {
            ".type": "zone",
            "name": "guest",
            "network": "guest",
            "input": "ACCEPT",
            "comment": "remove me",
        },
        "r": {
            ".type": "rule",
            "ezui_type": "rule",
            "name": "old",
            "src": "guest",
            "dest": "wan",
            "target": "REJECT",
        },
        "f": {".type": "forwarding", "name": "old", "src": "guest", "dest": "wan"},
        "d": {
            ".type": "redirect",
            "ezui_type": "forward",
            "name": "forward",
            "src": "wan",
            "dest": "guest",
        },
        "stock": {".type": "redirect", "name": "stock", "src": "wan", "dest": "guest"},
    }

    def write(_config, section, type_):
        state.setdefault(section, {})[".type"] = type_

    def set_opt(_config, section, option, value):
        state[section][option] = value

    def delete(_config, section, option=None):
        if option is None:
            state.pop(section, None)
        else:
            state[section].pop(option, None)

    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda _config, section: dict(state.get(section, {})),
    )
    monkeypatch.setattr("ezui.core.uci.write", write)
    monkeypatch.setattr("ezui.core.uci.set_option", set_opt)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    assert set(sections_referencing("guest", state)) == {"z", "r", "f", "d", "stock"}

    zones.write(
        "guest",
        networks=["kids"],
        input_="REJECT",
        output="ACCEPT",
        forward="REJECT",
    )
    assert state["z"] == {
        ".type": "zone",
        "name": "guest",
        "network": ["kids"],
        "input": "REJECT",
        "output": "ACCEPT",
        "forward": "REJECT",
    }
    zones.update("z", name="renamed", networks=["kids", "guest"], masq=True)
    assert state["z"]["name"] == "renamed"
    assert state["z"]["network"] == ["kids", "guest"]
    assert state["z"]["masq"] == "1"
    assert state["z"]["input"] == "REJECT"

    rules.update("r", name="new", src="visitors")
    assert state["r"]["name"] == "new"
    assert state["r"]["src"] == "visitors"
    assert state["r"]["target"] == "REJECT"

    forwardings.update("f", name="new", src="visitors")
    assert state["f"]["name"] == "new"
    assert state["f"]["src"] == "visitors"
    assert state["f"]["dest"] == "wan"

    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    assert set(redirects.list()) == {"d"}
    redirects.update("d", dest="visitors")
    assert state["d"]["dest"] == "visitors"
    redirects.delete("d")
    assert "d" not in state


def test_zone_write_resolves_identity_and_avoids_an_occupied_key(monkeypatch):
    state = {
        "stock": {".type": "zone", "name": "lan", "network": "lan"},
        "ezui_z_kids": {".type": "zone", "name": "other", "network": "other"},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda _config, section: dict(state.get(section, {})),
    )
    monkeypatch.setattr(
        "ezui.core.uci.write",
        lambda _config, section, type_: state.setdefault(section, {}).update({".type": type_}),
    )
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda _config, section, option, value: state[section].update({option: value}),
    )
    monkeypatch.setattr(
        "ezui.core.uci.delete",
        lambda _config, section, option=None: state[section].pop(option, None),
    )

    zones.write("lan", networks=["lan"])
    assert state["stock"]["network"] == ["lan"]

    zones.write("kids", networks=["kids"])
    assert state["ezui_z_kids"]["name"] == "other"
    assert any(
        body.get(".type") == "zone" and body.get("name") == "kids" for body in state.values()
    )


def test_rule_and_redirect_writers_read_only_the_written_section(monkeypatch):
    monkeypatch.setattr(
        "ezui.core.uci.show", lambda _config: pytest.fail("full firewall package read")
    )
    monkeypatch.setattr("ezui.core.uci.show_section", lambda _config, _section: {})
    monkeypatch.setattr("ezui.core.uci.write", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: None)

    rules.write(
        "r",
        name="rule",
        ezui_type=EzuiType.RULE,
        src="kids",
        dest="*",
        target="REJECT",
        ezui_section="zone",
    )
    redirects.write(
        "d",
        name="forward",
        src="wan",
        dest="kids",
        dest_ip="10.0.0.2",
    )


def test_listen_zone_input_stays_accept():
    assert protects_listen(["lan"], ["lan"], "REJECT")
    assert protects_listen(["lan", "iot"], ["lan"], "REJECT")
    assert not protects_listen(["lan"], ["lan"], "ACCEPT")
    assert not protects_listen(["wan"], ["lan"], "REJECT")


def test_forwarding_section_is_injective_for_underscored_names():
    names = ["a", "a_b", "a__b", "ab", "b_c", "c", "lan", "wan"]
    sections = {forwarding_section(src, dest) for src in names for dest in names}
    assert len(sections) == len(names) ** 2
    assert forwarding_section("a_b", "c") != forwarding_section("a", "b_c")
    assert forwarding_section("a_b", "c").startswith("ezui_f_")
    with pytest.raises(ValueError, match="bad forwarding identity"):
        forwarding_section("a-b", "c")
    with pytest.raises(ValueError, match="bad forwarding identity"):
        forwarding_section("a\n", "c")
