"""Read-only E2E helper: allowlists, state payload, client, and opt-in wiring."""

from __future__ import annotations

import hashlib
import json
import stat

import pytest
from tests.browser.support import lab_router
from tests.e2e import helper_client, helper_server


def _fake_uci(config: str) -> str:
    assert config in helper_server.ALLOWED_CONFIGS
    return f"{config}.lan=interface\n{config}.lan.proto='static'\n"


def test_uci_endpoint_admits_only_allowlisted_configs():
    status, payload = helper_server.handle("/uci", {"config": ["network"]}, uci=_fake_uci)
    assert status == 200
    assert payload == {"config": "network", "show": _fake_uci("network")}

    for query in ({}, {"config": []}, {"config": ["../network"]}, {"config": ["private"]}):
        with pytest.raises(helper_server.RequestError) as error:
            helper_server.handle("/uci", query, uci=_fake_uci)
        assert error.value.status == 400

    with pytest.raises(helper_server.RequestError) as error:
        helper_server.handle("/not-an-endpoint", {})
    assert error.value.status == 404


def test_state_payload_exposes_only_allowlisted_paths_and_fields(tmp_path):
    etc = tmp_path / "etc"
    (etc / "config").mkdir(parents=True)
    (etc / "config" / "network").write_text("config interface 'lan'\n", encoding="utf-8")
    (etc / "config" / "private").write_text("config private 'x'\n", encoding="utf-8")
    (etc / "ezui" / "profiles").mkdir(parents=True)
    (etc / "ezui" / "config.yaml").write_text(
        "week_start: sun\nai_api_key: super-secret\n", encoding="utf-8"
    )
    (etc / "ezui" / "profiles" / "abc.yaml").write_text("name: kid\n", encoding="utf-8")
    (etc / "ezui" / "profiles" / "notes.txt").write_text("ignored\n", encoding="utf-8")
    (etc / "TZ").write_text("GMT0\n", encoding="utf-8")
    (etc / "dropbear").mkdir()
    (etc / "dropbear" / "authorized_keys").write_text("ssh-ed25519 AAAA\n", encoding="utf-8")
    (etc / "ezui-lab.json").write_text(
        json.dumps({"clients": [{"mac": "aa:bb:cc:dd:ee:01", "hostname": "ezui-cust"}]}),
        encoding="utf-8",
    )
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "dhcp.leases").write_text(
        "1 aa:bb:cc:dd:ee:01 10.0.0.2 ezui-cust *\n2 aa:bb:cc:dd:ee:02 10.0.0.3 unrelated *\n",
        encoding="utf-8",
    )
    (tmp_path / "tmp" / "ezui-seen.json").write_text(
        json.dumps(
            {
                "aa:bb:cc:dd:ee:01": {
                    "ip": "10.0.0.2",
                    "hostname": "ezui-cust",
                    "name": "Dummy",
                    "unrelated": "drop",
                }
            }
        ),
        encoding="utf-8",
    )
    lock = tmp_path / "tmp" / "ezui-test-run.lock"
    lock.mkdir(mode=0o700)

    status, payload = helper_server.handle("/state", {}, root=tmp_path, uci=_fake_uci)
    assert status == 200
    assert payload["configs"] == {"network": _fake_uci("network")}
    assert payload["files"] == {
        "/etc/ezui/config.yaml": hashlib.sha256(
            b"week_start: sun\nai_api_key: super-secret\n"
        ).hexdigest(),
        "/etc/ezui-lab.json": hashlib.sha256((etc / "ezui-lab.json").read_bytes()).hexdigest(),
        "/etc/TZ": hashlib.sha256(b"GMT0\n").hexdigest(),
        "/etc/dropbear/authorized_keys": hashlib.sha256(b"ssh-ed25519 AAAA\n").hexdigest(),
        "/etc/ezui/profiles/abc.yaml": hashlib.sha256(b"name: kid\n").hexdigest(),
    }
    assert payload["week_start"] == "sun"
    assert payload["leases"] == [["aa:bb:cc:dd:ee:01", "10.0.0.2", "ezui-cust", "*"]]
    assert payload["seen"] == {
        "aa:bb:cc:dd:ee:01": {"ip": "10.0.0.2", "hostname": "ezui-cust", "name": "Dummy"}
    }
    assert payload["lab_clients"] == [{"mac": "aa:bb:cc:dd:ee:01", "hostname": "ezui-cust"}]
    assert payload["lock"][5:] == [stat.S_IFDIR, 0o700]
    assert "super-secret" not in json.dumps(payload)


