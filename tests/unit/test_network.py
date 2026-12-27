import copy
import ipaddress
from pathlib import Path
from types import SimpleNamespace

import pytest
from ezui.core import uci
from ezui.core.firewall.forwardings import forwarding_section
from ezui.core.network import bridges, networks
from ezui.core.network.logic import (
    _create_network,
    _detach_ports,
    _network_defaults,
    _rename_extra_net,
    _replace_hosts,
    _save_lan,
    _sync_internet,
    _validate_lan_change,
    create_bridge_network,
    delete_host_by_ip,
    delete_network,
    network_cards,
    network_page,
    normalize_net_name,
    overlaps_existing,
    parse_prefix,
    save_host,
    save_hosts,
    save_wan,
    update_lan,
    update_network,
    validate_lan,
    validate_lease,
    validate_wan,
)
from ezui.core.network.ports import has_link as port_has_link
from ezui.core.network.recovery import project_lan


def _patch_delete(monkeypatch: pytest.MonkeyPatch, snapshots: dict, delete) -> None:
    snapshots.setdefault("wireless", {})
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda config, section: snapshots[config].get(section, {}),
    )
    monkeypatch.setattr("ezui.core.uci.delete", delete)


def _patch_uci_snapshots(monkeypatch: pytest.MonkeyPatch, snapshots: dict) -> None:
    snapshots.setdefault("wireless", {})

    def show(config):
        return snapshots[config]

    def show_section(config, section):
        return snapshots[config].get(section, {})

    def write(config, section, type_):
        snapshots[config].setdefault(section, {})[".type"] = type_

    def set_option(config, section, option, value):
        snapshots[config].setdefault(section, {})[option] = value

    def delete(config, section, option=None):
        if option is None:
            snapshots[config].pop(section, None)
        else:
            snapshots[config].get(section, {}).pop(option, None)

    def rename(config, old, new):
        if old in snapshots[config]:
            snapshots[config][new] = snapshots[config].pop(old)

    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.uci.show_section", show_section)
    monkeypatch.setattr("ezui.core.uci.write", write)
    monkeypatch.setattr("ezui.core.uci.set_option", set_option)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.rename", rename)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def _isolate_firewall_section_reads(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.uci.show_section", lambda *args: {})
    monkeypatch.setattr(
        "ezui.core.network.ports.physical",
        lambda: ["eth0", "eth1", "eth2", "eth3"],
    )


def test_network_write_refuses_a_non_interface_section(monkeypatch):
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda *args: {".type": "device", "type": "bridge", "name": "br_other"},
    )
    with pytest.raises(ValueError, match="occupied"):
        networks.write("kids", ipaddr="10.20.0.1")


def test_bridge_rejects_a_pool_that_ends_before_it_starts(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _config: {"wan": {".type": "interface", "device": "eth0"}},
    )
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    with pytest.raises(ValueError, match="at least 1"):
        create_bridge_network(
            "kids",
            ports=["eth1"],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=True,
            start=200,
            limit=-5,
        )


def test_bridge_uses_submitted_pool_for_small_prefix_and_keeps_disabled_values(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _config: {"wan": {".type": "interface", "device": "eth0"}},
    )
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.network.logic._create_network", lambda *_args, **_kwargs: None)
    create_bridge_network(
        "small",
        ports=[],
        ipaddr="10.20.0.1",
        prefix=28,
        dhcp_enabled=True,
        start=2,
        limit=10,
    )
    create_bridge_network(
        "off",
        ports=[],
        ipaddr="10.20.1.1",
        prefix=28,
        dhcp_enabled=False,
        start=100,
        limit=150,
    )
    with pytest.raises(ValueError, match="outside the LAN"):
        create_bridge_network(
            "badpool",
            ports=[],
            ipaddr="10.20.2.1",
            prefix=28,
            dhcp_enabled=True,
            start=11,
            limit=5,
        )


def test_lan_pool_and_overlap():
    validate_lan("10.0.0.1", "255.255.255.0", 100, 150, None, None)
    with pytest.raises(ValueError):
        validate_lan("10.0.0.1", "255.255.255.0", 1, 50, None, None)
    with pytest.raises(ValueError):
        validate_lan("10.0.0.1", "255.255.255.0", 100, 150, "10.0.0.2", "255.255.255.0")
    with pytest.raises(ValueError):
        validate_lan("10.0.0.1", "255.255.255.0", 200, 100, None, None)
    with pytest.raises(ValueError):
        validate_lan("11.0.0.1", "254.0.0.0", 100, 150, None, None)
    with pytest.raises(ValueError):
        validate_lan("10.0.0.0", "255.255.255.0", 100, 150, None, None)
    with pytest.raises(ValueError):
        validate_lan("10.0.0.1", "255.255.255.0", 0, 10, None, None)


def test_live_prefix_and_overlap():
    text = "2: eth1: <BROADCAST>\n    inet 192.168.0.2/24 brd 192.168.0.255 scope global eth1\n"
    assert parse_prefix(text) == ("192.168.0.2", "255.255.255.0")
    assert parse_prefix("no address") is None
    overlaps_existing("10.10.0.1", "255.255.255.0", [("192.168.0.2", "255.255.255.0")])
    with pytest.raises(ValueError):
        overlaps_existing("192.168.0.1", "255.255.255.0", [("192.168.0.2", "255.255.255.0")])


def test_pool_enabled_follows_dhcpv4_and_ignore(monkeypatch):
    from ezui.core.dhcp import pools

    def state(body):
        monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"lan": body})
        return pools.get("lan")["enabled"]

    assert state({".type": "dhcp", "interface": "lan"})
    assert state({".type": "dhcp", "interface": "lan", "dhcpv4": "server"})
    assert not state({".type": "dhcp", "interface": "lan", "ignore": "1"})
    assert not state({".type": "dhcp", "interface": "lan", "dhcpv4": "disabled"})


def test_pool_facts_expose_static_only_dynamic(monkeypatch):
    from ezui.core.dhcp import pools

    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _config: {"lan": {".type": "dhcp", "interface": "lan", "dynamicdhcpv4": "0"}},
    )
    assert pools.get("lan")["dynamic"] is False


def test_host_delete_normalizes_stored_mac(monkeypatch):
    from ezui.core.dhcp import hosts

    state = {
        "h": {
            ".type": "host",
            "mac": "aa-bb-cc-dd-ee-ff",
            "ip": "10.0.0.5",
        }
    }
    deleted = []
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))

    assert hosts.delete("AA:BB:CC:DD:EE:FF", ip="10.0.0.5") is True
    assert deleted == [("dhcp", "h")]


def test_host_replacement_uses_one_inventory(monkeypatch):
    from ezui.core.dhcp import hosts

    reads = []
    writes = []
    deletes = []
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _config: (
            reads.append(1)
            or {
                "old": {
                    ".type": "host",
                    "mac": "aa:bb:cc:dd:ee:ff",
                    "ip": "10.0.0.5",
                    "name": "phone",
                }
            }
        ),
    )
    monkeypatch.setattr("ezui.core.uci.write", lambda *args: writes.append(args))
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deletes.append(args))

    assert hosts.replace(
        [{"mac": "aa:bb:cc:dd:ee:ff", "ip": "10.0.0.5", "hostname": "phone"}],
        [("aa:bb:cc:dd:ee:ff", "10.0.0.6", "phone")],
    )
    assert len(reads) == 1
    assert deletes == [("dhcp", "old")]
    assert len(writes) == 1


def test_host_replacement_noop_reads_no_package(monkeypatch):
    from ezui.core.dhcp import hosts

    monkeypatch.setattr("ezui.core.uci.show", lambda _config: pytest.fail("package read"))
    same = [{"mac": "aa:bb:cc:dd:ee:ff", "ip": "10.0.0.5", "hostname": "phone"}]

    assert hosts.replace(same, [("aa:bb:cc:dd:ee:ff", "10.0.0.5", "phone")]) is False


def test_lan_save_commits_without_touching_uhttpd(monkeypatch: pytest.MonkeyPatch):
    network = {
        "lan": {".type": "interface", "ipaddr": "10.0.0.1", "netmask": "255.255.255.0"},
        "wan": {".type": "interface", "proto": "dhcp"},
    }
    dhcp = {
        "lan": {
            ".type": "dhcp",
            "interface": "lan",
            "start": "100",
            "limit": "150",
            "leasetime": "12h",
        }
    }

    def show(cfg: str) -> dict:
        return {"network": network, "dhcp": dhcp, "firewall": {}}[cfg]

    seen: list[list[str]] = []
    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.network.logic.overlaps_existing", lambda *_a, **_k: None)

    def record(configs, _mutate):
        seen.append(list(configs))

    monkeypatch.setattr("ezui.core.pending.commit_now", record)
    _save_lan(
        ipaddr="10.0.0.1",
        prefix=24,
        start=50,
        limit=100,
        leasetime="12h",
        dhcp_enabled=False,
        internet=None,
        ipv6_enabled=False,
    )
    assert seen == [["network", "dhcp"]]
    assert "uhttpd" not in seen[0]


def test_lan_save_syncs_tailscale_only_when_changed(monkeypatch: pytest.MonkeyPatch):
    network = {
        "lan": {".type": "interface", "ipaddr": "10.0.0.1", "netmask": "255.255.255.0"},
        "wan": {".type": "interface", "proto": "dhcp"},
    }
    dhcp = {
        "lan": {
            ".type": "dhcp",
            "interface": "lan",
            "start": "100",
            "limit": "150",
            "leasetime": "12h",
        }
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: {"network": network, "dhcp": dhcp, "firewall": {}}[config],
    )
    monkeypatch.setattr("ezui.core.network.logic.overlaps_existing", lambda *_a, **_k: None)
    monkeypatch.setattr("ezui.core.network.logic.networks.write", lambda *_a, **_k: False)
    monkeypatch.setattr("ezui.core.network.logic.pools.write", lambda *_a, **_k: False)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    calls = []
    monkeypatch.setattr(
        "ezui.core.network.logic.tailscale.sync_if_enabled", lambda: calls.append("sync")
    )

    _save_lan(
        ipaddr="10.0.0.1",
        prefix=24,
        start=50,
        limit=100,
        leasetime="12h",
        dhcp_enabled=False,
        internet=None,
        ipv6_enabled=False,
    )
    assert calls == []

    monkeypatch.setattr("ezui.core.network.logic.networks.write", lambda *_a, **_k: True)
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    _save_lan(
        ipaddr="10.0.0.1",
        prefix=24,
        start=50,
        limit=100,
        leasetime="12h",
        dhcp_enabled=False,
        internet=None,
        ipv6_enabled=False,
    )
    assert calls == ["sync"]


def test_lan_save_without_internet_skips_firewall_read(monkeypatch: pytest.MonkeyPatch):
    network = {
        "lan": {".type": "interface", "ipaddr": "10.0.0.1", "netmask": "255.255.255.0"},
        "wan": {".type": "interface", "proto": "dhcp"},
    }
    dhcp = {"lan": {".type": "dhcp", "interface": "lan", "start": "100", "limit": "150"}}
    reads: list[str] = []

    def show(config: str) -> dict:
        reads.append(config)
        return network if config == "network" else dhcp

    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.network.logic.overlaps_existing", lambda *_a, **_k: None)
    monkeypatch.setattr("ezui.core.network.logic.pools.write", lambda *_a, **_k: False)
    monkeypatch.setattr("ezui.core.network.logic.networks.write", lambda *_a, **_k: False)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    _save_lan(
        ipaddr="10.0.0.1",
        prefix=24,
        start=50,
        limit=100,
        leasetime="12h",
        dhcp_enabled=False,
        internet=None,
        ipv6_enabled=False,
    )

    assert reads == ["network", "dhcp"]


def test_lan_host_planning_keeps_prechange_network_snapshot(monkeypatch: pytest.MonkeyPatch):
    persisted = {
        "lan": {".type": "interface", "ipaddr": "10.0.0.1", "netmask": "255.255.255.0"},
        "wan": {".type": "interface", "proto": "dhcp"},
    }
    snapshots = {"dhcp": {"lan": {".type": "dhcp", "interface": "lan"}}, "firewall": {}}

    def show(config):
        return copy.deepcopy(persisted) if config == "network" else snapshots[config]

    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.network.logic.pools.write", lambda *args, **kwargs: False)

    def write_network(name, **fields):
        persisted[name].update({key: value for key, value in fields.items() if value is not None})
        return True

    monkeypatch.setattr("ezui.core.network.logic.networks.write", write_network)
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda _argv: "")

    captured = {}

    def replace(subnet, router, rows, all_hosts, previous=None):
        captured["old"] = previous
        captured["new"] = subnet
        captured["router"] = router
        captured["rows"] = rows
        return False

    monkeypatch.setattr("ezui.core.network.logic._replace_hosts", replace)
    _save_lan(
        ipaddr="10.1.0.2",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=False,
        internet=None,
        hosts=[
            {
                "section": "ezui_h_abc123",
                "mac": "02:00:00:00:01:01",
                "ip": "10.0.0.10",
                "name": "host",
            }
        ],
        ipv6_enabled=False,
    )
    assert str(captured["old"]) == "10.0.0.0/24"
    assert str(captured["new"]) == "10.1.0.0/24"
    assert captured["router"] == "10.1.0.2"
    assert captured["rows"][0]["ip"] == "10.0.0.10"


