"""Designated LAB parental YAML/UCI/nft and real WAN egress acceptance."""

import ipaddress
import json
import os
import re
import time
import uuid

from tests.browser.support import lab_router
from tests.browser.support.lab_actions import _python
from tests.integration.router import Client


def _probe(namespace, gateway):
    return (
        lab_router.ssh_run(
            f"ip netns exec {namespace} /bin/ping -c 1 -W 1 {gateway}", check=False
        ).returncode
        == 0
    )


def _connections(ip, gateway):
    result = lab_router.ssh_run(f"conntrack -L -p icmp -s {ip} -d {gateway}", check=False)
    if result.returncode:
        assert result.returncode == 1 and re.fullmatch(
            r"conntrack v\S+ \(conntrack-tools\): 0 flow entries have been shown\.",
            result.stderr.strip(),
        )
    return set(re.findall(r"\bid=(\d+)", result.stdout))


def _schedule_form(
    action: str,
    days: list[int],
    start: str,
    end: str,
    *,
    old_days: list[int] | None = None,
    old_start: str = "",
    old_end: str = "",
) -> list[tuple[str, str]]:
    form = [
        ("csrf", "dev"),
        ("action", action),
        ("start", start),
        ("end", end),
    ]
    form.extend(("days", str(day)) for day in days)
    if old_days is not None:
        form.extend(("old_days", str(day)) for day in old_days)
        form.extend([("old_start", old_start), ("old_end", old_end)])
    return form


def _child_json(identity):
    return json.loads(
        _python(
            "from ezui.core import parental as p; import json; "
            f"kid=p.Child.load(p.child_path({identity!r})); "
            "print(json.dumps({'mode': kid.mode, "
            "'schedule': {day: [w.wire() for w in windows] "
            "for day, windows in kid.schedule.items()}, "
            "'devices': [d.model_dump() for d in kid.devices]}))"
        )
    )


def _assert_compiled_policy(name, mac, expected_ranges, wan_device):
    records = json.loads(lab_router.ssh_run("nft -j list table inet fw4").stdout)["nftables"]
    compiled = [row["rule"] for row in records if "rule" in row]
    rules = [
        row for row in compiled if (row.get("comment") or "").startswith(f"!fw4: EZUI {name} allow")
    ]
    assert len(rules) == len(expected_ranges)
    actual_ranges = set()
    for row in rules:
        assert row["chain"] == "forward"
        assert {"jump": {"target": "accept_to_wan"}} in row["expr"]
        matches = [expr["match"] for expr in row["expr"] if "match" in expr]
        assert {
            "op": "==",
            "left": {"payload": {"protocol": "ether", "field": "saddr"}},
            "right": mac,
        } in matches
        actual_ranges.add(
            tuple(
                next(m["right"]["range"] for m in matches if m["left"] == {"meta": {"key": "hour"}})
            )
        )
        days = next(m["right"]["set"] for m in matches if m["left"] == {"meta": {"key": "day"}})
        assert set(days) == {
            "Monday",
            "Tuesday",
            "Wednesday",
            "Thursday",
            "Friday",
            "Saturday",
            "Sunday",
        }
    assert actual_ranges == expected_ranges
    assert any(
        row["chain"] == "reject_to_wan"
        and {"match": {"op": "==", "left": {"meta": {"key": "oifname"}}, "right": wan_device}}
        in row["expr"]
        and {"jump": {"target": "handle_reject"}} in row["expr"]
        for row in compiled
    )
    assert any(
        row["chain"] == "handle_reject"
        and {"reject": {"type": "icmpx", "expr": "port-unreachable"}} in row["expr"]
        for row in compiled
    )


