"""Real HTTP/core mutation and retry pipelines with isolated command state."""

import asyncio
import copy
import gzip
import io
import json
import shlex
import subprocess
import tarfile
import tempfile
from itertools import cycle
from pathlib import Path

import pytest
from ezui.config import load
from ezui.config import save as save_config
from ezui.core import (
    adblock,
    application,
    auth,
    feeds,
    parental,
    restore,
    settings,
    sshkeys,
    uci,
    updater,
)
from ezui.core import (
    run as runner,
)
from ezui.core.files import write_atomic
from ezui.core.firewall import transaction
from ezui.core.network import logic as network
from ezui.core.run import CommandError
from ezui.main import create_app
from fastapi.testclient import TestClient
from tests import unit_guard
from tests.auth_state import reset_auth_state


def _restore_upload(client, entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        for name, content in entries:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    return client.post(
        "/settings/restore",
        data={"csrf": "dev"},
        files={"upload": ("owned.gz", gzip.compress(output.getvalue()), "application/gzip")},
        headers={"X-EZUI-Submit": "1"},
    )


def _ssh_key_line(seed: bytes, comment: str, *, key_type: str = "ssh-ed25519") -> str:
    import base64
    import struct

    payload = struct.pack(">I", len(key_type)) + key_type.encode() + seed
    blob = base64.b64encode(payload).decode("ascii")
    return f"{key_type} {blob} {comment}"


def _keys_form(rows: list[dict], version: str, **extra) -> dict:
    data = {
        "csrf": "dev",
        "hostname": "before",
        "ssh": "1",
        "ssh_password": "1",
        "keys_save": "1",
        "keys_version": version,
        "keys_json": json.dumps(rows),
    }
    data.update(extra)
    return data


def test_offline_http_effect_guard_is_independent_of_command_fakes(saved_runtime):
    import socket
    import sys

    client, _, _, _, directory = saved_runtime
    assert unit_guard.enabled and directory.is_relative_to(unit_guard._root)
    with pytest.raises(unit_guard.UnitEffectError, match="process launch"):
        sys.audit("subprocess.Popen", "unused", [], None, None)
    with pytest.raises(unit_guard.UnitEffectError, match="network socket"):
        socket.socket(socket.AF_INET)
    assert client.get("/healthz").status_code == 200


def test_restore_late_invalid_schema_never_publishes_earlier_valid_member(saved_runtime):
    client, saved, runtime, _, directory = saved_runtime
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    candidate = copy.deepcopy(saved["system"])
    candidate["main"]["hostname"] = "owned-new"
    response = _restore_upload(
        client,
        [
            ("etc/config/system", json.dumps(candidate).encode()),
            ("etc/ezui/config.yaml", b"version: 999\ndevel_unauth: true\n"),
        ],
    )
    assert response.status_code == 400 and "SECRET" not in response.text
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    assert runtime == saved and not uci.recovery_required()


def test_restore_late_invalid_child_clock_never_publishes_earlier_member(saved_runtime):
    client, saved, runtime, _, directory = saved_runtime
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    candidate = copy.deepcopy(saved["system"])
    candidate["main"]["hostname"] = "owned-new"
    child = {
        "id": "deadbeef",
        "name": "Owned",
        "mode": "schedule",
        "devices": [],
        "schedule": {day: [["00:00", "24:00"]] for day in range(7)},
    }
    child["schedule"][0] = [["-1:00", "10:00"]]
    response = _restore_upload(
        client,
        [
            ("etc/config/system", json.dumps(candidate).encode()),
            ("etc/ezui/profiles/deadbeef.yaml", json.dumps(child).encode()),
        ],
    )
    assert response.status_code == 400 and "Owned" not in response.text
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    assert runtime == saved and not uci.recovery_required()


def test_restore_child_filename_identity_mismatch_never_publishes(saved_runtime):
    client, saved, runtime, _, directory = saved_runtime
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    candidate = copy.deepcopy(saved["system"])
    candidate["main"]["hostname"] = "owned-new"
    child = {
        "id": "cafebabe",
        "name": "Owned",
        "mode": "schedule",
        "devices": [],
        "schedule": {day: [["00:00", "24:00"]] for day in range(7)},
    }
    response = _restore_upload(
        client,
        [
            ("etc/config/system", json.dumps(candidate).encode()),
            ("etc/ezui/profiles/deadbeef.yaml", json.dumps(child).encode()),
        ],
    )
    assert response.status_code == 400
    assert "Owned" not in response.text and "cafebabe" not in response.text
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    assert runtime == saved and not uci.recovery_required()


def test_restore_late_publication_failure_recovers_all_bytes_without_application(
    saved_runtime, monkeypatch
):
    client, saved, runtime, _, directory = saved_runtime
    config = directory.parent / "ezui/config.yaml"
    before_config = config.read_bytes()
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    candidate = copy.deepcopy(saved["system"])
    candidate["main"]["hostname"] = "owned-new"
    new_config = b"devel_unauth: true\nweek_start: sun\n"
    original = restore.os.replace

    def replace(source, target):
        if Path(target) == config and Path(source).read_bytes() == new_config:
            raise PermissionError("SECRET publication failure")
        return original(source, target)

    monkeypatch.setattr(restore.os, "replace", replace)
    response = _restore_upload(
        client,
        [
            ("etc/config/system", json.dumps(candidate).encode()),
            ("etc/ezui/config.yaml", new_config),
        ],
    )
    assert response.status_code == 503 and response.json()["saved"] is False
    assert "SECRET" not in response.text and response.json()["retry"] is None
    assert config.read_bytes() == before_config
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
    assert runtime == saved and not uci.recovery_required()


def test_postpublication_recovery_barrier_keeps_saved_identity_and_fixed_retry_only(
    saved_runtime, monkeypatch
):
    client, saved, runtime, _, directory = saved_runtime
    before = copy.deepcopy(runtime)
    candidate = copy.deepcopy(saved["system"])
    candidate["main"]["hostname"] = "owned-restored"
    content = json.dumps(candidate).encode()
    original = restore.os.replace
    marker = uci.recovery_marker()

    def replace(source, target):
        original(source, target)
        if Path(target) == directory / "system":
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("owned retained inspection evidence")

    with monkeypatch.context() as patch:
        patch.setattr(restore.os, "replace", replace)
        response = _restore_upload(client, [("etc/config/system", content)])
    assert response.status_code == 503 and response.json()["saved"] is True
    assert response.json()["retry"] is None
    assert response.json()["recovery_incomplete"] is True
    assert settings.restored_restart_status()["state"] == "failed"
    assert (directory / "system").read_bytes() == content and runtime == before
    refused = client.post(
        "/settings/restore/apply", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
    )
    assert refused.status_code == 503 and refused.json()["retry"] is None
    assert (directory / "system").read_bytes() == content and runtime == before


@pytest.mark.parametrize("remove", [False, True], ids=["change-producer", "remove-producer"])
@pytest.mark.parametrize("topology", ["veth-direct", "veth-bridge"], ids=str)
def test_restore_http_refuses_network_producer_change_before_publication(
    saved_runtime, remove, topology
):
    client, saved, runtime, _, directory = saved_runtime
    saved["network"]["lan"]["device"] = "br-lan" if topology == "veth-bridge" else "veth1"
    saved["network"]["producer"] = {
        ".type": "device",
        "type": "veth",
        "name": "veth0",
        "peer_name": "veth1",
    }
    if topology == "veth-bridge":
        saved["network"]["bridge"] = {".type": "device", "name": "br-lan", "ports": ["veth1"]}
    producer, option = "producer", "peer_name"
    write_atomic(directory / "network", json.dumps(saved["network"]))
    runtime["network"] = copy.deepcopy(saved["network"])
    before = copy.deepcopy(saved)
    files = {path.name: path.read_bytes() for path in directory.iterdir()}
    candidate = copy.deepcopy(saved["network"])
    if remove:
        del candidate[producer]
    else:
        candidate[producer][option] = "other"
    response = _restore_upload(client, [("etc/config/network", json.dumps(candidate).encode())])
    assert response.status_code == 400 and "Network/Wi-Fi" in response.json()["error"]
    assert saved == before and runtime == before
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == files
    assert not uci.recovery_required()


def test_restore_http_accepts_same_network_semantics_and_preserves_archived_bytes(saved_runtime):
    client, saved, runtime, _, directory = saved_runtime
    content = json.dumps(saved["network"], indent=2).encode() + b"\n"
    assert content != (directory / "network").read_bytes()
    response = _restore_upload(client, [("etc/config/network", content)])
    assert response.status_code == 202 and response.json()["pending"] is True
    assert (directory / "network").read_bytes() == content
    assert runtime == saved and not uci.recovery_required()


def test_restore_http_refuses_wireless_change_before_publication(saved_runtime):
    client, saved, runtime, _, directory = saved_runtime
    saved["wireless"] = {"radio": {".type": "wifi-device", "disabled": "0"}}
    write_atomic(directory / "wireless", json.dumps(saved["wireless"]))
    runtime["wireless"] = copy.deepcopy(saved["wireless"])
    original = (directory / "wireless").read_bytes()
    candidate = {"radio": {".type": "wifi-device", "disabled": "1"}}
    response = _restore_upload(client, [("etc/config/wireless", json.dumps(candidate).encode())])
    assert response.status_code == 400 and "Network/Wi-Fi" in response.json()["error"]
    assert (directory / "wireless").read_bytes() == original
    assert runtime == saved and not uci.recovery_required()


def test_restore_http_does_not_interpret_local_lab_identity(saved_runtime):
    from ezui.core.files import write_yaml_atomic

    client, saved, runtime, _, directory = saved_runtime
    (directory.parent / "ezui-lab.json").write_text(
        '{"version":1,"clients":[{"mac":"02:00:00:00:00:01","hostname":"owned-dummy"}]}',
        encoding="utf-8",
    )
    child = parental.Child.new("Protected")
    child.id = "deadbeef"
    child.devices = [parental.Device(label="Dummy", match="hostname", hostname="owned-dummy")]

    def record(kid):
        return {
            "id": kid.id,
            "name": kid.name,
            "mode": kid.mode,
            "devices": [device.model_dump() for device in kid.devices],
            "schedule": {
                day: [window.wire() for window in windows] for day, windows in kid.schedule.items()
            },
        }

    target = parental.child_path(child.id)
    write_yaml_atomic(target, record(child))
    child.devices = []
    staged = directory.parent / "candidate"
    write_yaml_atomic(staged, record(child))
    before = copy.deepcopy(runtime)
    response = _restore_upload(client, [("etc/ezui/profiles/deadbeef.yaml", staged.read_bytes())])
    assert response.status_code == 202 and response.json()["pending"] is True
    assert target.read_bytes() == staged.read_bytes()
    assert runtime == before and saved == before
    assert not uci.recovery_required()


def test_failed_restore_reloads_parental_policy_then_retry_applies_it(saved_runtime, monkeypatch):
    from ezui.core.leases import Lease

    client, saved, runtime, state, _directory = saved_runtime
    leases = [
        Lease(0, "02:00:00:00:00:31", "192.0.2.31", "owned"),
        Lease(0, "02:00:00:00:00:32", "192.0.2.32", "other"),
    ]
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: leases)
    monkeypatch.setattr("ezui.core.leases.neighbors", lambda: [])
    established = {"192.0.2.31", "192.0.2.32"}
    original_run = runner.run

    def command(argv, **kwargs):
        if argv[:3] == ["conntrack", "-D", "-s"]:
            assert argv[3] in {"192.0.2.31", "192.0.2.32"}
            established.discard(argv[3])
            return ""
        return original_run(argv, **kwargs)

    monkeypatch.setattr(runner, "run", command)
    kid = parental.Child.new("Owned")
    kid.id = "deadbeef"
    kid.devices = [parental.Device(label="Owned", match="mac", mac="02:00:00:00:00:31")]
    kid.schedule = {day: [parental.Window.parse("00:00", "24:00")] for day in range(7)}
    other = parental.Child.new("Unrelated")
    other.id = "cafebabe"
    other.mode = "allow"
    other.devices = [parental.Device(label="Other", match="mac", mac="02:00:00:00:00:32")]
    other.schedule = {day: [parental.Window.parse("00:00", "24:00")] for day in range(7)}
    parental.control.save_child(kid)
    parental.control.save_child(other)
    other_bytes = parental.child_path(other.id).read_bytes()
    assert {name for name in runtime["firewall"] if name.startswith("ezui_pc_")} == {
        f"ezui_pc_schedule_{kid.id}_s0",
        f"ezui_pc_block_{kid.id}",
        f"ezui_pc_schedule_{other.id}_s0",
        f"ezui_pc_block_{other.id}",
    }
    assert runtime["firewall"][f"ezui_pc_block_{kid.id}"]["enabled"] == "1"
    assert runtime["firewall"][f"ezui_pc_block_{other.id}"]["enabled"] == "0"
    assert all(
        rule["target"] == "ACCEPT"
        for name, rule in runtime["firewall"].items()
        if "_schedule_" in name
    )
    assert established == {"192.0.2.31", "192.0.2.32"}
    kid.schedule = {}
    kid._save_to_disk()
    entries = [(f"etc/ezui/profiles/{kid.id}.yaml", parental.child_path(kid.id).read_bytes())]
    state["fail_service"] = "network"
    response = _restore_upload(client, entries)
    assert response.status_code == 503 and response.json()["saved"] is True
    assert parental.control.children[kid.id].schedule == {}
    assert established == {"192.0.2.31", "192.0.2.32"}
    state["fail_service"] = ""
    applied = client.post(
        "/settings/restore/apply", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
    )
    assert applied.status_code == 202
    rule = runtime["firewall"][f"ezui_pc_block_{kid.id}"]
    assert rule["target"] == "REJECT" and rule["dest"] == "wan"
    assert rule["src_mac"] == ["02:00:00:00:00:31"]
    assert rule["enabled"] == "1"
    assert saved["firewall"][f"ezui_pc_block_{kid.id}"] == rule
    assert established == {"192.0.2.32"}
    assert parental.child_path(other.id).read_bytes() == other_bytes


