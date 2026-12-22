"""Shared device facts."""

import ipaddress
import json
from pathlib import Path

import pytest
from ezui.core.devices import list_devices, pinned_ips
from ezui.core.leases import Lease


def test_rows_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.devices.lease_store.read_leases", lambda: [])
    monkeypatch.setattr(
        "ezui.core.uci.show", lambda _cfg: pytest.fail("device facts must not read UCI")
    )
    assert list_devices() == []


def test_pinned_ips_reads_host_reservations(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _cfg: {
            "reserved": {".type": "host", "ip": "10.0.0.5", "mac": "aa:bb:cc:dd:ee:ff"},
            "no_ip": {".type": "host", "mac": "aa:bb:cc:dd:ee:01"},
            "pool": {".type": "dhcp", "interface": "lan"},
        },
    )
    assert pinned_ips() == {"10.0.0.5"}


def test_device_facts_do_not_include_pin_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    cache = tmp_path / "tmp" / "ezui-seen.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "aa:bb:cc:dd:ee:ff": {
                    "ip": "10.0.0.5",
                    "hostname": "phone",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                    "managed": True,
                    "down_bps": 1200,
                    "up_bps": 0,
                },
                "84:00:ec:00:00:72": {
                    "ip": "10.50.0.72",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": False,
                    "managed": False,
                },
                "24:5a:4c:00:00:09": {
                    "ip": "10.0.0.9",
                    "hostname": "ap",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
                "aa:bb:cc:dd:ee:01": {
                    "ip": "192.168.0.20",
                    "last_seen": 9999999999,
                    "iface": "wan",
                    "in_range": True,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "ezui.core.devices.lease_store.read_leases",
        lambda: [Lease(1, "aa:bb:cc:dd:ee:ff", "10.0.0.5", "phone")],
    )
    monkeypatch.setattr("ezui.core.devices.hosts.list", lambda: [])
    rows = {row["mac"]: row for row in list_devices()}
    assert set(rows) == {"aa:bb:cc:dd:ee:ff", "84:00:ec:00:00:72", "24:5a:4c:00:00:09"}
    assert rows["aa:bb:cc:dd:ee:ff"]["pinnable"] is True
    assert rows["aa:bb:cc:dd:ee:ff"]["iot"] is False
    assert rows["84:00:ec:00:00:72"]["pinnable"] is False
    assert rows["84:00:ec:00:00:72"]["in_range"] is False
    assert rows["84:00:ec:00:00:72"]["category"] == "smart-home"
    assert rows["84:00:ec:00:00:72"]["iot"] is True
    assert rows["24:5a:4c:00:00:09"]["category"] == "network"
    assert rows["24:5a:4c:00:00:09"]["label"] == "Network"
    assert rows["24:5a:4c:00:00:09"]["iot"] is False
    assert rows["aa:bb:cc:dd:ee:ff"]["down_bps"] == 1200
    assert rows["aa:bb:cc:dd:ee:ff"]["up_bps"] == 0
    assert "speed" not in rows["aa:bb:cc:dd:ee:ff"]
    assert "pinned" not in rows["aa:bb:cc:dd:ee:ff"]


def test_device_reservation_name_supplies_static_hostname(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    cache = tmp_path / "tmp" / "ezui-seen.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "02:00:00:00:00:99": {
                    "ip": "192.168.0.100",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                    "managed": False,
                },
                "aa:bb:cc:dd:ee:ff": {
                    "ip": "10.0.0.5",
                    "hostname": "seen-name",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                    "managed": True,
                },
                "b8:27:1e:00:00:02": {
                    "ip": "192.168.0.98",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                    "managed": False,
                },
                "b8:27:eb:00:00:01": {
                    "ip": "192.168.0.97",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                    "managed": False,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "ezui.core.devices.lease_store.read_leases",
        lambda: [Lease(1, "aa:bb:cc:dd:ee:ff", "10.0.0.5", "lease-name")],
    )
    monkeypatch.setattr(
        "ezui.core.devices.hosts.list",
        lambda: [
            {"mac": "02:00:00:00:00:99", "ip": "192.168.0.100", "hostname": "nas"},
            {"mac": "aa:bb:cc:dd:ee:ff", "ip": "10.0.0.5", "hostname": "pinned-name"},
        ],
    )
    from ezui.core import probes

    monkeypatch.setattr(
        "ezui.core.devices.probes.facts",
        lambda mac, ip, iface: {
            ("b8:27:1e:00:00:02", "192.168.0.98", "lan"): probes.Facts(mdns_host="printer.local"),
            ("b8:27:eb:00:00:01", "192.168.0.97", "lan"): probes.Facts(mdns_host="media"),
            ("02:00:00:00:00:99", "192.168.0.100", "lan"): probes.Facts(mdns_host="nas-mdns"),
            ("aa:bb:cc:dd:ee:ff", "10.0.0.5", "lan"): probes.Facts(mdns_host="lease-mdns"),
        }.get((mac, ip, iface), probes.Facts()),
    )

    rows = {row["mac"]: row for row in list_devices()}

    assert rows["02:00:00:00:00:99"]["hostname"] == "nas"
    assert rows["aa:bb:cc:dd:ee:ff"]["hostname"] == "pinned-name"
    assert rows["b8:27:eb:00:00:01"]["hostname"] == "media"
    assert rows["b8:27:1e:00:00:02"]["hostname"] == "printer"
    assert rows["b8:27:eb:00:00:01"]["name_from_probe"] is True
    assert rows["b8:27:1e:00:00:02"]["name_from_probe"] is True
    assert rows["02:00:00:00:00:99"]["name_from_probe"] is False
    assert rows["aa:bb:cc:dd:ee:ff"]["name_from_probe"] is False


def test_device_fallback_category_uses_mdns_host_and_dhcp_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    cache = tmp_path / "tmp" / "ezui-seen.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "00:11:22:33:44:10": {
                    "ip": "10.0.0.10",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
                "00:11:22:33:44:12": {
                    "ip": "10.0.0.12",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
                "00:11:22:33:44:11": {
                    "ip": "10.0.0.11",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
                "28:6c:07:00:00:12": {
                    "ip": "10.0.0.13",
                    "hostname": "phone",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
            }
        ),
        encoding="utf-8",
    )
    hint_dir = tmp_path / "tmp" / "run" / "dnsmasq"
    hint_dir.mkdir(parents=True)
    (hint_dir / "ezui-dhcp-vendor.001122334411").write_text("Roku/DVP-12\n", encoding="utf-8")
    monkeypatch.setattr("ezui.core.devices.lease_store.read_leases", lambda: [])
    monkeypatch.setattr("ezui.core.devices.hosts.list", lambda: [])
    from ezui.core import probes

    monkeypatch.setattr(
        "ezui.core.devices.probes.facts",
        lambda mac, ip, iface: {
            ("00:11:22:33:44:10", "10.0.0.10", "lan"): probes.Facts(mdns_host="shellyplus1.local"),
            ("00:11:22:33:44:12", "10.0.0.12", "lan"): probes.Facts(
                services=("_googlecast._tcp",), mdns_host="shellyplus1"
            ),
        }.get((mac, ip, iface), probes.Facts()),
    )

    rows = {row["mac"]: row for row in list_devices()}

    assert rows["00:11:22:33:44:10"]["hostname"] == "shellyplus1"
    assert rows["00:11:22:33:44:10"]["category"] == "smart-home"
    assert rows["00:11:22:33:44:12"]["hostname"] == "shellyplus1"
    assert rows["00:11:22:33:44:12"]["category"] == "streaming"
    assert rows["00:11:22:33:44:11"]["category"] == "streaming"
    assert rows["28:6c:07:00:00:12"]["category"] == "general"


def test_device_cast_app_names_and_container_vm_chips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    cache = tmp_path / "tmp" / "ezui-seen.json"
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "40:24:b2:00:00:01": {
                    "ip": "192.168.0.107",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
                "02:42:c0:a8:00:62": {
                    "ip": "192.168.0.98",
                    "hostname": "",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
                "52:54:00:00:00:61": {
                    "ip": "192.168.0.233",
                    "hostname": "openwrt",
                    "last_seen": 9999999999,
                    "iface": "lan",
                    "in_range": True,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("ezui.core.devices.lease_store.read_leases", lambda: [])
    monkeypatch.setattr("ezui.core.devices.hosts.list", lambda: [])
    from ezui.core import probes

    monkeypatch.setattr(
        "ezui.core.devices.probes.facts",
        lambda mac, ip, iface: {
            ("40:24:b2:00:00:01", "192.168.0.107", "lan"): probes.Facts(
                services=("_googlecast._tcp",),
                mdns_host="00000000-0000-4000-8000-000000000031",
                cast_name="LivingRoom",
            ),
            ("02:42:c0:a8:00:62", "192.168.0.98", "lan"): probes.Facts(app_name="OPL"),
        }.get((mac, ip, iface), probes.Facts()),
    )

    rows = {row["mac"]: row for row in list_devices()}

    assert rows["40:24:b2:00:00:01"]["hostname"] == "LivingRoom"
    assert rows["40:24:b2:00:00:01"]["name_from_probe"] is True
    assert rows["40:24:b2:00:00:01"]["category"] == "streaming"
    assert rows["02:42:c0:a8:00:62"]["hostname"] == "OPL"
    assert rows["02:42:c0:a8:00:62"]["name_from_probe"] is True
    assert rows["02:42:c0:a8:00:62"]["category"] == "container"
    assert rows["02:42:c0:a8:00:62"]["label"] == "Container"
    assert rows["52:54:00:00:00:61"]["hostname"] == "openwrt"
    assert rows["52:54:00:00:00:61"]["category"] == "vm"
    assert rows["52:54:00:00:00:61"]["label"] == "VM"


def test_pin_service_candidates_selects_services_and_network_devices(monkeypatch):
    from ezui.core import devices, iot
    from ezui.core.network import logic as network_logic

    def row(mac, ip, hostname="", *, iface="lan", in_range=True, randomized=False):
        return {
            "mac": mac,
            "ip": ip,
            "hostname": hostname,
            "iface": iface,
            "in_range": in_range,
            "randomized": randomized,
        }

    rows = [
        row("b8:27:eb:00:00:01", "10.0.0.50", "media"),
        row("24:5a:4c:00:00:09", "10.0.0.51", "ap"),
        row("00:11:22:33:44:55", "10.0.0.52", "phone"),
        row("00:11:22:33:44:66", "10.0.0.53", "livingroom"),
        row("52:54:00:11:22:33", "10.0.0.54", "phone-rand", randomized=True),
        row("00:11:22:33:44:77", "10.0.0.55", "reserved"),
        row("00:11:22:33:44:88", "10.0.0.60", "conflict"),
        row("00:11:22:33:44:99", "10.0.0.1", "router"),
        row("00:11:22:33:44:aa", "10.0.0.57", "mdns-svc"),
        row("00:11:22:33:44:bb", "10.0.0.58", ""),
        {**row("00:11:22:33:44:ab", "10.0.0.61", "shellyplus1"), "name_from_probe": True},
        row("00:11:22:33:44:cc", "10.0.0.59", "other-net", iface="kids"),
        row("00:11:22:33:44:dd", "10.0.1.10", "outside", in_range=False),
    ]
    monkeypatch.setattr(devices, "list_devices", lambda: rows)
    monkeypatch.setattr(
        devices.hosts,
        "list",
        lambda: [
            {"mac": "00:11:22:33:44:77", "ip": "10.0.0.55", "hostname": "reserved"},
            {"mac": "aa:bb:cc:dd:ee:ff", "ip": "10.0.0.60", "hostname": "taken"},
        ],
    )
    monkeypatch.setattr(
        network_logic,
        "interface_subnet",
        lambda name: (ipaddress.IPv4Network("10.0.0.0/24"), "10.0.0.1") if name == "lan" else None,
    )
    monkeypatch.setattr(
        network_logic,
        "seen_ifaces",
        lambda: [
            (
                "lan",
                "br-lan",
                ipaddress.IPv4Network("10.0.0.0/24"),
                ipaddress.IPv4Address("10.0.0.1"),
            )
        ],
    )
    monkeypatch.setattr(
        iot,
        "ssdp_sweep",
        lambda _dev, _ip: {"10.0.0.53": ("urn:dial-multiscreen-org:service:dial:1",)},
    )
    monkeypatch.setattr(
        iot,
        "mdns_lookup",
        lambda ip: {
            "10.0.0.50": iot.MdnsResult(hosts=("other.local",)),
            "10.0.0.53": iot.MdnsResult(("_googlecast._tcp",), ("livingroom",)),
            "10.0.0.57": iot.MdnsResult(("_services._dns-sd._udp",), ("_services._dns-sd._udp",)),
            "10.0.0.58": iot.MdnsResult(hosts=("ce0b1234.local",)),
            "10.0.0.61": iot.MdnsResult(("_googlecast._tcp",), ("shellyplus1",)),
        }.get(ip, iot.MdnsResult()),
    )
    monkeypatch.setattr(
        iot,
        "open_service_ports",
        lambda ip: {
            "10.0.0.50": (22, 80),
            "10.0.0.57": (1883,),
            "10.0.0.58": (8080,),
            "10.0.0.55": (80,),
            "10.0.0.52": (),
        }.get(ip, ()),
    )
    monkeypatch.setattr(devices.dhcp_vendor, "read_hint", lambda _mac: "")

    candidates = devices.pin_service_candidates(
        "lan",
        [item["mac"] for item in rows] + ["not-a-mac"],
    )
    by_mac = {item["mac"]: item for item in candidates}
    assert set(by_mac) == {
        "b8:27:eb:00:00:01",
        "24:5a:4c:00:00:09",
        "00:11:22:33:44:aa",
        "00:11:22:33:44:bb",
    }
    assert by_mac["b8:27:eb:00:00:01"]["name"] == "media"
    assert by_mac["b8:27:eb:00:00:01"]["ports"] == [22, 80]
    assert by_mac["24:5a:4c:00:00:09"]["category"] == "network"
    assert by_mac["00:11:22:33:44:aa"]["name"] == "mdns-svc"
    assert by_mac["00:11:22:33:44:aa"]["ports"] == [1883]
    assert by_mac["00:11:22:33:44:bb"]["name"] == "ce0b1234"
    assert by_mac["00:11:22:33:44:bb"]["category"] == "general"
    assert "00:11:22:33:44:ab" not in by_mac
    with pytest.raises(ValueError, match="unknown network"):
        devices.pin_service_candidates("wan", [])
