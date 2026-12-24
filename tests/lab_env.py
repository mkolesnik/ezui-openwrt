"""Shared disposable E2E/staging network and dummy-client definitions."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass

_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,11}$")
_PORT = re.compile(r"^eth[0-9]+$")
_MAC = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")
_HOSTNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$")
_NAMESPACE = re.compile(r"^[a-z][a-z0-9_-]{0,14}$")
_BRIDGE = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class CustomNetwork:
    """One supported disposable network used by browser and integration tests."""

    name: str
    address: str
    prefix: int
    vlan_id: int | None = None
    tagged_port: str = ""

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError(f"bad custom-network name: {self.name!r}")
        ip = ipaddress.IPv4Address(self.address)
        if not ip.is_private:
            raise ValueError(f"custom network must be private: {self.address}")
        if not 8 <= self.prefix <= 30:
            raise ValueError(f"bad custom-network prefix: {self.prefix}")
        network = ipaddress.IPv4Network(f"{ip}/{self.prefix}", strict=False)
        if ip in {network.network_address, network.broadcast_address}:
            raise ValueError(f"custom-network address is not a host: {self.address}")
        if self.vlan_id is not None and not 2 <= self.vlan_id <= 4094:
            raise ValueError(f"bad VLAN id: {self.vlan_id}")
        if self.tagged_port and (self.vlan_id is None or not _PORT.fullmatch(self.tagged_port)):
            raise ValueError("tagged port requires a VLAN id and ethN name")

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(f"{self.address}/{self.prefix}", strict=False)

    @property
    def netmask(self) -> str:
        return str(self.network.netmask)

    @property
    def octets(self) -> tuple[str, str, str, str]:
        return tuple(self.address.split("."))  # type: ignore[return-value]

    def address_fields(self) -> dict[str, str]:
        a, b, c, _d = self.octets
        return {"a": a, "b": b, "c": c, "end": str(self.prefix)}


PORT_TEST = CustomNetwork("zzporttest1", "10.77.42.1", 24)
VLAN_TEST = CustomNetwork("zzvlantest1", "10.77.43.1", 24, vlan_id=42, tagged_port="eth0")
FIREWALL_TEST = CustomNetwork("btestnet", "10.77.7.1", 24, vlan_id=77, tagged_port="eth0")
SMALL_POOL = CustomNetwork("zzsmallpool", "10.77.44.1", 24)
SMALL_SUBNET = CustomNetwork("zzsmallsub", "10.77.46.2", 30)
INTERIOR_ROUTER = CustomNetwork("zzrouter", "10.77.47.100", 24)
WIDE_NETWORK = CustomNetwork("zzwide", "10.1.0.1", 15)
IPV6_TEST = CustomNetwork("zzipv6test", "10.77.48.1", 24, vlan_id=4090, tagged_port="eth0")

E2E_VLAN = CustomNetwork("e2evlan", "10.88.0.1", 24, vlan_id=2010, tagged_port="eth0")
E2E_RENAMED = "e2erenamed"
E2E_PAIR = CustomNetwork("e2evl_a", "10.88.1.1", 24, vlan_id=2020, tagged_port="eth0")
# Mixed case intentionally exercises server-side case preservation in browser flows.
EDIT_TEST = CustomNetwork("ZzEditNet", "10.77.9.1", 24, vlan_id=4088, tagged_port="eth0")
EDIT_RENAMED = CustomNetwork("ZzEditNew", "10.77.9.1", 24, vlan_id=4088, tagged_port="eth0")
EDIT_ADDRESS = CustomNetwork("ZzEditNew", "10.77.10.1", 24, vlan_id=4088, tagged_port="eth0")
DUMMY_CLIENT_NAME = "ezui-cust"
DUMMY_CLIENT_HOSTNAME = "ezui-cust"
DUMMY_CLIENT_MAC = "52:54:00:de:ad:01"
E2E_PAIR_PREFIXED = CustomNetwork("e2evl_a_b", "10.88.2.1", 24, vlan_id=2021, tagged_port="eth0")


def lan_ipv6_enabled(lan: dict, pool: dict) -> bool:
    assigned = str(lan.get("ip6assign") or "").strip()
    inactive = {"", "0", "off", "disabled", "no"}
    return (
        assigned.isdigit()
        and int(assigned) > 0
        and all(
            str(pool.get(option) or "").strip().lower() not in inactive
            for option in ("ra", "dhcpv6")
        )
    )


def _check_namespace(name: str) -> None:
    if not _NAMESPACE.fullmatch(name):
        raise ValueError(f"bad dummy-client namespace: {name!r}")


def _check_mac(mac: str) -> None:
    if not _MAC.fullmatch(mac.lower()):
        raise ValueError(f"bad dummy-client MAC: {mac!r}")


def client_peer(name: str) -> str:
    _check_namespace(name)
    return f"{name}-br"


def create_client_commands(name: str, mac: str, bridge: str = "br-lan") -> list[list[str]]:
    """Commands that create an owned namespaced client on a bridge."""
    _check_namespace(name)
    _check_mac(mac)
    if not _BRIDGE.fullmatch(bridge):
        raise ValueError(f"bad bridge: {bridge!r}")
    peer = client_peer(name)
    return [
        ["ip", "netns", "add", name],
        ["ip", "link", "add", name, "type", "veth", "peer", "name", peer],
        ["ip", "link", "set", peer, "master", bridge],
        ["ip", "link", "set", peer, "up"],
        ["ip", "link", "set", name, "netns", name],
        ["ip", "netns", "exec", name, "ip", "link", "set", "lo", "up"],
        ["ip", "netns", "exec", name, "ip", "link", "set", name, "address", mac.lower()],
        ["ip", "netns", "exec", name, "ip", "link", "set", name, "up"],
    ]


def dhcp_client_commands(name: str, hostname: str, attempts: int = 10) -> list[list[str]]:
    _check_namespace(name)
    if not _HOSTNAME.fullmatch(hostname):
        raise ValueError(f"bad dummy-client hostname: {hostname!r}")
    if not 1 <= attempts <= 30:
        raise ValueError(f"bad DHCP attempt count: {attempts}")
    return [
        [
            "ip",
            "netns",
            "exec",
            name,
            "udhcpc",
            "-n",
            "-R",
            "-t",
            str(attempts),
            "-i",
            name,
            "-x",
            f"hostname:{hostname}",
        ]
    ]


def delete_client_commands(name: str) -> list[list[str]]:
    _check_namespace(name)
    peer = client_peer(name)
    return [["ip", "netns", "del", name], ["ip", "link", "del", peer]]