def test_moving_a_host_replaces_the_scoped_reservation(monkeypatch: pytest.MonkeyPatch):
    old = ipaddress.IPv4Network("10.0.0.0/24")
    new = ipaddress.IPv4Network("10.20.0.0/24")
    calls = []
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.replace",
        lambda current, desired: calls.append((current, desired)) or True,
    )
    rows = [
        {
            "mac": "aa:bb:cc:dd:ee:ff",
            "ip": "10.20.0.10",
            "name": "phone",
        }
    ]
    assert _replace_hosts(
        new,
        "10.20.0.1",
        rows,
        [{"mac": "aa:bb:cc:dd:ee:ff", "ip": "10.0.0.10", "hostname": "phone"}],
        old,
    )
    assert calls == [
        (
            [{"mac": "aa:bb:cc:dd:ee:ff", "ip": "10.0.0.10", "hostname": "phone"}],
            [("aa:bb:cc:dd:ee:ff", "10.20.0.10", "phone")],
        )
    ]


@pytest.mark.parametrize(
    ("mac", "ip", "hostname"),
    [
        ("not-a-mac", "10.0.0.10", "host"),
        ("02:00:00:00:03:01", "10.0.0.999", "host"),
        ("02:00:00:00:03:01", "10.0.0.10", "bad name"),
        ("02:00:00:00:03:01", "10.0.0.10", "host\n"),
    ],
    ids=["mac", "ip", "name", "name-control"],
)
def test_save_host_rejects_invalid_values(mac, ip, hostname):
    with pytest.raises(ValueError):
        save_host(mac, ip, hostname)


def test_host_write_sets_dns_for_reservations(monkeypatch: pytest.MonkeyPatch):
    from ezui.core.dhcp import hosts

    writes = []
    options = []
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {})
    monkeypatch.setattr(
        "ezui.core.uci.write",
        lambda config, section, type_: writes.append((config, section, type_)),
    )
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda config, section, option, value: options.append((config, section, option, value)),
    )

    assert hosts.write("02:00:00:00:03:01", ip="10.0.0.10", hostname="nas") is True
    assert len(writes) == 1
    config, section, type_ = writes[0]
    assert (config, type_) == ("dhcp", "host")
    assert ("dhcp", section, "dns", "1") in options


def test_save_host_with_old_ip_replaces_reservation(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    facts = [{"mac": "02:00:00:00:03:01", "ip": "10.0.0.10", "hostname": "old"}]
    deletes = []
    writes = []
    commits = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: facts)
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.delete",
        lambda mac, **fields: deletes.append((mac, fields)) or True,
    )
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.write",
        lambda mac, **fields: writes.append((mac, fields)) or True,
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: commits.append(config))
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    save_host("02:00:00:00:03:02", "10.0.0.20", "new", old_ip="10.0.0.10")

    assert deletes == [("02:00:00:00:03:01", {"ip": "10.0.0.10"})]
    assert writes == [
        (
            "02:00:00:00:03:02",
            {"ip": "10.0.0.20", "hostname": "new", "interface": "lan"},
        )
    ]
    assert commits == ["dhcp"]


def test_save_host_with_old_ip_same_mac_updates_in_place(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    facts = [
        {"mac": "02:00:00:00:03:01", "ip": "10.0.0.10", "hostname": "old"},
        {"mac": "02:00:00:00:03:02", "ip": "10.0.0.20", "hostname": "other"},
    ]
    writes = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: facts)
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.delete",
        lambda *args, **kwargs: pytest.fail("same-MAC edit deleted the reservation"),
    )
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.write",
        lambda mac, **fields: writes.append((mac, fields)) or True,
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    save_host("02:00:00:00:03:01", "10.0.0.30", "new", old_ip="10.0.0.10")

    assert writes == [
        (
            "02:00:00:00:03:01",
            {"ip": "10.0.0.30", "hostname": "new", "interface": "lan"},
        )
    ]

    writes.clear()
    with pytest.raises(ValueError, match="that IP address is already pinned"):
        save_host("02:00:00:00:03:01", "10.0.0.20", "new", old_ip="10.0.0.10")
    assert writes == []


def test_save_host_with_missing_old_ip_fails(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: [])
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.write",
        lambda *args, **kwargs: pytest.fail("stale edit wrote a reservation"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    with pytest.raises(ValueError, match="previous pinned IP was not found"):
        save_host("02:00:00:00:03:01", "10.0.0.20", "new", old_ip="10.0.0.10")


def test_save_hosts_writes_batch_in_one_transaction(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    writes = []
    commits = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: [])
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.write",
        lambda mac, **fields: writes.append((mac, fields)) or True,
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: commits.append(config))
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    save_hosts(
        [
            {"mac": "02:00:00:00:03:01", "ip": "10.0.0.10", "name": "one"},
            {"mac": "02:00:00:00:03:02", "ip": "10.0.0.11", "name": "two"},
        ]
    )

    assert writes == [
        ("02:00:00:00:03:01", {"ip": "10.0.0.10", "hostname": "one", "interface": "lan"}),
        ("02:00:00:00:03:02", {"ip": "10.0.0.11", "hostname": "two", "interface": "lan"}),
    ]
    assert commits == ["dhcp"]


def test_save_host_identical_is_noop(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    facts = [{"mac": "02:00:00:00:03:01", "ip": "10.0.0.10", "hostname": "host"}]
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: facts)
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.write",
        lambda *args, **kwargs: pytest.fail("wrote an identical reservation"),
    )
    monkeypatch.setattr(
        "ezui.core.uci.commit",
        lambda *args: pytest.fail("committed an identical reservation"),
    )
    results = []
    monkeypatch.setattr(
        "ezui.core.pending.commit_now",
        lambda _configs, mutate: results.append(mutate()),
    )

    save_host("02:00:00:00:03:01", "10.0.0.10", "host")

    assert results == [False]


def test_save_host_updates_existing_mac(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    facts = [{"mac": "02:00:00:00:03:01", "ip": "10.0.0.10", "hostname": "old"}]
    writes = []
    commits = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: facts)
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.write",
        lambda mac, **fields: writes.append((mac, fields)) or True,
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: commits.append(config))
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    save_host("02:00:00:00:03:01", "10.0.0.11", "new")

    assert writes == [
        ("02:00:00:00:03:01", {"ip": "10.0.0.11", "hostname": "new", "interface": "lan"})
    ]
    assert commits == ["dhcp"]


def test_save_host_rejects_ip_on_another_mac(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    facts = [{"mac": "02:00:00:00:03:02", "ip": "10.0.0.10", "hostname": "other"}]
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: facts)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.write",
        lambda *args, **kwargs: pytest.fail("wrote a conflicting reservation"),
    )

    with pytest.raises(ValueError, match="already pinned"):
        save_host("02:00:00:00:03:01", "10.0.0.10", "host")


def test_delete_host_by_ip_absent_is_noop(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.network.logic.hosts.list", lambda: [])
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.delete",
        lambda *args, **kwargs: pytest.fail("deleted an absent reservation"),
    )
    monkeypatch.setattr(
        "ezui.core.uci.commit",
        lambda *args: pytest.fail("committed an absent reservation"),
    )
    results = []
    monkeypatch.setattr(
        "ezui.core.pending.commit_now",
        lambda _configs, mutate: results.append(mutate()),
    )

    delete_host_by_ip("10.0.0.10")

    assert results == [False]


def test_update_network_preserves_hosts_when_omitted_and_clears_when_empty(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr("ezui.core.network.logic._sync_internet", lambda *args: None)
    calls = []
    monkeypatch.setattr(
        "ezui.core.network.logic._replace_hosts",
        lambda *args: calls.append(args) or False,
    )

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
    )
    assert calls == []

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
        hosts=[],
    )
    assert calls and calls[0][2] == []


def test_update_lan_updates_bridge_ports(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "proto": "static",
                "device": "br-lan",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            },
            "br-lan": {
                ".type": "device",
                "type": "bridge",
                "name": "br-lan",
                "ports": ["eth0:u*", "wlan0"],
            },
        },
        "dhcp": {
            "lan": {
                ".type": "dhcp",
                "interface": "lan",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
                "dhcpv4": "server",
            }
        },
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr("ezui.core.network.logic.tailscale.sync_if_enabled", lambda: None)

    update_lan(
        ipaddr="10.0.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        ipv6_enabled=False,
        internet=None,
        hosts=None,
        origin="",
        owner="owner",
        ports=["eth0", "eth1"],
    )

    assert snapshots["network"]["br-lan"]["ports"] == ["eth0:u*", "eth1", "wlan0"]


def test_update_network_updates_bridge_ports_and_rejects_wan(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
            "ezui_bd_guest": {
                ".type": "device",
                "type": "bridge",
                "name": "br_guest",
                "ports": ["eth2"],
            },
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {
            "guest": {
                ".type": "dhcp",
                "interface": "guest",
                "dhcpv4": "server",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
            }
        },
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr("ezui.core.network.logic._sync_internet", lambda *args: None)
    monkeypatch.setattr("ezui.core.network.logic.tailscale.sync_if_enabled", lambda: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: "")
    monkeypatch.setattr("ezui.core.network.logic.discovery.enabled", lambda: False)
    monkeypatch.setattr("ezui.core.network.logic._check_firewall", lambda: None)

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
        ports=["eth2", "eth3"],
    )
    assert snapshots["network"]["ezui_bd_guest"]["ports"] == ["eth2", "eth3"]

    with pytest.raises(ValueError, match="used by another network"):
        update_network(
            "guest",
            ipaddr="10.20.0.1",
            prefix=24,
            start=100,
            limit=150,
            leasetime="12h",
            dhcp_enabled=True,
            internet=False,
            ports=["eth1"],
        )


def test_create_and_update_share_private_network_validation(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {"wan": {".type": "interface", "proto": "dhcp", "device": "eth1"}}
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: network if config == "network" else {},
    )
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: "")
    with pytest.raises(ValueError, match="private"):
        create_bridge_network(
            "guest",
            ports=[],
            ipaddr="8.8.8.1",
            prefix=24,
            dhcp_enabled=False,
        )

    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {
                ".type": "interface",
                "proto": "static",
                "device": "eth1",
                "ipaddr": "192.168.1.2",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {},
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    with pytest.raises(ValueError, match="private"):
        update_network(
            "guest",
            ipaddr="8.8.8.1",
            prefix=24,
            start=100,
            limit=150,
            leasetime="12h",
            dhcp_enabled=False,
            internet=False,
        )


def _vlan_update_snapshots():
    return {
        "network": {
            "wan": {
                ".type": "interface",
                "proto": "static",
                "device": "eth1",
                "ipaddr": "192.168.1.2",
                "netmask": "255.255.255.0",
            },
            "ezui_vd_guest_eth0": {
                ".type": "device",
                "type": "8021q",
                "ifname": "eth0",
                "vid": "10",
                "name": "eth0.10",
            },
            "external_vlan": {
                ".type": "device",
                "type": "8021q",
                "ifname": "eth0",
                "vid": "30",
                "name": "eth0.30",
            },
            "ezui_bd_guest": {
                ".type": "device",
                "type": "bridge",
                "name": "br_guest",
                "ports": ["eth0.10", "eth0.30"],
            },
            "guest": {
                ".type": "interface",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
                "ezui_vid": "10",
            },
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {"ezui_z_guest": {".type": "zone", "name": "guest", "network": "guest"}},
        "wireless": {},
    }


def test_update_vlan_id_replaces_owned_devices_and_preserves_external(monkeypatch):
    snapshots = _vlan_update_snapshots()
    _patch_uci_snapshots(monkeypatch, snapshots)

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
        vlan_id=20,
        tagged=["eth0"],
    )

    assert "ezui_vd_guest_eth0" not in snapshots["network"]
    assert snapshots["network"]["ezui_vd_eth0_20"]["name"] == "eth0.20"
    assert snapshots["network"]["ezui_vd_eth0_20"]["vid"] == "20"
    assert snapshots["network"]["ezui_bd_guest"]["ports"] == ["eth0.30", "eth0.20"]
    assert snapshots["network"]["guest"]["ezui_vid"] == "20"
    assert snapshots["network"]["external_vlan"]["name"] == "eth0.30"


def test_update_vlan_id_rejects_another_vlan_id_before_effects(monkeypatch):
    snapshots = _vlan_update_snapshots()
    before = copy.deepcopy(snapshots)
    _patch_uci_snapshots(monkeypatch, snapshots)

    with pytest.raises(ValueError, match="VLAN id is already in use"):
        update_network(
            "guest",
            ipaddr="10.20.0.1",
            prefix=24,
            start=100,
            limit=150,
            leasetime="12h",
            dhcp_enabled=True,
            internet=False,
            vlan_id=30,
            tagged=["eth0"],
        )

    assert snapshots == before


def test_update_vlan_off_clears_owned_devices_and_keeps_network(monkeypatch):
    snapshots = _vlan_update_snapshots()
    _patch_uci_snapshots(monkeypatch, snapshots)

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
        vlan_on=False,
    )

    assert "ezui_vd_guest_eth0" not in snapshots["network"]
    assert "ezui_vid" not in snapshots["network"]["guest"]
    assert snapshots["network"]["ezui_bd_guest"]["ports"] == ["eth0.30"]
    assert snapshots["network"]["external_vlan"]["name"] == "eth0.30"
    assert snapshots["network"]["guest"]["ipaddr"] == "10.20.0.1"


