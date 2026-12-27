"""Isolated parental HTTP/child/UCI integration; no live router or OS effects."""

import copy
import json

import pytest
from ezui.core import parental, uci
from ezui.core.firewall import transaction
from ezui.core.run import CommandError
from ezui.main import create_app
from fastapi.testclient import TestClient
from tests.auth_state import reset_auth_state


@pytest.fixture
def parental_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    config = tmp_path / "etc/ezui/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("devel_unauth: true\n")
    reset_auth_state()
    firewall = tmp_path / "etc/config/firewall"
    firewall.parent.mkdir(parents=True)
    firewall.write_text("{}")
    staged = {}
    runtime = {}
    boundary = {"failure": None}
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    monkeypatch.setattr("ezui.core.leases.neighbors", lambda: [])
    monkeypatch.setattr(uci, "show", lambda config: copy.deepcopy(staged))
    monkeypatch.setattr("ezui.core.uci.show", lambda config: copy.deepcopy(staged))
    monkeypatch.setattr(
        "ezui.core.uci.show_section",
        lambda _config, section: copy.deepcopy(staged.get(section, {})),
    )

    def command(argv, **kwargs):
        if argv[:2] == ["uci", "changes"]:
            return ""
        if argv[:2] == ["uci", "set"]:
            key, value = argv[2].split("=", 1)
            fields = key.split(".")
            if len(fields) == 2:
                staged[fields[1]] = {".type": value}
            else:
                staged.setdefault(fields[1], {})[fields[2]] = value
        elif argv[:2] == ["uci", "delete"]:
            fields = argv[2].split(".")
            if len(fields) == 2:
                staged.pop(fields[1], None)
            else:
                staged.get(fields[1], {}).pop(fields[2], None)
        elif argv[:2] == ["uci", "add_list"]:
            key, value = argv[2].split("=", 1)
            _, name, option = key.split(".")
            staged.setdefault(name, {}).setdefault(option, []).append(value)
        elif argv[:2] == ["uci", "commit"]:
            firewall.write_text(json.dumps(staged))
        elif argv[:2] == ["uci", "revert"]:
            staged.clear()
            staged.update(json.loads(firewall.read_text()))
        elif argv == ["fw4", "check"]:
            if boundary["failure"] == "check":
                boundary["failure"] = None
                raise CommandError("fw4", 1, "controlled compile failure")
        elif argv == ["/etc/init.d/firewall", "reload"]:
            if boundary["failure"] == "reload":
                boundary["failure"] = None
                raise CommandError(argv[0], 1, "controlled reload failure")
            runtime.clear()
            runtime.update(copy.deepcopy(staged))
        elif argv[:2] == ["conntrack", "-D"]:
            if boundary["failure"] == "flush":
                boundary["failure"] = None
                raise CommandError("conntrack", 1, "controlled flush failure")
        else:
            raise AssertionError(f"unexpected boundary {argv[0]}")
        return ""

    monkeypatch.setattr(uci, "run", command)
    monkeypatch.setattr("ezui.core.run.run", command)
    monkeypatch.setattr(transaction, "run", command)
    client = TestClient(create_app(), follow_redirects=False)
    yield client, runtime, staged, boundary
    client.close()
    reset_auth_state()