@pytest.fixture
def saved_runtime(tmp_path, monkeypatch):
    # Offline HTTP pipelines retain independent process/network/write auditing,
    # even though live integration classification normally disables unit audit.
    monkeypatch.setattr(unit_guard, "_root", tmp_path)
    monkeypatch.setattr(unit_guard, "enabled", True)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    config = tmp_path / "etc/ezui/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("devel_unauth: true\ntrusted_rebind_domains: false\n")
    key = config.parent / "pollinations.key"
    key.write_text("sk_fixture_key\n", encoding="utf-8")
    key.chmod(0o600)
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("test-boot\n")
    directory = tmp_path / "etc/config"
    directory.mkdir()
    initial = {
        "network": {
            "lan": {
                ".type": "interface",
                "proto": "static",
                "ipaddr": "10.0.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp", "device": "eth1"},
        },
        "dhcp": {
            "cfg01411c": {
                ".type": "dnsmasq",
                "rebind_protection": "1",
                "rebind_domain": ["expert.example"],
            }
        },
        "firewall": {"wan": {".type": "zone", "name": "wan", "network": "wan"}},
        "system": {
            "main": {".type": "system", "hostname": "before", "timezone": "GMT0", "zonename": "UTC"}
        },
        "dropbear": {
            "main": {
                ".type": "dropbear",
                "enable": "1",
                "PasswordAuth": "on",
                "RootPasswordAuth": "on",
            }
        },
        "adblock": {"global": {".type": "adblock", "adb_feed": "old"}},
    }
    staged = copy.deepcopy(initial)
    runtime = copy.deepcopy(initial)
    for name, body in initial.items():
        write_atomic(directory / name, json.dumps(body))
    state = {
        "fail_service": "",
        "fail_code": 1,
        "response_sent": False,
        "restart_after_response": None,
        "fail_uci": set(),
        "partial_commit": False,
        "date_requests": 0,
        "service_calls": [],
    }

    def command(argv, **kwargs):
        if argv == ["apk", "info", "-e", "adblock"]:
            return ""
        if argv[0] == "uci":
            if argv[1:3] == ["-X", "show"]:
                target = argv[3]
                if "." in target:
                    config, wanted = target.split(".", 1)
                    sections = (
                        {wanted: staged.get(config, {}).get(wanted, {})}
                        if staged.get(config, {}).get(wanted)
                        else {}
                    )
                else:
                    config = target
                    sections = staged.get(config, {})
                lines = []
                for section, body in sections.items():
                    lines.append(f"{config}.{section}={body['.type']}")
                    for option, value in body.items():
                        if option != ".type":
                            values = value if isinstance(value, list) else [value]
                            lines.append(
                                f"{config}.{section}.{option}="
                                + " ".join(shlex.quote(str(v)) for v in values)
                            )
                return "\n".join(lines)
            action, value = argv[1:3]
            if (action, value) in state["fail_uci"]:
                if action == "commit" and state["partial_commit"]:
                    write_atomic(directory / value, json.dumps(staged[value]))
                raise CommandError("uci", 1, "SECRET staged/commit diagnostic")
            if action == "changes":
                return ""
            if action == "commit":
                write_atomic(directory / value, json.dumps(staged[value]))
            elif action == "revert":
                staged[value] = json.loads((directory / value).read_text())
            elif action == "rename":
                key, new = value.split("=", 1)
                name, old = key.split(".")
                staged[name][new] = staged[name].pop(old)
            elif action in {"set", "add_list"}:
                key, data = value.split("=", 1)
                name, section, *option = key.split(".")
                if not option:
                    staged[name][section] = {".type": data}
                elif action == "add_list":
                    staged[name][section].setdefault(option[0], []).append(data)
                else:
                    staged[name][section][option[0]] = data
            elif action == "delete":
                name, section, *option = value.split(".")
                if option:
                    staged[name].get(section, {}).pop(option[0], None)
                else:
                    staged[name].pop(section, None)
            else:
                raise AssertionError(argv)
            return ""
        if argv[0].startswith("/etc/init.d/"):
            if not kwargs.get("check", True) and argv[0] != "/etc/init.d/mdns-repeater":
                raise AssertionError(argv)
            service = argv[0].rsplit("/", 1)[-1]
            state["service_calls"].append(service)
            if service == "ezui":
                state["restart_after_response"] = state["response_sent"]
            if state["fail_service"] == service:
                if state.get("fail_exception") is not None:
                    raise state["fail_exception"]
                raise CommandError(argv[0], state["fail_code"], "SECRET service diagnostic")
            name = {"dnsmasq": "dhcp"}.get(service, service)
            if name in staged:
                runtime[name] = json.loads((directory / name).read_text())
            return ""
        if argv == ["fw4", "check"]:
            return ""
        if argv[0] == "ip":
            return ""
        if argv[0] == "date":
            state["date_requests"] += 1
            raise CommandError("date", 1, "SECRET clock diagnostic")
        if argv[0] == "/sbin/reboot":
            raise CommandError(argv[0], 1, "SECRET restart diagnostic")
        raise AssertionError(argv)

    for module in (uci, application, network, transaction, settings, parental, runner):
        monkeypatch.setattr(module, "run", command, raising=False)

    # Private archive parser sees this fixture's JSON-backed UCI packages.
    def candidate_command(argv, **kwargs):
        name = argv[-1]
        body = json.loads((Path(argv[2]) / name).read_text())
        lines = []
        for section, values in body.items():
            lines.append(f"{name}.{section}={values['.type']}")
            for option, value in values.items():
                if option != ".type":
                    values_list = value if isinstance(value, list) else [value]
                    lines.append(
                        f"{name}.{section}.{option}="
                        + " ".join(shlex.quote(str(v)) for v in values_list)
                    )
        return "\n".join(lines)

    monkeypatch.setattr(restore, "run", candidate_command)
    monkeypatch.setattr(adblock, "run", command)
    monkeypatch.setattr(adblock, "_live_pid", cycle(["", "owned_worker", ""]).__next__)
    monkeypatch.setattr(adblock, "status_text", lambda: " + adblock_status : disabled\n")
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("external process"))
    monkeypatch.setattr(settings, "_restore_restart", {"state": "unknown", "error": ""})
    reset_auth_state()
    with TestClient(create_app(), follow_redirects=False) as client:
        yield client, staged, runtime, state, directory
    reset_auth_state()


