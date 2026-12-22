from pathlib import Path

import pytest
from ezui.core.run import CommandError, run
from ezui.core.uci import first_ipv4, parse_show


def test_run_rejects_bad_argv():
    with pytest.raises(CommandError):
        run("uci show network")  # type: ignore[arg-type]
    with pytest.raises(CommandError):
        run([])
    with pytest.raises(CommandError):
        run(["rm", "-rf", "/"])
    with pytest.raises(CommandError):
        run(["uci", "set", "a\0b"])


def test_parse_show_fixtures():
    text = Path("tests/fixtures/uci_firewall.txt").read_text()
    data = parse_show(text)
    wan = data["cfg03dc81"]
    assert wan[".type"] == "zone"
    assert wan["name"] == "wan"
    assert wan["network"] == ["wan", "wan6"]
    assert wan["masq"] == "1"
    lan_fwd = data["cfg04ad58"]
    assert lan_fwd["src"] == "lan"
    assert lan_fwd["dest"] == "wan"


def test_parse_network_and_dhcp():
    network = parse_show(Path("tests/fixtures/uci_network.txt").read_text())
    assert network["lan"]["ipaddr"] == "10.0.0.1"
    assert network["loopback"]["ipaddr"] == "127.0.0.1/8"
    assert network["cfg030f15"][".type"] == "device"
    dhcp = parse_show(Path("tests/fixtures/uci_dhcp.txt").read_text())
    assert dhcp["lan"]["start"] == "100"
    assert dhcp["lan"]["ra_flags"] == ["managed-config", "other-config"]


def test_first_ipv4_forms():
    assert first_ipv4("10.0.0.1") == "10.0.0.1"
    assert first_ipv4("192.168.1.1/24") == "192.168.1.1"
    assert first_ipv4(["not-an-ip", "10.0.0.1/16"]) == "10.0.0.1"
    assert first_ipv4("fdd2::1") is None
    assert first_ipv4(None) is None


def test_show_section_treats_a_missing_section_as_empty(monkeypatch):
    from ezui.core import uci

    def missing(argv):
        raise CommandError("uci", 1, "uci: Entry not found")

    monkeypatch.setattr(uci, "run", missing)
    assert uci.show_section("firewall", "missing") == {}