def test_delete_vlan_preserves_external_device(monkeypatch):
    snapshots = _vlan_update_snapshots()
    _patch_uci_snapshots(monkeypatch, snapshots)

    delete_network("guest")

    assert "guest" not in snapshots["network"]
    assert "ezui_vd_guest_eth0" not in snapshots["network"]
    assert snapshots["network"]["external_vlan"]["name"] == "eth0.30"


def test_delete_and_update_network_sync_tailscale_when_changed(monkeypatch):
    snapshots = _vlan_update_snapshots()
    _patch_uci_snapshots(monkeypatch, snapshots)
    calls = []
    monkeypatch.setattr(
        "ezui.core.network.logic.tailscale.sync_if_enabled", lambda: calls.append("sync")
    )

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
        vlan_on=False,
    )
    assert calls == ["sync"]

    calls.clear()
    delete_network("guest")
    assert calls == ["sync"]


def test_update_network_reads_each_package_once(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp"},
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    business_show = uci.show
    reads = []
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: reads.append(config) or business_show(config),
    )

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
    )

    assert sorted(reads) == ["dhcp", "dhcp", "firewall", "network"]


def test_private_network_creation_preserves_case_in_public_identities(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {"wan": {".type": "interface", "proto": "dhcp", "device": "eth1"}},
        "dhcp": {},
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: "")

    create_bridge_network(
        "BuBu",
        ports=[],
        ipaddr="10.20.0.1",
        prefix=24,
        dhcp_enabled=True,
    )

    assert snapshots["network"]["BuBu"][".type"] == "interface"
    assert snapshots["network"]["BuBu"]["device"] == "br_BuBu"
    bridge = next(body for body in snapshots["network"].values() if body.get("name") == "br_BuBu")
    assert bridge["type"] == "bridge"
    zone = next(body for body in snapshots["firewall"].values() if body.get(".type") == "zone")
    assert zone["name"] == "BuBu"
    assert zone["network"] == ["BuBu"]
    service = next(
        body
        for body in snapshots["firewall"].values()
        if body.get("name") == "EZUI BuBu DNS and DHCP"
    )
    assert service["src"] == "BuBu"
    pool = next(body for body in snapshots["dhcp"].values() if body.get(".type") == "dhcp")
    assert pool["interface"] == "BuBu"


def test_private_network_creation_rejects_case_insensitive_duplicate(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {},
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )

    with pytest.raises(ValueError, match="already in use"):
        create_bridge_network(
            "Guest",
            ports=[],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=False,
        )


def test_private_network_creation_preserves_an_unrelated_same_name_host(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "wan": {
                ".type": "interface",
                "proto": "static",
                "device": "eth1",
                "ipaddr": "192.168.1.2",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {
            "guest": {
                ".type": "host",
                "mac": "02:00:00:00:03:01",
                "ip": "10.20.0.50",
                "name": "keep",
            }
        },
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    create_bridge_network(
        "guest",
        ports=[],
        ipaddr="10.20.0.1",
        prefix=24,
        dhcp_enabled=True,
        hosts=[],
    )

    assert snapshots["dhcp"]["guest"][".type"] == "host"
    assert snapshots["dhcp"]["guest"]["ip"] == "10.20.0.50"
    pool_section, pool = next(
        (section, body)
        for section, body in snapshots["dhcp"].items()
        if body.get(".type") == "dhcp" and body.get("interface") == "guest"
    )
    assert pool_section.startswith("ezui_p_")
    assert pool["start"] == "100"


def test_private_network_creation_rejects_a_reservation_collision(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "wan": {
                ".type": "interface",
                "proto": "static",
                "device": "eth1",
                "ipaddr": "192.168.1.2",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {
            "ezui_h_keep": {
                ".type": "host",
                "mac": "02:00:00:00:03:01",
                "ip": "10.20.0.50",
                "name": "keep",
            }
        },
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    with pytest.raises(ValueError, match="already pinned"):
        create_bridge_network(
            "guest",
            ports=[],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=True,
            hosts=[
                {
                    "mac": "02:00:00:00:03:02",
                    "ip": "10.20.0.50",
                    "name": "clash",
                }
            ],
        )


def test_replace_hosts_rejects_duplicate_rows(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.replace",
        lambda *args: pytest.fail("replaced duplicate reservation rows"),
    )

    with pytest.raises(ValueError, match="Duplicate pinned IP row"):
        _replace_hosts(
            ipaddress.IPv4Network("10.20.0.0/24"),
            "10.20.0.1",
            [
                {"mac": "02:00:00:00:03:01", "ip": "10.20.0.10", "name": "one"},
                {"mac": "02:00:00:00:03:02", "ip": "10.20.0.10", "name": "two"},
            ],
            [],
        )


@pytest.mark.parametrize("ip", ["10.20.0.0", "10.20.0.1", "10.20.0.255"])
def test_replace_hosts_rejects_non_host_addresses(monkeypatch: pytest.MonkeyPatch, ip: str):
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.replace",
        lambda *args: pytest.fail("replaced a non-host reservation"),
    )

    with pytest.raises(ValueError, match="router"):
        _replace_hosts(
            ipaddress.IPv4Network("10.20.0.0/24"),
            "10.20.0.1",
            [{"mac": "02:00:00:00:03:01", "ip": ip, "name": "host"}],
            [],
        )


def test_save_host_rejects_the_router_address(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    with pytest.raises(ValueError, match="router"):
        save_host("02:00:00:00:03:01", "10.0.0.1", "host")


def test_lan_change_rejects_the_router_reservation():
    network = {
        "lan": {
            ".type": "interface",
            "ipaddr": "10.0.0.1",
            "netmask": "255.255.255.0",
        }
    }
    dhcp = {"lan": {".type": "dhcp", "interface": "lan"}}

    with pytest.raises(ValueError, match="router"):
        _validate_lan_change(
            network,
            dhcp,
            ipaddr="10.0.0.1",
            netmask="255.255.255.0",
            start=100,
            limit=150,
            leasetime="12h",
            hosts=[{"mac": "02:00:00:00:03:01", "ip": "10.0.0.1", "name": "host"}],
        )


def test_save_host_preserves_network_option_shape(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_oldnet": {
                ".type": "device",
                "type": "bridge",
                "name": "br_oldnet",
            },
            "oldnet": {
                ".type": "interface",
                "device": "br_oldnet",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            },
            "ezui_bd_newnet": {
                ".type": "device",
                "type": "bridge",
                "name": "br_newnet",
            },
            "newnet": {
                ".type": "interface",
                "device": "br_newnet",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
        },
        "dhcp": {
            "ezui_h_move": {
                ".type": "host",
                "mac": "02:00:00:00:03:01",
                "ip": "10.0.0.10",
                "name": "host",
                "interface": "oldnet",
                "network": ["oldnet", "other"],
            }
        },
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    save_host("02:00:00:00:03:01", "10.20.0.10", "host")

    moved = snapshots["dhcp"]["ezui_h_move"]
    assert moved["interface"] == "newnet"
    assert moved["network"] == ["newnet", "other"]


def test_save_host_moves_network_binding_and_preserves_delete_ownership(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_oldnet": {
                ".type": "device",
                "type": "bridge",
                "name": "br_oldnet",
            },
            "oldnet": {
                ".type": "interface",
                "device": "br_oldnet",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            },
            "ezui_bd_newnet": {
                ".type": "device",
                "type": "bridge",
                "name": "br_newnet",
            },
            "newnet": {
                ".type": "interface",
                "device": "br_newnet",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
        },
        "dhcp": {
            "ezui_h_move": {
                ".type": "host",
                "mac": "02:00:00:00:03:01",
                "ip": "10.0.0.10",
                "name": "host",
                "interface": "oldnet",
            }
        },
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    save_host("02:00:00:00:03:01", "10.20.0.10", "host")

    moved = snapshots["dhcp"]["ezui_h_move"]
    assert moved["ip"] == "10.20.0.10"
    assert moved["interface"] == "newnet"

    delete_network("oldnet")

    assert "ezui_h_move" in snapshots["dhcp"]
    assert snapshots["dhcp"]["ezui_h_move"]["ip"] == "10.20.0.10"


def test_replace_hosts_rejects_an_outside_collision(monkeypatch: pytest.MonkeyPatch):
    previous = ipaddress.IPv4Network("10.0.0.0/24")
    subnet = ipaddress.IPv4Network("10.20.0.0/24")
    outside = [{"mac": "02:00:00:00:03:02", "ip": "10.20.0.10", "hostname": "other"}]
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.replace",
        lambda *args: pytest.fail("replaced a conflicting reservation"),
    )

    with pytest.raises(ValueError, match="already pinned"):
        _replace_hosts(
            subnet,
            "10.20.0.1",
            [{"mac": "02:00:00:00:03:01", "ip": "10.20.0.10", "name": "host"}],
            outside,
            previous,
        )


def test_replace_hosts_rejects_a_row_outside_the_target_subnet(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.network.logic.hosts.replace",
        lambda *args: pytest.fail("replaced an outside-subnet reservation"),
    )

    with pytest.raises(ValueError, match="not on this network"):
        _replace_hosts(
            ipaddress.IPv4Network("10.20.0.0/24"),
            "10.20.0.1",
            [{"mac": "02:00:00:00:03:01", "ip": "10.30.0.10", "name": "host"}],
            [],
        )


def test_commit_now_reloads_only_what_changed(monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    from ezui.core.pending import commit_now

    reloaded: list[list[str]] = []
    monkeypatch.setattr("ezui.core.pending._reload", lambda configs: reloaded.append(list(configs)))
    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    assert commit_now(["network", "dhcp", "firewall"], lambda: {"dhcp"}) == {"dhcp"}
    assert commit_now(["network"], lambda: False) is False
    assert reloaded == [["dhcp"]]


def test_wan_gateway_and_lease():
    validate_wan("192.168.0.2", "255.255.255.0", "192.168.0.1")
    with pytest.raises(ValueError):
        validate_wan("192.168.0.2", "255.255.255.0", "10.0.0.1")
    validate_lease("12h")
    validate_lease("1w")
    validate_lease("2w")
    with pytest.raises(ValueError):
        validate_lease("noon")
    with pytest.raises(ValueError):
        validate_lease("12h\n")


def test_uci_name_rejects_trailing_newline():
    with pytest.raises(ValueError, match="bad UCI name"):
        uci.write("network\n", "guest", "interface")


def test_mac_normalization_rejects_controls():
    from ezui.core.leases import is_randomized, normalize_mac

    assert normalize_mac("02:00:00:00:03:01") == "02:00:00:00:03:01"
    assert is_randomized("02:00:00:00:03:01") is True
    assert is_randomized("00:11:22:33:44:55") is False
    assert is_randomized("02:00:00:00:03:01\n") is False
    with pytest.raises(ValueError, match="bad MAC"):
        normalize_mac("02:00:00:00:03:01\n")


def test_save_wan_rejects_controls_in_device():
    with pytest.raises(ValueError, match="bad WAN port"):
        save_wan("dhcp", "", "", "", [], device="eth1\n")
    with pytest.raises(ValueError, match="bad DNS"):
        save_wan("static", "192.168.1.2", "255.255.255.0", "192.168.1.1", ["1.1.1.1\n"])


def test_detach_ports_uses_bridge_writer(monkeypatch):
    network = {
        "br_lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br_lan",
            "ports": ["eth0", "eth2"],
        },
        "br_other": {
            ".type": "device",
            "type": "bridge",
            "name": "br_other",
            "ports": ["eth3"],
        },
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: network)
    calls = []
    monkeypatch.setattr(
        "ezui.core.network.logic.bridges.write",
        lambda name, **fields: calls.append((name, fields)) or True,
    )

    _detach_ports(["eth0"])

    assert calls == [("br_lan", {"ports": ["eth2"]})]


def test_detach_ports_removes_owned_vlan_device_and_bridge_entry(monkeypatch):
    network = {
        "vlan_bridge": {
            ".type": "device",
            "type": "bridge",
            "name": "br_guest",
            "ports": ["eth2", "eth0.666"],
        },
        "ezui_vd_eth0_666": {
            ".type": "device",
            "type": "8021q",
            "name": "eth0.666",
            "ifname": "eth0",
        },
    }
    bridge_writes = []
    deletes = []
    monkeypatch.setattr("ezui.core.network.logic.uci.show", lambda _config: network)
    monkeypatch.setattr(
        "ezui.core.network.logic.bridges.write",
        lambda name, *, old_name=None, ports=None: bridge_writes.append((name, ports)) or True,
    )
    monkeypatch.setattr(
        "ezui.core.network.logic.vlan_devices.delete", lambda name: deletes.append(name)
    )

    _detach_ports(["eth0"])

    assert bridge_writes == [("br_guest", ["eth2"])]
    assert deletes == ["eth0.666"]


def test_bridge_members_ignore_empty_devices(monkeypatch):
    monkeypatch.setattr("ezui.core.network.ports.physical", lambda: ["eth0"])
    data = {
        "lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br-lan",
            "ports": ["eth0"],
        }
    }
    assert bridges._members("", data) == []
    assert bridges._members(None, data) == []
    assert bridges._members("eth0", {}) == ["eth0"]
    assert (
        bridges._members(
            "eth0.666",
            {
                "vlan": {
                    ".type": "device",
                    "type": "8021q",
                    "name": "eth0.666",
                    "ifname": "",
                }
            },
        )
        == []
    )


def test_save_wan_passes_device_to_the_wan_writer(monkeypatch):
    network = {
        "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
        "lan": {".type": "interface", "proto": "static", "device": "br_lan"},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: network)
    monkeypatch.setattr("ezui.core.network.logic._check_wan_port", lambda *args: None)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.adblock.sync_wan_target", lambda **kwargs: None)
    calls = []
    monkeypatch.setattr(
        "ezui.core.network.logic.wan_connection.write",
        lambda **fields: calls.append(fields) or True,
    )

    save_wan("dhcp", "", "", "", [], device="eth0")

    assert calls == [
        {
            "proto": "dhcp",
            "ipaddr": "",
            "netmask": "",
            "gateway": "",
            "dns": [],
            "device": "eth0",
        }
    ]


def test_save_wan_accepts_and_detaches_a_lan_bridge_port(monkeypatch):
    network = {
        "wan": {".type": "interface", "proto": "dhcp"},
        "wan6": {".type": "interface", "proto": "dhcpv6"},
        "lan": {".type": "interface", "proto": "static", "device": "br-lan"},
        "lan_device": {
            ".type": "device",
            "type": "bridge",
            "name": "br-lan",
            "ports": ["eth0", "eth1"],
        },
    }
    bridge_writes = []
    network_writes = []
    adblock_calls = []
    wan_calls = []
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: network)
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: ["eth0", "eth1"])
    monkeypatch.setattr(
        "ezui.core.network.logic.bridges.write",
        lambda name, *, old_name=None, ports=None: bridge_writes.append((name, ports)) or True,
    )
    monkeypatch.setattr(
        "ezui.core.network.logic.networks.write",
        lambda name, **fields: network_writes.append((name, fields)) or True,
    )
    monkeypatch.setattr(
        "ezui.core.network.logic.wan_connection.write",
        lambda **fields: wan_calls.append(fields) or True,
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr(
        "ezui.core.adblock.sync_wan_target", lambda **kwargs: adblock_calls.append(kwargs)
    )

    save_wan("dhcp", "", "", "", [], device="eth0")

    assert bridge_writes == [("br-lan", ["eth1"])]
    assert network_writes == [("wan6", {"device": "eth0"})]
    assert wan_calls == [
        {
            "proto": "dhcp",
            "ipaddr": "",
            "netmask": "",
            "gateway": "",
            "dns": [],
            "device": "eth0",
        }
    ]
    assert adblock_calls == [{"device": "eth0"}]
    with pytest.raises(ValueError, match="bad WAN port"):
        save_wan("dhcp", "", "", "", [], device="eth9")


@pytest.mark.parametrize(
    "lan, expected",
    [
        ("10.99.0.1/24", "10.99.1.1"),
        ("192.168.0.1/24", "192.168.1.1"),
        ("10.99.0.1/23", "10.99.2.1"),
        ("10.99.0.1/16", "10.100.0.1"),
    ],
)
def test_network_defaults_follow_next_aligned_lan_subnet(lan, expected):
    address, prefix = lan.split("/")
    network = {
        "lan": {
            ".type": "interface",
            "ipaddr": address,
            "netmask": str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask),
        }
    }
    assert _network_defaults(network)["ipaddr"] == expected