def test_schedule_save_reconciles_converged_real_wan_policy():
    lab_router.start_lab_run()
    try:
        facts = json.loads(
            _python("""
import json,re
from ezui.core import parental as p
from ezui.core.leases import read_leases
from ezui.core.run import run
routes=run(['ip','-4','route','show','default']).splitlines()
route=next(line.split() for line in routes if 'via' in line.split())
gateway=route[route.index('via')+1]
wan_device=route[route.index('dev')+1]
wan=run(['ip','-4','addr','show','dev',wan_device])
assert gateway not in re.findall(r'inet ([0-9.]+)/',wan)
clients={}
leases=read_leases()
for namespace in ('ezui-kid','ezui-iot'):
    link=run(['ip','-n',namespace,'link','show','veth0'])
    mac=re.search(r'link/ether ([0-9a-f:]+)',link)[1]
    lease=next(row for row in leases if row.mac==mac)
    p.control.load()
    assigned=any(
        mac in k._resolved_device_macs(leases)
        for k in p.control.children.values()
    )
    assert not assigned, 'lab client already assigned'
    clients[namespace]={'mac':mac,'ip':lease.ip}
assert gateway not in {c['ip'] for c in clients.values()}
print(json.dumps({'gateway':gateway,'wan_device':wan_device,'clients':clients}))
""")
        )
        gateway = facts["gateway"]
        ipaddress.IPv4Address(gateway)
        for data in facts["clients"].values():
            ipaddress.IPv4Address(data["ip"])
        assert _probe("ezui-kid", gateway) and _probe("ezui-iot", gateway), (
            "external WAN gateway must answer before packet proof"
        )
        client = facts["clients"]["ezui-kid"]
        other = facts["clients"]["ezui-iot"]
        http = Client(os.environ["EZUI_BASE_URL"])
        name = f"S1 {uuid.uuid4().hex[:8]}"
        rows = [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "24:00"}]
        devices = [
            {
                "label": "Owned baseline client",
                "match": "mac",
                "mac": client["mac"],
                "hostname": None,
            }
        ]
        form = {
            "csrf": "dev",
            "name": name,
            "schedule_json": json.dumps(rows),
            "devices_json": json.dumps(devices),
        }
        lab_router.arm_child_creation(
            name,
            {
                "devices": devices,
                "schedule": {str(day): [["00:00", "24:00"]] for day in range(7)},
                "mode": "schedule",
            },
        )
        status, location, text = http.open("/parental", form, follow=False)
        identity = location.rsplit("#", 1)[-1] if status == 303 and "#" in location else ""
        if re.fullmatch(r"[0-9a-f]{8}", identity):
            lab_router.own_child(identity)
        assert status == 303 and re.fullmatch(r"[0-9a-f]{8}", identity)
        # Two tick periods with stable MAC and egress prevent later discovery
        # from masking the unchanged-mode Save regression.
        deadline = time.monotonic() + 32
        while time.monotonic() < deadline:
            assert _probe("ezui-kid", gateway)
            time.sleep(1)
        current_window = ["00:00", "24:00"]
        for window, uci_ranges, nft_ranges in [
            (
                ["06:00", "18:00"],
                {("06:00:00", "17:59:59")},
                {("06:00", "17:59:59")},
            ),
            (
                ["07:00", "17:00"],
                {("07:00:00", "16:59:59")},
                {("07:00", "16:59:59")},
            ),
        ]:
            http.post(
                f"/parental/{identity}/action",
                _schedule_form(
                    "schedule_edit",
                    list(range(7)),
                    window[0],
                    window[1],
                    old_days=list(range(7)),
                    old_start=current_window[0],
                    old_end=current_window[1],
                ),
                headers={"X-EZUI-Submit": "1"},
            )
            current_window = list(window)
            saved_window = _child_json(identity)
            assert saved_window["mode"] == "schedule"
            assert saved_window["schedule"] == {str(day): [window] for day in range(7)}
            sections = [
                body
                for key, body in lab_router.uci_sections("firewall").items()
                if key.startswith(f"ezui_pc_schedule_{identity}_")
            ]
            assert len(sections) == 1
            assert {(body["start_time"], body["stop_time"]) for body in sections} == uci_ranges
            assert all(
                body["target"] == "ACCEPT"
                and body["dest"] == "wan"
                and body["src_mac"] == client["mac"]
                and body.get("enabled") != "0"
                for body in sections
            )
            _assert_compiled_policy(name, client["mac"], nft_ranges, facts["wan_device"])
        http.post(
            f"/parental/{identity}/action",
            _schedule_form(
                "schedule_edit",
                list(range(7)),
                "00:00",
                "24:00",
                old_days=list(range(7)),
                old_start=current_window[0],
                old_end=current_window[1],
            ),
            headers={"X-EZUI-Submit": "1"},
        )
        current_window = ["00:00", "24:00"]
        assert _probe("ezui-kid", gateway) and _probe("ezui-iot", gateway)
        old = _connections(client["ip"], gateway)
        unrelated = _connections(other["ip"], gateway)
        assert old and unrelated, "successful echo probes must leave tracked flows"
        http.post(
            f"/parental/{identity}/action",
            _schedule_form("schedule_delete", list(range(7)), "00:00", "24:00"),
            headers={"X-EZUI-Submit": "1"},
        )
        saved = _child_json(identity)
        assert saved["schedule"] == {}
        assert saved["mode"] == "schedule" and saved["devices"][0]["mac"] == client["mac"]
        sections = lab_router.uci_sections("firewall")
        assert not any(key.startswith(f"ezui_pc_schedule_{identity}_") for key in sections)
        assert sections[f"ezui_pc_block_{identity}"].get("enabled") == "1"
        assert not old.intersection(_connections(client["ip"], gateway))
        assert unrelated.issubset(_connections(other["ip"], gateway))
        assert not _probe("ezui-kid", gateway) and _probe("ezui-iot", gateway)
        http.post(
            f"/parental/{identity}/action",
            _schedule_form("schedule_add", list(range(7)), "00:00", "24:00"),
            headers={"X-EZUI-Submit": "1"},
        )
        sections = lab_router.uci_sections("firewall")
        allow = [
            body
            for key, body in sections.items()
            if key.startswith(f"ezui_pc_schedule_{identity}_")
        ]
        assert len(allow) == 1
        assert allow[0]["target"] == "ACCEPT" and allow[0]["dest"] == "wan"
        assert allow[0]["src_mac"] == client["mac"]
        assert allow[0]["weekdays"] == "Mon Tue Wed Thu Fri Sat Sun"
        assert allow[0]["start_time"] == "00:00:00" and allow[0]["stop_time"] == "23:59:59"
        assert sections[f"ezui_pc_block_{identity}"].get("enabled") == "1"
        assert _probe("ezui-kid", gateway)
        _assert_compiled_policy(name, client["mac"], {("00:00", "23:59:59")}, facts["wan_device"])
        http.post("/parental/mode", {"csrf": "dev", "ids": identity, "mode": "deny"})
        sections = lab_router.uci_sections("firewall")
        assert sections[f"ezui_pc_block_{identity}"].get("enabled") == "1"
        assert all(
            body.get("enabled") == "0"
            for key, body in sections.items()
            if key.startswith(f"ezui_pc_schedule_{identity}_")
        )
        assert not _probe("ezui-kid", gateway)
        http.post(
            f"/parental/{identity}/action",
            _schedule_form("schedule_delete", list(range(7)), "00:00", "24:00"),
            headers={"X-EZUI-Submit": "1"},
        )
        http.post(
            f"/parental/{identity}/action",
            {"csrf": "dev", "action": "name", "name": name + " edit"},
            headers={"X-EZUI-Submit": "1"},
        )
        http.post("/parental/mode", {"csrf": "dev", "ids": identity, "mode": "allow"})
        assert _probe("ezui-kid", gateway)
        assert (
            lab_router.uci_sections("firewall")[f"ezui_pc_block_{identity}"].get("enabled") == "0"
        )
        print(
            json.dumps(
                {
                    "child_id": identity,
                    "gateway": gateway,
                    "converged_seconds": 32,
                    "yaml_uci_nft_agree": True,
                    "actual_window_edits": ["06:00-18:00", "07:00-17:00"],
                    "fresh_wan_allow_deny": True,
                    "edited_established_flow_removed": True,
                    "unrelated_flow_preserved": True,
                }
            )
        )
    finally:
        lab_router.finish_lab_run()