def test_adblock_ai_key_settings_mask_validate_and_save(saved_runtime, monkeypatch):
    client, _saved, _runtime, _state, directory = saved_runtime
    from ezui.config import load

    checked: list[str] = []

    def check_key(key: str) -> None:
        checked.append(key)
        if key == "sk_bad_secret":
            raise ValueError(feeds.AI_KEY_REJECTED_ERROR)

    monkeypatch.setattr(feeds, "_check_ai_key", check_key)
    key = directory.parent / "ezui" / "pollinations.key"
    key.write_text("sk_existing_secret\n", encoding="utf-8")
    key.chmod(0o600)

    page = client.get("/adblock")
    assert page.status_code == 200
    assert "sk_e…" in page.text and "sk_existing_secret" not in page.text
    assert '<input type="text" id="pollinations-key" name="pollinations_key" value=""' in page.text
    assert 'placeholder="************"' in page.text
    assert "AI API key" in page.text
    assert "deletes the saved key" not in page.text
    assert 'href="https://enter.pollinations.ai/keys"' in page.text

    missing = client.post(
        "/adblock/global",
        data={"csrf": "dev", "safesearch": "0", "nftforce": "0", "pollinations_key": ""},
        headers={"X-EZUI-Submit": "1"},
    )
    assert missing.status_code == 400 and missing.json()["ok"] is False
    assert key.read_text(encoding="utf-8") == "sk_existing_secret\n"

    saved = client.post(
        "/adblock/global",
        data={
            "csrf": "dev",
            "safesearch": "0",
            "nftforce": "0",
            "ai_descriptions": "0",
            "pollinations_key": "",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert saved.status_code == 200 and saved.json()["ok"] is True
    assert not key.exists()
    assert load().ai_descriptions is False
    page = client.get("/adblock")
    assert "sk_" not in page.text and "&lt;not set&gt;" in page.text

    refresh = client.post(
        "/adblock/feeds/refresh", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
    )
    assert refresh.status_code == 400 and refresh.json()["ok"] is False
    assert feeds.REFRESH_NEEDS_AI in refresh.json()["error"]

    required = client.post(
        "/adblock/global",
        data={
            "csrf": "dev",
            "safesearch": "0",
            "nftforce": "0",
            "ai_descriptions": "1",
            "pollinations_key": "",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert required.status_code == 400 and required.json()["ok"] is False
    assert feeds.AI_KEY_REQUIRED_ERROR in required.json()["error"]
    assert not key.exists() and load().ai_descriptions is False

    invalid = client.post(
        "/adblock/global",
        data={
            "csrf": "dev",
            "safesearch": "0",
            "nftforce": "0",
            "ai_descriptions": "1",
            "pollinations_key": "****",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert invalid.status_code == 400 and invalid.json()["ok"] is False
    assert "valid API key" in invalid.json()["error"]
    assert not key.exists() and load().ai_descriptions is False
    assert checked == []

    rejected = client.post(
        "/adblock/global",
        data={
            "csrf": "dev",
            "safesearch": "0",
            "nftforce": "0",
            "ai_descriptions": "1",
            "pollinations_key": "sk_bad_secret",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert rejected.status_code == 400 and rejected.json()["ok"] is False
    assert feeds.AI_KEY_REJECTED_ERROR in rejected.json()["error"]
    assert checked == ["sk_bad_secret"]
    assert not key.exists() and load().ai_descriptions is False

    replaced = client.post(
        "/adblock/global",
        data={
            "csrf": "dev",
            "safesearch": "0",
            "nftforce": "0",
            "ai_descriptions": "1",
            "pollinations_key": "sk_new_secret",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert replaced.status_code == 200 and replaced.json()["ok"] is True
    assert checked == ["sk_bad_secret", "sk_new_secret"]
    assert key.read_text(encoding="utf-8") == "sk_new_secret\n"
    assert key.stat().st_mode & 0o777 == 0o600
    assert load().ai_descriptions is True
    page = client.get("/adblock")
    assert "sk_n…" in page.text and "sk_new_secret" not in page.text

    package = directory.parent / "adblock"
    package.mkdir()
    (package / "adblock.feeds").write_text(
        json.dumps({"adguard": {"url": "https://example/adguard.txt", "descr": "general"}}),
        encoding="utf-8",
    )
    (package / "adblock.categories").write_text("", encoding="utf-8")
    catalog = directory.parent / "ezui" / "feed_catalog.json"
    catalog.write_text(
        json.dumps(
            {
                "version": 3,
                "categories": {
                    "standalone": {
                        "adguard": {
                            "size": 2000,
                            "fetched_at": 1_900_000_000,
                            "state": "done",
                            "name": "Old",
                            "desc": "Old",
                            "tags": ["privacy"],
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(feeds, "ensure_catalog_daemon", lambda: None)
    feeds._cache = None
    feeds._bound_root = None
    refreshed = client.post(
        "/adblock/feeds/refresh", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
    )
    assert refreshed.status_code == 200 and refreshed.json()["ok"] is True
    entry = json.loads(catalog.read_text(encoding="utf-8"))["categories"]["standalone"]["adguard"]
    assert entry == {
        "size": 2000,
        "fetched_at": 1_900_000_000,
        "state": "fill_meta",
        "name": "Old",
        "desc": "Old",
        "tags": ["privacy"],
    }


def _create(client, name="apply"):
    return client.post(
        "/network/add",
        data={"csrf": "dev", "bridge": "1", "name": name, "ipaddr": "10.91.0.1", "prefix": "24"},
        headers={"X-EZUI-Submit": "1"},
    )


@pytest.mark.parametrize("operation", ["create", "rename", "delete"])
def test_identity_mutation_failure_retries_saved_state_without_replay(saved_runtime, operation):
    client, saved, runtime, state, directory = saved_runtime
    if operation != "create":
        assert _create(client).status_code == 200
    state["fail_service"] = "network"
    state["fail_exception"] = OSError("SECRET IO")
    if operation == "create":
        failed = _create(client)
        expected = "apply"
    elif operation == "rename":
        failed = client.post(
            "/network/apply",
            data={
                "csrf": "dev",
                "iface_name": "renamed",
                "ipaddr": "10.91.0.1",
                "prefix": "24",
                "start": "100",
                "limit": "150",
                "leasetime": "12h",
                "ignore": "1",
            },
            headers={"X-EZUI-Submit": "1"},
        )
        expected = "renamed"
    else:
        failed = client.post(
            "/network/apply/delete", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
        )
        expected = None
    assert failed.status_code == 503
    payload = failed.json()
    assert payload["saved"] is True and payload["retry"] == "/network/actions/apply"
    assert payload["inspect"] == "/network" and "SECRET" not in failed.text
    if expected:
        assert expected in saved["network"]
    else:
        assert "apply" not in saved["network"]
    assert saved["network"] != runtime["network"]
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    state["fail_service"] = ""
    applied = client.post(payload["retry"], data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"})
    assert applied.status_code == 200
    assert runtime["network"] == saved["network"]
    assert runtime["dhcp"] == saved["dhcp"] and runtime["firewall"] == saved["firewall"]
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before
    if operation in {"rename", "delete"}:
        assert "apply" not in saved["network"]
    else:
        assert "apply" in saved["network"]


def test_network_rename_updates_owned_refs_and_rejects_stock_ref(saved_runtime):
    client, saved, _runtime, _state, _directory = saved_runtime
    saved["network"]["lan"]["device"] = "br-lan"
    assert _create(client, "guest").status_code == 200
    saved["dhcp"]["ezui_h_abc123"] = {
        ".type": "host",
        "interface": "guest",
        "ip": "10.91.0.9",
    }
    saved["firewall"]["ezui_rule_abc123"] = {
        ".type": "rule",
        "ezui_type": "rule",
        "ezui_section": "global",
        "src": "guest",
        "dest": "wan",
    }
    saved["firewall"]["ezui_rule_zone"] = {
        ".type": "rule",
        "ezui_type": "rule",
        "ezui_section": "zone",
        "name": "zone rule",
        "src": "guest",
        "dest": "*",
        "proto": "tcp",
        "target": "DROP",
    }
    saved["firewall"]["ezui_redirect_abc123"] = {
        ".type": "redirect",
        "ezui_type": "forward",
        "src": "wan",
        "dest": "guest",
    }
    fields = {
        "csrf": "dev",
        "iface_name": "renamed",
        "ipaddr": "10.91.0.1",
        "prefix": "24",
        "start": "100",
        "limit": "150",
        "leasetime": "12h",
        "ignore": "1",
    }
    renamed = client.post("/network/guest", data=fields, headers={"X-EZUI-Submit": "1"})
    assert renamed.status_code == 200
    assert "guest" not in saved["network"] and "renamed" in saved["network"]
    assert saved["dhcp"]["ezui_h_abc123"]["interface"] == "renamed"
    assert saved["firewall"]["ezui_rule_abc123"]["src"] == "renamed"
    assert saved["firewall"]["ezui_rule_zone"]["src"] == "renamed"
    assert saved["firewall"]["ezui_redirect_abc123"]["dest"] == "renamed"

    zone_fields = {
        "csrf": "dev",
        "input": "REJECT",
        "output": "ACCEPT",
        "forward": "REJECT",
        "masq": "0",
        "rules_save": "1",
    }
    edit_data = {
        **zone_fields,
        "rule_section": ["ezui_rule_zone"],
        "rule_name": ["edited zone rule"],
        "rule_target": ["ACCEPT"],
        "rule_proto": ["tcp"],
        "rule_src": ["renamed"],
        "rule_dest": ["*"],
        "rule_src_ip": [""],
        "rule_dest_ip": [""],
        "rule_src_mac": [""],
        "rule_dest_port": [""],
    }
    edited = client.post(
        "/firewall/zones/renamed",
        data=edit_data,
        headers={"X-EZUI-Submit": "1"},
    )
    assert edited.status_code == 200, edited.text
    zone_rule = saved["firewall"]["ezui_rule_zone"]
    assert zone_rule["name"] == "edited zone rule"
    assert zone_rule["target"] == "ACCEPT"
    assert zone_rule["src"] == "renamed"
    assert zone_rule["ezui_section"] == "zone"

    deleted = client.post(
        "/firewall/zones/renamed",
        data=zone_fields,
        headers={"X-EZUI-Submit": "1"},
    )
    assert deleted.status_code == 200
    assert "ezui_rule_zone" not in saved["firewall"]

    saved["firewall"]["stock_rule"] = {
        ".type": "rule",
        "src": "renamed",
        "dest": "wan",
    }
    refused = client.post(
        "/network/renamed",
        data={**fields, "iface_name": "guest"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert refused.status_code == 400
    assert "renamed" in saved["network"] and "guest" not in saved["network"]

    saved["dhcp"]["renamed"] = {".type": "host", "name": "renamed"}
    same_name_saved = client.post(
        "/network/renamed",
        data={**fields, "iface_name": "renamed"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert same_name_saved.status_code == 200
    assert saved["dhcp"]["renamed"]["name"] == "renamed"
    assert saved["network"]["renamed"]["device"] == "br_renamed"


@pytest.mark.parametrize(
    "runner_fault", [None, PermissionError("SECRET permission"), OSError("SECRET IO")]
)
def test_general_partial_apply_failure_reports_completed_component_without_replaying_keys(
    saved_runtime,
    runner_fault,
):
    client, saved, runtime, state, directory = saved_runtime
    state["fail_service"] = "system"
    state["fail_exception"] = runner_fault
    row = {
        "kind": "new",
        "line": _ssh_key_line(b"n" * 32, "new@host"),
        "enabled": True,
        "expiry": "none",
    }
    response = client.post(
        "/settings/general",
        data=_keys_form([row], sshkeys.snapshot().version, hostname="after", ssh="0"),
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 503 and response.json()["saved"] is True
    assert "SSH and key changes not saved" in response.json()["error"]
    assert saved["system"]["main"]["hostname"] == "after"
    assert runtime["system"]["main"]["hostname"] == "before"
    assert saved["dropbear"]["main"]["enable"] == "1"
    assert not (directory.parent / "dropbear/authorized_keys").exists()
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    state["fail_service"] = ""
    applied = client.post(
        response.json()["retry"], data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
    )
    assert applied.status_code == 200
    assert runtime["system"]["main"]["hostname"] == "after"
    assert saved["dropbear"]["main"]["enable"] == "1"
    assert not (directory.parent / "dropbear/authorized_keys").exists()
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before


def test_general_hostname_dns_reload_failure_keeps_saved_hostname_and_reports_retry(
    saved_runtime,
):
    client, saved, runtime, state, _directory = saved_runtime
    state["fail_service"] = "dnsmasq"
    failed = client.post(
        "/settings/general",
        data={"csrf": "dev", "hostname": "after", "ssh": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    payload = failed.json()
    assert failed.status_code == 503 and payload["saved"] is True
    assert "hostname DNS application" in payload["error"]
    assert payload["retry"] == "/settings/apply/general"
    assert saved["system"]["main"]["hostname"] == "after"
    assert runtime["system"]["main"]["hostname"] == "after"
    state["fail_service"] = ""
    applied = client.post(payload["retry"], data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"})
    assert applied.status_code == 200
    assert runtime["system"]["main"]["hostname"] == "after"


def test_general_validation_precedes_hostname_persistence(saved_runtime):
    client, saved, runtime, _state, directory = saved_runtime
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    row = {
        "kind": "new",
        "line": "ssh-ed25519 invalid",
        "enabled": True,
        "expiry": "none",
    }
    failed = client.post(
        "/settings/general",
        data=_keys_form([row], sshkeys.snapshot().version, hostname="after", ssh="0"),
        headers={"X-EZUI-Submit": "1"},
    )
    assert failed.status_code == 400
    assert "public key" in failed.json()["error"]
    assert saved == runtime
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before


def test_general_auto_update_settings_save_and_validate(saved_runtime):
    client, saved, runtime, state, directory = saved_runtime
    payload = {
        "csrf": "dev",
        "hostname": "before",
        "ssh": "1",
        "ssh_password": "1",
        "auto_update": "1",
        "auto_update_cadence": "monthly",
        "auto_update_time": "23:45",
        "auto_update_month_day": "last",
        "auto_update_unit": "weeks",
        "auto_update_interval": "3",
    }
    response = client.post("/settings/general", data=payload, headers={"X-EZUI-Submit": "1"})
    assert response.status_code == 200 and response.json()["ok"] is True
    cfg = load()
    assert cfg.auto_update is True
    assert cfg.auto_update_cadence == "monthly"
    assert cfg.auto_update_time == "23:45"
    assert cfg.auto_update_month_day == "last"
    assert cfg.auto_update_unit == "weeks"
    assert cfg.auto_update_interval == 3
    assert cfg.auto_update_anchor == ""
    assert state["service_calls"] == []
    config_file = (directory.parent / "ezui/config.yaml").read_bytes()
    repeated = client.post("/settings/general", data=payload, headers={"X-EZUI-Submit": "1"})
    assert repeated.status_code == 200 and repeated.json()["ok"] is True
    assert (directory.parent / "ezui/config.yaml").read_bytes() == config_file
    custom = {**payload, "auto_update_cadence": "custom", "auto_update_unit": "weeks"}
    custom_saved = client.post("/settings/general", data=custom, headers={"X-EZUI-Submit": "1"})
    assert custom_saved.status_code == 200 and custom_saved.json()["ok"] is True
    cfg = load()
    assert cfg.auto_update_cadence == "custom"
    assert cfg.auto_update_anchor
    config_file = (directory.parent / "ezui/config.yaml").read_bytes()
    invalid = client.post(
        "/settings/general",
        data={**custom, "auto_update_interval": "7"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert invalid.status_code == 400
    assert "auto_update_interval" in invalid.json()["error"]
    assert (directory.parent / "ezui/config.yaml").read_bytes() == config_file
    empty = client.post(
        "/settings/general",
        data={**custom, "auto_update_time": ""},
        headers={"X-EZUI-Submit": "1"},
    )
    assert empty.status_code == 400
    assert "auto_update_time" in empty.json()["error"]
    assert (directory.parent / "ezui/config.yaml").read_bytes() == config_file
    assert saved == runtime


def test_dashboard_update_routes_use_updater_status_and_actions(saved_runtime, monkeypatch):
    client, *_ = saved_runtime
    calls = []
    snapshot = {
        "current_version": "25.12.7",
        "checking": False,
        "check_error": "",
        "last_check": {
            "target_version": "25.12.8",
            "release_update": True,
            "package_updates": 0,
            "available": True,
            "checked_at_ms": 1000,
        },
        "update": {"state": "idle", "error": ""},
        "auto_update": {"enabled": False, "next_run_ms": None},
    }
    monkeypatch.setattr(
        updater,
        "status",
        lambda **kwargs: calls.append(("status", kwargs)) or snapshot,
    )
    monkeypatch.setattr(
        updater,
        "manual_check",
        lambda: calls.append(("check",)) or {**snapshot, "checking": True},
    )
    monkeypatch.setattr(
        updater,
        "manual_update",
        lambda: (
            calls.append(("update",)) or {**snapshot, "update": {"state": "updating", "error": ""}}
        ),
    )
    status = client.get("/dashboard/update.json")
    assert status.status_code == 200
    assert status.headers["cache-control"] == "no-store"
    assert status.json() == snapshot
    check = client.post(
        "/dashboard/update/check", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
    )
    assert check.status_code == 200 and check.json()["ok"] is True
    assert check.json()["status"]["checking"] is True
    update = client.post("/dashboard/update", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"})
    assert update.status_code == 200 and update.json()["ok"] is True
    assert update.json()["status"]["update"]["state"] == "updating"
    assert calls == [("status", {"trigger_auto": True}), ("check",), ("update",)]


def test_general_ssh_keys_preserve_external_lines_and_apply_timer(saved_runtime):
    client, saved, runtime, state, directory = saved_runtime
    path = directory.parent / "dropbear" / "authorized_keys"
    path.parent.mkdir(parents=True)
    key_a = _ssh_key_line(b"a" * 32, "a@laptop")
    key_b = _ssh_key_line(b"b" * 32, "b@desktop")
    path.write_text(
        "# external note\n\nno-pty " + key_a + "\n# " + key_b + "\nnot a key\n",
        encoding="utf-8",
    )
    snapshot = sshkeys.snapshot()
    rows = [
        {
            "kind": "existing",
            "index": 2,
            "fingerprint": snapshot.lines[2].key.fingerprint,
            "enabled": False,
            "expiry": "none",
        },
        {
            "kind": "existing",
            "index": 3,
            "fingerprint": snapshot.lines[3].key.fingerprint,
            "enabled": True,
            "expiry": "1h",
        },
        {
            "kind": "new",
            "line": "restrict " + _ssh_key_line(b"c" * 32, "c@host"),
            "enabled": False,
            "expiry": "none",
        },
    ]
    page = client.get("/settings")
    assert page.status_code == 200
    assert "a@laptop" in page.text and "b@desktop" in page.text
    assert f'value="{snapshot.version}"' in page.text
    response = client.post(
        "/settings/general",
        data=_keys_form(rows, snapshot.version),
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 200 and response.json()["ok"] is True
    assert state["service_calls"] == []
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["# external note", ""]
    assert lines[2] == "# no-pty " + key_a
    assert lines[3].startswith("ssh-ed25519 ") and "b@desktop [ezui-exp=" in lines[3]
    assert lines[4] == "not a key"
    assert lines[5] == "# restrict " + _ssh_key_line(b"c" * 32, "c@host")
    assert saved == runtime


def test_general_ssh_key_last_enabled_confirmation_and_stale_version(saved_runtime):
    client, saved, runtime, state, directory = saved_runtime
    path = directory.parent / "dropbear" / "authorized_keys"
    path.parent.mkdir(parents=True)
    key_a = _ssh_key_line(b"a" * 32, "a@laptop")
    path.write_text("# keep\n" + key_a + "\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    missing_confirm = client.post(
        "/settings/general",
        data=_keys_form([], snapshot.version, hostname="after"),
        headers={"X-EZUI-Submit": "1"},
    )
    assert missing_confirm.status_code == 400
    assert "Confirm" in missing_confirm.json()["error"]
    assert path.read_text(encoding="utf-8") == "# keep\n" + key_a + "\n"
    assert saved["system"]["main"]["hostname"] == "before"

    new_row = {
        "kind": "new",
        "line": _ssh_key_line(b"n" * 32, "new@host"),
        "enabled": True,
        "expiry": "none",
    }
    stale = client.post(
        "/settings/general",
        data=_keys_form([new_row], "stale", hostname="after"),
        headers={"X-EZUI-Submit": "1"},
    )
    assert stale.status_code == 400 and "changed" in stale.json()["error"].lower()
    assert saved["system"]["main"]["hostname"] == "before"

    confirmed = client.post(
        "/settings/general",
        data=_keys_form([], snapshot.version, hostname="after", keys_confirm_last="1"),
        headers={"X-EZUI-Submit": "1"},
    )
    assert confirmed.status_code == 200 and confirmed.json()["ok"] is True
    assert path.read_text(encoding="utf-8") == "# keep\n"
    assert saved["system"]["main"]["hostname"] == "after"
    assert runtime["system"]["main"]["hostname"] == "after"


def test_network_ipv6_toggle_saves_options_and_reloads_odhcpd(saved_runtime):
    client, saved, runtime, state, _directory = saved_runtime
    created = client.post(
        "/network/add",
        data={
            "csrf": "dev",
            "name": "guest",
            "ipaddr": "10.91.0.1",
            "prefix": "24",
            "start": "100",
            "limit": "150",
            "leasetime": "12h",
            "ignore": "0",
            "ipv6": "1",
            "internet": "0",
            "bridge": "1",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert created.status_code == 200 and created.json()["ok"] is True
    assert saved["network"]["guest"]["ip6assign"] == "60"
    pool = saved["dhcp"]["guest"]
    assert pool["ra"] == "server" and pool["dhcpv6"] == "server"
    assert pool["ra_slaac"] == "1"
    assert pool["ra_flags"] == ["managed-config", "other-config"]
    assert state["service_calls"] == ["network", "dnsmasq", "odhcpd", "firewall"]

    state["service_calls"].clear()
    disabled = client.post(
        "/network/guest",
        data={
            "csrf": "dev",
            "ipaddr": "10.91.0.1",
            "prefix": "24",
            "start": "100",
            "limit": "150",
            "leasetime": "12h",
            "ignore": "0",
            "internet": "0",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert disabled.status_code == 200 and disabled.json()["ok"] is True
    assert "ip6assign" not in saved["network"]["guest"]
    assert pool["ra"] == "disabled" and pool["dhcpv6"] == "disabled"
    assert "ra_slaac" not in pool and "ra_flags" not in pool
    assert state["service_calls"] == ["network", "dnsmasq", "odhcpd"]


def test_lan_ipv6_toggle_saves_options_and_reloads_odhcpd(saved_runtime):
    client, saved, _runtime, state, _directory = saved_runtime
    payload = {
        "csrf": "dev",
        "ipaddr": "10.0.0.1",
        "prefix": "24",
        "start": "100",
        "limit": "150",
        "leasetime": "12h",
        "ignore": "0",
        "ipv6": "1",
    }
    enabled = client.post("/network/lan", data=payload, headers={"X-EZUI-Submit": "1"})
    assert enabled.status_code == 200 and enabled.json()["ok"] is True
    assert saved["network"]["lan"]["ip6assign"] == "60"
    pool = saved["dhcp"]["lan"]
    assert pool["ra"] == "server" and pool["dhcpv6"] == "server"
    assert pool["ra_slaac"] == "1"
    assert pool["ra_flags"] == ["managed-config", "other-config"]
    assert "network" in state["service_calls"]
    assert "odhcpd" in state["service_calls"]

    state["service_calls"].clear()
    disabled = client.post(
        "/network/lan",
        data={**payload, "ipv6": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert disabled.status_code == 200 and disabled.json()["ok"] is True
    assert "ip6assign" not in saved["network"]["lan"]
    assert pool["ra"] == "disabled" and pool["dhcpv6"] == "disabled"
    assert "ra_slaac" not in pool and "ra_flags" not in pool
    assert "network" in state["service_calls"]
    assert "odhcpd" in state["service_calls"]


def test_general_trusted_rebind_domains_toggle_preserves_expert_entries(saved_runtime):
    client, saved, runtime, state, directory = saved_runtime
    allowlist = directory.parent / "adblock" / "adblock.allowlist"
    allowlist.parent.mkdir(parents=True, exist_ok=True)
    allowlist.write_text("# keep\nexpert.example\n", encoding="utf-8")
    payload = {
        "csrf": "dev",
        "hostname": "before",
        "ssh": "1",
        "ssh_password": "1",
    }
    enabled = client.post(
        "/settings/general",
        data={**payload, "trusted_rebind_domains": "1"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert enabled.status_code == 200 and enabled.json()["ok"] is True
    assert state["service_calls"] == ["dnsmasq", "adblock"]
    for config in (saved, runtime):
        assert config["dhcp"]["cfg01411c"]["rebind_domain"] == [
            "expert.example",
            "sslip.io",
            "nip.io",
        ]
    assert allowlist.read_text(encoding="utf-8") == ("# keep\nexpert.example\nsslip.io\nnip.io\n")
    assert load().trusted_rebind_domains is True
    state["service_calls"].clear()
    before_config = (directory.parent / "ezui/config.yaml").read_bytes()
    before_list = allowlist.read_bytes()
    repeated = client.post(
        "/settings/general",
        data={**payload, "trusted_rebind_domains": "1"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert repeated.status_code == 200 and repeated.json()["ok"] is True
    assert state["service_calls"] == []
    assert (directory.parent / "ezui/config.yaml").read_bytes() == before_config
    assert allowlist.read_bytes() == before_list

    disabled = client.post(
        "/settings/general",
        data={**payload, "trusted_rebind_domains": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert disabled.status_code == 200 and disabled.json()["ok"] is True
    assert state["service_calls"] == ["dnsmasq", "adblock"]
    for config in (saved, runtime):
        assert config["dhcp"]["cfg01411c"]["rebind_domain"] == ["expert.example"]
    assert allowlist.read_text(encoding="utf-8") == "# keep\nexpert.example\n"
    assert load().trusted_rebind_domains is False
    state["service_calls"].clear()
    off_again = client.post(
        "/settings/general",
        data={**payload, "trusted_rebind_domains": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert off_again.status_code == 200 and off_again.json()["ok"] is True
    assert state["service_calls"] == []


def test_general_ssh_password_toggle_saves_both_options_and_restarts_once(saved_runtime):
    client, saved, runtime, state, directory = saved_runtime
    payload = {
        "csrf": "dev",
        "hostname": "before",
        "ssh": "1",
        "ssh_password": "0",
    }
    response = client.post("/settings/general", data=payload, headers={"X-EZUI-Submit": "1"})
    assert response.status_code == 200 and response.json()["ok"] is True
    for config in (saved, runtime):
        assert config["dropbear"]["main"]["enable"] == "1"
        assert config["dropbear"]["main"]["PasswordAuth"] == "off"
        assert config["dropbear"]["main"]["RootPasswordAuth"] == "off"
    assert state["service_calls"] == ["dropbear"]
    assert not (directory.parent / "dropbear/authorized_keys").exists()
    state["service_calls"].clear()
    repeated = client.post("/settings/general", data=payload, headers={"X-EZUI-Submit": "1"})
    assert repeated.status_code == 200 and repeated.json()["ok"] is True
    assert state["service_calls"] == []
    enabled = client.post(
        "/settings/general",
        data={**payload, "ssh_password": "1"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert enabled.status_code == 200 and enabled.json()["ok"] is True
    for config in (saved, runtime):
        assert config["dropbear"]["main"]["PasswordAuth"] == "on"
        assert config["dropbear"]["main"]["RootPasswordAuth"] == "on"
    assert state["service_calls"] == ["dropbear"]


def test_adblock_name_write_failure_is_503_unsaved_and_keeps_previous_list(
    saved_runtime, tmp_path, monkeypatch
):
    from ezui.core import files

    client, _saved, _runtime, _state, _directory = saved_runtime
    path = tmp_path / "etc/adblock/adblock.blocklist"
    path.parent.mkdir()
    path.write_text("old.example\n")

    def fail_publish(*_args):
        raise OSError("SECRET write detail")

    monkeypatch.setattr(files.os, "replace", fail_publish)
    failed = client.post(
        "/adblock/names/block",
        data={"csrf": "dev", "domains_save": "1", "domains": "new.example"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert failed.status_code == 503 and failed.json()["saved"] is False
    assert failed.json()["retry"] is None and "SECRET" not in failed.text
    assert path.read_text() == "old.example\n"


def test_adblock_feed_commit_failure_keeps_unsaved_classification_and_rows(
    saved_runtime, monkeypatch
):
    client, saved, runtime, state, directory = saved_runtime
    monkeypatch.setattr("ezui.core.adblock.feeds.ui_ids_to_uci", lambda _active: (["new"], {}))
    monkeypatch.setattr(adblock, "_load_feeds_json_keys", lambda: {"new"})
    state["fail_uci"] = {("commit", "adblock")}
    before = (directory / "adblock").read_bytes()
    failed = client.post(
        "/adblock/feeds",
        data={"csrf": "dev", "feed": "new"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert failed.status_code == 503 and failed.json()["saved"] is False
    assert failed.json()["retry"] is None and "SECRET" not in failed.text
    assert (directory / "adblock").read_bytes() == before
    assert saved["adblock"] == runtime["adblock"]


@pytest.mark.parametrize(
    "fails", [False, True, PermissionError("SECRET permission"), OSError("SECRET IO")]
)
def test_restored_restart_runs_after_202_and_retains_truthful_surviving_outcome(
    saved_runtime, fails
):
    _client, saved, runtime, state, directory = saved_runtime
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    state["fail_service"] = "ezui" if fails else ""
    state["fail_exception"] = fails if isinstance(fails, Exception) else None
    messages = []
    pending_at_response = []

    async def request():
        delivered = False

        async def receive():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": b"csrf=dev", "more_body": False}
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)
            if message["type"] == "http.response.start":
                assert message["status"] == 202
                pending_at_response.append(settings.restored_restart_status())
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                state["response_sent"] = True

        await create_app()(
            {
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.4"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/settings/restore/apply",
                "raw_path": b"/settings/restore/apply",
                "query_string": b"",
                "root_path": "",
                "server": ("testserver", 80),
                "client": ("127.0.0.1", 1234),
                "headers": [
                    (b"host", b"testserver"),
                    (b"content-type", b"application/x-www-form-urlencoded"),
                    (b"x-ezui-submit", b"1"),
                ],
            },
            receive,
            send,
        )

    asyncio.run(request())
    assert pending_at_response == [{"state": "pending", "error": ""}]
    assert state["restart_after_response"] is True
    payload = json.loads(b"".join(m.get("body", b"") for m in messages))
    assert payload["pending"] is True and "requested" in payload["message"]
    assert "applied" not in payload["message"] and "complete" not in payload["message"]
    status = settings.restored_restart_status()
    assert status["state"] == ("failed" if fails else "requested")
    assert "SECRET" not in status["error"]
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before
    assert runtime == saved


def test_fixed_apply_requires_csrf_and_cannot_select_arbitrary_service(saved_runtime, monkeypatch):
    client, saved, runtime, state, directory = saved_runtime
    cfg = load()
    cfg.devel_unauth = False
    save_config(cfg)
    monkeypatch.setattr(auth, "password_is_set", lambda: True)
    token = auth.create("root")
    csrf = auth.get(token).csrf
    client.cookies.set("ezui_session", token)
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    response = client.post("/network/actions/apply", data={"csrf": "wrong", "service": "dropbear"})
    assert response.status_code == 403
    assert saved == runtime
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before

    runtime["dropbear"] = {"protected": "existing runtime"}
    state["fail_service"] = "dropbear"
    response = client.post(
        "/network/actions/apply",
        data={"csrf": csrf, "service": "dropbear"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 200
    assert runtime["dropbear"] == {"protected": "existing runtime"}
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before


@pytest.mark.parametrize("component", ["system", "dropbear"])
def test_settings_precommit_failure_keeps_unsaved_component_editable_and_partial_context(
    saved_runtime, component
):
    client, saved, runtime, state, directory = saved_runtime
    state["fail_uci"] = {("commit", component)}
    failed = client.post(
        "/settings/general",
        data={"csrf": "dev", "hostname": "after", "ssh": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    payload = failed.json()
    assert failed.status_code == 503 and payload["saved"] is False
    assert payload["retry"] is None and payload["recovery_incomplete"] is False
    assert "SECRET" not in failed.text
    if component == "dropbear":
        assert saved["system"]["main"]["hostname"] == "after"
        assert runtime["system"]["main"]["hostname"] == "after"
        assert "Hostname saved and applied" in payload["error"]
    else:
        assert saved["system"]["main"]["hostname"] == "before"
        assert runtime["system"]["main"]["hostname"] == "before"
    assert saved["dropbear"]["main"]["enable"] == "1"
    assert json.loads((directory / component).read_text()) == saved[component]


def test_settings_incomplete_rollback_remains_visible_through_wrapper(saved_runtime, monkeypatch):
    import shutil
    from pathlib import Path

    client, saved, runtime, state, directory = saved_runtime
    state.update(fail_uci={("commit", "system")}, partial_commit=True)
    original = uci.shutil.copy2
    retained = []

    def incomplete(source, destination):
        if Path(destination) == directory / "system":
            retained.append(Path(source))
            raise OSError("SECRET rollback diagnostic")
        return original(source, destination)

    monkeypatch.setattr(uci.shutil, "copy2", incomplete)
    failed = client.post(
        "/settings/general",
        data={"csrf": "dev", "hostname": "after", "ssh": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    payload = failed.json()
    assert failed.status_code == 503 and payload["recovery_incomplete"] is True
    assert payload["saved"] is False and payload["recovery_uncertain"] is True
    assert payload["retry"] is None and payload["inspect"] == "/settings"
    assert "Some settings may have been saved" in payload["error"]
    assert "SECRET" not in failed.text and str(retained[0]) not in failed.text
    assert json.loads((directory / "system").read_text())["main"]["hostname"] == "after"
    assert runtime["system"]["main"]["hostname"] == "before"
    assert json.loads(retained[0].read_text())["main"]["hostname"] == "before"
    assert saved["dropbear"]["main"]["enable"] == "1"
    original(retained[0], directory / "system")
    shutil.rmtree(retained[0].parent)


def test_clock_action_failure_reports_prior_saved_steps_and_fixed_retry_never_replays_date(
    saved_runtime,
):
    import time

    client, _saved, runtime, state, _directory = saved_runtime
    failed = client.post(
        "/settings/time",
        data={
            "csrf": "dev",
            "timezone": "UTC",
            "week_start": "sun",
            "client_ms": str(int(time.time() * 1000) + 60000),
        },
        headers={"X-EZUI-Submit": "1"},
    )
    payload = failed.json()
    assert failed.status_code == 503 and payload["saved"] is False and payload["retry"] is None
    assert "Timezone and week start processed; clock action failed" in payload["error"]
    assert load().week_start == "sun" and state["date_requests"] == 1
    applied = client.post(
        "/settings/apply/time",
        data={"csrf": "dev", "client_ms": "9999999999999"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert applied.status_code == 200 and state["date_requests"] == 1
    assert runtime["system"]["main"]["timezone"] == "GMT0"


def test_initial_restore_apply_failure_survives_navigation_and_retry_uses_current_files(
    saved_runtime,
):
    client, saved, runtime, state, directory = saved_runtime
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    state["fail_service"] = "network"
    failed = client.post(
        "/settings/restore/apply", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"}
    )
    assert failed.status_code == 503 and failed.json()["saved"] is True
    status = settings.restored_restart_status()
    assert status["state"] == "failed" and "SECRET" not in status["error"]
    settings_page = client.get("/settings").text
    assert "some settings could not be applied" in settings_page
    assert "Retry applying saved settings" in settings_page
    assert "SECRET" not in settings_page
    state["fail_service"] = ""
    applied = client.post(
        failed.json()["retry"],
        data={"csrf": "dev", "upload": "must not replay"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert applied.status_code == 202 and applied.json()["pending"] is True
    assert settings.restored_restart_status()["state"] == "requested"
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before
    assert saved == runtime


def test_reboot_request_acknowledges_before_operational_failure_is_observed(saved_runtime):
    client, saved, runtime, _state, directory = saved_runtime
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    accepted = client.post("/settings/reboot", data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"})
    assert accepted.status_code == 202 and accepted.json()["pending"] is True
    assert accepted.json()["boot"] == "test-boot"
    assert saved == runtime and {p.name: p.read_bytes() for p in directory.iterdir()} == before


def test_valid_adblock_save_survives_failed_registration_without_phantom_task_and_retries(
    saved_runtime, monkeypatch
):
    client, saved, runtime, _state, directory = saved_runtime
    flag = adblock.paths.p("/tmp/ezui-adblock.restart")
    old = copy.deepcopy(runtime["adblock"])
    original_atomic = adblock.files.write_atomic

    def fail_atomic(path, *args, **kwargs):
        if path == flag:
            raise OSError("SECRET publication detail")
        return original_atomic(path, *args, **kwargs)

    monkeypatch.setattr(
        adblock,
        "_restart_and_wait",
        lambda: runtime.update(adblock=copy.deepcopy(saved["adblock"])),
    )
    with monkeypatch.context() as patch:
        patch.setattr(adblock.files, "write_atomic", fail_atomic)
        failed = client.post(
            "/adblock/global",
            data={
                "csrf": "dev",
                "safesearch": "1",
                "nftforce": "1",
                "ai_descriptions": "1",
                "pollinations_key": "",
            },
            headers={"X-EZUI-Submit": "1"},
        )
    assert failed.status_code == 503 and failed.json()["saved"] is True
    assert failed.json()["retry"] == "/adblock/restart" and "SECRET" not in failed.text
    assert saved["adblock"]["global"]["adb_safesearch"] == "1"
    assert saved["adblock"]["global"]["adb_nftforce"] == "1"
    assert runtime["adblock"] == old
    assert adblock._PENDING is False and adblock.restarting() is False and not flag.exists()
    assert adblock.application_status()["state"] == "failed"
    before = (directory / "adblock").read_bytes()
    applied = client.post(
        "/adblock/restart",
        data={"csrf": "dev"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert applied.status_code == 200 and applied.json()["ok"] is True
    assert adblock.application_status() == {"state": "success", "error": ""}
    assert adblock._PENDING is False and not flag.exists()
    assert runtime["adblock"] == saved["adblock"]
    assert (directory / "adblock").read_bytes() == before
    plain = client.post("/adblock/restart", data={"csrf": "dev"})
    assert plain.status_code == 303


@pytest.mark.parametrize(
    "route,config",
    [
        ("/network/actions/apply", "network"),
        ("/firewall/apply", "firewall"),
        ("/settings/apply/general", "dropbear"),
        ("/settings/apply/time", "system"),
        ("/settings/restore/apply", "dhcp"),
    ],
)
def test_fixed_http_apply_preserves_foreign_override_and_current_runtime(
    saved_runtime, route, config
):
    client, staged, runtime, state, directory = saved_runtime
    before = copy.deepcopy(runtime)
    files = {path.name: path.read_bytes() for path in directory.iterdir()}
    override = directory.parents[1] / "var/run/uci" / config
    override.parent.mkdir(parents=True)
    override.write_text("foreign override, must not be applied")
    timezone = directory.parent / "TZ"
    timezone.write_text("original timezone")
    response = client.post(route, data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"})
    assert response.status_code == 503 and response.json()["saved"] is False
    assert not response.json().get("retry")
    assert runtime == before
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == files
    assert override.read_text() == "foreign override, must not be applied"
    assert timezone.read_text() == "original timezone"


@pytest.mark.parametrize(
    "fault", [PermissionError("SECRET runner permission"), OSError("SECRET IO")]
)
def test_saved_adblock_worker_io_failure_is_visible_and_current_restart_recovers(
    saved_runtime, monkeypatch, fault
):
    client, saved, runtime, _state, directory = saved_runtime
    old_runtime = copy.deepcopy(runtime["adblock"])

    def fail(argv, **kwargs):
        raise fault

    monkeypatch.setattr(adblock, "run", fail)
    response = client.post(
        "/adblock/global",
        data={
            "csrf": "dev",
            "safesearch": "1",
            "nftforce": "1",
            "ai_descriptions": "1",
            "pollinations_key": "",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 200
    assert saved["adblock"]["global"]["adb_safesearch"] == "1"
    assert runtime["adblock"] == old_runtime
    assert adblock.application_status()["state"] == "failed"
    assert "SECRET" not in adblock.application_status()["error"]
    assert adblock._RESTART_CAUSE is fault and adblock._PENDING is False
    committed = (directory / "adblock").read_bytes()
    pids = iter(["", "owned_worker", ""])
    monkeypatch.setattr(adblock, "_live_pid", lambda: next(pids))
    monkeypatch.setattr(adblock, "status_text", lambda: " + adblock_status : disabled\n")

    def success(argv, **kwargs):
        assert argv == ["/etc/init.d/adblock", "restart"]
        runtime["adblock"] = copy.deepcopy(saved["adblock"])
        return ""

    monkeypatch.setattr(adblock, "run", success)
    retry = client.post("/adblock/restart", data={"csrf": "dev"})
    assert retry.status_code == 303
    assert adblock.application_status() == {"state": "success", "error": ""}
    assert runtime["adblock"] == saved["adblock"]
    assert (directory / "adblock").read_bytes() == committed


@pytest.mark.parametrize("barrier", ["foreign", "recovery"])
def test_published_restore_guard_failure_never_invites_archive_replay(saved_runtime, barrier):
    import io
    import tarfile

    client, saved, runtime, _state, directory = saved_runtime
    old_runtime = copy.deepcopy(runtime)
    restored = copy.deepcopy(saved["system"])
    restored["main"]["hostname"] = "restored-owned-value"
    content = json.dumps(restored).encode()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        member = tarfile.TarInfo("etc/config/system")
        member.size = len(content)
        tar.addfile(member, io.BytesIO(content))
    override = directory.parents[1] / "var/run/uci/dropbear"
    override.parent.mkdir(parents=True)
    override.write_text("foreign SSH override")
    if barrier == "recovery":
        uci.recovery_marker().parent.mkdir(parents=True, exist_ok=True)
        uci.recovery_marker().write_text("retained recovery evidence")
    response = client.post(
        "/settings/restore",
        data={"csrf": "dev"},
        files={"upload": ("owned-backup.tar.gz", archive.getvalue(), "application/gzip")},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 503
    if barrier == "recovery":
        assert json.loads((directory / "system").read_text()) == saved["system"]
        assert response.json()["saved"] is False and response.json()["retry"] is None
        assert runtime == old_runtime
        assert override.read_text() == "foreign SSH override"
        return
    assert json.loads((directory / "system").read_text()) == restored
    assert runtime == old_runtime
    assert override.read_text() == "foreign SSH override"
    assert response.json()["saved"] is True
    assert response.json()["retry"] == (
        None if barrier == "recovery" else "/settings/restore/apply"
    )
    assert response.json()["recovery_incomplete"] == (barrier == "recovery")
    assert "saved" in settings.restored_restart_status()["error"]
    if barrier == "recovery":
        assert uci.recovery_marker().read_text() == "retained recovery evidence"
        assert response.json()["recovery_incomplete"] is True


def test_committed_create_cleanup_warning_does_not_escape_as_unsaved_or_skip_apply(
    saved_runtime, monkeypatch, caplog
):
    client, saved, runtime, _state, directory = saved_runtime
    original_cleanup = uci.shutil.rmtree
    leftovers = []

    def failed_cleanup(path, *args, **kwargs):
        leftovers.append(path)
        raise PermissionError("SECRET backup cleanup")

    monkeypatch.setattr(uci.shutil, "rmtree", failed_cleanup)
    try:
        response = _create(client)
        assert response.status_code == 200 and response.json()["ok"] is True
        assert "apply" in saved["network"] and runtime["network"] == saved["network"]
        assert runtime["dhcp"] == saved["dhcp"] and runtime["firewall"] == saved["firewall"]
        assert json.loads((directory / "network").read_text()) == saved["network"]
        assert len(leftovers) == 1 and (leftovers[0] / "network").exists()
        assert not uci.recovery_required()
        assert str(leftovers[0]) in caplog.text and "PermissionError" in caplog.text
        assert "SECRET" not in caplog.text and "csrf" not in response.text.lower()
    finally:
        for path in leftovers:
            original_cleanup(path)


@pytest.mark.parametrize(
    "route", ["/network/actions/apply", "/settings/apply/time", "/settings/restore"]
)
@pytest.mark.parametrize("fault_kind", ["permission", "filesystem"])
def test_guard_inspection_io_keeps_saved_classification_and_original_cause(
    saved_runtime, monkeypatch, route, fault_kind
):
    import io
    import tarfile
    from pathlib import Path

    client, saved, runtime, _state, directory = saved_runtime
    before = copy.deepcopy(runtime)
    original_bytes = {path.name: path.read_bytes() for path in directory.iterdir()}
    fault = PermissionError("SECRET inspection permission")
    original_run = uci.run
    original_stat = Path.stat
    marker = uci.recovery_marker()

    def command(argv, **kwargs):
        published = (directory / "system").read_bytes() != original_bytes["system"]
        if argv[:2] == ["uci", "changes"] and (route != "/settings/restore" or published):
            raise fault
        return original_run(argv, **kwargs)

    def stat(path, *args, **kwargs):
        published = (directory / "system").read_bytes() != original_bytes["system"]
        if path == marker and (route != "/settings/restore" or published):
            raise fault
        return original_stat(path, *args, **kwargs)

    if fault_kind == "filesystem":
        monkeypatch.setattr(Path, "stat", stat)
    else:
        monkeypatch.setattr(uci, "run", command)
    if route == "/settings/restore":
        content = json.dumps({"main": {".type": "system", "hostname": "restored"}}).encode()
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            member = tarfile.TarInfo("etc/config/system")
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
        response = client.post(
            route,
            data={"csrf": "dev"},
            files={"upload": ("owned.tar.gz", archive.getvalue(), "application/gzip")},
            headers={"X-EZUI-Submit": "1"},
        )
        assert (directory / "system").read_bytes() == content
        assert settings.restored_restart_status()["state"] == "failed"
        assert response.json()["retry"] == "/settings/restore/apply"
    else:
        response = client.post(route, data={"csrf": "dev"}, headers={"X-EZUI-Submit": "1"})
        assert {path.name: path.read_bytes() for path in directory.iterdir()} == original_bytes
        assert response.json()["retry"] is None
    assert response.status_code == 503 and response.json()["saved"] == (
        route == "/settings/restore"
    )
    assert (
        runtime == before and "SECRET" not in response.text and "csrf" not in response.text.lower()
    )
    assert saved == before


@pytest.mark.parametrize("operation", ["network", "settings", "firewall"])
def test_ordinary_http_allocation_refusal_preserves_state_and_retry(
    saved_runtime, monkeypatch, operation
):
    client, saved, runtime, _state, directory = saved_runtime
    before = copy.deepcopy(saved)
    files = {path.name: path.read_bytes() for path in directory.iterdir()}

    def submit():
        if operation == "network":
            return _create(client)
        if operation == "settings":
            return client.post(
                "/settings/general",
                data={"csrf": "dev", "hostname": "after", "ssh": "1"},
                headers={"X-EZUI-Submit": "1"},
            )
        return client.post(
            "/firewall/zones/wan",
            data={
                "csrf": "dev",
                "input": "REJECT",
                "output": "ACCEPT",
                "network": "wan",
                "masq": "1",
            },
            headers={"X-EZUI-Submit": "1"},
        )

    def allocation(**kwargs):
        raise OSError(28, "SECRET ENOSPC")

    with monkeypatch.context() as patch:
        patch.setattr(uci.tempfile, "mkdtemp", allocation)
        response = submit()
    assert response.status_code == 503 and response.json()["saved"] is False
    assert response.json()["retry"] is None and "SECRET" not in response.text
    assert "csrf" not in response.text.lower()
    assert saved == before and runtime == before
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == files
    assert not uci.recovery_required()
    response = submit()
    assert response.status_code == 200 and response.json()["ok"] is True
    assert saved != before and runtime == saved and not uci.recovery_required()


@pytest.mark.parametrize(
    "route,key,value",
    [("/adblock/enabled", "enabled", None), ("/adblock/pause", "paused", "2")],
    ids=["enabled-missing", "paused-invalid"],
)
def test_adblock_direct_state_requires_explicit_supported_flag(saved_runtime, route, key, value):
    client, staged, runtime, _state, directory = saved_runtime
    before = copy.deepcopy(staged)
    effective = copy.deepcopy(runtime)
    files = {path.name: path.read_bytes() for path in directory.iterdir()}
    data = {"csrf": "dev"}
    if value is not None:
        data[key] = value
    response = client.post(
        route,
        data=data,
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 400 and response.json()["ok"] is False
    assert "not changed" in response.json()["error"]
    assert staged == before and runtime == effective
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == files


@pytest.mark.parametrize("route", ["/adblock/enabled", "/adblock/global", "/adblock/feeds"])
@pytest.mark.parametrize("foreign", ["staged", "override"])
def test_adblock_mutation_conflict_is_actionable_unsaved_and_preserves_all_state(
    saved_runtime, monkeypatch, route, foreign
):
    client, staged, runtime, _state, directory = saved_runtime
    monkeypatch.setattr(adblock, "_load_feeds_json_keys", lambda: {"new"})
    monkeypatch.setattr("ezui.core.adblock.feeds.ui_ids_to_uci", lambda active: (["new"], {}))
    original_run = uci.run
    if foreign == "staged":
        staged["adblock"]["global"]["foreign"] = "owned foreign delta"

        def command(argv, **kwargs):
            if argv == ["uci", "changes", "adblock"]:
                return "adblock.global.foreign='owned foreign delta'"
            return original_run(argv, **kwargs)

        monkeypatch.setattr(uci, "run", command)
    else:
        override = directory.parents[1] / "var/run/uci/adblock"
        override.parent.mkdir(parents=True)
        override.write_text("owned foreign override")
    before = copy.deepcopy(staged)
    effective = copy.deepcopy(runtime)
    files = {path.name: path.read_bytes() for path in directory.iterdir()}
    queue = (adblock._PENDING, adblock.application_status())
    response = client.post(
        route,
        data={
            "csrf": "dev",
            "enabled": "1",
            "safesearch": "1",
            "nftforce": "1",
            "feed": "new",
            "ai_descriptions": "1",
            "pollinations_key": "",
        },
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 400 and response.json()["ok"] is False
    assert (
        "Changes not saved" in response.json()["error"]
        and "Inspect UCI state" in response.json()["error"]
    )
    assert not response.json().get("saved") and not response.json().get("retry")
    assert staged == before and runtime == effective
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == files
    assert (adblock._PENDING, adblock.application_status()) == queue
    assert not uci.recovery_required()
    if foreign == "override":
        assert override.read_text() == "owned foreign override"


@pytest.mark.parametrize("foreign", ["staged", "override"])
def test_partial_general_conflict_reports_completed_hostname_and_keeps_unsaved_ssh_draft(
    saved_runtime, monkeypatch, foreign
):
    client, staged, runtime, _state, directory = saved_runtime
    original_run = uci.run
    original_dropbear = (directory / "dropbear").read_bytes()
    if foreign == "staged":
        staged["dropbear"]["main"]["foreign"] = "owned foreign delta"

        def command(argv, **kwargs):
            if argv == ["uci", "changes", "dropbear"]:
                return "dropbear.main.foreign='owned foreign delta'"
            return original_run(argv, **kwargs)

        monkeypatch.setattr(uci, "run", command)
    else:
        override = directory.parents[1] / "var/run/uci/dropbear"
        override.parent.mkdir(parents=True)
        override.write_text("owned foreign override")
    before_ssh = copy.deepcopy(staged["dropbear"])
    response = client.post(
        "/settings/general",
        data={"csrf": "dev", "hostname": "after", "ssh": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 503 and response.json()["saved"] is False
    assert "Hostname saved and applied" in response.json()["error"]
    assert "SSH and key changes not saved" in response.json()["error"]
    assert response.json()["retry"] is None
    assert staged["system"]["main"]["hostname"] == "after"
    assert runtime["system"] == staged["system"]
    assert (
        staged["dropbear"] == before_ssh
        and (directory / "dropbear").read_bytes() == original_dropbear
    )
    assert runtime["dropbear"]["main"]["enable"] == "1"
    if foreign == "override":
        assert override.read_text() == "owned foreign override"


@pytest.mark.parametrize("route", ["/settings/apply/time", "/settings/general", "/settings/time"])
@pytest.mark.parametrize("fault_kind", ["command", "filesystem", "missing"])
def test_settings_system_snapshot_failure_after_guard_preserves_state_and_retry(
    saved_runtime, monkeypatch, route, fault_kind
):
    client, saved, runtime, _state, directory = saved_runtime
    before = copy.deepcopy(saved)
    files = {path.name: path.read_bytes() for path in directory.iterdir()}
    timezone = directory.parent / "TZ"
    write_atomic(timezone, "prior timezone\n", mode=0o644)
    original = uci.run
    faults = {
        "command": CommandError("uci", 1, "SECRET inspection"),
        "filesystem": OSError("SECRET filesystem"),
    }

    def command(argv, **kwargs):
        if argv == ["uci", "-X", "show", "system"]:
            if fault_kind == "missing":
                return ""
            raise faults[fault_kind]
        return original(argv, **kwargs)

    data = {"csrf": "dev", "hostname": "after", "ssh": "1", "timezone": "UTC", "week_start": "mon"}
    with monkeypatch.context() as patch:
        patch.setattr(uci, "run", command)
        response = client.post(route, data=data, headers={"X-EZUI-Submit": "1"})
    assert response.status_code == (
        400 if fault_kind == "missing" and route != "/settings/apply/time" else 503
    )
    assert not response.json().get("saved") and not response.json().get("retry")
    assert "SECRET" not in response.text and "csrf" not in response.text.lower()
    assert saved == before and runtime == before
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == files
    assert timezone.read_text() == "prior timezone\n" and not uci.recovery_required()
    retry = client.post(route, data=data, headers={"X-EZUI-Submit": "1"})
    assert retry.status_code == 200 and retry.json()["ok"] is True
    assert runtime == saved
    if route != "/settings/general":
        assert timezone.read_text() == "GMT0\n"


def test_timezone_saved_file_inspection_io_is_precommit_and_retryable(saved_runtime, monkeypatch):
    from pathlib import Path

    client, saved, runtime, _state, directory = saved_runtime
    before = copy.deepcopy(saved)
    timezone = directory.parent / "TZ"
    write_atomic(timezone, "prior timezone\n")
    original = Path.read_text

    def read(path, *args, **kwargs):
        if path == timezone:
            raise PermissionError("SECRET existing TZ")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", read)
        response = client.post(
            "/settings/time",
            data={"csrf": "dev", "timezone": "UTC", "week_start": "mon"},
            headers={"X-EZUI-Submit": "1"},
        )
    assert response.status_code == 503 and response.json()["saved"] is False
    assert saved == before and runtime == before and timezone.read_text() == "prior timezone\n"
    assert "SECRET" not in response.text


def test_time_save_catalog_stat_failure_keeps_existing_fallback_contract(
    saved_runtime, monkeypatch
):
    from pathlib import Path

    client, saved, runtime, _state, directory = saved_runtime
    catalog = directory.parents[1] / settings._ZONEINFO_PATH.lstrip("/")
    timezone = directory.parent / "TZ"
    write_atomic(timezone, "prior timezone\n")
    original = Path.stat

    def stat(path, *args, **kwargs):
        if path == catalog:
            raise PermissionError("SECRET catalog stat")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    response = client.post(
        "/settings/time",
        data={"csrf": "dev", "timezone": "UTC", "week_start": "mon"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert response.status_code == 200 and response.json()["ok"] is True
    assert timezone.read_text() == "GMT0\n" and runtime == saved


def test_cast_discovery_toggles_global_setting_rules_and_mdns_helper(saved_runtime):
    from ezui.core import discovery

    client, saved, _runtime, state, directory = saved_runtime
    tmp = directory.parent.parent
    init = tmp / "etc/init.d/mdns-repeater"
    init.parent.mkdir(parents=True)
    init.write_text("#!/bin/sh\n", encoding="utf-8")
    for device in ("br-lan", "br_guest"):
        (tmp / "sys/class/net" / device).mkdir(parents=True)
    saved["mdns_repeater"] = {}
    saved["network"]["lan"]["device"] = "br-lan"
    saved["network"]["guest"] = {
        ".type": "interface",
        "proto": "static",
        "device": "br_guest",
        "ipaddr": "10.20.0.1",
        "netmask": "255.255.255.0",
    }
    saved["firewall"]["lan_zone"] = {
        ".type": "zone",
        "name": "lan",
        "network": ["lan"],
        "input": "ACCEPT",
        "output": "ACCEPT",
        "forward": "ACCEPT",
    }
    saved["firewall"]["guest_zone"] = {
        ".type": "zone",
        "name": "guest",
        "network": ["guest"],
        "input": "REJECT",
        "output": "ACCEPT",
        "forward": "REJECT",
    }
    payload = {
        "csrf": "dev",
        "hostname": "before",
        "ssh": "1",
        "ssh_password": "1",
        "trusted_rebind_domains": "0",
    }
    state["service_calls"].clear()
    assert load().cast_discovery is False
    assert discovery._OBSERVED is None or not discovery._OBSERVED.active

    enabled = client.post(
        "/settings/general",
        data={**payload, "cast_discovery": "1"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert enabled.status_code == 200 and enabled.json()["ok"] is True, enabled.text
    assert load().cast_discovery is True
    assert not any(body.get("ezui_cast") for body in saved["firewall"].values())
    for zone in ("lan", "guest"):
        rule = saved["firewall"][f"ezui_cast_{zone}"]
        assert rule["ezui_type"] == "discovery"
        assert rule["src"] == zone
        assert rule["dest_ip"] == "224.0.0.0/4"
        assert rule["dest_port"] == "5353 1900"
        assert rule["target"] == "ACCEPT"
    mdns = json.loads((directory / "mdns_repeater").read_text(encoding="utf-8"))
    assert mdns["main"]["interface"] == ["br_guest", "br-lan"]
    assert "firewall" in state["service_calls"]
    assert state["service_calls"].count("mdns-repeater") == 2

    state["service_calls"].clear()
    disabled = client.post(
        "/settings/general",
        data={**payload, "cast_discovery": "0"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert disabled.status_code == 200 and disabled.json()["ok"] is True
    assert load().cast_discovery is False
    assert not any(body.get("ezui_type") == "discovery" for body in saved["firewall"].values())
    mdns = json.loads((directory / "mdns_repeater").read_text(encoding="utf-8"))
    assert "interface" not in mdns["main"]
    assert state["service_calls"].count("mdns-repeater") == 2
