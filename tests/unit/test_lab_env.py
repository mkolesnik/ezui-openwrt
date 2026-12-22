"""Shared disposable lab environment definitions."""

import ipaddress

import pytest
from tests import lab_env


def test_disposable_networks_are_safe_and_distinct():
    specs = [
        lab_env.PORT_TEST,
        lab_env.VLAN_TEST,
        lab_env.FIREWALL_TEST,
        lab_env.SMALL_POOL,
        lab_env.E2E_VLAN,
        lab_env.E2E_PAIR,
        lab_env.E2E_PAIR_PREFIXED,
    ]
    assert len({spec.name for spec in specs}) == len(specs)
    assert len({spec.network for spec in specs}) == len(specs)
    for spec in specs:
        assert spec.network.is_private
        assert ipaddress.IPv4Address(spec.address) in spec.network
        assert spec.network.network_address != ipaddress.IPv4Address(spec.address)
        assert spec.network.broadcast_address != ipaddress.IPv4Address(spec.address)


def test_custom_network_address_fields():
    assert lab_env.FIREWALL_TEST.address_fields() == {
        "a": "10",
        "b": "77",
        "c": "7",
        "end": "24",
    }


def test_dummy_client_commands_are_complete_and_ordered():
    commands = lab_env.create_client_commands("ezui-dyn", "52:54:00:11:22:33")
    assert commands[0] == ["ip", "netns", "add", "ezui-dyn"]
    assert commands[1][-2:] == ["name", "ezui-dyn-br"]
    assert ["ip", "link", "set", "ezui-dyn-br", "master", "br-lan"] in commands
    assert [
        "ip",
        "netns",
        "exec",
        "ezui-dyn",
        "ip",
        "link",
        "set",
        "ezui-dyn",
        "address",
        "52:54:00:11:22:33",
    ] in commands
    assert lab_env.dhcp_client_commands("ezui-dyn", "dyn-host")[0][-1] == "hostname:dyn-host"
    assert lab_env.delete_client_commands("ezui-dyn") == [
        ["ip", "netns", "del", "ezui-dyn"],
        ["ip", "link", "del", "ezui-dyn-br"],
    ]


@pytest.mark.parametrize(
    "args",
    [
        ("bad/name", "52:54:00:11:22:33"),
        ("ezui-dyn", "not-a-mac"),
    ],
)
def test_dummy_client_commands_reject_invalid_identity(args):
    with pytest.raises(ValueError):
        lab_env.create_client_commands(*args)