def test_network_defaults_skip_occupied_subnets_and_stop_outside_private_space():
    used = {
        "lan": {".type": "interface", "ipaddr": "10.99.0.1", "netmask": "255.255.255.0"},
        "guest": {".type": "interface", "ipaddr": "10.99.1.1", "netmask": "255.255.255.0"},
    }
    assert _network_defaults(used)["ipaddr"] == "10.99.2.1"
    assert (
        _network_defaults(
            {"lan": {".type": "interface", "ipaddr": "10.255.0.1", "netmask": "255.255.0.0"}}
        )
        == {}
    )
    assert (
        _network_defaults(
            {"lan": {".type": "interface", "ipaddr": "10.0.0.1", "netmask": "255.254.0.0"}}
        )
        == {}
    )


def test_network_page_defaults_skip_used_subnets_and_own_ports(monkeypatch):
    network = {
        "wan": {
            ".type": "interface",
            "proto": "static",
            "device": "eth1",
            "ipaddr": "192.168.1.2",
            "netmask": "255.255.255.0",
        },
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br-lan",
            "ipaddr": "10.10.0.1",
            "netmask": "255.255.255.0",
        },
        "br-lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br-lan",
            "ports": ["eth0"],
        },
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: network if config == "network" else {},
    )
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: ["eth0", "eth1"])
    monkeypatch.setattr("ezui.core.network.logic.ports.has_link", lambda name: name == "eth0")

    page = network_page()

    assert page["defaults"] == {
        "ipaddr": "10.10.1.1",
        "prefix": 24,
        "start": 100,
        "limit": 155,
        "leasetime": "12h",
    }
    assert page["ports"] == [
        {"name": "eth0", "link": True, "owner": "lan"},
        {"name": "eth1", "link": False, "owner": "wan"},
    ]


def test_network_page_handles_unbound_wan_interfaces(monkeypatch):
    network = {
        "wan": {".type": "interface", "proto": "dhcp"},
        "wan6": {".type": "interface", "proto": "dhcpv6"},
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br-lan",
            "ipaddr": "10.0.0.1",
            "netmask": "255.255.255.0",
        },
        "br-lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br-lan",
            "ports": ["eth0"],
        },
    }
    dhcp = {
        "lan": {
            ".type": "dhcp",
            "interface": "lan",
            "start": "100",
            "limit": "150",
            "leasetime": "12h",
        }
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: {"network": network, "dhcp": dhcp, "firewall": {}}.get(config, {}),
    )
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: ["eth0"])
    monkeypatch.setattr("ezui.core.network.logic.ports.has_link", lambda _name: True)

    page = network_page()

    assert [card["name"] for card in page["networks"]] == ["wan", "lan"]
    assert page["networks"][0]["device"] == ""
    assert page["networks"][0]["member_ports"] == []
    assert page["ports"] == [{"name": "eth0", "link": True, "owner": "lan"}]
    cards = network_cards()
    assert [card["name"] for card in cards] == ["wan", "lan"]
    assert cards[0]["device"] == ""


def test_network_page_pool_less_small_subnet_gets_valid_defaults(monkeypatch):
    network = {
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br_lan",
            "ipaddr": "10.0.0.1",
            "netmask": "255.255.255.240",
        },
        "br_lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br_lan",
            "ports": ["eth0"],
        },
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: network if config == "network" else {},
    )
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: ["eth0"])
    monkeypatch.setattr("ezui.core.network.logic.ports.has_link", lambda _name: False)

    page = network_page()

    lan = next(card for card in page["networks"] if card["name"] == "lan")
    assert (lan["start"], lan["limit"]) == (2, 13)


def test_network_cards_reads_only_network_and_firewall(monkeypatch):
    network = {
        "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br-lan",
            "ipaddr": "10.10.0.1",
            "netmask": "255.255.255.0",
        },
        "br-lan": {".type": "device", "type": "bridge", "name": "br-lan", "ports": ["eth0"]},
        "guest": {
            ".type": "interface",
            "proto": "static",
            "device": "br_guest",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.0",
        },
        "br_guest": {".type": "device", "type": "bridge", "name": "br_guest", "ports": ["eth2"]},
    }
    firewall = {
        "z1": {".type": "zone", "name": "wan", "network": ["wan"]},
        "z2": {".type": "zone", "name": "lan", "network": ["lan"]},
        "z3": {".type": "zone", "name": "guest", "network": ["guest"]},
    }
    reads = []

    def show(config):
        reads.append(config)
        return network if config == "network" else firewall

    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr(
        "ezui.core.network.logic._live_subnet",
        lambda _device: ("192.168.1.23", "255.255.255.0"),
    )

    cards = network_cards()

    assert reads == ["network", "firewall"]
    assert cards == [
        {
            "name": "wan",
            "kind": "wan",
            "proto": "dhcp",
            "device": "eth1",
            "member_ports": ["eth1"],
            "ipaddr": "192.168.1.23",
            "zone": "wan",
            "vid": "",
            "tagged_ports": [],
        },
        {
            "name": "lan",
            "kind": "lan",
            "proto": "static",
            "device": "br-lan",
            "member_ports": ["eth0"],
            "ipaddr": "10.10.0.1",
            "zone": "lan",
            "vid": "",
            "tagged_ports": [],
        },
        {
            "name": "guest",
            "kind": "extra",
            "proto": "static",
            "device": "br_guest",
            "member_ports": ["eth2"],
            "ipaddr": "10.20.0.1",
            "zone": "guest",
            "vid": "",
            "tagged_ports": [],
        },
    ]


def test_network_page_pool_less_minimum_small_subnet_defaults(monkeypatch):
    network = {
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br_lan",
            "ipaddr": "10.0.0.2",
            "netmask": "255.255.255.252",
        },
        "br_lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br_lan",
            "ports": ["eth0"],
        },
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: network if config == "network" else {},
    )
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: ["eth0"])
    monkeypatch.setattr("ezui.core.network.logic.ports.has_link", lambda _name: False)

    page = network_page()

    lan = next(card for card in page["networks"] if card["name"] == "lan")
    assert (lan["start"], lan["limit"]) == (1, 1)


def test_network_page_pool_less_default_skips_router(monkeypatch):
    network = {
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br_lan",
            "ipaddr": "10.0.0.100",
            "netmask": "255.255.255.0",
        },
        "br_lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br_lan",
            "ports": ["eth0"],
        },
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: network if config == "network" else {},
    )
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: ["eth0"])
    monkeypatch.setattr("ezui.core.network.logic.ports.has_link", lambda _name: False)

    page = network_page()

    lan = next(card for card in page["networks"] if card["name"] == "lan")
    assert (lan["start"], lan["limit"]) == (101, 154)


def test_network_page_pool_less_wide_subnet_keeps_legal_start(monkeypatch):
    network = {
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br_lan",
            "ipaddr": "10.1.0.1",
            "netmask": "255.254.0.0",
        },
        "br_lan": {
            ".type": "device",
            "type": "bridge",
            "name": "br_lan",
            "ports": ["eth0"],
        },
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: network if config == "network" else {},
    )
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: ["eth0"])
    monkeypatch.setattr("ezui.core.network.logic.ports.has_link", lambda _name: False)

    page = network_page()

    lan = next(card for card in page["networks"] if card["name"] == "lan")
    assert (lan["start"], lan["limit"]) == (100, 65436)


