"""Private LAN recovery projection; no business validation or policy."""

from __future__ import annotations

import copy

from ezui.core.dhcp import hosts, pools
from ezui.core.firewall import forwardings
from ezui.core.firewall import logic as firewall_logic
from ezui.core.network import networks


def project_lan(
    before: dict,
    *,
    ipaddr: str,
    netmask: str,
    start: int,
    limit: int,
    leasetime: str,
    dhcp_enabled: bool,
    ipv6_enabled: bool,
    internet: bool | None,
    host_plan: tuple[list[dict], list[tuple[str, str, str]]] | None,
    wan_zone: str,
) -> dict:
    """Encode one already-validated LAN change into package bodies for recovery."""
    after = copy.deepcopy(before)
    after["network"]["lan"].update(networks._address_body(ipaddr, netmask))
    for option, value in networks.ipv6_changes(after["network"]["lan"], ipv6_enabled).items():
        if value is None:
            after["network"]["lan"].pop(option, None)
        else:
            after["network"]["lan"][option] = value
    pool = pools._section_from(after["dhcp"], "lan")
    if pool or dhcp_enabled or ipv6_enabled:
        section = pool[0] if pool else pools.plan_section(after["dhcp"], "lan")
        body = {
            **(pool[1] if pool else {}),
            **pools.encode(
                "lan",
                start=start,
                limit=limit,
                leasetime=leasetime,
                enabled=dhcp_enabled,
            ),
        }
        body.pop("ignore", None)
        for option, value in pools.ipv6_changes(body, ipv6_enabled).items():
            if value is None:
                body.pop(option, None)
            else:
                body[option] = value
        after["dhcp"][section] = body
    if internet is not None:
        wanted = [
            str(body.get("dest") or "")
            for body in forwardings._list(before["firewall"]).values()
            if body.get("src") == "lan" and body.get("dest") != wan_zone
        ]
        if internet:
            wanted.append(wan_zone)
        delete_names, add = firewall_logic.forwarding_plan(before["firewall"], "lan", wanted)
        for name in delete_names:
            after["firewall"].pop(name, None)
        for dest in add:
            section, body = forwardings._plan(
                before["firewall"], "lan", dest, forwardings.forwarding_name("lan", dest)
            )
            after["firewall"][section] = body
    if host_plan is not None:
        current_facts, desired = host_plan
        if not hosts._same_reservations(current_facts, desired):
            delete, planned = hosts._replacement_plan(current_facts, desired, after["dhcp"])
            for section in delete:
                after["dhcp"].pop(section, None)
            after["dhcp"].update(planned)
    return after