def test_root_password_probe_reports_hash_presence_only(tmp_path):
    shadow = tmp_path / "etc" / "shadow"
    shadow.parent.mkdir()
    shadow.write_text("root::0:0:99999:7:::\n", encoding="utf-8")
    assert helper_server.root_password_set(tmp_path) is False
    shadow.write_text("root:$6$salt$digest:0:0:99999:7:::\n", encoding="utf-8")
    assert helper_server.root_password_set(tmp_path) is True


def test_client_retries_once_and_parses_responses(monkeypatch):
    client = helper_client.HelperClient("http://127.0.0.1:9")
    responses = iter(
        [ConnectionResetError(), {"config": "network", "show": "network.lan=interface\n"}]
    )
    dropped = []

    def request(target):
        assert target.startswith("/uci?")
        value = next(responses)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(client, "_drop", lambda: dropped.append(True))

    assert client.uci_show("network") == "network.lan=interface\n"
    assert dropped == [True]
    assert client.calls == 1
    assert "1 calls" in client.stats()


def test_client_propagates_helper_errors_without_retry(monkeypatch):
    client = helper_client.HelperClient("http://127.0.0.1:9")
    attempts = []

    def request(target):
        attempts.append(target)
        raise helper_client.HelperError("bad endpoint")

    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(helper_client.HelperError):
        client.health()
    assert attempts == ["/health"]


def test_client_requires_url_and_parses_enable_toggle(monkeypatch):
    monkeypatch.delenv(helper_client.ENV_URL, raising=False)
    with pytest.raises(RuntimeError):
        helper_client.from_environment()
    monkeypatch.setenv(helper_client.ENV_ENABLE, "0")
    assert helper_client.enabled() is False
    monkeypatch.setenv(helper_client.ENV_ENABLE, "1")
    assert helper_client.enabled() is True


def test_lab_router_composes_helper_state_when_enabled(monkeypatch):
    class FakeHelper:
        def uci_show(self, config):
            assert config == "network"
            return "network.lan=interface\nnetwork.lan.proto='static'\n"

        def state(self):
            return {
                "configs": {
                    "system": (
                        "system.system=system\n"
                        "system.system.timezone='UTC'\n"
                        "system.system.zonename='UTC'\n"
                    ),
                    "adblock": ("adblock.global=global\nadblock.global.adb_nftforce='1'\n"),
                },
                "files": {"/etc/TZ": "digest"},
                "leases": [["aa:bb:cc:dd:ee:01", "10.0.0.2", "ezui-cust", "*"]],
                "seen": {"aa:bb:cc:dd:ee:01": {"ip": "10.0.0.2"}},
                "lab_clients": [{"mac": "aa:bb:cc:dd:ee:01", "hostname": "ezui-cust"}],
                "lock": [1, 2, 3, 4, 5, stat.S_IFDIR, 0o700],
                "week_start": "sun",
            }

    monkeypatch.setenv(helper_client.ENV_ENABLE, "1")
    monkeypatch.setattr(lab_router, "_helper", FakeHelper())

    assert lab_router.uci_sections("network") == {"lan": {".type": "interface", "proto": "static"}}
    state = lab_router.protected_state()
    assert state == {
        "files": {"/etc/TZ": "digest"},
        "settings": {
            "week_start": "sun",
            "nftforce": "1",
            "safesearch": None,
            "timezone": ("UTC", "UTC"),
        },
        "management": {
            "system": {"system": {".type": "system", "timezone": "UTC", "zonename": "UTC"}},
            "adblock": {"global": {".type": "global", "adb_nftforce": "1"}},
        },
        "clients": {
            "aa:bb:cc:dd:ee:01": {
                "hostname": "ezui-cust",
                "lease_ips": ["10.0.0.2"],
                "lease_hostnames": ["ezui-cust"],
                "seen": {"ip": "10.0.0.2"},
            }
        },
        "runtime": {"lock": [1, 2, 3, 4, 5, stat.S_IFDIR, 0o700]},
    }
