import copy
import json
from types import SimpleNamespace

import pytest
from ezui.core import tailscale
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    (tmp_path / "etc/config").mkdir(parents=True)
    (tmp_path / "etc/config/tailscale").write_text("", encoding="utf-8")
    init = tmp_path / "etc/init.d/tailscale"
    init.parent.mkdir(parents=True)
    init.write_text("#!/bin/sh\n", encoding="utf-8")
    state = {
        "network": {
            "lan": {
                ".type": "interface",
                "proto": "static",
                "ipaddr": "192.168.0.1",
                "netmask": "255.255.255.0",
            },
            "guest": {
                ".type": "interface",
                "proto": "static",
                "ipaddr": "10.20.0.1",
                "netmask": "255.255.255.0",
            },
            "wan": {".type": "interface", "proto": "dhcp"},
        },
        "firewall": {
            "lan_zone": {".type": "zone", "name": "lan", "network": "lan"},
            "guest_zone": {".type": "zone", "name": "guest", "network": "guest"},
            "wan_zone": {".type": "zone", "name": "wan", "network": "wan"},
        },
        "system": {"system": {".type": "system", "hostname": "openwrt"}},
        "tailscale": {"settings": {".type": "settings", "port": "41641"}},
    }
    commands = []
    applied = []
    commits = []
    status = {"value": None, "up_error": None}

    def show(config):
        return {name: copy.deepcopy(body) for name, body in state.get(config, {}).items()}

    def show_section(config, section):
        return copy.deepcopy(state.get(config, {}).get(section, {}))

    def write(config, section, type_):
        state.setdefault(config, {}).setdefault(section, {})[".type"] = type_

    def set_option(config, section, option, value):
        state.setdefault(config, {}).setdefault(section, {})[option] = value

    def delete(config, section, option=None):
        if option is None:
            state.get(config, {}).pop(section, None)
        else:
            state.get(config, {}).get(section, {}).pop(option, None)

    def commit(config):
        commits.append(config)

    def fake_run(argv, **kwargs):
        argv = list(argv)
        commands.append((argv, kwargs))
        if argv[:2] == ["tailscale", "status"]:
            if status["value"] is None:
                raise CommandError("tailscale", 1, "not running")
            return json.dumps(status["value"])
        if argv[:2] == ["tailscale", "up"]:
            if status["up_error"] is not None:
                raise CommandError("tailscale", status["up_error"], "boom")
            if status["value"] is not None and status["value"].get("BackendState") == "NeedsLogin":
                raise CommandError("tailscale", 1, "timeout")
            return ""
        return ""

    def apply_command(argv, action, **kwargs):
        applied.append((list(argv), action, kwargs))

    monkeypatch.setattr(tailscale.uci, "show", show)
    monkeypatch.setattr(tailscale.uci, "show_section", show_section)
    monkeypatch.setattr(tailscale.uci, "write", write)
    monkeypatch.setattr(tailscale.uci, "set_option", set_option)
    monkeypatch.setattr(tailscale.uci, "delete", delete)
    monkeypatch.setattr(tailscale.uci, "commit", commit)
    monkeypatch.setattr(tailscale, "run", fake_run)
    clock = {"now": 0.0}

    def sleep(seconds):
        clock["now"] += seconds

    monkeypatch.setattr(tailscale.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(tailscale.time, "sleep", sleep)
    monkeypatch.setattr(tailscale.application, "apply_command", apply_command)
    monkeypatch.setattr(tailscale.pending, "commit_now", lambda _configs, mutate: mutate())
    monkeypatch.setattr(tailscale.config_module, "load", lambda: SimpleNamespace(wan_zone="wan"))
    return SimpleNamespace(
        tmp=tmp_path,
        state=state,
        commands=commands,
        applied=applied,
        commits=commits,
        status=status,
    )


def _forwarding_pairs(state):
    return {
        (body.get("src"), body.get("dest"))
        for body in state["firewall"].values()
        if body.get(".type") == "forwarding"
    }


def _zone(state):
    return next(
        body
        for body in state["firewall"].values()
        if body.get(".type") == "zone" and body.get("name") == "tailscale"
    )


def test_disabled_status_does_not_run_commands(env):
    result = tailscale.status()
    assert result["enabled"] is False
    assert result["state"] == "disabled"
    assert result["internet"] is True
    assert env.commands == []


def test_connected_status_reports_router_and_sorted_peers(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    env.status["value"] = {
        "BackendState": "Running",
        "AuthURL": "",
        "Self": {
            "HostName": "openwrt",
            "DNSName": "openwrt.tail1234.ts.net.",
            "TailscaleIPs": ["100.101.102.103", "fd7a::1"],
            "Online": True,
            "AllowedIPs": [
                "100.101.102.103/32",
                "fd7a::1/128",
                "10.20.0.0/24",
                "192.168.0.0/24",
            ],
        },
        "Peer": {
            "p1": {
                "HostName": "phone",
                "DNSName": "phone.tail1234.ts.net.",
                "TailscaleIPs": ["100.64.0.23"],
                "Online": False,
            },
            "p2": {
                "HostName": "laptop",
                "DNSName": "laptop.tail1234.ts.net.",
                "TailscaleIPs": ["100.64.0.12"],
                "Online": True,
            },
            "p3": {
                "HostName": "",
                "DNSName": "server.tail1234.ts.net.",
                "TailscaleIPs": ["100.64.0.5"],
                "Online": True,
            },
        },
    }
    result = tailscale.status()
    assert result["state"] == "connected"
    assert result["name"] == "openwrt"
    assert result["dns_name"] == "openwrt.tail1234.ts.net"
    assert result["ip"] == "100.101.102.103"
    assert result["warnings"] == []
    assert result["admin_url"] == "https://console.tailscale.com/admin/machines/100.101.102.103"
    assert result["devices"] == [
        {
            "name": "laptop",
            "dns_name": "laptop.tail1234.ts.net",
            "ip": "100.64.0.12",
            "online": True,
        },
        {
            "name": "server",
            "dns_name": "server.tail1234.ts.net",
            "ip": "100.64.0.5",
            "online": True,
        },
        {
            "name": "phone",
            "dns_name": "phone.tail1234.ts.net",
            "ip": "100.64.0.23",
            "online": False,
        },
    ]


def test_connected_status_falls_back_to_router_hostname(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    env.status["value"] = {"BackendState": "Running", "Self": {}}
    result = tailscale.status()
    assert result["state"] == "connected"
    assert result["name"] == "openwrt"


def test_connected_status_flags_unapproved_exit_node_and_subnets(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    env.state["firewall"]["tailscale_zone"] = {
        ".type": "zone",
        "name": "tailscale",
        "network": "tailscale",
    }
    env.state["firewall"]["tailscale_wan"] = {
        ".type": "forwarding",
        "src": "tailscale",
        "dest": "wan",
    }
    env.status["value"] = {
        "BackendState": "Running",
        "Self": {"AllowedIPs": ["100.64.0.10/32"]},
    }
    assert tailscale.status()["warnings"] == [
        {"kind": "exit_node"},
        {"kind": "subnet", "route": "10.20.0.0/24"},
        {"kind": "subnet", "route": "192.168.0.0/24"},
    ]

    env.status["value"]["Self"]["AllowedIPs"] = [
        "100.64.0.10/32",
        "0.0.0.0/0",
        "::/0",
    ]
    assert tailscale.status()["warnings"] == [
        {"kind": "subnet", "route": "10.20.0.0/24"},
        {"kind": "subnet", "route": "192.168.0.0/24"},
    ]

    env.status["value"]["Self"]["AllowedIPs"] = [
        "100.64.0.10/32",
        "10.20.0.0/24",
        "192.168.0.0/24",
        "0.0.0.0/0",
        "::/0",
    ]
    assert tailscale.status()["warnings"] == []

    env.status["value"] = {"BackendState": "NeedsLogin", "Self": {}}
    assert tailscale.status()["warnings"] == []


def test_key_expiry_warnings(env):
    from datetime import datetime, timedelta, timezone

    env.state["tailscale"]["settings"]["enabled"] = "1"
    now = datetime.now(timezone.utc)

    def expiry(delta):
        return (now + delta).isoformat().replace("+00:00", "Z")

    env.status["value"] = {
        "BackendState": "NeedsLogin",
        "Self": {"KeyExpiry": expiry(timedelta(days=-1))},
    }
    assert tailscale.status()["warnings"] == [{"kind": "key_expired"}]

    env.status["value"] = {
        "BackendState": "NeedsLogin",
        "Self": {"KeyExpiry": expiry(timedelta(days=2, hours=12))},
    }
    assert tailscale.status()["warnings"] == [{"kind": "key_expiring", "days": 3}]

    env.status["value"] = {
        "BackendState": "NeedsLogin",
        "Self": {"KeyExpiry": expiry(timedelta(days=30))},
    }
    assert tailscale.status()["warnings"] == []

    env.status["value"] = {
        "BackendState": "NeedsLogin",
        "Self": {"Expired": True, "KeyExpiry": "0001-01-01T00:00:00Z"},
    }
    assert tailscale.status()["warnings"] == [{"kind": "key_expired"}]

    env.status["value"] = {
        "BackendState": "NeedsLogin",
        "Self": {"KeyExpiry": "0001-01-01T00:00:00Z"},
    }
    assert tailscale.status()["warnings"] == []


def test_machine_approval_status_is_disconnected_with_warning(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    env.status["value"] = {"BackendState": "NeedsMachineAuth", "Self": {}}
    result = tailscale.status()
    assert result["state"] == "disconnected"
    assert result["warnings"] == [{"kind": "machine_approval"}]
    assert result["admin_url"] == "https://console.tailscale.com/admin/machines"


def test_running_but_offline_status_is_disconnected(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    env.status["value"] = {
        "BackendState": "Running",
        "Self": {"HostName": "openwrt", "Online": False},
    }
    result = tailscale.status()
    assert result["state"] == "disconnected"
    assert result["devices"] == []
    assert result["warnings"] == []

    env.status["value"] = {"BackendState": "Stopped", "Self": {}}
    assert tailscale.status()["state"] == "disconnected"


def test_waiting_status_exposes_only_tailscale_auth_url(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    env.status["value"] = {
        "BackendState": "NeedsLogin",
        "AuthURL": "https://login.tailscale.com/a/abc",
        "Self": {},
    }
    result = tailscale.status()
    assert result["state"] == "waiting"
    assert result["auth_url"] == "https://login.tailscale.com/a/abc"

    env.status["value"]["AuthURL"] = "http://evil.example/a"
    assert tailscale.status()["auth_url"] == ""

    for bad in (
        "https://evil.example\\@tailscale.com/a",
        "https://user@login.tailscale.com/a",
        "https://login.tailscale.com:8443/a",
    ):
        env.status["value"]["AuthURL"] = bad
        assert tailscale.status()["auth_url"] == "", bad


def test_starting_status_when_daemon_is_unavailable(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    result = tailscale.status()
    assert result["state"] == "starting"
    assert result["name"] == "openwrt"


def test_enable_ignores_expert_zone_with_invalid_forwarding_name(env):
    env.state["firewall"]["expert_zone"] = {
        ".type": "zone",
        "name": "guest-net",
        "network": "guest-net",
    }
    tailscale.save(True, True)
    pairs = _forwarding_pairs(env.state)
    assert ("tailscale", "guest-net") not in pairs
    assert ("guest-net", "tailscale") not in pairs


def test_routes_exclude_all_wan_zone_members(env):
    env.state["network"]["uplink"] = {
        ".type": "interface",
        "proto": "static",
        "ipaddr": "198.51.100.2",
        "netmask": "255.255.255.0",
    }
    env.state["firewall"]["wan_zone"]["network"] = ["wan", "wan6", "uplink"]
    routes = tailscale._routes()
    assert "198.51.100.0/24" not in routes
    assert "192.168.0.0/24" in routes


def test_save_enable_creates_interface_zone_forwardings_and_flags(env):
    tailscale.save(True, True)

    assert env.state["tailscale"]["settings"]["enabled"] == "1"
    assert env.state["network"]["tailscale"] == {
        ".type": "interface",
        "proto": "none",
        "device": "tailscale0",
    }
    zone = _zone(env.state)
    assert zone["network"] in ("tailscale", ["tailscale"])
    assert zone["input"] == "ACCEPT"
    assert zone["output"] == "ACCEPT"
    assert zone["forward"] == "REJECT"
    assert "masq" not in zone
    pairs = _forwarding_pairs(env.state)
    assert ("tailscale", "lan") in pairs
    assert ("lan", "tailscale") in pairs
    assert ("tailscale", "guest") in pairs
    assert ("guest", "tailscale") in pairs
    assert ("tailscale", "wan") in pairs
    assert set(env.commits) >= {"network", "firewall", "tailscale"}
    assert (["/etc/init.d/tailscale", "enable"], "Tailscale service enable", {}) in env.applied
    assert (["/etc/init.d/tailscale", "start"], "Tailscale service start", {}) in env.applied
    up = [argv for argv, _kwargs in env.commands if argv[:2] == ["tailscale", "up"]]
    assert up
    flags = up[-1]
    assert "--hostname=openwrt" in flags
    assert "--accept-dns=false" in flags
    assert "--accept-routes=false" in flags
    assert "--ssh=false" in flags
    assert "--advertise-routes=10.20.0.0/24,192.168.0.0/24" in flags
    assert "--advertise-exit-node=true" in flags
    assert "--timeout=3s" in flags
    assert not any("auth-key" in flag for flag in flags)


def test_save_enable_without_internet_disables_exit_node(env):
    tailscale.save(True, False)
    assert ("tailscale", "wan") not in _forwarding_pairs(env.state)
    up = [argv for argv, _kwargs in env.commands if argv[:2] == ["tailscale", "up"]][-1]
    assert "--advertise-exit-node=false" in up


def test_status_treats_command_oserror_as_starting(env, monkeypatch):
    env.state["tailscale"]["settings"]["enabled"] = "1"

    def fail(*_args, **_kwargs):
        raise OSError("not executable")

    monkeypatch.setattr(tailscale, "run", fail)
    assert tailscale.status()["state"] == "starting"


def test_save_noop_does_not_apply_service_or_up(env):
    env.state["tailscale"]["settings"]["enabled"] = "0"
    tailscale.save(False, True)
    assert env.commands == []
    assert env.applied == []
    assert env.commits == []

    tailscale.save(True, True)
    env.commands.clear()
    env.applied.clear()
    env.commits.clear()
    env.status["value"] = {"BackendState": "Running"}
    tailscale.save(True, True)
    assert not any(
        argv[:2] == ["tailscale", "up"] or argv[0] == tailscale.INIT
        for argv, _kwargs in env.commands
    )
    assert env.applied == []
    assert env.commits == []

    env.commands.clear()
    env.applied.clear()
    env.status["value"] = None
    tailscale.save(True, True)
    assert (["/etc/init.d/tailscale", "enable"], "Tailscale service enable", {}) in env.applied
    assert (["/etc/init.d/tailscale", "start"], "Tailscale service start", {}) in env.applied
    assert any(argv[:2] == ["tailscale", "up"] for argv, _kwargs in env.commands)


def test_enabled_accepts_uci_boolean_spellings(env):
    for value in ("1", "true", "yes", "on", "enabled"):
        env.state["tailscale"]["settings"]["enabled"] = value
        assert tailscale.enabled() is True
    for value in ("0", "false", "no", "off", "disabled"):
        env.state["tailscale"]["settings"]["enabled"] = value
        assert tailscale.enabled() is False

    env.state["tailscale"]["settings"]["enabled"] = "true"
    assert tailscale._write_config(True) is False
    assert env.state["tailscale"]["settings"]["enabled"] == "true"


def test_disabled_status_reports_missing_wan_forwarding(env):
    env.state["firewall"]["tailscale_zone"] = {
        ".type": "zone",
        "name": "tailscale",
        "network": "tailscale",
    }
    result = tailscale.status()
    assert result["internet"] is False
    assert env.commands == []


def test_run_up_raises_on_genuine_failure_and_tolerates_timeout(env):
    env.status["value"] = {"BackendState": "Running"}
    env.status["up_error"] = 1
    with pytest.raises(ApplicationError) as caught:
        tailscale._run_up()
    assert caught.value.saved is True

    env.status["up_error"] = 124
    tailscale._run_up()


def test_run_up_wraps_oserror_as_saved_application_error(env, monkeypatch):
    def fail(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(tailscale, "run", fail)
    with pytest.raises(ApplicationError) as caught:
        tailscale._run_up()
    assert caught.value.saved is True


def test_apply_current_stops_disabled_service_and_reports_missing_init(env):
    env.state["tailscale"]["settings"]["enabled"] = "0"
    tailscale.apply_current()
    assert (["/etc/init.d/tailscale", "stop"], "Tailscale service stop", {}) in env.applied
    assert (["/etc/init.d/tailscale", "disable"], "Tailscale service disable", {}) in env.applied

    env.state["tailscale"]["settings"]["enabled"] = "1"
    (env.tmp / "etc/init.d/tailscale").unlink()
    with pytest.raises(ApplicationError) as caught:
        tailscale.apply_current()
    assert caught.value.saved is True


def test_save_disable_keeps_plumbing_and_stops_service(env):
    tailscale.save(True, True)
    env.commands.clear()
    env.applied.clear()
    plumbing = copy.deepcopy(env.state["network"]["tailscale"]), copy.deepcopy(_zone(env.state))
    pairs = _forwarding_pairs(env.state)

    tailscale.save(False, True)

    assert env.state["tailscale"]["settings"]["enabled"] == "0"
    assert (env.state["network"]["tailscale"], _zone(env.state)) == plumbing
    assert _forwarding_pairs(env.state) == pairs
    assert (["/etc/init.d/tailscale", "stop"], "Tailscale service stop", {}) in env.applied
    assert (["/etc/init.d/tailscale", "disable"], "Tailscale service disable", {}) in env.applied
    assert not any(argv[:2] == ["tailscale", "up"] for argv, _kwargs in env.commands)
    assert not any(argv[0] == tailscale.INIT for argv, _kwargs in env.commands)


def test_save_disable_surfaces_service_stop_failure(env, monkeypatch):
    env.state["tailscale"]["settings"]["enabled"] = "1"

    def fail(argv, action, **_kwargs):
        if argv[-1] == "stop":
            raise ApplicationError(action, saved=True)
        return None

    monkeypatch.setattr(tailscale.application, "apply_command", fail)
    with pytest.raises(ApplicationError) as caught:
        tailscale.save(False, True)
    assert caught.value.saved is True
    assert env.state["tailscale"]["settings"]["enabled"] == "0"


def test_reenable_preserves_disabled_reach_and_updates_internet(env):
    env.state["tailscale"]["settings"]["enabled"] = "0"
    env.state["firewall"]["tailscale_zone"] = {
        ".type": "zone",
        "name": "tailscale",
        "network": "tailscale",
        "input": "ACCEPT",
        "output": "ACCEPT",
        "forward": "REJECT",
        "masq": "1",
    }
    env.state["firewall"]["f_ts_lan"] = {
        ".type": "forwarding",
        "src": "tailscale",
        "dest": "lan",
        "name": "EZUI tailscale to lan",
    }

    tailscale.save(True, True)

    pairs = _forwarding_pairs(env.state)
    assert ("tailscale", "lan") in pairs
    assert ("tailscale", "guest") not in pairs
    assert ("tailscale", "wan") in pairs
    assert _zone(env.state)["masq"] == "0"


def test_new_network_forwardings_require_tailscale_zone(env):
    assert tailscale.ensure_network_forwardings("kids", env.state["firewall"]) is False
    env.state["firewall"]["tailscale_zone"] = {
        ".type": "zone",
        "name": "tailscale",
        "network": "tailscale",
    }
    assert tailscale.ensure_network_forwardings("kids", env.state["firewall"]) is True
    pairs = _forwarding_pairs(env.state)
    assert ("tailscale", "kids") in pairs
    assert ("kids", "tailscale") in pairs


def test_sync_if_enabled_updates_exit_node_flag_from_firewall(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    env.state["firewall"]["f_ts_wan"] = {
        ".type": "forwarding",
        "src": "tailscale",
        "dest": "wan",
        "name": "EZUI tailscale to wan",
    }
    env.status["value"] = {"BackendState": "Running"}
    tailscale.sync_if_enabled()
    up = [argv for argv, _kwargs in env.commands if argv[:2] == ["tailscale", "up"]][-1]
    assert "--advertise-exit-node=true" in up

    env.state["tailscale"]["settings"]["enabled"] = "0"
    env.commands.clear()
    tailscale.sync_if_enabled()
    assert env.commands == []


def test_sync_if_enabled_starts_stopped_service(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    assert env.status["value"] is None
    tailscale.sync_if_enabled()
    assert (["/etc/init.d/tailscale", "enable"], "Tailscale service enable", {}) in env.applied
    assert (["/etc/init.d/tailscale", "start"], "Tailscale service start", {}) in env.applied
    assert any(argv[:2] == ["tailscale", "up"] for argv, _kwargs in env.commands)


def test_restart_service_requires_enabled_and_reports_failure(env):
    with pytest.raises(ValueError, match="disabled"):
        tailscale.restart_service()
    env.state["tailscale"]["settings"]["enabled"] = "1"
    tailscale.restart_service()
    assert (
        ["/etc/init.d/tailscale", "restart"],
        "Tailscale service restart",
        {"saved": False},
    ) in env.applied
    (env.tmp / "etc/init.d/tailscale").unlink()
    with pytest.raises(ApplicationError) as caught:
        tailscale.restart_service()
    assert caught.value.saved is False


def test_apply_restored_restarts_service_without_running_up(env):
    env.state["tailscale"]["settings"]["enabled"] = "1"
    tailscale.apply_restored()
    assert (["/etc/init.d/tailscale", "enable"], "Tailscale service enable", {}) in env.applied
    assert (["/etc/init.d/tailscale", "restart"], "Tailscale service restart", {}) in env.applied
    assert not any(argv[:2] == ["tailscale", "up"] for argv, _kwargs in env.commands)


def test_setup_disables_unconfigured_tailscale_service(tmp_path, monkeypatch):
    from pathlib import Path

    from ezui import setup

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    (tmp_path / "etc/config").mkdir(parents=True)
    (tmp_path / "etc/config/tailscale").write_text("", encoding="utf-8")
    init = tmp_path / "etc/init.d/tailscale"
    init.parent.mkdir(parents=True)
    init.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(
        setup,
        "Path",
        lambda value: init if str(value) == "/etc/init.d/tailscale" else Path(value),
    )
    monkeypatch.setattr("ezui.core.adblock.sync_wan_target", lambda: None)
    config = {"enabled": False}
    monkeypatch.setattr(
        tailscale.uci,
        "show",
        lambda _name: {
            "settings": {
                ".type": "settings",
                **({"enabled": "1"} if config["enabled"] else {}),
            }
        },
    )
    calls = []

    def command(argv, **kwargs):
        calls.append((list(argv), kwargs))
        if argv[:2] == ["apk", "info"] and argv[-1] in {"tailscale", "kmod-tun"}:
            raise CommandError("apk", 1, "not installed")
        return ""

    monkeypatch.setattr(setup, "run", command)
    setup._ensure_apk_packages()
    assert (["apk", "add", "tailscale"], {"timeout": 180}) in calls
    assert (["apk", "add", "kmod-tun"], {"timeout": 180}) in calls
    assert (["/etc/init.d/tailscale", "stop"], {"check": False}) in calls
    assert (["/etc/init.d/tailscale", "disable"], {"check": False}) in calls

    calls.clear()
    config["enabled"] = True
    setup._ensure_apk_packages()
    assert not any(argv[:2] == ["/etc/init.d/tailscale", "stop"] for argv, _kwargs in calls)
    assert not any(argv[:2] == ["/etc/init.d/tailscale", "disable"] for argv, _kwargs in calls)