def full_day():
    return json.dumps([{"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "24:00"}])


def device(mac):
    return {"label": "Laptop", "match": "mac", "mac": mac, "hostname": ""}


def create(client, name, mac, *, mode="schedule", schedule=None, devices=None):
    response = client.post(
        "/parental",
        data={
            "csrf": "dev",
            "name": name,
            "schedule_json": full_day() if schedule is None else json.dumps(schedule),
            "devices_json": json.dumps([device(mac)] if devices is None else devices),
        },
    )
    assert response.status_code == 303, response.text
    kid = response.headers["location"].rsplit("#", 1)[-1]
    if mode != "schedule":
        response = client.post("/parental/mode", data={"csrf": "dev", "ids": kid, "mode": mode})
        assert response.status_code == 303, response.text
    return kid


def test_child_surfaces_expose_status_facts_for_client_phrases(parental_runtime):
    client, _, _, _ = parental_runtime
    create(client, "Child", "02:00:00:00:00:01")
    parental_page = client.get("/parental").text
    quick_toggle = client.get("/quick-toggle").text
    for page in (parental_page, quick_toggle):
        assert 'data-status-reason="none"' in page
        assert 'data-status-blocked="0"' in page
        assert 'data-status-until="24:00"' in page
    assert client.get("/api/parental/status").json()["children"][0]["until"] == "24:00"


def test_parental_device_tables_show_resolved_ip_addresses(parental_runtime, monkeypatch):
    client, _, _, _ = parental_runtime
    create(client, "Child", "02:00:00:00:00:01")
    monkeypatch.setattr(
        "ezui.core.devices.list_devices",
        lambda: [
            {
                "mac": "02:00:00:00:00:01",
                "ip": "192.168.1.50",
                "hostname": "laptop",
                "ago": 1,
                "last_seen": 100,
                "iot": False,
                "category": "",
                "label": "",
                "in_range": True,
                "randomized": False,
            },
            {
                "mac": "02:00:00:00:00:02",
                "ip": "192.168.1.51",
                "hostname": "phone",
                "ago": 2,
                "last_seen": 99,
                "iot": False,
                "category": "",
                "label": "",
                "in_range": True,
                "randomized": False,
            },
        ],
    )
    page = client.get("/parental").text
    rendered = page.split('<template id="blank-kid-template">', 1)[0]
    assert rendered.count("<th>IP address</th>") == 2
    assert 'data-mac="02:00:00:00:00:01"' in rendered
    assert 'data-ip="192.168.1.50"' in rendered
    assert "<td>192.168.1.50</td>" in rendered
    assert 'data-mac="02:00:00:00:00:02"' in rendered
    assert 'data-ip="192.168.1.51"' in rendered
    assert "<td>192.168.1.51</td>" in rendered


def test_quick_toggle_rejects_missing_mode_without_mutation(parental_runtime):
    client, _, _, _ = parental_runtime
    kid = create(client, "Child", "02:00:00:00:00:01", mode="deny")
    response = client.post("/quick-toggle/mode", data={"ids": kid})
    assert response.status_code == 400
    assert parental.control.children[kid].mode == "deny"


def test_targeted_child_actions_update_only_their_target(parental_runtime):
    client, runtime, _, _ = parental_runtime
    first = create(client, "First", "02:00:00:00:00:01")
    second = create(client, "Second", "02:00:00:00:00:02")
    second_before = {name: copy.deepcopy(body) for name, body in runtime.items() if second in name}
    response = client.post(
        f"/parental/{first}/action",
        data={
            "csrf": "dev",
            "action": "schedule_delete",
            "days": ["0", "1", "2", "3", "4", "5", "6"],
            "start": "00:00",
            "end": "24:00",
        },
    )
    assert response.status_code == 303
    response = client.post(
        f"/parental/{first}/action",
        data={
            "csrf": "dev",
            "action": "schedule_add",
            "days": ["0"],
            "start": "07:00",
            "end": "08:00",
        },
    )
    assert response.status_code == 303
    saved = parental.Child.load(parental.child_path(first))
    assert saved is not None
    assert saved.schedule == {0: [parental.Window.parse("07:00", "08:00")]}
    rule = runtime[f"ezui_pc_schedule_{first}_s0"]
    assert rule["src_mac"] == ["02:00:00:00:00:01"]
    assert rule["weekdays"] == "Mon"
    assert rule["start_time"] == "07:00:00" and rule["stop_time"] == "07:59:59"
    assert rule["target"] == "ACCEPT" and rule["dest"] == "wan"
    assert runtime[f"ezui_pc_block_{first}"]["enabled"] == "1"
    assert {name: body for name, body in runtime.items() if second in name} == second_before

    response = client.post(
        f"/parental/{first}/action",
        data={
            "csrf": "dev",
            "action": "name",
            "name": "First edited",
            "mode": "allow",
        },
    )
    assert response.status_code == 303
    saved = parental.Child.load(parental.child_path(first))
    assert saved is not None and saved.name == "First edited" and saved.mode == "schedule"
    assert {name: body for name, body in runtime.items() if second in name} == second_before


def test_apply_failure_keeps_saved_child_manageable_and_retry_applies(parental_runtime):
    client, runtime, _, boundary = parental_runtime
    kid = create(client, "Child", "02:00:00:00:00:01")
    before = copy.deepcopy(runtime)
    form = {"csrf": "dev", "action": "name", "name": "Changed"}
    boundary["failure"] = "check"
    response = client.post(f"/parental/{kid}/action", data=form)
    assert response.status_code == 503
    assert response.json()["saved"] is True
    assert "could not be applied" in response.json()["error"]
    assert runtime == before
    saved = parental.Child.load(parental.child_path(kid))
    assert saved is not None and saved.name == "Changed"
    assert parental.control.children[kid].name == "Changed"

    retry = client.post(f"/parental/{kid}/action", data=form)
    assert retry.status_code == 303
    assert parental.control.children[kid].applied is True
    assert runtime[f"ezui_pc_block_{kid}"]["src_mac"] == ["02:00:00:00:00:01"]
    assert len([name for name in runtime if name.startswith(f"ezui_pc_block_{kid}")]) == 1


def test_failed_mode_application_is_saved_but_not_reported_active(parental_runtime):
    client, runtime, _, boundary = parental_runtime
    kid = create(client, "Child", "02:00:00:00:00:01", mode="allow")
    before = copy.deepcopy(runtime)
    boundary["failure"] = "check"
    response = client.post("/parental/mode", data={"csrf": "dev", "ids": kid, "mode": "deny"})
    assert response.status_code == 503
    assert response.json()["saved"] is True
    assert runtime == before
    status_row = next(
        row for row in client.get("/api/parental/status").json()["children"] if row["id"] == kid
    )
    assert status_row["applied"] is False and status_row["blocked"] is False
    assert status_row["reason"] == "unapplied"

    retry = client.post("/parental/mode", data={"csrf": "dev", "ids": kid, "mode": "deny"})
    assert retry.status_code == 303
    status_row = next(
        row for row in client.get("/api/parental/status").json()["children"] if row["id"] == kid
    )
    assert status_row["applied"] is True and status_row["blocked"] is True
    assert runtime[f"ezui_pc_block_{kid}"]["enabled"] == "1"


def test_mode_change_toggles_enabled_without_rewriting_sections(parental_runtime):
    client, runtime, _, _ = parental_runtime
    kid = create(
        client,
        "Child",
        "02:00:00:00:00:01",
        schedule=[{"days": [0], "start": "08:00", "end": "09:00"}],
    )
    schedule_name = f"ezui_pc_schedule_{kid}_s0"
    block_name = f"ezui_pc_block_{kid}"
    schedule_body = copy.deepcopy(runtime[schedule_name])
    assert runtime[block_name]["enabled"] == "1"
    response = client.post("/parental/mode", data={"csrf": "dev", "ids": kid, "mode": "deny"})
    assert response.status_code == 303
    assert runtime[block_name]["enabled"] == "1"
    assert runtime[schedule_name]["enabled"] == "0"
    assert parental.control.children[kid].mode == "deny"
    response = client.post("/parental/mode", data={"csrf": "dev", "ids": kid, "mode": "allow"})
    assert response.status_code == 303
    assert runtime[block_name]["enabled"] == "0"
    assert "enabled" not in runtime[schedule_name]
    assert {name: value for name, value in runtime[schedule_name].items() if name != "enabled"} == {
        name: value for name, value in schedule_body.items() if name != "enabled"
    }
    response = client.post("/parental/mode", data={"csrf": "dev", "ids": kid, "mode": "schedule"})
    assert response.status_code == 303
    assert runtime[block_name]["enabled"] == "1"
    assert "enabled" not in runtime[schedule_name]


def test_all_children_toggle_updates_every_child(parental_runtime):
    client, runtime, _, _ = parental_runtime
    first = create(client, "First", "02:00:00:00:00:01")
    second = create(client, "Second", "02:00:00:00:00:02")
    response = client.post(
        "/parental/mode",
        data={"csrf": "dev", "ids": [first, second], "mode": "deny"},
    )
    assert response.status_code == 303
    assert parental.control.children[first].mode == "deny"
    assert parental.control.children[second].mode == "deny"
    assert runtime[f"ezui_pc_block_{first}"]["enabled"] == "1"
    assert runtime[f"ezui_pc_block_{second}"]["enabled"] == "1"
    cleared = client.post(
        "/parental/mode",
        data={"csrf": "dev", "ids": [first, second], "mode": "schedule"},
    )
    assert cleared.status_code == 303
    assert parental.control.children[first].mode == "schedule"
    assert parental.control.children[second].mode == "schedule"
    assert runtime[f"ezui_pc_block_{first}"]["enabled"] == "1"
    assert runtime[f"ezui_pc_block_{second}"]["enabled"] == "1"


def test_delete_child_removes_only_its_rules(parental_runtime):
    client, runtime, _, _ = parental_runtime
    first = create(client, "First", "02:00:00:00:00:01")
    second = create(client, "Second", "02:00:00:00:00:02")
    response = client.post(f"/parental/{first}/delete", data={"csrf": "dev"})
    assert response.status_code == 303
    assert first not in parental.control.children
    assert parental.child_path(first).exists() is False
    assert not any(first in name for name in runtime)
    assert any(second in name for name in runtime)


def test_entire_child_request_is_rejected_before_persistence(parental_runtime):
    client, runtime, _, _ = parental_runtime
    for invalid in (
        {"schedule_json": "broken"},
        {"schedule_json": json.dumps([{"days": [99], "start": "20:00", "end": "21:00"}])},
        {"schedule_json": json.dumps([{"days": [2], "start": "bad", "end": "21:00"}])},
        {"devices_json": "broken"},
        {"devices_json": json.dumps([{"label": "x", "match": "mac", "mac": "bad"}])},
    ):
        response = client.post(
            "/parental",
            data={
                "csrf": "dev",
                "name": "Rejected",
                "schedule_json": full_day(),
                "devices_json": json.dumps([]),
                **invalid,
            },
        )
        assert response.status_code == 400
    assert parental.control.children == {} and runtime == {}


def test_device_action_updates_rules_and_removal_reverts_known_devices(parental_runtime):
    client, runtime, _, _ = parental_runtime
    kid = create(client, "Child", "02:00:00:00:00:01", devices=[])
    response = client.post(
        f"/parental/{kid}/action",
        data={
            "csrf": "dev",
            "action": "device_add",
            "label": "Laptop",
            "match": "mac",
            "mac": "02:00:00:00:00:12",
        },
    )
    assert response.status_code == 303
    assert runtime[f"ezui_pc_block_{kid}"]["src_mac"] == ["02:00:00:00:00:12"]
    response = client.post(
        f"/parental/{kid}/action",
        data={
            "csrf": "dev",
            "action": "device_remove",
            "label": "Laptop",
            "match": "mac",
            "mac": "02:00:00:00:00:12",
        },
    )
    assert response.status_code == 303
    saved = parental.Child.load(parental.child_path(kid))
    assert saved is not None and saved.devices == []
