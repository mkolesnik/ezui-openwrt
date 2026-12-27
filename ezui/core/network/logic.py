"""LAN, WAN, DHCP, and VLAN changes."""

import ipaddress
import json
import logging
import re

from ezui import config as config_module
from ezui import paths
from ezui.core import application, discovery, pending, tailscale, uci
from ezui.core.application import ApplicationError
from ezui.core.dhcp import hosts, pools
from ezui.core.firewall import forwardings, redirects, rules, zones
from ezui.core.firewall import logic as firewall_logic
from ezui.core.firewall.types import EzuiType
from ezui.core.network import bridges, networks, ports, vlan_devices
from ezui.core.network import wan as wan_connection
from ezui.core.run import CommandError, run
from ezui.core.text import has_control

_UI_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,11}$")


def interface_subnet(name: str) -> tuple[ipaddress.IPv4Network, str] | None:
    body = uci.show("network").get(name) or {}
    if body.get(".type") != "interface" or name in {"loopback", "wan", "wan6"}:
        return None
    net = _subnet(body)
    router, _mask = _addr_mask(body)
    if net is None or not router:
        return None
    return net, router


def valid_host_name(value: str) -> bool:
    return bool(_HOST.fullmatch(str(value or "")))


log = logging.getLogger(__name__)
_UNSET = object()


def _check_firewall() -> None:
    try:
        run(["fw4", "check"])
    except (CommandError, OSError) as exc:
        log.warning("config apply failed: firewall validation (%s)", type(exc).__name__)
        raise


def normalize_net_name(name: str) -> str:
    raw = str(name or "")
    if has_control(raw):
        raise ValueError("bad name")
    text = raw.strip()
    if not _UI_NAME.fullmatch(text) or text.lower() in {"lan", "wan", "loopback", "tailscale"}:
        raise ValueError("bad name")
    return text


_LEASE = re.compile(r"^[1-9][0-9]*[mhdw]$")


def _addr_mask(section: dict) -> tuple[str | None, str | None]:
    raw = section.get("ipaddr")
    items = raw if isinstance(raw, list) else ([raw] if raw else [])
    if not items or not items[0]:
        return None, None
    text = str(items[0])
    if "/" in text:
        ip, prefix = text.split("/", 1)
        mask = str(ipaddress.IPv4Network(f"{ip}/{prefix}", strict=False).netmask)
        return ip, mask
    mask = section.get("netmask")
    if isinstance(mask, list):
        mask = mask[0] if mask else None
    return text, str(mask) if mask else None


def seen_ifaces() -> list[tuple[str, str, ipaddress.IPv4Network, ipaddress.IPv4Address]]:
    """LAN and extra nets: name, kernel device, subnet, router address. WAN is left out."""
    found: list[tuple[str, str, ipaddress.IPv4Network, ipaddress.IPv4Address]] = []
    for name, body in uci.show("network").items():
        if body.get(".type") != "interface" or name in {"loopback", "wan", "wan6"}:
            continue
        addr, mask = _addr_mask(body)
        if (not addr or not mask) and body.get("proto") == "dhcp":
            live = _live_subnet(body.get("device"))
            if live:
                addr, mask = live
        dev = body.get("device") or ""
        if isinstance(dev, list):
            dev = dev[0] if dev else ""
        parts = str(dev).split()
        if not parts:
            continue
        dev = parts[0]
        if not addr or not mask or not dev:
            continue
        found.append((name, dev, _net(addr, mask), ipaddress.IPv4Address(addr)))
    return found


def _net(addr: str, netmask: str) -> ipaddress.IPv4Network:
    ip = ipaddress.IPv4Address(addr)
    return ipaddress.IPv4Network(f"{ip}/{netmask}", strict=False)


def validate_lan(
    ip: str, netmask: str, start: int, limit: int, wan_ip: str | None, wan_mask: str | None
) -> None:
    lan = validate_lan_address(ip, netmask)
    _validate_pool_values(start, limit)
    first = int(lan.network_address)
    pool_first = first + start
    pool_last = pool_first + limit - 1
    router = ipaddress.IPv4Address(ip)
    if pool_first <= int(router) <= pool_last:
        raise ValueError("DHCP pool contains the router address")
    if pool_last > int(lan.broadcast_address) - 1 or pool_first <= int(lan.network_address):
        raise ValueError("DHCP pool is outside the LAN")
    if wan_ip and wan_mask:
        wan = _net(wan_ip, wan_mask)
        if lan.overlaps(wan):
            raise ValueError("LAN and WAN subnets overlap")


def validate_lan_address(ip: str, netmask: str) -> ipaddress.IPv4Network:
    lan = _net(ip, netmask)
    router = ipaddress.IPv4Address(ip)
    private = (
        router.is_private and lan.network_address.is_private and lan.broadcast_address.is_private
    )
    if not private:
        raise ValueError("LAN address must be private")
    if router not in lan or router in {lan.network_address, lan.broadcast_address}:
        raise ValueError("router address must be a host on the LAN")
    return lan


def _validate_pool_values(start: int, limit: int) -> None:
    if not 1 <= start <= 65535 or not 1 <= limit <= 65535:
        raise ValueError("DHCP start and limit must be at least 1 and no more than 65535")


def validate_wan(ip: str, netmask: str, gateway: str) -> None:
    wan = _net(ip, netmask)
    gw = ipaddress.IPv4Address(gateway)
    if gw not in wan:
        raise ValueError("gateway is outside the WAN subnet")


def validate_lease(value: str) -> None:
    if not _LEASE.fullmatch(value):
        raise ValueError("lease time looks like 12h, 30m, 1d, or 1w")


def parse_prefix(text: str) -> tuple[str, str] | None:
    for line in text.splitlines():
        parts = line.split()
        if "inet" not in parts:
            continue
        cidr = parts[parts.index("inet") + 1]
        if "/" not in cidr:
            continue
        addr, prefix = cidr.split("/", 1)
        mask = str(ipaddress.IPv4Network(f"{addr}/{prefix}", strict=False).netmask)
        return addr, mask
    return None


def _live_subnet(device: str | list | None) -> tuple[str, str] | None:
    if isinstance(device, list):
        device = device[0] if device else None
    if not device:
        return None
    text = run(["ip", "-4", "addr", "show", "dev", str(device)], check=False)
    return parse_prefix(text)


