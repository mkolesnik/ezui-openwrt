import ipaddress

import pytest
from ezui.core import iot, probes

LAN = (
    "lan",
    "br-lan",
    ipaddress.IPv4Network("10.0.0.0/24"),
    ipaddress.IPv4Address("10.0.0.1"),
)


@pytest.fixture(autouse=True)
def clean_probe_cache(monkeypatch):
    monkeypatch.setattr(probes, "_CACHE", {})
    monkeypatch.setattr(probes, "_IFACES", {})
    monkeypatch.setattr(probes, "_SSDP_CACHE", {})
    probes._WAKE.clear()


def _quiet(monkeypatch):
    monkeypatch.setattr(iot, "mdns_lookup", lambda _ip: iot.MdnsResult())
    monkeypatch.setattr(iot, "open_ports", lambda _ip: ())
    monkeypatch.setattr(iot, "http_app_name", lambda _ip: ("", False))
    monkeypatch.setattr(iot, "ssdp_sweep", lambda _dev, _ip: {})


def test_probe_cache_probes_all_devices_and_stores_facts(monkeypatch):
    _quiet(monkeypatch)
    calls = []

    def fake_mdns(ip):
        calls.append(ip)
        if ip == "10.0.0.30":
            return iot.MdnsResult(hosts=("shellyplus1",), answered=True)
        if ip == "10.0.0.31":
            return iot.MdnsResult(
                services=("_googlecast._tcp",),
                hosts=("00000000-0000-4000-8000-000000000031",),
                cast_name="LivingRoom",
                answered=True,
            )
        return iot.MdnsResult(answered=True)

    monkeypatch.setattr(iot, "mdns_lookup", fake_mdns)
    monkeypatch.setattr(iot, "open_ports", lambda ip: (554,) if ip == "10.0.0.30" else ())
    monkeypatch.setattr(
        iot, "http_app_name", lambda ip: ("OPL", True) if ip == "10.0.0.32" else ("", False)
    )
    rows = {
        "84:00:ec:00:00:30": {"ip": "10.0.0.30", "hostname": "", "iface": "lan"},
        "40:24:b2:00:00:01": {"ip": "10.0.0.31", "hostname": "", "iface": "lan"},
        "02:42:c0:a8:00:62": {"ip": "10.0.0.32", "hostname": "", "iface": "lan"},
    }
    probes.sync(rows, [LAN], now=0)
    probed = 0
    while probes.probe_due(0):
        probed += 1
    assert probed == 3
    assert set(calls) == {"10.0.0.30", "10.0.0.31", "10.0.0.32"}
    assert probes.facts("84:00:ec:00:00:30", "10.0.0.30", "lan") == probes.Facts(
        mdns_host="shellyplus1", ports=(554,)
    )
    assert probes.facts("40:24:b2:00:00:01", "10.0.0.31", "lan").cast_name == "LivingRoom"
    assert probes.facts("02:42:c0:a8:00:62", "10.0.0.32", "lan").app_name == "OPL"
    assert probes.probe_due(0) is False


def test_probe_cache_retries_with_backoff_and_invalidation_resets(monkeypatch):
    _quiet(monkeypatch)
    calls = []

    def unresponsive(ip):
        calls.append(ip)
        return iot.MdnsResult()

    monkeypatch.setattr(iot, "mdns_lookup", unresponsive)
    rows = {"00:11:22:33:44:30": {"ip": "10.0.0.30", "hostname": "", "iface": "lan"}}
    probes.sync(rows, [], now=0)
    assert probes.probe_due(0) is True
    assert calls == ["10.0.0.30"]
    assert probes.probe_due(60) is False
    assert probes.probe_due(120) is True
    assert calls == ["10.0.0.30", "10.0.0.30"]

    def responsive(ip):
        calls.append(ip)
        if ip == "10.0.0.30":
            return iot.MdnsResult(hosts=("shellyplus1",), answered=True)
        return iot.MdnsResult()

    monkeypatch.setattr(iot, "mdns_lookup", responsive)
    assert probes.probe_due(359) is False
    assert probes.probe_due(360) is True
    assert probes.facts("00:11:22:33:44:30", "10.0.0.30", "lan").mdns_host == "shellyplus1"
    assert probes.probe_due(419) is False
    assert probes.probe_due(420) is True

    rows["00:11:22:33:44:30"] = {"ip": "10.0.0.31", "hostname": "", "iface": "lan"}
    probes.sync(rows, [], now=421)
    assert probes.facts("00:11:22:33:44:30", "10.0.0.30", "lan") == probes.Facts()
    assert probes.probe_due(421) is True
    assert calls[-1] == "10.0.0.31"
    assert probes.facts("00:11:22:33:44:30", "10.0.0.31", "lan") == probes.Facts()


def test_probe_cache_reuses_ssdp_sweep_per_network(monkeypatch):
    _quiet(monkeypatch)
    sweeps = []

    def fake_sweep(dev, source_ip):
        sweeps.append((dev, source_ip))
        return {"10.0.0.10": ("roku:ecp",)}

    monkeypatch.setattr(iot, "ssdp_sweep", fake_sweep)
    monkeypatch.setattr(iot, "mdns_lookup", lambda _ip: iot.MdnsResult(answered=True))
    rows = {
        "00:11:22:33:44:10": {"ip": "10.0.0.10", "hostname": "", "iface": "lan"},
        "00:11:22:33:44:11": {"ip": "10.0.0.11", "hostname": "", "iface": "lan"},
    }
    probes.sync(rows, [LAN], now=0)
    assert probes.probe_due(0) is True
    assert probes.probe_due(0) is True
    assert sweeps == [("br-lan", "10.0.0.1")]
    assert probes.facts("00:11:22:33:44:10", "10.0.0.10", "lan").ssdp == ("roku:ecp",)
    assert probes.facts("00:11:22:33:44:11", "10.0.0.11", "lan").ssdp == ()

    assert probes.probe_due(60) is True
    assert probes.probe_due(60) is True
    assert sweeps == [("br-lan", "10.0.0.1"), ("br-lan", "10.0.0.1")]


def test_probe_cache_discards_result_if_key_invalidated_during_probe(monkeypatch):
    _quiet(monkeypatch)

    def invalidating_mdns(_ip):
        probes.sync({}, [], now=5)
        return iot.MdnsResult(hosts=("stale",), answered=True)

    monkeypatch.setattr(iot, "mdns_lookup", invalidating_mdns)
    rows = {"00:11:22:33:44:30": {"ip": "10.0.0.30", "hostname": "", "iface": "lan"}}
    probes.sync(rows, [], now=0)
    assert probes.probe_due(0) is True
    assert probes.facts("00:11:22:33:44:30", "10.0.0.30", "lan") == probes.Facts()