def test_port_has_link_reads_sysfs_carrier(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    carrier = tmp_path / "sys/class/net/eth0/carrier"
    carrier.parent.mkdir(parents=True)
    carrier.write_text("1\n", encoding="utf-8")
    assert port_has_link("eth0") is True
    carrier.write_text("0\n", encoding="utf-8")
    assert port_has_link("eth0") is False
    assert port_has_link("eth9") is False


def test_bridge_members_keep_only_physical_ports(monkeypatch: pytest.MonkeyPatch):
    from ezui.core.network import bridges

    monkeypatch.setattr("ezui.core.network.ports.physical", lambda: ["lan1", "lan2"])
    network = {
        "bridge": {
            ".type": "device",
            "type": "bridge",
            "name": "br-test",
            "ports": ["lan1", "veth0", "lan2"],
        }
    }
    assert bridges._members("br-test", network) == ["lan1", "lan2"]


def test_create_rejects_a_nonphysical_port(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.network.ports.physical", lambda: ["eth0"])
    with pytest.raises(ValueError, match="bad port"):
        create_bridge_network(
            "guest",
            ports=["veth0"],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=False,
        )


@pytest.mark.parametrize(
    "name",
    [
        "",
        "bad;name",
        "bad/name",
        "lan",
        "wan",
        "loopback",
        "tailscale",
        "LAN",
        "Wan",
        "Loopback",
        "Tailscale",
    ],
    ids=[
        "empty",
        "semicolon",
        "slash",
        "lan",
        "wan",
        "loopback",
        "tailscale",
        "LAN",
        "Wan",
        "Loopback",
        "Tailscale",
    ],
)
def test_rename_rejects_invalid_or_reserved_destination(name):
    with pytest.raises(ValueError, match="bad name"):
        _rename_extra_net("custom", name)


def test_normalize_net_name_preserves_case():
    assert normalize_net_name("BuBu") == "BuBu"
    assert normalize_net_name("Kids2") == "Kids2"
    with pytest.raises(ValueError, match="bad name"):
        normalize_net_name("bad-name")
    with pytest.raises(ValueError, match="bad name"):
        normalize_net_name("BuBu\n")


def test_rename_same_name_is_noop():
    assert _rename_extra_net("guest", "guest") == "guest"


def test_rename_preserves_case_across_public_identities(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {
            "guest": {".type": "dhcp", "interface": "guest"},
            "ezui_h_abc123": {".type": "host", "interface": "guest", "name": "keep"},
        },
        "firewall": {
            "ezui_z_guest": {".type": "zone", "name": "guest", "network": ["guest"]},
            "ezui_r_guest_svc": {
                ".type": "rule",
                "ezui_type": "service",
                "src": "guest",
                "name": "EZUI guest DNS and DHCP",
            },
            "ezui_f_guest_wan": {
                ".type": "forwarding",
                "src": "guest",
                "dest": "wan",
                "name": "EZUI guest to wan",
            },
        },
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )

    assert _rename_extra_net("guest", "Guest") == "Guest"

    assert "Guest" in snapshots["network"] and "guest" not in snapshots["network"]
    assert snapshots["network"]["Guest"]["device"] == "br_Guest"
    assert snapshots["network"]["ezui_bd_guest"]["name"] == "br_Guest"
    assert snapshots["dhcp"]["guest"]["interface"] == "Guest"
    assert snapshots["dhcp"]["ezui_h_abc123"]["interface"] == "Guest"
    assert snapshots["firewall"]["ezui_z_guest"]["name"] == "Guest"
    assert snapshots["firewall"]["ezui_z_guest"]["network"] == ["Guest"]
    assert snapshots["firewall"]["ezui_r_guest_svc"]["name"] == "EZUI Guest DNS and DHCP"
    assert snapshots["firewall"]["ezui_f_guest_wan"]["src"] == "Guest"
    assert snapshots["firewall"]["ezui_f_guest_wan"]["name"] == "EZUI Guest to wan"


def test_rename_rejects_case_insensitive_destination(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
            "ezui_bd_visitors": {
                ".type": "device",
                "type": "bridge",
                "name": "br_visitors",
            },
            "visitors": {".type": "interface", "device": "br_visitors"},
        },
        "dhcp": {},
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    before = copy.deepcopy(snapshots)

    with pytest.raises(ValueError, match="already used"):
        _rename_extra_net("guest", "VISITORS")

    assert snapshots == before


def test_rename_updates_public_identities_and_owned_refs(monkeypatch: pytest.MonkeyPatch):
    network = {
        "ezui_bd_guest": {
            ".type": "device",
            "type": "bridge",
            "name": "br_guest",
            "ports": ["eth0.10"],
        },
        "ezui_vd_eth0_10": {
            ".type": "device",
            "type": "8021q",
            "name": "eth0.10",
            "ifname": "eth0",
            "vid": "10",
        },
        "guest": {
            ".type": "interface",
            "device": "br_guest",
            "ezui_vid": "10",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.0",
        },
        "wan": {".type": "interface", "proto": "dhcp"},
    }
    dhcp = {
        "guest": {".type": "dhcp", "interface": "guest"},
        "ezui_h_abc123": {".type": "host", "interface": "guest", "ip": "10.20.0.9"},
    }
    firewall = {
        "ezui_z_guest": {
            ".type": "zone",
            "name": "guest",
            "network": ["guest"],
        },
        "ezui_cast_guest": {
            ".type": "rule",
            "ezui_type": "discovery",
            "name": "EZUI guest cast and discovery",
            "src": "guest",
        },
        "ezui_r_guest_svc": {
            ".type": "rule",
            "ezui_type": "service",
            "src": "guest",
            "name": "EZUI guest DNS and DHCP",
        },
        "ezui_f_guest_wan": {
            ".type": "forwarding",
            "src": "guest",
            "dest": "wan",
            "name": "EZUI guest to wan",
        },
        "ezui_rule_abc123": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "global",
            "src": "guest",
            "dest": "wan",
            "comment": "guest is intentionally preserved",
        },
        "cfg_redirect": {
            ".type": "redirect",
            "ezui_type": "forward",
            "src": "wan",
            "dest": "guest",
        },
    }
    snapshots = {"network": network, "dhcp": dhcp, "firewall": firewall}
    _patch_uci_snapshots(monkeypatch, snapshots)

    assert _rename_extra_net("guest", "visitors") == "visitors"

    assert "visitors" in network and "guest" not in network
    assert network["visitors"]["device"] == "br_visitors"
    assert network["ezui_bd_guest"]["name"] == "br_visitors"
    assert network["ezui_vd_eth0_10"]["name"] == "eth0.10"
    assert dhcp["guest"]["interface"] == "visitors"
    assert "visitors" not in dhcp
    assert dhcp["ezui_h_abc123"]["interface"] == "visitors"
    assert firewall["ezui_z_guest"]["name"] == "visitors"
    assert firewall["ezui_z_guest"]["network"] == ["visitors"]
    assert firewall["ezui_cast_guest"]["src"] == "visitors"
    assert firewall["ezui_cast_guest"]["name"] == "EZUI visitors cast and discovery"
    assert firewall["ezui_r_guest_svc"]["src"] == "visitors"
    assert firewall["ezui_r_guest_svc"]["name"] == "EZUI visitors DNS and DHCP"
    assert firewall["ezui_f_guest_wan"]["src"] == "visitors"
    assert firewall["ezui_f_guest_wan"]["name"] == "EZUI visitors to wan"
    assert firewall["ezui_rule_abc123"]["src"] == "visitors"
    assert firewall["ezui_rule_abc123"]["comment"] == "guest is intentionally preserved"
    assert firewall["cfg_redirect"]["dest"] == "visitors"


def test_rename_rejects_destination_with_an_associated_pool(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {"pool_b": {".type": "dhcp", "interface": "visitors"}},
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    before = copy.deepcopy(snapshots)

    with pytest.raises(ValueError, match="already used"):
        _rename_extra_net("guest", "visitors")

    assert snapshots == before


def test_rename_network_without_a_pool_does_not_create_one(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {},
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    _rename_extra_net("guest", "visitors")

    assert snapshots["dhcp"] == {}


def _associated_pool_snapshots() -> dict:
    return {
        "network": {
            "ezui_bd_guest": {
                ".type": "device",
                "type": "bridge",
                "name": "br_guest",
                "ports": [],
            },
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {
                ".type": "interface",
                "proto": "static",
                "device": "eth1",
                "ipaddr": "192.168.1.2",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {
            "pool_a": {
                ".type": "dhcp",
                "interface": "guest",
                "start": "110",
                "limit": "40",
                "leasetime": "12h",
            }
        },
        "firewall": {},
    }


def test_expert_prefix_save_preserves_address_and_pool(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_small": {".type": "device", "type": "bridge", "name": "br_small"},
            "small": {
                ".type": "interface",
                "device": "br_small",
                "ipaddr": "10.77.44.129",
                "netmask": "255.255.255.128",
            },
            "wan": {".type": "interface", "proto": "dhcp"},
        },
        "dhcp": {
            "pool_small": {
                ".type": "dhcp",
                "interface": "small",
                "start": "2",
                "limit": "10",
                "leasetime": "12h",
            }
        },
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    update_network(
        "small",
        ipaddr="10.77.44.129",
        prefix=25,
        start=2,
        limit=10,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
    )

    assert snapshots["network"]["small"]["ipaddr"] == "10.77.44.129"
    assert snapshots["network"]["small"]["netmask"] == "255.255.255.128"
    assert snapshots["dhcp"]["pool_small"]["start"] == "2"
    assert snapshots["dhcp"]["pool_small"]["limit"] == "10"


def test_pool_less_network_address_change_keeps_pool_offsets(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_router": {".type": "device", "type": "bridge", "name": "br_router"},
            "router": {
                ".type": "interface",
                "device": "br_router",
                "ipaddr": "10.77.47.100",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp"},
        },
        "dhcp": {
            "pool_a": {
                ".type": "dhcp",
                "interface": "router",
                "start": "101",
                "limit": "154",
                "leasetime": "12h",
            }
        },
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    update_network(
        "router",
        ipaddr="10.77.48.100",
        prefix=24,
        start=101,
        limit=154,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
    )

    assert snapshots["network"]["router"]["ipaddr"] == "10.77.48.100"
    assert snapshots["dhcp"]["pool_a"]["start"] == "101"
    assert snapshots["dhcp"]["pool_a"]["limit"] == "154"


def test_network_page_reads_pool_by_interface_association(monkeypatch):
    snapshots = _associated_pool_snapshots()
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: [])

    page = network_page()

    guest = next(card for card in page["networks"] if card["name"] == "guest")
    assert guest["start"] == 110
    assert guest["limit"] == 40
    assert guest["ignore"] is False


def test_rename_updates_pool_with_associated_key(monkeypatch: pytest.MonkeyPatch):
    snapshots = _associated_pool_snapshots()
    _patch_uci_snapshots(monkeypatch, snapshots)

    _rename_extra_net("guest", "visitors")

    assert snapshots["dhcp"]["pool_a"]["interface"] == "visitors"
    assert "visitors" not in snapshots["dhcp"]


def test_delete_removes_pool_with_associated_key(monkeypatch: pytest.MonkeyPatch):
    snapshots = _associated_pool_snapshots()
    _patch_uci_snapshots(monkeypatch, snapshots)

    delete_network("guest")

    assert "pool_a" not in snapshots["dhcp"]


def test_rename_rejects_unknown_owned_rule_before_writes(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {
            "ezui_rule_legacy": {
                ".type": "rule",
                "ezui_type": "rule",
                "src": "guest",
                "dest": "wan",
            }
        },
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    before = copy.deepcopy(snapshots)
    with pytest.raises(ValueError, match="external firewall"):
        _rename_extra_net("guest", "visitors")
    assert snapshots == before


def test_rename_rejects_external_firewall_reference_before_writes(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {"stock_rule": {".type": "rule", "src": "guest", "dest": "wan"}},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    before = copy.deepcopy(snapshots)
    with pytest.raises(ValueError, match="external firewall"):
        _rename_extra_net("guest", "visitors")
    assert snapshots == before


def test_rename_rejects_external_network_or_dhcp_reference_before_writes(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
            "stock_alias": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    before = copy.deepcopy(snapshots)
    with pytest.raises(ValueError, match="external network"):
        _rename_extra_net("guest", "visitors")
    assert snapshots == before

    snapshots["network"].pop("stock_alias")
    snapshots["dhcp"]["stock_pool"] = {".type": "host", "interface": "guest"}
    before = copy.deepcopy(snapshots)
    with pytest.raises(ValueError, match="external DHCP"):
        _rename_extra_net("guest", "visitors")
    assert snapshots == before


def test_delete_removes_owned_dependents_and_rejects_external_reference(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {
        "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
        "guest": {
            ".type": "interface",
            "device": "br_guest",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.0",
        },
    }
    dhcp = {
        "guest": {".type": "dhcp", "interface": "guest"},
        "ezui_h_abc123": {".type": "host", "ip": "10.20.0.9"},
    }
    firewall = {
        "ezui_z_guest": {".type": "zone", "name": "guest", "network": "guest"},
        "ezui_rule_abc123": {
            ".type": "rule",
            "ezui_type": "rule",
            "ezui_section": "zone",
            "src": "guest",
            "dest": "*",
        },
    }
    snapshots = {"network": network, "dhcp": dhcp, "firewall": firewall}
    deleted = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    _patch_delete(monkeypatch, snapshots, lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda _argv: "")
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    delete_network("guest")
    assert ("network", "guest") in deleted
    assert ("dhcp", "ezui_h_abc123") in deleted
    assert ("firewall", "ezui_rule_abc123") in deleted


def test_delete_cascade_reads_dhcp_once_for_all_reservations(monkeypatch: pytest.MonkeyPatch):
    network = {
        "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
        "guest": {
            ".type": "interface",
            "device": "br_guest",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.0",
        },
    }
    dhcp = {
        "guest": {".type": "dhcp", "interface": "guest"},
        "ezui_h_a": {
            ".type": "host",
            "mac": "02:00:00:00:00:01",
            "ip": "10.20.0.10",
            "name": "one",
        },
        "ezui_h_b": {
            ".type": "host",
            "mac": "02:00:00:00:00:02",
            "ip": "10.20.0.11",
            "name": "two",
        },
    }
    snapshots = {"network": network, "dhcp": dhcp, "firewall": {}}
    reads = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda _argv: "")
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    _patch_delete(monkeypatch, snapshots, lambda *args: None)
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: reads.append(config) or snapshots[config],
    )

    delete_network("guest")

    assert reads == ["network", "dhcp", "firewall", "wireless", "network", "dhcp", "dhcp"]
    assert "ezui_h_a" not in snapshots["dhcp"]
    assert "ezui_h_b" not in snapshots["dhcp"]


def test_delete_removes_zone_by_membership_not_section_name(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {
            "cfg_guest": {".type": "zone", "name": "guest", "network": "guest"},
        },
    }
    deleted = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    _patch_delete(monkeypatch, snapshots, lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda _argv: "")
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())

    delete_network("guest")

    assert ("firewall", "cfg_guest") in deleted


def test_delete_rejects_external_firewall_reference_before_commit(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {"stock_rule": {".type": "rule", "src": "guest", "dest": "wan"}},
        "wireless": {},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    with pytest.raises(ValueError, match="external firewall"):
        delete_network("guest")


def test_delete_accepts_owned_firewall_reference(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {
            "ezui_lab_guard": {
                ".type": "redirect",
                "ezui_type": "forward",
                "src": "guest",
                "dest": "wan",
            }
        },
    }
    deleted = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    _patch_delete(monkeypatch, snapshots, lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deleted.append(args))
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: None)
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    delete_network("guest")
    assert ("firewall", "ezui_lab_guard") in deleted


def test_rename_preserves_unrelated_dhcp_key(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {"visitors": {".type": "host", "name": "unrelated", "ip": "10.20.0.9"}},
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    _rename_extra_net("guest", "visitors")

    assert snapshots["dhcp"]["visitors"]["name"] == "unrelated"


def test_wireless_reference_rejects_network_delete_or_rename(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {"guest": {".type": "dhcp", "interface": "guest"}},
        "firewall": {},
        "wireless": {"radio0_iface": {".type": "wifi-iface", "network": "guest"}},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    with pytest.raises(ValueError, match="wireless"):
        _rename_extra_net("guest", "visitors")
    with pytest.raises(ValueError, match="wireless"):
        delete_network("guest")


def test_rename_updates_inbound_forwarding_identity(monkeypatch: pytest.MonkeyPatch):
    network = {
        "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
        "guest": {".type": "interface", "device": "br_guest"},
    }
    firewall = {
        "ezui_f_wan_guest": {
            ".type": "forwarding",
            "src": "wan",
            "dest": "guest",
        }
    }
    snapshots = {"network": network, "dhcp": {}, "firewall": firewall}
    _patch_uci_snapshots(monkeypatch, snapshots)

    _rename_extra_net("guest", "visitors")

    assert "ezui_f_wan_guest" in firewall
    assert firewall["ezui_f_wan_guest"]["dest"] == "visitors"
    assert firewall["ezui_f_wan_guest"]["name"] == "EZUI wan to visitors"
    assert forwarding_section("wan", "visitors") not in firewall


def test_disabled_extra_network_save_keeps_pool_outside_small_subnet(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {
        "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
        "guest": {
            ".type": "interface",
            "device": "br_guest",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.240",
        },
        "wan": {".type": "interface", "proto": "dhcp"},
    }
    dhcp = {"guest": {".type": "dhcp", "interface": "guest"}}
    snapshots = {"network": network, "dhcp": dhcp, "firewall": {}, "wireless": {}}
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    seen = []
    monkeypatch.setattr(
        "ezui.core.pending.commit_now", lambda configs, mutate: seen.append(configs)
    )
    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=28,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=False,
        internet=False,
    )
    assert seen == [["network", "dhcp", "firewall"]]
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    with pytest.raises(ValueError, match="outside the LAN"):
        update_network(
            "guest",
            ipaddr="10.20.0.1",
            prefix=28,
            start=100,
            limit=150,
            leasetime="12h",
            dhcp_enabled=True,
            internet=False,
        )


def test_unchanged_extra_save_preserves_unrelated_same_name_dhcp_host(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {"guest": {".type": "host", "name": "guest"}},
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
    )

    assert snapshots["dhcp"]["guest"]["name"] == "guest"


def test_rename_rejects_bridge_device_collision_before_writes(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
            "stock_bridge": {".type": "device", "type": "bridge", "name": "br_visitors"},
        },
        "dhcp": {},
        "firewall": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    before = copy.deepcopy(snapshots)
    with pytest.raises(ValueError, match="already used"):
        _rename_extra_net("guest", "visitors")
    assert snapshots == before


def test_rename_supports_another_rename_and_reuses_the_old_name(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {
        "ezui_bd_guest": {
            ".type": "device",
            "type": "bridge",
            "name": "br_guest",
            "ports": [],
        },
        "guest": {
            ".type": "interface",
            "device": "br_guest",
            "proto": "static",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.0",
        },
        "ezui_vd_visitors_eth0": {
            ".type": "device",
            "type": "8021q",
            "name": "eth0.99",
            "ifname": "eth0",
            "vid": "99",
        },
        "wan": {".type": "interface", "proto": "dhcp"},
    }
    dhcp = {"guest": {".type": "dhcp", "interface": "guest"}}
    firewall = {
        "ezui_z_guest": {".type": "zone", "name": "guest", "network": ["guest"]},
        "ezui_r_guest_svc": {
            ".type": "rule",
            "ezui_type": "service",
            "src": "guest",
            "name": "EZUI guest DNS and DHCP",
        },
        "ezui_f_guest_wan": {
            ".type": "forwarding",
            "src": "guest",
            "dest": "wan",
            "name": "EZUI guest to wan",
        },
    }
    snapshots = {"network": network, "dhcp": dhcp, "firewall": firewall}
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr("ezui.core.network.logic._detach_ports", lambda *args: None)

    assert _rename_extra_net("guest", "visitors") == "visitors"
    assert _rename_extra_net("visitors", "again") == "again"
    assert "again" in network
    assert "ezui_bd_guest" in network
    assert "ezui_vd_visitors_eth0" in network

    _create_network(
        "guest",
        vid=None,
        untagged=["eth2"],
        tagged=[],
        ipaddr="10.30.0.1",
        netmask="255.255.255.0",
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=True,
        hosts=None,
        network=network,
        dhcp=dhcp,
        firewall=firewall,
        wan_zone="wan",
    )

    assert network["guest"]["device"] == "br_guest"
    assert "ezui_bd_guest" in network
    assert "ezui_z_guest" in firewall
    assert any(
        body.get(".type") == "zone" and body.get("name") == "guest" for body in firewall.values()
    )
    assert any(
        body.get(".type") == "rule"
        and body.get("ezui_type") == "service"
        and body.get("name") == "EZUI guest DNS and DHCP"
        for body in firewall.values()
    )
    assert any(
        body.get(".type") == "forwarding"
        and body.get("src") == "guest"
        and body.get("dest") == "wan"
        for body in firewall.values()
    )


def test_rename_rejects_orphaned_inbound_forwarding_id_before_writes(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {".type": "interface", "device": "br_guest"},
        },
        "dhcp": {},
        "firewall": {
            "ezui_f_wan_visitors": {
                ".type": "forwarding",
                "src": "wan",
                "dest": "visitors",
            }
        },
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    before = copy.deepcopy(snapshots)
    with pytest.raises(ValueError, match="already used"):
        _rename_extra_net("guest", "visitors")
    assert snapshots == before


def test_created_pool_keeps_settings_when_dhcp_is_off(monkeypatch):
    from ezui.core.dhcp import pools

    writes = []
    options = []
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {})
    monkeypatch.setattr("ezui.core.uci.write", lambda *args: writes.append(args))
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: options.append(args))

    assert pools.write(
        "kids",
        start=100,
        limit=150,
        leasetime="4h",
        enabled=False,
    )
    assert writes == [("dhcp", "kids", "dhcp")]
    assert ("dhcp", "kids", "leasetime", "4h") in options
    assert ("dhcp", "kids", "dhcpv4", "disabled") in options


def test_pool_ipv6_toggle_writes_ra_dhcpv6_and_preserves_ipv4(
    monkeypatch: pytest.MonkeyPatch,
):
    from ezui.core.dhcp import pools

    snapshots = {
        "dhcp": {
            "guest": {
                ".type": "dhcp",
                "interface": "guest",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
                "dhcpv4": "server",
            }
        }
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    pool = snapshots["dhcp"]["guest"]

    assert pools.write("guest", ipv6=True) is True
    assert pool["ra"] == "server" and pool["dhcpv6"] == "server"
    assert pool["ra_slaac"] == "1"
    assert pool["ra_flags"] == ["managed-config", "other-config"]
    assert pool["dhcpv4"] == "server"
    assert pools.write("guest", ipv6=True) is False

    assert pools.write("guest", ipv6=False) is True
    assert pool["ra"] == "disabled" and pool["dhcpv6"] == "disabled"
    assert "ra_slaac" not in pool and "ra_flags" not in pool
    assert pool["dhcpv4"] == "server"
    assert pools.write("guest", ipv6=False) is False


def test_network_interface_ipv6_assignment_toggles(monkeypatch: pytest.MonkeyPatch):
    snapshots = {"network": {"guest": {".type": "interface", "proto": "static"}}}
    _patch_uci_snapshots(monkeypatch, snapshots)
    body = snapshots["network"]["guest"]

    assert networks.write("guest", ipv6=True) is True
    assert body["ip6assign"] == "60"
    assert networks.write("guest", ipv6=True) is False
    assert networks.write("guest", ipv6=False) is True
    assert "ip6assign" not in body
    assert networks.write("guest", ipv6=False) is False


def test_update_network_ipv6_toggle_changes_interface_and_pool(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
        },
        "dhcp": {
            "guest": {
                ".type": "dhcp",
                "interface": "guest",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
            }
        },
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr("ezui.core.network.logic._sync_internet", lambda *args: None)
    monkeypatch.setattr("ezui.core.network.logic._live_subnet", lambda _device: None)

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
        ipv6_enabled=True,
    )
    assert snapshots["network"]["guest"]["ip6assign"] == "60"
    pool = snapshots["dhcp"]["guest"]
    assert pool["ra"] == "server" and pool["dhcpv6"] == "server"

    update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=False,
        ipv6_enabled=False,
    )
    assert "ip6assign" not in snapshots["network"]["guest"]
    assert pool["ra"] == "disabled" and pool["dhcpv6"] == "disabled"


def test_update_lan_ipv6_toggle_changes_interface_and_pool(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "proto": "static",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {
            "lan": {
                ".type": "dhcp",
                "interface": "lan",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
                "dhcpv4": "server",
            }
        },
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr("ezui.core.network.logic.tailscale.sync_if_enabled", lambda: None)

    update_lan(**_lan_kwargs(ipv6_enabled=True))
    assert snapshots["network"]["lan"]["ip6assign"] == "60"
    pool = snapshots["dhcp"]["lan"]
    assert pool["ra"] == "server" and pool["dhcpv6"] == "server"
    assert pool["ra_slaac"] == "1"
    assert pool["ra_flags"] == ["managed-config", "other-config"]

    update_lan(**_lan_kwargs(ipv6_enabled=False))
    assert "ip6assign" not in snapshots["network"]["lan"]
    assert pool["ra"] == "disabled" and pool["dhcpv6"] == "disabled"
    assert "ra_slaac" not in pool and "ra_flags" not in pool
    assert pool["dhcpv4"] == "server"


def test_network_page_reports_custom_network_ipv6_state(
    monkeypatch: pytest.MonkeyPatch,
):
    snapshots = {
        "network": {
            "wan": {".type": "interface", "proto": "dhcp"},
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
                "ip6assign": "60",
            },
        },
        "dhcp": {
            "guest": {
                ".type": "dhcp",
                "interface": "guest",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
                "ra": "server",
                "dhcpv6": "server",
            }
        },
        "firewall": {},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.devices.list_devices", lambda: [])
    monkeypatch.setattr("ezui.core.network.logic.ports.physical", lambda: [])

    guest = next(card for card in network_page()["networks"] if card["name"] == "guest")
    assert guest["ipv6"] is True
    snapshots["dhcp"]["guest"]["ra"] = "disabled"
    guest = next(card for card in network_page()["networks"] if card["name"] == "guest")
    assert guest["ipv6"] is False


def test_pool_write_reads_dhcp_once(monkeypatch):
    from ezui.core.dhcp import pools

    reads: list[str] = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: reads.append(config) or {})
    monkeypatch.setattr("ezui.core.uci.write", lambda *_args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *_args: None)

    assert pools.write("kids", start=100, limit=150, leasetime="12h", enabled=True)
    assert reads == ["dhcp"]


def test_ignored_interface_without_pool_skips_pool_write(monkeypatch):
    from ezui.core.network import logic as network_module

    snapshots = {
        "network": {
            "ezui_bd_guest": {
                ".type": "device",
                "type": "bridge",
                "name": "br_guest",
                "ports": [],
            },
            "guest": {
                ".type": "interface",
                "proto": "static",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {},
        "firewall": {},
    }
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.network.logic.networks.write", lambda *args, **kwargs: False)
    monkeypatch.setattr("ezui.core.network.logic._replace_hosts", lambda *args: False)
    monkeypatch.setattr("ezui.core.network.logic._sync_internet", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.commit", lambda *args: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: "")
    monkeypatch.setattr(
        "ezui.core.network.logic.pools.write",
        lambda *args, **kwargs: pytest.fail("created a pool"),
    )

    network_module.update_network(
        "guest",
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=False,
        internet=False,
    )


def test_network_creation_refuses_an_occupied_generated_section(monkeypatch: pytest.MonkeyPatch):
    section = forwarding_section("kids", "wan")
    snapshots = {
        "network": {"wan": {".type": "interface", "device": "eth1"}},
        "dhcp": {},
        "firewall": {
            section: {
                ".type": "forwarding",
                "src": "kids",
                "dest": "wan",
                "name": "stock",
            }
        },
    }
    writes = []
    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: writes.append(("set", args)))
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: writes.append(("set", args)))
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: writes.append(("set", args)))
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: writes.append(("set", args)))
    monkeypatch.setattr("ezui.core.network.logic.run", lambda *args, **kwargs: "")
    monkeypatch.setattr(
        "ezui.core.network.logic._detach_ports",
        lambda *args: pytest.fail("must check identities before detaching ports"),
    )
    with pytest.raises(ValueError, match="already in use"):
        create_bridge_network(
            "kids",
            ports=["eth0"],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=False,
            internet=True,
        )
    with pytest.raises(ValueError, match="already in use"):
        create_bridge_network(
            "kids",
            ports=["eth0"],
            ipaddr="10.20.0.1",
            prefix=24,
            dhcp_enabled=False,
            internet=False,
        )
    assert writes == []


def test_lan_projection_uses_the_unambiguous_wan_identity():
    before = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp"},
        },
        "dhcp": {"lan": {".type": "dhcp", "interface": "lan"}},
        "firewall": {},
    }
    after = project_lan(
        before,
        ipaddr="10.0.0.1",
        netmask="255.255.255.0",
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=True,
        host_plan=None,
        wan_zone="wan",
        ipv6_enabled=False,
    )
    assert after["firewall"][forwarding_section("lan", "wan")] == {
        ".type": "forwarding",
        "src": "lan",
        "dest": "wan",
        "name": "EZUI lan to wan",
    }


def test_lan_projection_updates_the_associated_pool_key():
    before = {
        "network": {
            "lan": {
                ".type": "interface",
                "device": "br-lan",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {
            "pool_a": {
                ".type": "dhcp",
                "interface": "lan",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
                "dhcpv4": "server",
            }
        },
        "firewall": {},
    }
    after = project_lan(
        before,
        ipaddr="10.0.0.1",
        netmask="255.255.255.0",
        start=110,
        limit=40,
        leasetime="12h",
        dhcp_enabled=True,
        internet=None,
        host_plan=None,
        wan_zone="wan",
        ipv6_enabled=False,
    )
    assert "lan" not in after["dhcp"]
    assert after["dhcp"]["pool_a"]["start"] == "110"
    assert after["dhcp"]["pool_a"]["limit"] == "40"

    after = project_lan(
        before,
        ipaddr="10.0.0.1",
        netmask="255.255.255.0",
        start=110,
        limit=40,
        leasetime="12h",
        dhcp_enabled=False,
        internet=None,
        host_plan=None,
        wan_zone="wan",
        ipv6_enabled=False,
    )
    assert "lan" not in after["dhcp"]
    assert after["dhcp"]["pool_a"]["dhcpv4"] == "disabled"


def test_lan_projection_applies_ipv6_toggle():
    before = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {
            "lan": {
                ".type": "dhcp",
                "interface": "lan",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
                "dhcpv4": "server",
            }
        },
        "firewall": {},
    }
    after = project_lan(
        before,
        ipaddr="10.0.0.1",
        netmask="255.255.255.0",
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        ipv6_enabled=True,
        internet=None,
        host_plan=None,
        wan_zone="wan",
    )
    assert after["network"]["lan"]["ip6assign"] == "60"
    assert after["dhcp"]["lan"]["ra"] == "server"
    assert after["dhcp"]["lan"]["dhcpv6"] == "server"
    assert after["dhcp"]["lan"]["ra_slaac"] == "1"
    assert after["dhcp"]["lan"]["ra_flags"] == ["managed-config", "other-config"]
    assert "ip6assign" not in before["network"]["lan"]
    assert "ra" not in before["dhcp"]["lan"]

    off = project_lan(
        after,
        ipaddr="10.0.0.1",
        netmask="255.255.255.0",
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        ipv6_enabled=False,
        internet=None,
        host_plan=None,
        wan_zone="wan",
    )
    assert "ip6assign" not in off["network"]["lan"]
    assert off["dhcp"]["lan"]["ra"] == "disabled"
    assert off["dhcp"]["lan"]["dhcpv6"] == "disabled"
    assert "ra_slaac" not in off["dhcp"]["lan"]
    assert "ra_flags" not in off["dhcp"]["lan"]


def test_pool_write_allocates_a_free_key_when_canonical_is_occupied(monkeypatch):
    from ezui.core.dhcp import pools

    state = {"visitors": {".type": "host", "name": "unrelated"}}
    writes = []
    options = []
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr(
        "ezui.core.uci.write",
        lambda _config, section, _type: writes.append(section),
    )
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda _config, section, option, value: options.append((section, option, value)),
    )

    assert pools.write("visitors", start=100, limit=150, leasetime="12h", enabled=True)
    assert writes and writes[0].startswith("ezui_p_")
    assert ("interface", "visitors") in {(option, value) for _section, option, value in options}


def test_pool_write_retains_its_key_on_rename(monkeypatch):
    from ezui.core.dhcp import pools

    state = {"pool_a": {".type": "dhcp", "interface": "old", "start": "100"}}
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)

    assert pools.write("new", old_name="old")

    assert "new" not in state
    assert state["pool_a"]["interface"] == "new"


def test_lan_change_rejects_multiple_associated_pools():
    network = {
        "lan": {
            ".type": "interface",
            "device": "br-lan",
            "ipaddr": "10.0.0.1",
            "netmask": "255.255.255.0",
        }
    }
    dhcp = {
        "pool_a": {".type": "dhcp", "interface": "lan"},
        "pool_b": {".type": "dhcp", "interface": "lan"},
    }

    with pytest.raises(ValueError, match="multiple DHCP pools"):
        _validate_lan_change(
            network,
            dhcp,
            ipaddr="10.0.0.1",
            netmask="255.255.255.0",
            start=100,
            limit=150,
            leasetime="12h",
            hosts=None,
        )


def test_update_network_rejects_multiple_associated_pools(monkeypatch: pytest.MonkeyPatch):
    snapshots = {
        "network": {
            "ezui_bd_guest": {".type": "device", "type": "bridge", "name": "br_guest"},
            "guest": {
                ".type": "interface",
                "device": "br_guest",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
        },
        "dhcp": {
            "pool_a": {".type": "dhcp", "interface": "guest"},
            "pool_b": {".type": "dhcp", "interface": "guest"},
        },
        "firewall": {},
        "wireless": {},
    }
    _patch_uci_snapshots(monkeypatch, snapshots)

    with pytest.raises(ValueError, match="multiple DHCP pools"):
        update_network(
            "guest",
            ipaddr="10.20.0.1",
            prefix=24,
            start=100,
            limit=150,
            leasetime="12h",
            dhcp_enabled=True,
            internet=False,
        )


def _lan_kwargs(**overrides):
    values = {
        "ipaddr": "10.0.0.1",
        "prefix": 24,
        "start": 100,
        "limit": 150,
        "leasetime": "12h",
        "dhcp_enabled": True,
        "ipv6_enabled": False,
        "internet": None,
        "hosts": None,
        "ports": None,
        "origin": "",
        "owner": "owner",
    }
    values.update(overrides)
    return values


def _patch_update_lan(monkeypatch: pytest.MonkeyPatch, calls: list, *, lan_type="interface"):
    from contextlib import nullcontext

    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=["lan"], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.firewall.zones.networks", lambda _zone: set())
    monkeypatch.setattr("ezui.core.lan_transition.operation", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr("ezui.core.run.command_budget", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.application_guard", lambda *args, **kwargs: nullcontext())
    snapshots = {
        "network": {
            "lan": {
                ".type": lan_type,
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {"lan": {".type": "dhcp", "interface": "lan"}},
        "firewall": {},
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: snapshots[config],
    )
    monkeypatch.setattr(
        "ezui.core.network.logic._save_lan",
        lambda **kwargs: calls.append(("save", kwargs)),
    )
    monkeypatch.setattr(
        "ezui.core.lan_transition.prepare",
        lambda *args, **kwargs: calls.append(("prepare", args, kwargs)) or None,
    )


def test_update_lan_reserves_rollback_time_after_the_normal_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from contextlib import nullcontext

    from ezui.core import run as runner
    from ezui.core import uci
    from ezui.core.application import ApplicationError

    clock = {"now": 10.0}
    launched = []
    monkeypatch.setattr(runner.time, "clock_gettime", lambda _clock: clock["now"])
    monkeypatch.setattr(runner.os, "killpg", lambda *_args: pytest.fail("unexpected signal"))

    class Process:
        def __init__(self, argv):
            self.argv = argv
            self.returncode = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def communicate(self, input=None, timeout=None):
            launched.append((self.argv, timeout))
            return "", ""

    monkeypatch.setattr(runner.subprocess, "Popen", lambda argv, **_kwargs: Process(argv))
    directory = tmp_path / "etc/config"
    directory.mkdir(parents=True)
    config = directory / "network"
    config.write_text("original")

    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=["lan"], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.firewall.zones.networks", lambda _zone: set())
    monkeypatch.setattr("ezui.core.lan_transition.operation", lambda *args, **kwargs: nullcontext())
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _config: {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
    )

    def failing_save(**_args):
        with uci.transaction(["network"]):
            config.write_text("partially committed")
            clock["now"] = 26.0
            uci.commit("network")

    monkeypatch.setattr("ezui.core.network.logic._save_lan", failing_save)

    with pytest.raises(ApplicationError):
        update_lan(**_lan_kwargs())

    assert config.read_text() == "original"
    assert launched[-1] == (["uci", "revert", "network"], 26.0)
    assert uci.recovery_required() is False
    assert runner._BUDGET.deadline is None


def test_update_lan_selects_ordinary_save_before_planning(monkeypatch: pytest.MonkeyPatch):
    calls = []
    _patch_update_lan(monkeypatch, calls)

    assert update_lan(**_lan_kwargs()) is None

    expected = _lan_kwargs()
    expected.pop("origin")
    expected.pop("owner")
    assert calls == [("save", expected)]


def test_update_lan_preflight_reads_only_network(monkeypatch: pytest.MonkeyPatch):
    calls = []
    reads = []
    _patch_update_lan(monkeypatch, calls)
    snapshots = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {"lan": {".type": "dhcp", "interface": "lan"}},
        "firewall": {},
    }
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda config: reads.append(config) or snapshots[config],
    )

    update_lan(**_lan_kwargs())

    assert reads == ["network"]


def test_update_lan_selects_recovery_for_an_address_change(monkeypatch: pytest.MonkeyPatch):
    calls = []
    _patch_update_lan(monkeypatch, calls)
    values = _lan_kwargs(ipaddr="10.0.0.2")

    assert update_lan(**values) is None

    kind, args, kwargs = calls[0]
    assert kind == "prepare"
    assert args[0]["network"]["lan"]["ipaddr"] == "10.0.0.1"
    assert args[1]["network"]["lan"]["ipaddr"] == "10.0.0.2"
    assert kwargs["old_ip"] == "10.0.0.1"
    assert kwargs["new_ip"] == "10.0.0.2"
    assert kwargs["old_prefix"] == 24
    assert kwargs["new_prefix"] == 24
    assert kwargs["origin"] == ""
    assert kwargs["owner"] == "owner"


def test_update_lan_refuses_lan_in_the_wan_zone_before_planning(
    monkeypatch: pytest.MonkeyPatch,
):
    calls = []
    _patch_update_lan(monkeypatch, calls)
    monkeypatch.setattr("ezui.core.firewall.zones.networks", lambda _zone: {"lan"})

    with pytest.raises(ValueError, match="WAN-zone"):
        update_lan(**_lan_kwargs())

    assert calls == []


def test_update_lan_saves_when_lan_is_not_a_listener(monkeypatch: pytest.MonkeyPatch):
    calls = []
    _patch_update_lan(monkeypatch, calls)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )

    update_lan(**_lan_kwargs())

    expected = _lan_kwargs()
    expected.pop("origin")
    expected.pop("owner")
    assert calls == [("save", expected)]


def test_update_lan_rejects_a_missing_lan_interface_before_planning(
    monkeypatch: pytest.MonkeyPatch,
):
    calls = []
    _patch_update_lan(monkeypatch, calls, lan_type="device")

    with pytest.raises(ValueError, match="LAN interface is missing"):
        update_lan(**_lan_kwargs())

    assert calls == []


def test_internet_forwarding_avoids_an_unrelated_occupant(monkeypatch: pytest.MonkeyPatch):
    section = forwarding_section("guest", "wan")
    snap = {"firewall": {section: {".type": "rule", "name": "stock"}}}
    monkeypatch.setattr("ezui.config.load", lambda: SimpleNamespace(wan_zone="wan"))
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: snap["firewall"])
    writes = []
    monkeypatch.setattr(
        "ezui.core.uci.write",
        lambda _config, name, _type: writes.append(name),
    )
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr(
        "ezui.core.network.logic.forwardings.delete",
        lambda *args: pytest.fail("must not delete an unrelated section"),
    )

    _sync_internet(snap["firewall"], set(), "guest", True, "wan")

    assert writes and writes[0] != section
    assert snap["firewall"][section]["name"] == "stock"


def test_rename_updates_only_the_matching_underscore_forwarding(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {
        "ezui_bd_a_b": {".type": "device", "type": "bridge", "name": "br_a_b"},
        "a_b": {".type": "interface", "device": "br_a_b"},
        "a": {".type": "interface", "device": "br_a"},
    }
    firewall = {
        forwarding_section("a_b", "c"): {
            ".type": "forwarding",
            "src": "a_b",
            "dest": "c",
            "name": "EZUI a_b to c",
            "family": "ipv4",
        },
        forwarding_section("a", "b_c"): {
            ".type": "forwarding",
            "src": "a",
            "dest": "b_c",
            "name": "EZUI a to b_c",
            "enabled": "1",
        },
    }
    snapshots = {"network": network, "dhcp": {}, "firewall": firewall}
    _patch_uci_snapshots(monkeypatch, snapshots)

    _rename_extra_net("a_b", "x_y")

    moved = firewall[forwarding_section("a_b", "c")]
    assert moved["src"] == "x_y"
    assert moved["dest"] == "c"
    assert moved["name"] == "EZUI x_y to c"
    assert moved["family"] == "ipv4"
    other = firewall[forwarding_section("a", "b_c")]
    assert other["src"] == "a"
    assert other["dest"] == "b_c"
    assert other["enabled"] == "1"
    assert forwarding_section("x_y", "c") not in firewall


def test_delete_removes_only_the_deleted_networks_forwardings(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {
        "ezui_bd_a_b": {".type": "device", "type": "bridge", "name": "br_a_b"},
        "a_b": {
            ".type": "interface",
            "device": "br_a_b",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.0",
        },
        "a": {
            ".type": "interface",
            "device": "br_a",
            "ipaddr": "10.21.0.1",
            "netmask": "255.255.255.0",
        },
        "b_c": {
            ".type": "interface",
            "device": "br_b_c",
            "ipaddr": "10.22.0.1",
            "netmask": "255.255.255.0",
        },
    }
    dhcp = {"a_b": {".type": "dhcp", "interface": "a_b"}}
    firewall = {
        "ezui_z_a_b": {".type": "zone", "name": "a_b", "network": "a_b"},
        forwarding_section("a_b", "c"): {
            ".type": "forwarding",
            "src": "a_b",
            "dest": "c",
            "family": "ipv4",
        },
        forwarding_section("a", "b_c"): {
            ".type": "forwarding",
            "src": "a",
            "dest": "b_c",
            "enabled": "1",
        },
    }
    snapshots = {"network": network, "dhcp": dhcp, "firewall": firewall}
    deleted = []

    def delete(config, section, option=None):
        deleted.append((config, section))
        if option is None:
            snapshots[config].pop(section, None)

    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    _patch_delete(monkeypatch, snapshots, delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda _argv: "")

    delete_network("a_b")

    assert ("firewall", "ezui_z_a_b") in deleted
    assert ("firewall", forwarding_section("a_b", "c")) in deleted
    assert ("firewall", forwarding_section("a", "b_c")) not in deleted
    remaining = snapshots["firewall"][forwarding_section("a", "b_c")]
    assert remaining["src"] == "a"
    assert remaining["dest"] == "b_c"
    assert remaining["enabled"] == "1"


def _prefixed_vlan_snapshots():
    snapshots = {"network": {}, "dhcp": {}, "firewall": {}, "wireless": {}}
    for name, vid, parent, ip in (
        ("a", 10, "eth0", "10.10.0.1"),
        ("a_b", 20, "eth1", "10.20.0.1"),
    ):
        snapshots["network"][f"ezui_vd_{name}_{parent}"] = {
            ".type": "device",
            "type": "8021q",
            "ifname": parent,
            "vid": str(vid),
            "name": f"{parent}.{vid}",
        }
        snapshots["network"][f"ezui_bd_{name}"] = {
            ".type": "device",
            "type": "bridge",
            "name": f"br_{name}",
            "ports": [f"{parent}.{vid}"],
        }
        snapshots["network"][name] = {
            ".type": "interface",
            "device": f"br_{name}",
            "ipaddr": ip,
            "netmask": "255.255.255.0",
            "ezui_vid": str(vid),
        }
    snapshots["network"]["ezui_vd_a_b_eth1"]["ezui_extra"] = "keep"
    return snapshots


def test_delete_network_preserves_prefixed_sibling_device(monkeypatch: pytest.MonkeyPatch):
    snapshots = _prefixed_vlan_snapshots()
    deleted = []

    def delete(config, section, option=None):
        deleted.append((config, section))
        if option is None:
            snapshots[config].pop(section, None)

    monkeypatch.setattr("ezui.core.uci.show", lambda config: snapshots[config])
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan"),
    )
    monkeypatch.setattr("ezui.core.pending.commit_now", lambda _configs, mutate: mutate())
    _patch_delete(monkeypatch, snapshots, delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: None)
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.network.logic.run", lambda _argv: "")

    delete_network("a")

    assert ("network", "ezui_vd_a_eth0") in deleted
    assert ("network", "ezui_vd_a_b_eth1") not in deleted
    assert snapshots["network"]["ezui_vd_a_b_eth1"]["ezui_extra"] == "keep"
    assert snapshots["network"]["a_b"]["device"] == "br_a_b"
    assert snapshots["network"]["ezui_bd_a_b"]["ports"] == ["eth1.20"]


def test_rename_vlan_preserves_prefixed_sibling_device(monkeypatch: pytest.MonkeyPatch):
    snapshots = _prefixed_vlan_snapshots()
    _patch_uci_snapshots(monkeypatch, snapshots)

    _rename_extra_net("a", "x_y")

    assert "ezui_vd_a_eth0" in snapshots["network"]
    assert "ezui_vd_x_y_eth0" not in snapshots["network"]
    assert snapshots["network"]["ezui_vd_a_b_eth1"]["ezui_extra"] == "keep"
    assert snapshots["network"]["a_b"]["device"] == "br_a_b"
    assert snapshots["network"]["ezui_bd_a_b"]["name"] == "br_a_b"
    assert snapshots["network"]["ezui_bd_a_b"]["ports"] == ["eth1.20"]
    assert snapshots["network"]["ezui_bd_a"]["name"] == "br_x_y"
    assert snapshots["network"]["x_y"]["device"] == "br_x_y"


def test_lan_projection_keeps_unchanged_reservations():
    before = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {
            "lan": {".type": "dhcp", "interface": "lan"},
            "host": {
                ".type": "host",
                "mac": "02:00:00:00:01:01",
                "ip": "10.0.0.10",
                "name": "phone",
                "leasetime": "1h",
            },
        },
        "firewall": {},
    }
    after = project_lan(
        before,
        ipaddr="10.0.0.2",
        netmask="255.255.255.0",
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=None,
        host_plan=(
            [
                {
                    "mac": "02:00:00:00:01:01",
                    "ip": "10.0.0.10",
                    "hostname": "phone",
                }
            ],
            [("02:00:00:00:01:01", "10.0.0.10", "phone")],
        ),
        wan_zone="wan",
        ipv6_enabled=False,
    )
    assert after["dhcp"]["host"] == before["dhcp"]["host"]


def test_lan_projection_uses_shared_forwarding_allocation():
    canonical = forwarding_section("lan", "wan")
    before = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp"},
        },
        "dhcp": {"lan": {".type": "dhcp", "interface": "lan"}},
        "firewall": {canonical: {".type": "rule", "name": "stock"}},
    }
    after = project_lan(
        before,
        ipaddr="10.0.0.2",
        netmask="255.255.255.0",
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=True,
        host_plan=None,
        wan_zone="wan",
        ipv6_enabled=False,
    )
    forwards = {
        section: body
        for section, body in after["firewall"].items()
        if body.get(".type") == "forwarding"
        and body.get("src") == "lan"
        and body.get("dest") == "wan"
    }
    assert len(forwards) == 1
    assert canonical not in forwards


def test_host_replacement_recreates_the_complete_desired_set(monkeypatch):
    from ezui.core.dhcp import hosts

    state = {
        "keep": {
            ".type": "host",
            "mac": "aa:bb:cc:dd:ee:ff",
            "ip": "10.0.0.5",
            "name": "phone",
            "leasetime": "1h",
        }
    }
    deletes = []
    writes = []
    options = []
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr("ezui.core.uci.delete", lambda *args: deletes.append(args))
    monkeypatch.setattr("ezui.core.uci.write", lambda *args: writes.append(args))
    monkeypatch.setattr("ezui.core.uci.set_option", lambda *args: options.append(args))

    assert hosts.replace(
        [{"mac": "aa:bb:cc:dd:ee:ff", "ip": "10.0.0.5", "hostname": "phone"}],
        [
            ("aa:bb:cc:dd:ee:ff", "10.0.0.5", "phone"),
            ("02:00:00:00:00:01", "10.0.0.6", "tablet"),
        ],
    )
    assert deletes == [("dhcp", "keep")]
    assert len(writes) == 2
    assert not any(args[2] == "leasetime" for args in options)


def test_lan_projection_replaces_changed_reservations():
    before = {
        "network": {
            "lan": {
                ".type": "interface",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {
            "lan": {".type": "dhcp", "interface": "lan"},
            "old": {
                ".type": "host",
                "mac": "02:00:00:00:01:01",
                "ip": "10.0.0.10",
                "name": "phone",
            },
        },
        "firewall": {},
    }
    after = project_lan(
        before,
        ipaddr="10.0.0.2",
        netmask="255.255.255.0",
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
        internet=None,
        host_plan=(
            [
                {
                    "mac": "02:00:00:00:01:01",
                    "ip": "10.0.0.10",
                    "hostname": "phone",
                }
            ],
            [("02:00:00:00:01:02", "10.0.0.11", "tablet")],
        ),
        wan_zone="wan",
        ipv6_enabled=False,
    )
    assert "old" not in after["dhcp"]
    hosts = [body for body in after["dhcp"].values() if body.get(".type") == "host"]
    assert [(body["mac"], body["ip"], body["name"]) for body in hosts] == [
        ("02:00:00:00:01:02", "10.0.0.11", "tablet")
    ]


def test_create_network_adds_cast_discovery_rule_when_active(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br-lan",
            "ipaddr": "10.99.0.1",
            "netmask": "255.255.255.0",
        },
        "wan": {
            ".type": "interface",
            "proto": "static",
            "device": "eth1",
            "ipaddr": "192.168.1.1",
            "netmask": "255.255.255.0",
        },
    }
    dhcp = {}
    firewall = {
        "wan_zone": {".type": "zone", "name": "wan", "network": ["wan"]},
        "lan_zone": {".type": "zone", "name": "lan", "network": ["lan"]},
    }
    snapshots = {"network": network, "dhcp": dhcp, "firewall": firewall}
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan", cast_discovery=True),
    )
    synced = []
    monkeypatch.setattr(
        "ezui.core.network.logic.discovery.sync", lambda: synced.append("sync") or True
    )

    create_bridge_network(
        "guest",
        ports=[],
        ipaddr="10.20.0.1",
        prefix=24,
        start=100,
        limit=150,
        leasetime="12h",
        dhcp_enabled=True,
    )

    assert firewall["ezui_cast_lan"]["src"] == "lan"
    assert firewall["ezui_cast_guest"]["src"] == "guest"
    assert synced == ["sync"]


def test_delete_network_keeps_global_cast_discovery_rules(
    monkeypatch: pytest.MonkeyPatch,
):
    network = {
        "lan": {
            ".type": "interface",
            "proto": "static",
            "device": "br-lan",
            "ipaddr": "10.99.0.1",
            "netmask": "255.255.255.0",
        },
        "ezui_bd_guest": {
            ".type": "device",
            "type": "bridge",
            "name": "br_guest",
            "ports": [],
        },
        "guest": {
            ".type": "interface",
            "proto": "static",
            "device": "br_guest",
            "ipaddr": "10.20.0.1",
            "netmask": "255.255.255.0",
        },
        "wan": {
            ".type": "interface",
            "proto": "static",
            "device": "eth1",
            "ipaddr": "192.168.1.1",
            "netmask": "255.255.255.0",
        },
    }
    dhcp = {"guest": {".type": "dhcp", "interface": "guest"}}
    firewall = {
        "wan_zone": {".type": "zone", "name": "wan", "network": ["wan"]},
        "lan_zone": {".type": "zone", "name": "lan", "network": ["lan"]},
        "guest_zone": {
            ".type": "zone",
            "name": "guest",
            "network": ["guest"],
        },
        "ezui_r_guest_svc": {
            ".type": "rule",
            "ezui_type": "service",
            "name": "EZUI guest DNS and DHCP",
            "src": "guest",
        },
        "ezui_cast_guest": {
            ".type": "rule",
            "ezui_type": "discovery",
            "name": "EZUI guest cast and discovery",
            "src": "guest",
        },
    }
    snapshots = {"network": network, "dhcp": dhcp, "firewall": firewall}
    _patch_uci_snapshots(monkeypatch, snapshots)
    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=[], wan_zone="wan", cast_discovery=True),
    )
    synced = []
    monkeypatch.setattr(
        "ezui.core.network.logic.discovery.sync", lambda: synced.append("sync") or True
    )

    delete_network("guest")

    assert "guest" not in network
    assert "guest_zone" not in firewall
    assert firewall["ezui_cast_lan"]["src"] == "lan"
    assert "ezui_cast_guest" not in firewall
    assert synced == ["sync"]