def other_subnets(network: dict, skip: set[str]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for name, body in network.items():
        if body.get(".type") != "interface" or name in skip:
            continue
        addr, mask = _addr_mask(body)
        if addr and mask:
            found.append((addr, mask))
            continue
        if body.get("proto") == "dhcp":
            live = _live_subnet(body.get("device"))
            if live:
                found.append(live)
    return found


def overlaps_existing(ip: str, mask: str, existing: list[tuple[str, str]]) -> None:
    network = _net(ip, mask)
    for addr, other in existing:
        if network.overlaps(_net(addr, other)):
            raise ValueError("subnet overlaps an existing interface")


def netmask_for(prefix: int) -> str:
    if prefix < 1 or prefix > 32:
        raise ValueError("bad prefix")
    return str(ipaddress.IPv4Network((0, prefix)).netmask)


def prefix_of(netmask: str) -> int:
    return ipaddress.IPv4Network((0, netmask)).prefixlen


def _internet_wanted(firewall: dict, src: str, wan: str, internet: bool) -> list[str]:
    """Every current destination except WAN, plus WAN when internet is on."""
    wanted = [
        str(body.get("dest") or "")
        for body in forwardings._list(firewall).values()
        if body.get("src") == src and body.get("dest") != wan
    ]
    if internet:
        wanted.append(wan)
    return wanted


def _sync_internet(
    firewall: dict,
    touched: set[str],
    src: str,
    internet: bool,
    wan_zone: str,
) -> None:
    """Set the WAN forwarding without touching the zone's other forwardings."""
    delete, add = firewall_logic.forwarding_plan(
        firewall, src, _internet_wanted(firewall, src, wan_zone, internet)
    )
    if not delete and not add:
        return
    for section in delete:
        forwardings.delete(section)
    for dest in add:
        forwardings.write(src, dest, name=forwardings.forwarding_name(src, dest))
    touched.add("firewall")


def _validate_lan_inputs(
    network: dict,
    dhcp: dict,
    *,
    ipaddr: str,
    netmask: str,
    start: int,
    limit: int,
    leasetime: str,
) -> None:
    wan = network.get("wan", {})
    wan_ip, wan_mask = _addr_mask(wan) if wan.get("proto") == "static" else (None, None)
    validate_lan(ipaddr, netmask, start, limit, wan_ip, wan_mask)
    validate_lease(leasetime)
    overlaps_existing(ipaddr, netmask, other_subnets(network, {"lan"}))
    if network.get("lan", {}).get(".type") != "interface":
        raise ValueError("LAN interface is missing")
    _check_single_pool("lan", dhcp)
    pool = _pool_section("lan", dhcp)
    if pool and pool[1].get(".type") != "dhcp":
        raise ValueError("LAN DHCP section has wrong type")


def _host_plan(
    subnet: ipaddress.IPv4Network,
    router: str,
    rows: list[dict],
    all_hosts: list[dict],
    previous: ipaddress.IPv4Network | None,
) -> tuple[list[dict], list[tuple[str, str, str]]]:
    current = (
        []
        if previous is None
        else [host for host in all_hosts if _ip_in_network(host["ip"], previous)]
    )
    current_keys = {(host["mac"], host["ip"], host["hostname"]) for host in current}
    outside = [
        host
        for host in all_hosts
        if (host["mac"], host["ip"], host["hostname"]) not in current_keys
    ]
    desired = _normalize_host_rows(rows, subnet, router)
    _validate_host_rows(desired, outside)
    return current, desired


def _validate_lan_change(
    network: dict,
    dhcp: dict,
    *,
    ipaddr: str,
    netmask: str,
    start: int,
    limit: int,
    leasetime: str,
    hosts: list[dict] | None,
) -> tuple[list[dict], list[tuple[str, str, str]]] | None:
    """Validate one complete LAN change and return its normalized host plan."""
    _validate_lan_inputs(
        network,
        dhcp,
        ipaddr=ipaddr,
        netmask=netmask,
        start=start,
        limit=limit,
        leasetime=leasetime,
    )
    if hosts is None:
        return None
    previous = _subnet(network["lan"])
    return _host_plan(
        _net(ipaddr, netmask),
        ipaddr,
        hosts,
        _host_facts(dhcp),
        previous,
    )


def update_lan(
    *,
    ipaddr: str,
    prefix: int,
    start: int,
    limit: int,
    leasetime: str,
    dhcp_enabled: bool,
    ipv6_enabled: bool,
    internet: bool | None,
    hosts: list[dict] | None,
    origin: str,
    owner: str,
    ports: list[str] | None = None,
):
    """Select the ordinary LAN save or managed recovery before planning."""
    from ezui import config as config_module
    from ezui.core import lan_transition, uci
    from ezui.core.lan_transition import COMMAND_SECONDS, RECOVERY_SECONDS
    from ezui.core.network import recovery as network_recovery
    from ezui.core.run import command_budget

    cfg = config_module.load()
    netmask = netmask_for(prefix)
    deadline = lan_transition.now()
    with (
        lan_transition.operation(["network", "dhcp", "firewall"], blocking=False),
        command_budget(
            deadline + COMMAND_SECONDS,
            recovery_deadline=deadline + COMMAND_SECONDS + RECOVERY_SECONDS,
        ),
    ):
        if "lan" not in cfg.listen_interfaces:
            _save_lan(
                ipaddr=ipaddr,
                prefix=prefix,
                start=start,
                limit=limit,
                leasetime=leasetime,
                dhcp_enabled=dhcp_enabled,
                ipv6_enabled=ipv6_enabled,
                internet=internet,
                hosts=hosts,
                ports=ports,
            )
            return None
        wan_networks = zones.networks(cfg.wan_zone)
        if "lan" in wan_networks:
            raise ValueError("Refusing WAN-zone LAN listener")
        with uci.application_guard(["network"]):
            network_now = uci.show("network")
            body = network_now.get("lan") or {}
            if body.get(".type") != "interface":
                raise ValueError("LAN interface is missing")
            old_ip, old_mask = _addr_mask(body)
        if old_ip and old_mask and (old_ip, old_mask) == (str(ipaddr), netmask):
            _save_lan(
                ipaddr=ipaddr,
                prefix=prefix,
                start=start,
                limit=limit,
                leasetime=leasetime,
                dhcp_enabled=dhcp_enabled,
                ipv6_enabled=ipv6_enabled,
                internet=internet,
                hosts=hosts,
                ports=ports,
            )
            return None
        if ports is not None:
            cleaned = _clean_ports(ports)
            if cleaned != iface_member_ports(body.get("device"), network_now):
                raise ValueError("Apply LAN port changes separately from address changes")
        with uci.application_guard(["network", "dhcp", "firewall"]):
            before = {config: uci.show(config) for config in ("network", "dhcp", "firewall")}
            body = before["network"].get("lan") or {}
            if body.get(".type") != "interface":
                raise ValueError("LAN interface is missing")
            old_ip, old_mask = _addr_mask(body)
            if not old_ip or not old_mask:
                raise ValueError("LAN address recovery needs existing IPv4 address and prefix")
            host_plan = _validate_lan_change(
                before["network"],
                before["dhcp"],
                ipaddr=ipaddr,
                netmask=netmask,
                start=start,
                limit=limit,
                leasetime=leasetime,
                hosts=hosts,
            )
            after = network_recovery.project_lan(
                before,
                ipaddr=ipaddr,
                netmask=netmask,
                start=start,
                limit=limit,
                leasetime=leasetime,
                dhcp_enabled=dhcp_enabled,
                ipv6_enabled=ipv6_enabled,
                internet=internet,
                host_plan=host_plan,
                wan_zone=cfg.wan_zone,
            )
            return lan_transition.prepare(
                before,
                after,
                old_ip=old_ip,
                old_prefix=prefix_of(old_mask),
                new_ip=ipaddr,
                new_prefix=prefix,
                origin=origin,
                owner=owner,
                wan_networks=wan_networks,
            )


def _lan_update_values() -> dict:
    network = uci.show("network")
    dhcp = uci.show("dhcp")
    body = network.get("lan") or {}
    if body.get(".type") != "interface":
        raise ValueError("LAN interface is missing")
    address, mask = _addr_mask(body)
    if not address or not mask:
        raise ValueError("LAN address is missing")
    pool_found = _pool_section("lan", dhcp)
    raw_pool = pool_found[1] if pool_found else {}
    pool_facts = pools._facts("lan", raw_pool) if pool_found else None
    default_start, default_limit = _pool_defaults(_net(address, mask), address)
    return {
        "ipaddr": address,
        "prefix": prefix_of(mask),
        "start": pool_facts["start"] if pool_facts else default_start,
        "limit": pool_facts["limit"] if pool_facts else default_limit,
        "leasetime": pool_facts["leasetime"] if pool_facts else "12h",
        "dhcp_enabled": bool(pool_facts and pool_facts["enabled"]),
        "ipv6_enabled": _ipv6_enabled(body, raw_pool),
    }


def save_lan_network(ipaddr: str, prefix: int, *, origin: str = "", owner: str = ""):
    """Change only the LAN IPv4 address/prefix, preserving saved DHCP and hosts."""
    current = _lan_update_values()
    return update_lan(
        ipaddr=ipaddr,
        prefix=prefix,
        start=current["start"],
        limit=current["limit"],
        leasetime=current["leasetime"],
        dhcp_enabled=current["dhcp_enabled"],
        ipv6_enabled=current["ipv6_enabled"],
        internet=None,
        hosts=None,
        ports=None,
        origin=origin,
        owner=owner,
    )


def save_lan_ports(ports: list[str]) -> None:
    """Change only the LAN physical member ports."""
    current = _lan_update_values()
    return update_lan(
        **current,
        internet=None,
        hosts=None,
        ports=ports,
        origin="",
        owner="",
    )


def save_lan_dhcp(
    *,
    dhcp_enabled: bool,
    start: int,
    limit: int,
    leasetime: str,
    ipv6_enabled: bool,
) -> None:
    """Change only the LAN DHCP options and IPv6 addressing switch."""
    current = _lan_update_values()
    return update_lan(
        ipaddr=current["ipaddr"],
        prefix=current["prefix"],
        start=start,
        limit=limit,
        leasetime=leasetime,
        dhcp_enabled=dhcp_enabled,
        ipv6_enabled=ipv6_enabled,
        internet=None,
        hosts=None,
        ports=None,
        origin="",
        owner="",
    )


def save_lan_internet(enabled: bool) -> None:
    """Change only LAN's WAN forwarding."""
    current = _lan_update_values()
    return update_lan(
        **current,
        internet=enabled,
        hosts=None,
        ports=None,
        origin="",
        owner="",
    )


def _save_lan(
    *,
    ipaddr: str,
    prefix: int,
    start: int,
    limit: int,
    leasetime: str,
    dhcp_enabled: bool,
    ipv6_enabled: bool,
    internet: bool | None = None,
    hosts: list[dict] | None = None,
    ports: list[str] | None = None,
) -> None:
    netmask = netmask_for(prefix)
    configs = ["network", "dhcp"]
    if internet is not None:
        configs.append("firewall")

    def mutate() -> bool:
        touched: set[str] = set()
        snap = {
            "network": uci.show("network"),
            "dhcp": uci.show("dhcp"),
        }
        if internet is not None:
            snap["firewall"] = uci.show("firewall")
        network = snap["network"]
        previous_subnet = _subnet(network["lan"])
        _validate_lan_inputs(
            network,
            snap["dhcp"],
            ipaddr=ipaddr,
            netmask=netmask,
            start=start,
            limit=limit,
            leasetime=leasetime,
        )
        if networks.write("lan", ipaddr=ipaddr, netmask=netmask, ipv6=ipv6_enabled):
            touched.add("network")
        if ports is not None:
            cleaned = _clean_ports(ports)
            if cleaned != iface_member_ports((network.get("lan") or {}).get("device"), network):
                _validate_port_change("lan", cleaned, network)
                if _apply_bridge_ports("lan", cleaned, network):
                    touched.add("network")
        if dhcp_enabled or ipv6_enabled or _pool_section("lan", snap["dhcp"]) is not None:
            if pools.write(
                "lan",
                start=int(start),
                limit=int(limit),
                leasetime=leasetime,
                enabled=dhcp_enabled,
                ipv6=ipv6_enabled,
            ):
                touched.add("dhcp")
        if internet is not None:
            _sync_internet(
                snap["firewall"], touched, "lan", internet, config_module.load().wan_zone
            )
        if hosts is not None and _replace_hosts(
            _net(ipaddr, netmask),
            ipaddr,
            hosts,
            _host_facts(snap["dhcp"]),
            previous_subnet,
        ):
            touched.add("dhcp")
        if not touched:
            return False
        for cfg in sorted(touched):
            uci.commit(cfg)
        if "firewall" in touched:
            _check_firewall()
        return touched

    changed = pending.commit_now(configs, mutate)
    if changed is not False:
        tailscale.sync_if_enabled()


def _wan_device(value) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    parts = str(value or "").split()
    return parts[0] if parts else ""


def _check_wan_port(device: str) -> None:
    if device not in ports.physical():
        raise ValueError("bad WAN port")


def save_wan(
    proto: str,
    ip: str,
    netmask: str,
    gateway: str,
    dns: list[str],
    device: str = "",
) -> None:
    if proto not in {"dhcp", "static"}:
        raise ValueError("WAN is dhcp or static")
    raw_device = str(device or "")
    if has_control(raw_device):
        raise ValueError("bad WAN port")
    selected = raw_device.strip()
    clean_dns: list[str] = []
    for item in dns:
        raw = str(item or "")
        if has_control(raw):
            raise ValueError("bad DNS")
        clean_dns.append(raw.strip())
    device_changed = False

    def mutate() -> bool:
        nonlocal device_changed
        touched: set[str] = set()
        snap = {"network": uci.show("network")}
        network = snap["network"]
        current_device = _wan_device((network.get("wan") or {}).get("device"))
        if selected and selected != current_device:
            _check_wan_port(selected)
            _detach_ports([selected], network)
            wan6 = network.get("wan6") or {}
            if (
                wan6.get(".type") == "interface"
                and _wan_device(wan6.get("device")) == current_device
            ):
                if networks.write("wan6", device=selected):
                    touched.add("network")
            device_changed = True
        if proto == "static":
            validate_wan(ip, netmask, gateway)
            for item in clean_dns:
                ipaddress.IPv4Address(item)
            overlaps_existing(ip, netmask, other_subnets(network, {"wan"}))
        if wan_connection.write(
            proto=proto,
            ipaddr=ip,
            netmask=netmask,
            gateway=gateway,
            dns=clean_dns,
            device=selected if device_changed else None,
        ):
            touched.add("network")
        if not touched:
            return False
        uci.commit("network")
        return True

    pending.commit_now(["network"], mutate)
    if device_changed:
        from ezui.core import adblock

        adblock.sync_wan_target(device=selected)


def save_wan_port(device: str) -> None:
    """Set only the WAN physical port, preserving its addressing settings."""
    raw = str(device or "")
    if has_control(raw):
        raise ValueError("bad WAN port")
    selected = raw.strip()
    changed = False

    def mutate() -> bool:
        nonlocal changed
        network = uci.show("network")
        current_device = _wan_device((network.get("wan") or {}).get("device"))
        if not selected or selected == current_device:
            return False
        _check_wan_port(selected)
        touched: set[str] = set()
        _detach_ports([selected], network)
        wan6 = network.get("wan6") or {}
        if wan6.get(".type") == "interface" and _wan_device(wan6.get("device")) == current_device:
            if networks.write("wan6", device=selected):
                touched.add("network")
        if networks.write("wan", device=selected):
            touched.add("network")
        if touched:
            uci.commit("network")
            changed = True
            return True
        return False

    pending.commit_now(["network"], mutate)
    if changed:
        from ezui.core import adblock

        adblock.sync_wan_target(device=selected)


def bounce_interface(name: str) -> None:
    from ezui.core import lan_transition

    with lan_transition.operation(["network"]):
        _bounce_interface(name)


def _bounce_interface(name: str) -> None:
    if not _UI_NAME.fullmatch(name):
        raise ValueError("bad interface")
    body = uci.show("network").get(name)
    if not body or body.get(".type") != "interface":
        raise ValueError("unknown interface")
    try:
        state = json.loads(run(["ifstatus", name]))
        if not isinstance(state.get("up"), bool):
            raise ValueError("interface state unavailable")
    except Exception as exc:
        raise ApplicationError("interface state inspection", saved=False) from exc
    if state["up"]:
        application.apply_command(
            ["/sbin/ifdown", name], "interface shutdown", saved=False, timeout=30
        )
    application.apply_command(["/sbin/ifup", name], "interface startup", saved=False)


def iface_member_ports(device: str | list | None, network: dict) -> list[str]:
    return bridges._members(device, network)


def _current_ports(name: str, network: dict) -> list[str]:
    if is_ezui_vlan(name, network):
        return vlan_port_roles(name, network)[0]
    return iface_member_ports((network.get(name) or {}).get("device"), network)


def _used_ports(network: dict, skip: str) -> set[str]:
    used: set[str] = set()
    for name, body in network.items():
        if name == skip or name == "loopback" or body.get(".type") != "interface":
            continue
        if not body.get("device"):
            continue
        used.update(iface_member_ports(body.get("device"), network))
        if is_ezui_vlan(name, network):
            used.update(vlan_port_roles(name, network)[1])
    return used


def _validate_port_change(name: str, cleaned: list[str], network: dict) -> list[str]:
    if name == "lan" and not cleaned:
        raise ValueError("choose at least one port for LAN")
    if set(cleaned) & _used_ports(network, name):
        raise ValueError("port is used by another network")
    if is_ezui_vlan(name, network):
        tagged = set(vlan_port_roles(name, network)[1])
        if tagged & set(cleaned):
            raise ValueError("Port cannot be both tagged and untagged")
    return cleaned


def _apply_bridge_ports(name: str, cleaned: list[str], network: dict) -> bool:
    iface = network.get(name) or {}
    raw_device = iface.get("device")
    if isinstance(raw_device, list):
        raw_device = raw_device[0] if raw_device else ""
    device = str(raw_device or "").split()
    wanted = device[0] if device else ""
    found: dict = {}
    for body in network.values():
        if (
            body.get(".type") == "device"
            and body.get("type") == "bridge"
            and body.get("name") == wanted
        ):
            found = body
            break
    if not found:
        raise ValueError("network bridge is missing")
    owned_vlans: list[str] = []
    if is_ezui_vlan(name, network):
        for section in _vlan_device_keys(name, network):
            vlan_name = str((network.get(section) or {}).get("name") or "")
            if vlan_name:
                owned_vlans.append(vlan_name)
    physical = set(ports.physical())
    raw_for = {}
    external: list[str] = []
    for raw in (str(item) for item in uci.as_list(found.get("ports"))):
        base = raw.split(":", 1)[0].split("@", 1)[0]
        if base in physical:
            if base in cleaned:
                raw_for.setdefault(base, raw)
        elif raw not in owned_vlans:
            external.append(raw)
    written = [raw_for.get(port, port) for port in cleaned] + owned_vlans + external
    return bridges.write(str(found.get("name")), ports=written)


def _bridge(name: str, network: dict) -> tuple[str, dict]:
    """Resolve one bridge by public device name from a bounded snapshot."""
    wanted = f"br_{name}"
    for section, body in network.items():
        if (
            body.get(".type") == "device"
            and body.get("type") == "bridge"
            and body.get("name") == wanted
        ):
            return section, body
    return "", {}


def _vlan_device_keys(name: str, network: dict) -> list[str]:
    _, bridge = _bridge(name, network)
    ports = set(uci.as_list(bridge.get("ports")))
    return [
        section
        for section, body in network.items()
        if section.startswith("ezui_vd_")
        and body.get(".type") == "device"
        and body.get("type") == "8021q"
        and body.get("name") in ports
    ]


def _vid_from_device(body: dict) -> str:
    vid = str(body.get("vid") or "").strip()
    if vid:
        return vid
    name = str(body.get("name") or "")
    if "." in name:
        tail = name.rsplit(".", 1)[-1]
        if tail.isdigit():
            return tail
    return ""


def vlan_id_of(name: str, network: dict) -> str:
    """Selected VLAN intent lives on the logical network definition."""
    return networks._vlan_id(name, network)


def vlan_port_roles(name: str, network: dict) -> tuple[list[str], list[str]]:
    """Untagged physical ports and tagged physical parents for a bridge-backed VLAN."""
    _, bridge = _bridge(name, network)
    if bridge.get("type") != "bridge":
        return ([], [])
    available = set(ports.physical())
    tagged_names: dict[str, str] = {}
    for key in _vlan_device_keys(name, network):
        body = network.get(key) or {}
        dev = str(body.get("name") or "")
        parent = (str(body.get("ifname") or "").split() or [""])[0]
        if dev and parent in available:
            tagged_names[dev] = parent
    untagged: list[str] = []
    tagged: list[str] = []
    for raw in uci.as_list(bridge.get("ports")):
        base = str(raw).split(":")[0].split("@")[0]
        if base in tagged_names:
            parent = tagged_names[base]
            if parent not in tagged:
                tagged.append(parent)
        elif base in available and base not in untagged:
            untagged.append(base)
    return (untagged, tagged)


def _sync_vlan_devices(name: str, vlan_id: int | None, tagged: list[str], network: dict) -> bool:
    """Replace EZUI-owned 8021q devices and bridge membership for one VLAN network."""
    _, bridge = _bridge(name, network)
    if bridge.get(".type") != "device" or bridge.get("type") != "bridge":
        raise ValueError("VLAN network bridge is missing")
    owned = _vlan_device_keys(name, network)
    owned_names = {str((network.get(section) or {}).get("name") or "") for section in owned}
    untagged = [
        str(raw)
        for raw in uci.as_list(bridge.get("ports"))
        if str(raw).split(":")[0].split("@")[0] not in owned_names
    ]
    wanted = {f"{parent}.{vlan_id}": parent for parent in tagged} if vlan_id is not None else {}
    changed = False
    for section in owned:
        device = str((network.get(section) or {}).get("name") or "")
        if device not in wanted:
            vlan_devices.delete(device)
            changed = True
    for device, parent in wanted.items():
        if vlan_devices.write(device, parent=parent, vlan_id=vlan_id):
            changed = True
    if bridges.write(f"br_{name}", ports=untagged + list(wanted)):
        changed = True
    return changed


def _detach_ports(values: list[str], network: dict | None = None) -> None:
    wanted = set(values)
    if not wanted:
        return
    data = uci.show("network") if network is None else network
    vlan_names: set[str] = set()
    owned_vlans: list[str] = []
    for section, body in data.items():
        if body.get(".type") != "device" or body.get("type") != "8021q":
            continue
        parts = str(body.get("ifname") or "").split()
        parent = parts[0] if parts else ""
        name = str(body.get("name") or "")
        if parent in wanted and name:
            vlan_names.add(name)
            if section.startswith("ezui_vd_"):
                owned_vlans.append(name)
    detached = wanted | vlan_names
    for body in data.values():
        if body.get(".type") != "device" or body.get("type") != "bridge":
            continue
        current = uci.as_list(body.get("ports"))
        kept = []
        for raw in current:
            base = raw.split(":", 1)[0].split("@", 1)[0]
            if base in detached:
                continue
            kept.append(raw)
        if kept != current:
            name = str(body.get("name") or "")
            if name:
                bridges.write(name, ports=kept)
    for name in owned_vlans:
        vlan_devices.delete(name)


def _validate_editable_network(
    ipaddr: str,
    netmask: str,
    start: int,
    limit: int,
    leasetime: str,
    dhcp_enabled: bool,
    network: dict,
    skip: set[str],
) -> None:
    """Validate the address, pool, and lease shared by create and update."""
    if dhcp_enabled:
        validate_lan(ipaddr, netmask, start, limit, None, None)
    else:
        validate_lan_address(ipaddr, netmask)
        _validate_pool_values(start, limit)
    validate_lease(leasetime)
    overlaps_existing(ipaddr, netmask, other_subnets(network, skip))


def _clean_ports(values: list[str]) -> list[str]:
    cleaned: list[str] = []
    available = set(ports.physical())
    for value in values:
        base = str(value).split(":")[0].split("@")[0]
        if base not in available:
            raise ValueError("bad port")
        if base not in cleaned:
            cleaned.append(base)
    return cleaned


def vlan_taken(
    name: str,
    tagged: list[str],
    vid: int,
    network: dict,
    firewall: dict,
    *,
    skip: set[str] | None = None,
) -> bool:
    """True when the name, EZUI VLAN id, or a tagged parent.vid device is already used."""
    skip = skip or set()
    wanted = name.lower()
    if any(section.lower() == wanted for section in network if section not in skip):
        return True
    if any(
        section not in skip
        and body.get(".type") == "device"
        and body.get("type") == "bridge"
        and str(body.get("name") or "").lower() == f"br_{wanted}"
        for section, body in network.items()
    ):
        return True
    for section, body in firewall.items():
        if section in skip or body.get(".type") != "zone":
            continue
        if str(body.get("name") or "").lower() != wanted:
            continue
        if any(str(item).lower() == wanted for item in uci.as_list(body.get("network"))):
            # The current network's own zone is not an identity conflict.
            continue
        return True
    if vid < 1:
        return False
    want = str(vid)
    for section, body in network.items():
        if section in skip:
            continue
        if body.get(".type") == "interface" and str(body.get("ezui_vid") or "") == want:
            return True
        if (
            body.get(".type") == "device"
            and body.get("type") == "8021q"
            and (str(body.get("vid") or "") == want or _vid_from_device(body) == want)
        ):
            return True
    for parent in tagged:
        device = f"{parent}.{vid}"
        for section, body in network.items():
            if section in skip:
                continue
            if body.get("name") == device:
                return True
    return False


def is_ezui_vlan(name: str, network: dict) -> bool:
    """True for current bridge-backed VLANs (ezui_vid / tagged devices)."""
    iface = network.get(name) or {}
    if iface.get(".type") != "interface":
        return False
    _, bridge = _bridge(name, network)
    return bool(
        bridge.get(".type") == "device"
        and bridge.get("type") == "bridge"
        and iface.get("device") == bridge.get("name")
        and (iface.get("ezui_vid") or _vlan_device_keys(name, network))
    )


def is_ezui_bridge(name: str, network: dict) -> bool:
    """True for an EZUI non-VLAN bridge network."""
    if is_ezui_vlan(name, network):
        return False
    _, device = _bridge(name, network)
    iface = network.get(name) or {}
    return (
        device.get(".type") == "device"
        and device.get("type") == "bridge"
        and iface.get("device") == device.get("name")
    )


def _is_ezui_extra_net(name: str, network: dict) -> bool:
    return is_ezui_vlan(name, network) or is_ezui_bridge(name, network)


def _creation_taken(
    name: str,
    *,
    vid: int | None,
    tagged: list[str],
    network: dict,
    dhcp: dict,
    firewall: dict,
) -> bool:
    if vlan_taken(name, tagged, vid or 0, network, firewall):
        return True
    if _pool_named(name, dhcp):
        return True
    wanted = name.lower()
    service = rules.service_rule_name(name).lower()
    if any(
        body.get(".type") == "rule"
        and body.get("ezui_type") == EzuiType.SERVICE.value
        and str(body.get("name") or "").lower() == service
        for body in firewall.values()
    ):
        return True
    return any(
        body.get(".type") == "forwarding"
        and any(
            str(item).lower() == wanted
            for option in ("src", "dest")
            for item in uci.as_list(body.get(option))
        )
        for body in firewall.values()
    )


def _apply_editable_network(
    active: str,
    *,
    ipaddr: str,
    netmask: str,
    start: int,
    limit: int,
    leasetime: str,
    dhcp_enabled: bool,
    ipv6_enabled: bool,
    internet: bool | None,
    hosts: list[dict] | None,
    previous_subnet: ipaddress.IPv4Network | None,
    dhcp: dict,
    firewall: dict,
    wan_zone: str,
    create_pool: bool,
) -> set[str]:
    """Apply the address/DHCP/reservation/internet values shared by create and update."""
    touched: set[str] = set()
    _check_single_pool(active, dhcp)
    _check_dhcp_interface_section(active, dhcp)
    if create_pool or dhcp_enabled or ipv6_enabled or _pool_section(active, dhcp) is not None:
        if pools.write(
            active,
            start=start,
            limit=limit,
            leasetime=leasetime,
            enabled=dhcp_enabled,
            ipv6=ipv6_enabled,
        ):
            touched.add("dhcp")
    if hosts is not None and _replace_hosts(
        _net(ipaddr, netmask),
        ipaddr,
        hosts,
        _host_facts(dhcp),
        previous_subnet,
    ):
        touched.add("dhcp")
    if internet is not None:
        _sync_internet(firewall, touched, active, internet, wan_zone)
    return touched


def _create_network(
    name: str,
    *,
    vid: int | None,
    untagged: list[str],
    tagged: list[str],
    ipaddr: str,
    netmask: str,
    start: int,
    limit: int,
    leasetime: str,
    dhcp_enabled: bool,
    internet: bool,
    hosts: list[dict] | None,
    network: dict,
    dhcp: dict,
    firewall: dict,
    wan_zone: str,
    ipv6_enabled: bool = False,
) -> None:
    if untagged:
        _detach_ports(untagged, network)
    for parent in tagged:
        vlan_devices.write(f"{parent}.{vid}", parent=parent, vlan_id=vid or 0)
    ports = list(untagged) + [f"{parent}.{vid}" for parent in tagged]
    bridges.write(f"br_{name}", ports=ports)
    networks.write(
        name,
        proto="static",
        device=f"br_{name}",
        ipaddr=ipaddr,
        netmask=netmask,
        vlan_id=vid,
        ipv6=ipv6_enabled,
    )
    _apply_editable_network(
        name,
        ipaddr=ipaddr,
        netmask=netmask,
        start=start,
        limit=limit,
        leasetime=leasetime,
        dhcp_enabled=dhcp_enabled,
        ipv6_enabled=ipv6_enabled,
        internet=internet,
        hosts=hosts,
        previous_subnet=None,
        dhcp=dhcp,
        firewall=firewall,
        wan_zone=wan_zone,
        create_pool=True,
    )
    zones.write(
        name,
        networks=name,
        input_="REJECT",
        output="ACCEPT",
        forward="REJECT",
    )
    rules.write_service(name, name=rules.service_rule_name(name))
    tailscale.ensure_network_forwardings(name, firewall)
    if discovery.enabled():
        discovery.sync_firewall_rules(uci.show("firewall"), wan_zone)
    uci.commit("network")
    uci.commit("dhcp")
    uci.commit("firewall")
    _check_firewall()


def create_vlan_network(
    name: str,
    *,
    vlan_id: int,
    untagged: list[str],
    tagged: list[str],
    ipaddr: str,
    prefix: int,
    start: int = 100,
    limit: int = 150,
    leasetime: str = "12h",
    dhcp_enabled: bool,
    ipv6_enabled: bool = False,
    internet: bool = False,
    hosts: list[dict] | None = None,
) -> None:
    """Create a bridge-backed VLAN. Untagged and tagged ports are both optional."""
    name = normalize_net_name(name)
    if vlan_id < 2 or vlan_id > 4094:
        raise ValueError("VLAN id must be from 2 to 4094")
    clean_u = _clean_ports(untagged)
    clean_t = _clean_ports(tagged)
    if set(clean_u) & set(clean_t):
        raise ValueError("Port cannot be both tagged and untagged")

    needs_discovery = False

    def mutate() -> bool:
        nonlocal needs_discovery
        cfg = config_module.load()
        network = uci.show("network")
        dhcp = uci.show("dhcp")
        firewall = uci.show("firewall")
        needs_discovery = discovery.enabled()
        wan_device = network.get("wan", {}).get("device")
        wan_ports = set(iface_member_ports(wan_device, network))
        if wan_ports & set(clean_u + clean_t):
            raise ValueError("WAN port cannot join another network")
        if _creation_taken(
            name,
            vid=vlan_id,
            tagged=clean_t,
            network=network,
            dhcp=dhcp,
            firewall=firewall,
        ):
            raise ValueError("that name or VLAN id is already in use")
        netmask = netmask_for(prefix)
        _validate_editable_network(
            ipaddr, netmask, start, limit, leasetime, dhcp_enabled, network, set()
        )
        _create_network(
            name,
            vid=vlan_id,
            untagged=clean_u,
            tagged=clean_t,
            ipaddr=ipaddr,
            netmask=netmask,
            start=start,
            limit=limit,
            leasetime=leasetime,
            dhcp_enabled=dhcp_enabled,
            ipv6_enabled=ipv6_enabled,
            internet=internet,
            hosts=hosts,
            network=network,
            dhcp=dhcp,
            firewall=firewall,
            wan_zone=cfg.wan_zone,
        )
        return True

    changed = pending.commit_now(["network", "dhcp", "firewall"], mutate)
    if needs_discovery:
        discovery.sync()
    if changed is not False:
        tailscale.sync_if_enabled()


def create_bridge_network(
    name: str,
    *,
    ports: list[str],
    ipaddr: str,
    prefix: int,
    start: int = 100,
    limit: int = 150,
    leasetime: str = "12h",
    dhcp_enabled: bool,
    ipv6_enabled: bool = False,
    internet: bool = False,
    hosts: list[dict] | None = None,
) -> None:
    name = normalize_net_name(name)
    cleaned = _clean_ports(ports)

    needs_discovery = False

    def mutate() -> bool:
        nonlocal needs_discovery
        cfg = config_module.load()
        network = uci.show("network")
        dhcp = uci.show("dhcp")
        firewall = uci.show("firewall")
        needs_discovery = discovery.enabled()
        wan_device = network.get("wan", {}).get("device")
        wan_ports = iface_member_ports(wan_device, network)
        if set(cleaned) & set(wan_ports):
            raise ValueError("WAN port cannot join another network")
        if _creation_taken(
            name,
            vid=None,
            tagged=[],
            network=network,
            dhcp=dhcp,
            firewall=firewall,
        ):
            raise ValueError("that name is already in use")
        netmask = netmask_for(prefix)
        _validate_editable_network(
            ipaddr, netmask, start, limit, leasetime, dhcp_enabled, network, set()
        )
        _create_network(
            name,
            vid=None,
            untagged=cleaned,
            tagged=[],
            ipaddr=ipaddr,
            netmask=netmask,
            start=start,
            limit=limit,
            leasetime=leasetime,
            dhcp_enabled=dhcp_enabled,
            ipv6_enabled=ipv6_enabled,
            internet=internet,
            hosts=hosts,
            network=network,
            dhcp=dhcp,
            firewall=firewall,
            wan_zone=cfg.wan_zone,
        )
        return True

    changed = pending.commit_now(["network", "dhcp", "firewall"], mutate)
    if needs_discovery:
        discovery.sync()
    if changed is not False:
        tailscale.sync_if_enabled()


def delete_network(name: str) -> None:
    needs_discovery = False

    def mutate() -> None:
        nonlocal needs_discovery
        cfg = config_module.load()
        if name in (getattr(cfg, "listen_interfaces", None) or []):
            raise ValueError("Deleting an active EZUI listener is unsupported")
        if name == getattr(cfg, "wan_zone", "wan"):
            raise ValueError("the configured WAN zone cannot be deleted")
        network = uci.show("network")
        if not re.fullmatch(r"[A-Za-z0-9_]+", name) or not _is_ezui_extra_net(name, network):
            raise ValueError("not an EZUI network")
        dhcp = uci.show("dhcp")
        firewall = uci.show("firewall")
        needs_discovery = discovery.enabled()
        _check_no_external_refs(name, network, dhcp, firewall)
        pool_section = _check_dhcp_interface_section(name, dhcp)
        subnet = _subnet(network.get(name, {}))
        host_delete: list[dict] = []
        for section, body in dhcp.items():
            if section == pool_section:
                continue
            host_ref = _has_exact_ref(body, _DHCP_REF_OPTIONS, name)
            ip_ref = False
            if body.get(".type") == "host" and subnet:
                try:
                    ip_ref = (
                        ipaddress.IPv4Address(str(body.get("ip") or "").split("/", 1)[0]) in subnet
                    )
                except ValueError:
                    pass
            if not (host_ref or ip_ref):
                continue
            if section.startswith("ezui_h_"):
                host_delete.append(
                    {
                        "mac": body.get("mac"),
                        "ip": str(body.get("ip") or "").split("/", 1)[0],
                        "hostname": str(body.get("name") or ""),
                    }
                )
            else:
                raise ValueError(f"Network {name} is referenced by external DHCP section {section}")
        firewall_delete: list[tuple[str, str]] = []
        zone_delete: list[str] = []
        for section, body in firewall_logic.sections_referencing(name, firewall).items():
            kind = body.get(".type")
            if kind == "zone":
                zone_delete.append(section)
                continue
            if kind == "rule":
                if not _owned_rule(body):
                    raise ValueError(
                        f"Network {name} is referenced by external firewall section {section}"
                    )
                firewall_delete.append(("rule", section))
                continue
            if kind == "redirect":
                if not _owned_redirect(body):
                    raise ValueError(
                        f"Network {name} is referenced by external firewall section {section}"
                    )
                firewall_delete.append(("redirect", section))
                continue
            if kind == "forwarding":
                firewall_delete.append(("forwarding", section))
                continue
            raise ValueError(f"Network {name} is referenced by external firewall section {section}")
        for section in _vlan_device_keys(name, network):
            device = str((network.get(section) or {}).get("name") or "")
            if device:
                vlan_devices.delete(device)
        bridges.delete(f"br_{name}")
        networks.delete(name)
        pools.delete(name)
        if host_delete:
            hosts.replace(host_delete, [])
        for kind, section in firewall_delete:
            if kind == "rule":
                rules.delete(section)
            elif kind == "redirect":
                redirects.delete(section)
            else:
                forwardings.delete(section)
        if zone_delete:
            for section in zone_delete:
                zones.delete(section)
        has_cast_rules = any(
            body.get(".type") == "rule" and body.get("ezui_type") == EzuiType.DISCOVERY.value
            for body in firewall.values()
        )
        if needs_discovery or has_cast_rules:
            discovery.sync_firewall_rules(uci.show("firewall"), cfg.wan_zone)
        uci.commit("network")
        uci.commit("dhcp")
        uci.commit("firewall")
        _check_firewall()

    changed = pending.commit_now(["network", "dhcp", "firewall"], mutate)
    if needs_discovery:
        discovery.sync()
    if changed is not False:
        tailscale.sync_if_enabled()


_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_FIREWALL_REF_OPTIONS = ("network", "src", "dest")
_DHCP_REF_OPTIONS = ("interface", "network")


def _subnet(body: dict) -> ipaddress.IPv4Network | None:
    addr, mask = _addr_mask(body)
    if not addr or not mask:
        return None
    return _net(addr, mask)


def _check_host_address(ip: str, subnet: ipaddress.IPv4Network, router: str) -> None:
    addr = ipaddress.IPv4Address(ip)
    if addr not in subnet:
        raise ValueError("address is not on this network")
    if addr in {subnet.network_address, subnet.broadcast_address} or str(addr) == str(router):
        raise ValueError("that address is the router")


def interface_for_ip(ip: str, network: dict) -> str:
    addr = ipaddress.IPv4Address(ip)
    for name, body in network.items():
        if body.get(".type") != "interface":
            continue
        net = _subnet(body)
        router, _mask = _addr_mask(body)
        if net is None or addr not in net:
            continue
        _check_host_address(str(addr), net, router or "")
        return name
    raise ValueError("address is not on a network")


def _normalize_host_value(mac, ip, hostname) -> tuple[str, str, str]:
    from ezui.core import leases as lease_store

    mac = lease_store.normalize_mac(str(mac or ""))
    ip = str(ip or "")
    ipaddress.IPv4Address(ip)
    raw_name = str(hostname or "device")
    if has_control(raw_name):
        raise ValueError("bad name")
    hostname = raw_name.strip() or "device"
    if not _HOST.fullmatch(hostname):
        raise ValueError("bad name")
    return mac, ip, hostname


def _normalize_host_rows(
    rows: list[dict], subnet: ipaddress.IPv4Network, router: str
) -> list[tuple[str, str, str]]:
    desired: list[tuple[str, str, str]] = []
    for row in rows:
        value = _normalize_host_value(row.get("mac"), row.get("ip"), row.get("name"))
        _check_host_address(value[1], subnet, router)
        desired.append(value)
    return desired


def _validate_host_rows(desired: list[tuple[str, str, str]], outside: list[dict]) -> None:
    macs: set[str] = set()
    ips: set[str] = set()
    for mac, ip, _hostname in desired:
        if mac in macs or ip in ips:
            raise ValueError("Duplicate pinned IP row")
        macs.add(mac)
        ips.add(ip)
    for host in outside:
        if host["mac"].lower() in macs or host["ip"] in ips:
            raise ValueError("that IP address is already pinned")


def _host_facts(dhcp: dict) -> list[dict]:
    return hosts._facts_from(dhcp)


def _ip_in_network(ip: str, subnet: ipaddress.IPv4Network) -> bool:
    try:
        return ipaddress.IPv4Address(ip) in subnet
    except ValueError:
        return False


def _replace_hosts(
    subnet: ipaddress.IPv4Network,
    router: str,
    rows: list[dict],
    all_hosts: list[dict],
    previous: ipaddress.IPv4Network | None = None,
) -> bool:
    """Replace one network's reservations inside its parent transaction."""
    current, desired = _host_plan(subnet, router, rows, all_hosts, previous)
    return hosts.replace(current, desired)


def save_host(mac: str, ip: str, hostname: str, old_ip: str = "") -> None:
    mac, ip, hostname = _normalize_host_value(mac, ip, hostname)
    old_raw = str(old_ip or "").strip()
    old_addr = ""
    if old_raw:
        try:
            old_addr = str(ipaddress.IPv4Address(old_raw))
        except ValueError:
            raise ValueError("bad previous address") from None

    def mutate() -> bool:
        network = uci.show("network")
        target = interface_for_ip(ip, network)
        all_hosts = hosts.list()
        old = next((host for host in all_hosts if old_addr and host["ip"] == old_addr), None)
        if old_addr and old is None:
            raise ValueError("previous pinned IP was not found")
        if old is not None:
            outside = [host for host in all_hosts if host is not old]
            _validate_host_rows([(mac, ip, hostname)], outside)
            if old["mac"].lower() == mac:
                if not hosts.write(mac, ip=ip, hostname=hostname, interface=target):
                    return False
            else:
                if not hosts.delete(old["mac"], ip=old["ip"]):
                    raise ValueError("previous pinned IP was not found")
                hosts.write(mac, ip=ip, hostname=hostname, interface=target)
            uci.commit("dhcp")
            return True
        existing = next((host for host in all_hosts if host["mac"].lower() == mac), None)
        if existing and existing["ip"] == ip and existing["hostname"] == hostname:
            return False
        outside = [host for host in all_hosts if host is not existing]
        _validate_host_rows([(mac, ip, hostname)], outside)
        if not hosts.write(mac, ip=ip, hostname=hostname, interface=target):
            return False
        uci.commit("dhcp")
        return True

    pending.commit_now(["dhcp"], mutate)


def save_hosts(rows: list[dict]) -> None:
    normalized = [
        _normalize_host_value(row.get("mac"), row.get("ip"), row.get("name")) for row in rows
    ]
    if not normalized:
        return

    def mutate() -> bool:
        network = uci.show("network")
        all_hosts = hosts.list()
        _validate_host_rows(normalized, all_hosts)
        for mac, ip, hostname in normalized:
            target = interface_for_ip(ip, network)
            hosts.write(mac, ip=ip, hostname=hostname, interface=target)
        uci.commit("dhcp")
        return True

    pending.commit_now(["dhcp"], mutate)


def delete_host_by_ip(ip: str) -> None:
    ipaddress.IPv4Address(ip)

    def mutate() -> bool:
        match = next((host for host in hosts.list() if host["ip"] == ip), None)
        if match is None:
            return False
        hosts.delete(match["mac"], ip=ip)
        uci.commit("dhcp")
        return True

    pending.commit_now(["dhcp"], mutate)


def pool_ips(
    name: str,
    body: dict,
    pool: dict,
    hosts: list[dict],
    net: ipaddress.IPv4Network | None,
) -> list[str]:
    if net is None or name == "wan":
        return []
    start = int(pool.get("start") or 100)
    limit = int(pool.get("limit") or 150)
    router, _mask = _addr_mask(body)
    used = {host["ip"] for host in hosts}
    base = int(net.network_address)
    choices = []
    for offset in range(start, start + limit):
        ip = str(ipaddress.IPv4Address(base + offset))
        if ip in used or ip == router:
            continue
        if ipaddress.IPv4Address(ip) in net:
            choices.append(ip)
    return choices


def _ref_matches(value: str | list[str] | None, target: str) -> bool:
    return any(item == target for item in uci.as_list(value))


def _has_exact_ref(body: dict, options: tuple[str, ...], value: str) -> bool:
    return any(_ref_matches(body.get(option), value) for option in options)


def _replace_ref(value: str | list[str] | None, old: str, new: str):
    def replace(item: str) -> str:
        return new if item == old else item

    if isinstance(value, list):
        return [replace(str(item)) for item in value]
    if value is None:
        return value
    return replace(str(value)) if _ref_matches(value, old) else value


def _ref_name(value: str | list[str] | None, old: str, new: str) -> str:
    items = uci.as_list(value)
    if not items:
        return ""
    item = str(items[0])
    return new if item == new or _ref_matches(item, old) else item


def _owned_rule(body: dict) -> bool:
    if body.get("ezui_type") in {EzuiType.SERVICE.value, EzuiType.DISCOVERY.value}:
        return True
    if body.get("ezui_type") != EzuiType.RULE.value:
        return False
    marker = str(body.get("ezui_section") or "")
    if marker == "zone":
        return bool(body.get("src"))
    return marker in {"global", "device"}


def _owned_redirect(body: dict) -> bool:
    return body.get("ezui_type") == EzuiType.FORWARD.value


def _network_owned_sections(name: str, network: dict) -> set[str]:
    owned = {name}
    section, _ = _bridge(name, network)
    if section:
        owned.add(section)
    owned.update(_vlan_device_keys(name, network))
    return owned


def _check_external_network_refs(name: str, network: dict, owned: set[str]) -> None:
    targets = {name, *owned}
    for section in owned:
        body = network.get(section) or {}
        for option in ("name", "device", "bridge"):
            targets.update(uci.as_list(body.get(option)))
    for section, body in network.items():
        if section in owned:
            continue
        if any(
            _ref_matches(value, target)
            for option, value in body.items()
            if option != ".type"
            for target in targets
        ):
            raise ValueError(f"Network {name} is referenced by external network section {section}")


def _check_external_dhcp_refs(name: str, dhcp: dict, owned: set[str]) -> None:
    for section, body in dhcp.items():
        if section in owned:
            continue
        if _has_exact_ref(body, _DHCP_REF_OPTIONS, name):
            raise ValueError(f"Network {name} is referenced by external DHCP section {section}")


def _rewrite_dhcp_refs(old: str, new: str, dhcp: dict) -> None:
    pool = _pool_section(old, dhcp)
    for section, body in dhcp.items():
        if not _has_exact_ref(body, _DHCP_REF_OPTIONS, old):
            continue
        if body.get(".type") == "dhcp":
            if pool is None or section != pool[0]:
                raise ValueError(f"Network {old} is referenced by external DHCP section {section}")
            continue
        if body.get(".type") == "host" and (section == old or section.startswith("ezui_h_")):
            continue
        raise ValueError(f"Network {old} is referenced by external DHCP section {section}")
    if pool is not None:
        pools.write(new, old_name=old)
    hosts.rewrite_network_refs(old, new)


def _rewrite_firewall_refs(old: str, new: str, firewall: dict) -> None:
    for section, body in firewall_logic.sections_referencing(old, firewall).items():
        kind = body.get(".type")
        if kind == "zone":
            networks = _replace_ref(body.get("network"), old, new)
            fields = {"networks": networks}
            if body.get("name") == old:
                fields["name"] = new
            zones.update(section, **fields)
            body["network"] = networks
            if "name" in fields:
                body["name"] = new
            continue
        if kind == "rule":
            if not _owned_rule(body):
                raise ValueError(
                    f"Network {old} is referenced by external firewall section {section}"
                )
            fields = {}
            for option in ("src", "dest"):
                current = body.get(option)
                updated = _replace_ref(current, old, new)
                if updated != current:
                    fields[option] = updated
            if (
                body.get("ezui_type") == EzuiType.SERVICE.value
                and str(body.get("src") or "") == old
            ):
                fields["name"] = rules.service_rule_name(new)
            if (
                body.get("ezui_type") == EzuiType.DISCOVERY.value
                and str(body.get("src") or "") == old
            ):
                fields["name"] = rules.discovery_rule_name(new)
            if fields:
                rules.update(section, **fields)
                body.update(fields)
            continue
        if kind == "redirect":
            if not _owned_redirect(body):
                raise ValueError(
                    f"Network {old} is referenced by external firewall section {section}"
                )
            fields = {}
            for option in ("src", "dest"):
                current = body.get(option)
                updated = _replace_ref(current, old, new)
                if updated != current:
                    fields[option] = updated
            if fields:
                redirects.update(section, **fields)
                body.update(fields)
            continue
        if kind == "forwarding":
            source = _ref_name(body.get("src"), old, new)
            destination = _ref_name(body.get("dest"), old, new)
            fields = {
                "src": source,
                "dest": destination,
                "name": forwardings.forwarding_name(source, destination),
            }
            forwardings.update(section, **fields)
            body.update(fields)
            continue
        raise ValueError(f"Network {old} is referenced by external firewall section {section}")


def _check_external_firewall_refs(old: str, firewall: dict) -> None:
    for section, body in firewall_logic.sections_referencing(old, firewall).items():
        kind = body.get(".type")
        if kind in {"zone", "forwarding"}:
            continue
        if kind == "rule" and _owned_rule(body):
            continue
        if kind == "redirect" and _owned_redirect(body):
            continue
        raise ValueError(f"Network {old} is referenced by external firewall section {section}")


def _check_external_wireless_refs(name: str, wireless: dict) -> None:
    for section, body in wireless.items():
        if _has_exact_ref(body, ("network",), name):
            raise ValueError(f"Network {name} is referenced by wireless section {section}")


def _wireless_sections() -> dict:
    try:
        return uci.show("wireless")
    except CommandError:
        if not paths.p("/etc/config/wireless").exists():
            return {}
        raise


def _pool_section(name: str, dhcp: dict) -> tuple[str, dict] | None:
    return pools._section_from(dhcp, name)


def _pool_named(name: str, dhcp: dict, *, skip: set[str] | None = None) -> bool:
    """True when any DHCP pool uses this interface name, ignoring case."""
    wanted = name.lower()
    skip = skip or set()
    return any(
        section not in skip
        and body.get(".type") == "dhcp"
        and any(str(item).lower() == wanted for item in uci.as_list(body.get("interface")))
        for section, body in dhcp.items()
    )


def _check_single_pool(name: str, dhcp: dict) -> None:
    pools._single(dhcp, name)


def _check_dhcp_interface_section(name: str, dhcp: dict) -> str | None:
    return pools._associated(dhcp, name)


def _check_no_external_refs(name: str, network: dict, dhcp: dict, firewall: dict) -> bool:
    """Refuse to mutate a network that unrelated UCI still references."""
    owned_network = _network_owned_sections(name, network)
    _check_external_network_refs(name, network, owned_network)
    _check_external_wireless_refs(name, _wireless_sections())
    pool_section = _check_dhcp_interface_section(name, dhcp)
    _check_external_dhcp_refs(
        name,
        dhcp,
        ({pool_section} if pool_section else set())
        | {section for section in dhcp if section.startswith("ezui_h_")},
    )
    _check_external_firewall_refs(name, firewall)
    return pool_section is not None


def _rename_extra_net(
    old: str,
    new: str,
    *,
    network: dict | None = None,
    dhcp: dict | None = None,
    firewall: dict | None = None,
) -> str:
    """Rename an extra network's public identities and owned references."""
    new = normalize_net_name(new)
    if new == old:
        return old
    network = uci.show("network") if network is None else network
    dhcp = uci.show("dhcp") if dhcp is None else dhcp
    firewall = uci.show("firewall") if firewall is None else firewall
    if not _is_ezui_extra_net(old, network):
        raise ValueError("not an EZUI network")
    cfg = config_module.load()
    if old in (getattr(cfg, "listen_interfaces", None) or []):
        raise ValueError("an EZUI listener cannot be renamed")
    if old == getattr(cfg, "wan_zone", "wan"):
        raise ValueError("the configured WAN zone cannot be renamed")
    owned_network = _network_owned_sections(old, network)
    _check_no_external_refs(old, network, dhcp, firewall)
    owned_firewall = set(firewall_logic.sections_referencing(old, firewall))
    old_pool = _pool_section(old, dhcp)
    pool_skip = {old_pool[0]} if old_pool else set()
    bridge_section, _ = _bridge(old, network)
    has_bridge = bool(bridge_section)
    forwarding_pairs: dict[str, tuple[str, str]] = {}
    for section, body in forwardings._list(firewall).items():
        if not _has_exact_ref(body, _FIREWALL_REF_OPTIONS, old):
            continue
        source = _ref_name(body.get("src"), old, new)
        destination = _ref_name(body.get("dest"), old, new)
        if (
            not source
            or not destination
            or len(uci.as_list(body.get("src"))) != 1
            or len(uci.as_list(body.get("dest"))) != 1
        ):
            raise ValueError(f"forwarding {section} has an unsupported network reference")
        forwarding_pairs[section] = (source, destination)
    target_pairs = set(forwarding_pairs.values())
    wanted = new.lower()
    if (
        any(section.lower() == wanted for section in network if section not in owned_network)
        or any(
            section not in owned_network
            and body.get(".type") == "device"
            and body.get("type") == "bridge"
            and str(body.get("name") or "").lower() == f"br_{wanted}"
            for section, body in network.items()
        )
        or _pool_named(new, dhcp, skip=pool_skip)
        or any(
            section not in owned_firewall
            and body.get(".type") == "zone"
            and str(body.get("name") or "").lower() == wanted
            for section, body in firewall.items()
        )
        or any(
            section not in owned_firewall
            and body.get(".type") == "rule"
            and body.get("ezui_type") == EzuiType.SERVICE.value
            and str(body.get("name") or "").lower() == rules.service_rule_name(new).lower()
            for section, body in firewall.items()
        )
        or any(
            section not in owned_firewall
            and body.get(".type") == "forwarding"
            and any(
                str(item).lower() == wanted
                for option in ("src", "dest")
                for item in uci.as_list(body.get(option))
            )
            for section, body in firewall.items()
        )
        or len(target_pairs) != len(forwarding_pairs)
    ):
        raise ValueError("that name is already used")
    if has_bridge:
        bridge_target = f"br_{new}"
        for section, body in network.items():
            if section in owned_network:
                continue
            if _has_exact_ref(body, ("name", "device", "ifname", "ports", "bridge"), bridge_target):
                raise ValueError(
                    f"bridge device {bridge_target} is already referenced by "
                    f"network section {section}"
                )
    _rewrite_dhcp_refs(old, new, dhcp)
    _rewrite_firewall_refs(old, new, firewall)
    if has_bridge:
        bridges.write(f"br_{new}", old_name=f"br_{old}")
    networks.write(new, old_name=old, device=f"br_{new}" if has_bridge else None)
    return new


def update_network(
    name: str,
    *,
    old_name: str | None = None,
    ipaddr=_UNSET,
    prefix=_UNSET,
    start=_UNSET,
    limit=_UNSET,
    leasetime=_UNSET,
    dhcp_enabled=_UNSET,
    internet=_UNSET,
    hosts: list[dict] | None = None,
    ports: list[str] | None = None,
    vlan_id=_UNSET,
    tagged: list[str] | None = None,
    vlan_on: bool | None = None,
    ipv6_enabled=_UNSET,
) -> None:
    needs_discovery = False

    def mutate() -> bool:
        nonlocal needs_discovery
        cfg = config_module.load()
        current = old_name if old_name is not None else name
        network = uci.show("network")
        if current in {"lan", "wan"} or not _is_ezui_extra_net(current, network):
            raise ValueError("not an EZUI network")
        requested = normalize_net_name(name)
        body = network.get(current) or {}
        cur_addr, cur_mask = _addr_mask(body)
        address = ipaddr
        prefix_value = prefix
        if address is _UNSET or prefix_value is _UNSET:
            if not cur_addr or not cur_mask:
                raise ValueError("network address is missing")
            if address is _UNSET:
                address = cur_addr
            if prefix_value is _UNSET:
                prefix_value = prefix_of(cur_mask)
        netmask = netmask_for(prefix_value)
        if current in (getattr(cfg, "listen_interfaces", None) or []) and (
            requested != current or _addr_mask(network[current]) != (address, netmask)
        ):
            raise ValueError("Address changes to an extra EZUI listener are unsupported")

        resolved_start = start
        resolved_limit = limit
        resolved_leasetime = leasetime
        resolved_dhcp = dhcp_enabled
        resolved_ipv6 = ipv6_enabled
        dhcp_snapshot = None
        needs_pool = any(
            value is _UNSET for value in (start, limit, leasetime, dhcp_enabled, ipv6_enabled)
        )
        if needs_pool:
            dhcp_snapshot = uci.show("dhcp")
            pool_found = _pool_section(current, dhcp_snapshot)
            raw_pool = pool_found[1] if pool_found else {}
            pool_facts = pools._facts(current, raw_pool) if pool_found else None
            default_start, default_limit = _pool_defaults(_subnet(body), cur_addr or "")
            if resolved_start is _UNSET:
                resolved_start = pool_facts["start"] if pool_facts else default_start
            if resolved_limit is _UNSET:
                resolved_limit = pool_facts["limit"] if pool_facts else default_limit
            if resolved_leasetime is _UNSET:
                resolved_leasetime = pool_facts["leasetime"] if pool_facts else "12h"
            if resolved_dhcp is _UNSET:
                resolved_dhcp = bool(pool_facts and pool_facts["enabled"])
            if resolved_ipv6 is _UNSET:
                resolved_ipv6 = _ipv6_enabled(body, raw_pool)

        _validate_editable_network(
            address,
            netmask,
            resolved_start,
            resolved_limit,
            resolved_leasetime,
            resolved_dhcp,
            network,
            {current},
        )
        dhcp = dhcp_snapshot if dhcp_snapshot is not None else uci.show("dhcp")
        firewall = uci.show("firewall")
        needs_discovery = discovery.enabled()
        clean_ports: list[str] | None = None
        if ports is not None:
            requested_ports = _clean_ports(ports)
            if requested_ports != _current_ports(current, network):
                clean_ports = _validate_port_change(current, requested_ports, network)
        clean_tagged: list[str] | None = None
        clear_vlan = False
        target_vlan_id = None if vlan_id is _UNSET else vlan_id
        if vlan_on is False:
            clear_vlan = is_ezui_vlan(current, network)
            target_vlan_id = None
            if clear_vlan:
                clean_tagged = []
        elif vlan_on is True or target_vlan_id is not None:
            if target_vlan_id is None or target_vlan_id < 2 or target_vlan_id > 4094:
                raise ValueError("VLAN id must be from 2 to 4094")
            clean_tagged = _clean_ports(tagged or [])
            untagged_ports, _current_tagged = vlan_port_roles(current, network)
            if set(clean_tagged) & set(untagged_ports):
                raise ValueError("Port cannot be both tagged and untagged")
            wan_ports = set(iface_member_ports((network.get("wan") or {}).get("device"), network))
            if wan_ports & (set(clean_tagged) | set(untagged_ports)):
                raise ValueError("WAN port cannot join another network")
            skip = _network_owned_sections(current, network) | {current}
            if vlan_taken(
                current,
                clean_tagged,
                target_vlan_id,
                network,
                firewall,
                skip=skip,
            ):
                raise ValueError("that VLAN id is already in use")
        touched: set[str] = set()
        previous_subnet = _subnet(network.get(current) or {})
        if requested != current:
            active = _rename_extra_net(
                current, requested, network=network, dhcp=dhcp, firewall=firewall
            )
            touched.update({"network", "dhcp", "firewall"})
            network = uci.show("network")
            dhcp = uci.show("dhcp")
        else:
            active = current
        if clean_tagged is not None and _sync_vlan_devices(
            active, target_vlan_id, clean_tagged, network
        ):
            touched.add("network")
        if networks.write(
            active,
            ipaddr=address,
            netmask=netmask,
            vlan_id=target_vlan_id,
            clear_vlan=clear_vlan,
            ipv6=resolved_ipv6,
        ):
            touched.add("network")
        if clean_ports is not None:
            current_network = uci.show("network")
            if _apply_bridge_ports(active, clean_ports, current_network):
                touched.add("network")
        internet_value = None if internet is _UNSET else bool(internet)
        touched |= _apply_editable_network(
            active,
            ipaddr=address,
            netmask=netmask,
            start=resolved_start,
            limit=resolved_limit,
            leasetime=resolved_leasetime,
            dhcp_enabled=resolved_dhcp,
            ipv6_enabled=resolved_ipv6,
            internet=internet_value,
            hosts=hosts,
            previous_subnet=previous_subnet,
            dhcp=dhcp,
            firewall=firewall,
            wan_zone=cfg.wan_zone,
            create_pool=False,
        )
        if not touched:
            return False
        for config in sorted(touched):
            uci.commit(config)
        if "firewall" in touched:
            _check_firewall()
        return touched

    changed = pending.commit_now(["network", "dhcp", "firewall"], mutate)
    if needs_discovery:
        discovery.sync()
    if changed is not False:
        tailscale.sync_if_enabled()


def _zone_name(firewall: dict, iface: str) -> str:
    for body in firewall.values():
        if body.get(".type") == "zone" and iface in uci.as_list(body.get("network")):
            return str(body.get("name") or iface)
    return iface


def _interface_names(data: dict) -> list[str]:
    names = [name for name in ("wan", "lan") if data.get(name, {}).get(".type") == "interface"]
    extra = []
    for name, body in data.items():
        if body.get(".type") != "interface" or name in names or name == "loopback":
            continue
        if body.get("proto") not in {"static", "dhcp"}:
            continue
        extra.append(name)
    return names + sorted(extra)


def interface_names() -> list[str]:
    """WAN, LAN, then other static or DHCP interfaces by name. Skips loopback."""
    return _interface_names(uci.show("network"))


def _pool_defaults(net: ipaddress.IPv4Network | None, router: str) -> tuple[int, int]:
    """Default pool offsets that fit the network and skip the router."""
    if net is None:
        return 100, 155
    base = int(net.network_address)
    last = int(net.broadcast_address) - base - 1
    if last < 1:
        return 100, 155
    desired = 100 if last >= 100 else 1

    def window(lo: int, hi: int) -> tuple[int, int] | None:
        lo = max(lo, 1)
        hi = min(hi, last, 65535)
        if lo > hi or lo > 65535:
            return None
        start = desired if lo <= desired <= hi else lo
        if start > 65535:
            return None
        return start, min(hi - start + 1, 65535)

    router_offset = int(ipaddress.IPv4Address(router)) - base if router else -1
    if 1 <= router_offset <= last:
        before = window(1, router_offset - 1)
        after = window(router_offset + 1, last)
        choice = (before or after) if desired < router_offset else (after or before)
        if choice:
            return choice
    else:
        choice = window(1, last)
        if choice:
            return choice
    return 100, 155


def _ipv6_enabled(body: dict, pool: dict) -> bool:
    assigned = str(body.get("ip6assign") or "").strip()
    if not assigned.isdigit() or int(assigned) <= 0:
        return False

    def active(option: str) -> bool:
        value = str(pool.get(option) or "").strip().lower()
        return value not in {"", "0", "off", "disabled", "no"}

    return active("ra") and active("dhcpv6")


def _network_facts(
    name: str,
    *,
    network: dict,
    dhcp: dict,
    firewall: dict,
    host_rows: list[dict],
    managed_rows: list[dict],
    wan_zone: str,
    brief: bool = False,
) -> dict:
    body = network.get(name) or {}
    addr, mask = _addr_mask(body)
    if body.get("proto") == "dhcp" and not addr:
        live = _live_subnet(body.get("device"))
        if live:
            addr, mask = live
    zone = _zone_name(firewall, name)
    device = body.get("device")
    if isinstance(device, list):
        device = " ".join(device)
    vid = vlan_id_of(name, network) if name not in {"wan", "lan"} else ""
    untagged_ports: list[str] = []
    tagged_ports: list[str] = []
    members = iface_member_ports(device, network)
    if name not in {"wan", "lan"} and vid:
        untagged_ports, tagged_ports = vlan_port_roles(name, network)
        members = list(untagged_ports)
    card = {
        "name": name,
        "kind": name if name in {"wan", "lan"} else "extra",
        "proto": body.get("proto") or "static",
        "device": device or "",
        "member_ports": members,
        "ipaddr": addr or "",
        "zone": zone,
        "vid": vid,
        "tagged_ports": tagged_ports,
    }
    if brief:
        return card
    prefix = prefix_of(mask) if addr and mask else 24
    net = _net(addr, mask) if addr and mask else None
    pool_found = _pool_section(name, dhcp)
    raw_pool = pool_found[1] if pool_found else {}
    pool = raw_pool if pool_found else None
    own = []
    if name != "wan" and net is not None:
        own = [host for host in host_rows if ipaddress.IPv4Address(host["ip"]) in net]
    seen = []
    if name != "wan":
        for row in managed_rows:
            if row.get("iface") != name:
                continue
            seen.append(
                {
                    "mac": row["mac"],
                    "ip": row["ip"],
                    "hostname": row.get("hostname") or "",
                    "iot": row.get("iot"),
                    "category": row.get("category") or "",
                    "ago": row.get("ago"),
                    "last_seen": row.get("last_seen", 0),
                    "in_range": row.get("in_range", True),
                }
            )
    pool_facts = pools._facts(name, raw_pool) if pool else None
    default_start, default_limit = _pool_defaults(net, addr or "")
    return {
        **card,
        "prefix": prefix,
        "ipv6": _ipv6_enabled(body, raw_pool),
        "gateway": body.get("gateway") or "",
        "dns": uci.as_list(body.get("dns")),
        "start": pool_facts["start"] if pool_facts else default_start,
        "limit": pool_facts["limit"] if pool_facts else default_limit,
        "leasetime": pool_facts["leasetime"] if pool_facts else "12h",
        "ignore": not (pool_facts is not None and pool_facts["enabled"]),
        "internet": forwardings._enabled(zone, wan_zone, firewall),
        "hosts": own,
        "seen": seen,
        "pool_ips": pool_ips(name, body, raw_pool, own, net),
    }


def _list_networks(
    network: dict,
    dhcp: dict,
    firewall: dict,
    managed_rows: list[dict],
    wan_zone: str,
    *,
    brief: bool = False,
) -> list[dict]:
    host_rows = [] if brief else _host_facts(dhcp)
    return [
        _network_facts(
            name,
            network=network,
            dhcp=dhcp,
            firewall=firewall,
            host_rows=host_rows,
            managed_rows=managed_rows,
            wan_zone=wan_zone,
            brief=brief,
        )
        for name in _interface_names(network)
    ]


def network_cards() -> list[dict]:
    """Dashboard network identities without pools, hosts, seen rows, or ports."""
    network = uci.show("network")
    firewall = uci.show("firewall")
    return _list_networks(network, {}, firewall, [], "", brief=True)


def _network_defaults(network: dict) -> dict:
    """Suggest the next aligned private subnet after LAN."""
    lan = network.get("lan") or {}
    addr, mask = _addr_mask(lan) if lan.get(".type") == "interface" else (None, None)
    if not addr or not mask:
        return {}
    subnet = _net(addr, mask)
    prefix = subnet.prefixlen
    if prefix < 16 or prefix > 24:
        return {}
    first = int(subnet.network_address) >> 24
    second = (int(subnet.network_address) >> 16) & 255
    if first == 10:
        block_end = (10 << 24) + (1 << 24) - 1
    elif first == 172 and 16 <= second <= 31:
        block_end = 172 << 24 | 31 << 16 | 0xFFFF
    elif first == 192 and second == 168:
        block_end = 192 << 24 | 168 << 16 | 0xFFFF
    else:
        return {}
    used = []
    for body in network.values():
        if body.get(".type") != "interface":
            continue
        other_addr, other_mask = _addr_mask(body)
        if other_addr and other_mask:
            used.append(_net(other_addr, other_mask))
    size = 1 << (32 - prefix)
    candidate = int(subnet.network_address) + size
    while candidate + size - 1 <= block_end:
        suggestion = ipaddress.IPv4Network((candidate, prefix))
        if not any(suggestion.overlaps(other) for other in used):
            return {
                "ipaddr": str(suggestion.network_address + 1),
                "prefix": prefix,
                "start": 100,
                "limit": 155,
                "leasetime": "12h",
            }
        candidate += size
    return {}


def _port_facts(network: dict) -> list[dict]:
    owner: dict[str, str] = {}
    for name in _interface_names(network):
        for port in iface_member_ports(network[name].get("device"), network):
            owner[port] = name
    return [
        {"name": port, "link": ports.has_link(port), "owner": owner.get(port, "")}
        for port in ports.physical()
    ]


def network_page() -> dict:
    """Network page domain data with one device inventory."""
    from ezui.core import devices as devices_core

    network = uci.show("network")
    dhcp = uci.show("dhcp")
    firewall = uci.show("firewall")
    managed = devices_core.list_devices()
    return {
        "networks": _list_networks(network, dhcp, firewall, managed, config_module.load().wan_zone),
        "defaults": _network_defaults(network),
        "ports": _port_facts(network),
    }


def host_facts() -> list[dict]:
    """Fixed-address facts for selectors, including reservations made outside EZUI."""
    network = uci.show("network")
    facts = []
    for host in hosts._facts_from(uci.show("dhcp")):
        try:
            zone = interface_for_ip(host["ip"], network)
        except ValueError:
            zone = ""
        facts.append({**host, "network": zone})
    return facts
