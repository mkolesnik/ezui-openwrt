"""Settings page and core helpers."""

import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from ezui.core import settings as core
from ezui.core.auth import _crypt


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    etc = tmp_path / "etc"
    (etc / "ezui").mkdir(parents=True)
    (etc / "ezui" / "config.yaml").write_text(
        "devel_unauth: true\n",
        encoding="utf-8",
    )
    (etc / "config").mkdir()
    (etc / "dropbear").mkdir()
    (etc / "TZ").write_text("UTC0\n", encoding="utf-8")
    hashed = _crypt("old-pass-1!", "$6$testsalt")
    assert hashed
    (etc / "shadow").write_text(f"root:{hashed}:19000:0:99999:7:::\n", encoding="utf-8")
    yield tmp_path


def test_clock_endpoint_returns_router_epoch_without_snapshot(monkeypatch):
    from ezui.web import settings as web

    monkeypatch.setattr("ezui.web.settings.system.now_ms", lambda: 1_700_000_000_123)
    monkeypatch.setattr(
        "ezui.core.system.snapshot", lambda: pytest.fail("clock used full snapshot")
    )

    response = web.settings_clock(SimpleNamespace(csrf="dev"))

    assert json.loads(response.body) == {"now": 1_700_000_000_123}


def test_sync_clock_skips_when_already_aligned(root: Path, monkeypatch: pytest.MonkeyPatch):
    import time

    monkeypatch.setattr("ezui.core.application.run", lambda *a, **k: "")
    now_ms = int(time.time()) * 1000
    assert core.sync_clock_from_client(now_ms) is False
    assert core.sync_clock_from_client(now_ms + 5000) is True


def test_load_timezones_from_luci_zoneinfo(root: Path):
    path = root / "usr/share/ucode/luci/zoneinfo.uc"
    path.parent.mkdir(parents=True)
    path.write_text(
        "export default {\n"
        "\t'Europe/Berlin': 'CET-1CEST,M3.5.0,M10.5.0',\n"
        "\t'America/Argentina/Buenos_Aires': '<-03>3',\n"
        "};\n",
        encoding="utf-8",
    )
    zones = core.load_timezones()
    assert zones["Europe/Berlin"].startswith("CET")
    assert zones["America/Argentina/Buenos_Aires"] == "<-03>3"
    assert zones["UTC"] == "GMT0"


def test_current_zone_prefers_uci_zonename(root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _cfg: {
            "cfg": {
                ".type": "system",
                "zonename": "Europe/Berlin",
                "timezone": "CET-1CEST,M3.5.0,M10.5.0",
            }
        },
    )
    (root / "etc/TZ").write_text("GMT0\n", encoding="utf-8")
    assert core._current_zone(core.load_timezones()) == "Europe/Berlin"


def test_load_timezones_fallback_without_zoneinfo(root: Path):
    zones = core.load_timezones()
    assert "UTC" in zones
    assert "Europe/Berlin" in zones
    assert not (root / "usr/share/ucode/luci/zoneinfo.uc").exists()


def test_apply_time_updates_process_timezone_used_by_parental_status(root, monkeypatch):
    from datetime import datetime, timezone

    from ezui.core.parental import Child, Window

    core._apply_process_timezone("GMT0")
    now = datetime.now(timezone.utc)
    start = now.hour
    end = "24:00" if start == 23 else f"{start + 1:02d}:00"
    kid = Child.new("Kid")
    kid.schedule = {now.weekday(): [Window.parse(f"{start:02d}:00", end)]}
    assert not kid.status().blocked

    monkeypatch.setattr(
        "ezui.core.uci.show", lambda _config: {"main": {".type": "system", "timezone": "JST-9"}}
    )
    monkeypatch.setattr("ezui.core.uci.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.application.apply_command", lambda *_args, **_kwargs: None)
    core.apply_time()

    assert (root / "etc/TZ").read_text(encoding="utf-8") == "JST-9\n"
    assert kid.status().blocked


def test_save_time_rejects_unknown_zone_before_effects(root: Path):
    with pytest.raises(ValueError, match="bad timezone"):
        core.save_time("Not/AZone", "mon")


def test_save_time_rejects_later_invalid_input_before_timezone_write(root: Path):
    original = (root / "etc/TZ").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="bad week start"):
        core.save_time("UTC", "tue")
    with pytest.raises(ValueError, match="bad time"):
        core.save_time("UTC", "mon", client_ms=1)
    assert (root / "etc/TZ").read_text(encoding="utf-8") == original


def test_general_save_rejects_hostname_control(root: Path):
    with pytest.raises(ValueError, match="bad hostname"):
        core._save_general("router\n", True, True, True, None)


def test_ssh_password_switch_writes_both_options_and_restarts_once(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    from contextlib import nullcontext

    state = {"enable": "1", "PasswordAuth": "on", "RootPasswordAuth": "on"}
    writes = []
    applied = []

    def show(_config):
        return {"main": {".type": "dropbear", **state}}

    def set_option(config, section, option, value):
        writes.append((config, section, option, value))
        state[option] = str(value)

    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.uci.set_option", set_option)
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: writes.append(("commit", config)))
    monkeypatch.setattr(
        "ezui.core.application.apply_command",
        lambda argv, action: applied.append((list(argv), action)),
    )

    assert core._save_ssh(True, False) is True
    assert writes == [
        ("dropbear", "main", "PasswordAuth", "off"),
        ("dropbear", "main", "RootPasswordAuth", "off"),
        ("commit", "dropbear"),
    ]
    assert applied == [(["/etc/init.d/dropbear", "restart"], "SSH settings application")]
    writes.clear()
    applied.clear()
    assert core._save_ssh(True, False) is False
    assert writes == [] and applied == []
    assert core._save_ssh(False, True) is True
    assert writes == [
        ("dropbear", "main", "enable", "0"),
        ("dropbear", "main", "PasswordAuth", "on"),
        ("dropbear", "main", "RootPasswordAuth", "on"),
        ("commit", "dropbear"),
    ]
    assert applied == [(["/etc/init.d/dropbear", "restart"], "SSH settings application")]


def test_settings_page_reports_password_login_only_when_both_options_enabled(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    state = {"main": {".type": "dropbear", "enable": "1"}}
    monkeypatch.setattr(
        core,
        "_uci",
        lambda config: (
            {"main": {".type": "system", "hostname": "router"}}
            if config == "system"
            else state
            if config == "dropbear"
            else {}
        ),
    )
    assert core.page()["ssh_password"] is True
    state["main"]["PasswordAuth"] = "on"
    state["main"]["RootPasswordAuth"] = "off"
    assert core.page()["ssh_password"] is False
    state["main"]["RootPasswordAuth"] = "on"
    assert core.page()["ssh_password"] is True


def test_settings_page_exposes_parsed_ssh_keys_and_expiry_warning(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    import base64
    import struct

    blob = base64.b64encode(struct.pack(">I", 11) + b"ssh-ed25519" + b"k" * 32).decode("ascii")
    keys_path = root / "etc" / "dropbear" / "authorized_keys"
    keys_path.write_text(
        f"no-pty ssh-ed25519 {blob} laptop [ezui-exp=1900000000]\n# foreign comment\nbad line\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        core,
        "_uci",
        lambda config: (
            {"main": {".type": "system", "hostname": "router"}}
            if config == "system"
            else {"main": {".type": "dropbear", "enable": "1"}}
            if config == "dropbear"
            else {}
        ),
    )
    data = core.page()
    assert data["ssh_key_invalid"] == 1
    assert data["ssh_keys_version"]
    assert data["ssh_keys"] == [
        {
            "index": 0,
            "enabled": True,
            "fingerprint": data["ssh_keys"][0]["fingerprint"],
            "short_fingerprint": data["ssh_keys"][0]["fingerprint"][:20] + "…",
            "comment": "laptop",
            "display_comment": "laptop",
            "key_type": "ssh-ed25519",
            "options": "no-pty",
            "blob": blob,
            "expires_at": 1900000000,
            "special": False,
        }
    ]


def test_hostname_change_reloads_system_and_dnsmasq(root: Path, monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    state = {"hostname": "old"}
    writes = []
    applied = []

    def show(_config):
        return {"main": {".type": "system", "hostname": state["hostname"]}}

    def set_option(config, section, option, value):
        writes.append((config, section, option, value))
        state["hostname"] = str(value)

    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.uci.set_option", set_option)
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: writes.append(("commit", config)))
    monkeypatch.setattr(
        "ezui.core.application.apply_command",
        lambda argv, action: applied.append((list(argv), action)),
    )

    assert core._save_hostname("new") is True
    assert writes == [("system", "main", "hostname", "new"), ("commit", "system")]
    assert applied == [
        (["/etc/init.d/system", "reload"], "hostname application"),
        (["/etc/init.d/dnsmasq", "reload"], "hostname DNS application"),
    ]
    writes.clear()
    applied.clear()
    assert core._save_hostname("new") is False
    assert writes == []
    assert applied == []


def test_hostname_change_syncs_enabled_tailscale(root: Path, monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    state = {"hostname": "old"}
    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _config: {"main": {".type": "system", "hostname": state["hostname"]}},
    )
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda _config, _section, _option, value: state.update(hostname=str(value)),
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr("ezui.core.application.apply_command", lambda *_a, **_k: None)
    calls = []
    monkeypatch.setattr("ezui.core.tailscale.sync_if_enabled", lambda: calls.append("sync"))

    assert core._save_hostname("new") is True
    assert calls == ["sync"]
    assert core._save_hostname("new") is False
    assert calls == ["sync"]


def test_restore_stops_tailscale_before_publishing_state(root: Path, monkeypatch):
    from ezui.core import archive, restore, tailscale
    from ezui.core.application import ApplicationError
    from ezui.core.run import CommandError

    init = root / "etc/init.d/tailscale"
    init.parent.mkdir(parents=True)
    init.write_text("#!/bin/sh\n", encoding="utf-8")
    staged = root / "staged-state"
    staged.write_text("restored\n", encoding="utf-8")
    monkeypatch.setattr(
        archive,
        "unpack",
        lambda _data, _folder: [("etc/tailscale/tailscaled.state", staged)],
    )
    monkeypatch.setattr(restore, "validate_uci", lambda _entries, _folder: {})
    monkeypatch.setattr(tailscale, "enabled", lambda: True)
    events = []
    policy_error = {"value": None}

    def check_policy(*_args):
        if policy_error["value"] is not None:
            raise policy_error["value"]

    monkeypatch.setattr(restore, "check_policy", check_policy)
    monkeypatch.setattr(
        "ezui.core.settings.run",
        lambda argv, **kwargs: events.append(("run", list(argv), kwargs)),
    )
    monkeypatch.setattr(
        restore,
        "publish",
        lambda *_args: events.append(("publish",)),
    )
    monkeypatch.setattr(
        "ezui.core.settings.apply_restored",
        lambda: events.append(("apply",)),
    )

    core._restore_archive(b"archive")
    assert events == [
        ("run", ["/etc/init.d/tailscale", "stop"], {"timeout": 15}),
        ("publish",),
        ("apply",),
    ]

    events.clear()

    def fail_publish(*_args):
        events.append(("publish",))
        raise OSError("publish failed")

    monkeypatch.setattr(restore, "publish", fail_publish)
    with pytest.raises(ApplicationError) as caught:
        core._restore_archive(b"archive")
    assert caught.value.saved is False
    assert events == [
        ("run", ["/etc/init.d/tailscale", "stop"], {"timeout": 15}),
        ("publish",),
        ("run", ["/etc/init.d/tailscale", "start"], {"check": False, "timeout": 15}),
    ]

    events.clear()
    monkeypatch.setattr(restore, "publish", lambda *_args: events.append(("publish",)))

    def fail_apply():
        events.append(("apply",))
        raise ApplicationError("restore apply failed", saved=False)

    monkeypatch.setattr("ezui.core.settings.apply_restored", fail_apply)
    with pytest.raises(ApplicationError):
        core._restore_archive(b"archive")
    assert events[:3] == [
        ("run", ["/etc/init.d/tailscale", "stop"], {"timeout": 15}),
        ("publish",),
        ("apply",),
    ]
    assert events[3:] == [
        ("run", ["/etc/init.d/tailscale", "start"], {"check": False, "timeout": 15})
    ]

    events.clear()

    def fail_apply_unexpectedly():
        events.append(("apply",))
        raise RuntimeError("unexpected apply failure")

    monkeypatch.setattr("ezui.core.settings.apply_restored", fail_apply_unexpectedly)
    with pytest.raises(RuntimeError):
        core._restore_archive(b"archive")
    assert events[:3] == [
        ("run", ["/etc/init.d/tailscale", "stop"], {"timeout": 15}),
        ("publish",),
        ("apply",),
    ]
    assert events[3:] == [
        ("run", ["/etc/init.d/tailscale", "start"], {"check": False, "timeout": 15})
    ]

    events.clear()
    monkeypatch.setattr(restore, "publish", lambda *_args: events.append(("publish",)))
    policy_error["value"] = ValueError("listener change refused")
    with pytest.raises(ValueError, match="listener change refused"):
        core._restore_archive(b"archive")
    assert events == []
    policy_error["value"] = None
    monkeypatch.setattr(
        "ezui.core.settings.apply_restored",
        lambda: events.append(("apply",)),
    )

    events.clear()

    def fail_stop(argv, **kwargs):
        events.append(("run", list(argv), kwargs))
        raise CommandError("tailscale", 1, "stop failed")

    monkeypatch.setattr("ezui.core.settings.run", fail_stop)
    monkeypatch.setattr(restore, "publish", lambda *_args: events.append(("publish",)))
    with pytest.raises(ApplicationError):
        core._restore_archive(b"archive")
    assert events == [
        ("run", ["/etc/init.d/tailscale", "stop"], {"timeout": 15}),
        ("run", ["/etc/init.d/tailscale", "start"], {"check": False, "timeout": 15}),
    ]


def test_general_save_trims_hostname_before_validation(root: Path, monkeypatch: pytest.MonkeyPatch):
    seen: list[str] = []
    ssh_args: list[tuple[bool, bool]] = []
    rebind_args: list[bool] = []
    monkeypatch.setattr(core, "_save_hostname", lambda name: seen.append(name) or False)
    monkeypatch.setattr(
        core,
        "_save_ssh",
        lambda enabled, password_auth: ssh_args.append((enabled, password_auth)) or False,
    )
    monkeypatch.setattr(core, "_save_rebind", lambda enabled: rebind_args.append(enabled) or False)
    assert core._save_general(" router ", True, False, True, None) is False
    assert seen == ["router"]
    assert ssh_args == [(True, False)]
    assert rebind_args == [True]


def test_general_save_rejects_invalid_update_schedule_before_mutation(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    calls = []
    monkeypatch.setattr(core, "_save_hostname", lambda name: calls.append(name) or True)
    for kwargs in (
        {"auto_update_time": "24:00"},
        {"auto_update_month_day": "29"},
        {"auto_update_unit": "years"},
        {"auto_update_interval": 7},
    ):
        with pytest.raises(ValueError):
            core._save_general("router", True, True, True, None, **kwargs)
    assert calls == []


def test_general_save_persists_auto_update_schedule(root: Path, monkeypatch: pytest.MonkeyPatch):
    from ezui import config as config_module

    monkeypatch.setattr(core, "_save_hostname", lambda _name: False)
    monkeypatch.setattr(core, "_save_ssh", lambda _enabled, _auth: False)
    monkeypatch.setattr(core, "_save_rebind", lambda _enabled: False)
    monkeypatch.setattr(core.discovery, "set_enabled", lambda _enabled: False)
    today = ["2026-12-21"]
    monkeypatch.setattr(core, "_router_date", lambda: today[0])
    kwargs = {
        "auto_update": True,
        "auto_update_cadence": "custom",
        "auto_update_time": "03:17",
        "auto_update_weekday": "sun",
        "auto_update_month_day": "last",
        "auto_update_unit": "weeks",
        "auto_update_interval": 2,
    }
    assert core._save_general("router", True, True, True, None, **kwargs) is True
    cfg = config_module.load()
    assert cfg.auto_update is True
    assert cfg.auto_update_cadence == "custom"
    assert cfg.auto_update_time == "03:17"
    assert cfg.auto_update_weekday == "sun"
    assert cfg.auto_update_month_day == "last"
    assert cfg.auto_update_unit == "weeks"
    assert cfg.auto_update_interval == 2
    assert cfg.auto_update_anchor == "2026-12-21"
    assert core._save_general("router", True, True, True, None, **kwargs) is False
    today[0] = "2026-12-22"
    weekday_only = {**kwargs, "auto_update_weekday": "mon"}
    assert core._save_general("router", True, True, True, None, **weekday_only) is True
    assert config_module.load().auto_update_weekday == "mon"
    assert config_module.load().auto_update_anchor == "2026-12-21"
    disabled = {**weekday_only, "auto_update": False}
    assert core._save_general("router", True, True, True, None, **disabled) is True
    assert config_module.load().auto_update_anchor == "2026-12-21"
    assert core._save_general("router", True, True, True, None, **weekday_only) is True
    assert config_module.load().auto_update_anchor == "2026-12-22"
    changed = {**weekday_only, "auto_update_interval": 3}
    today[0] = "2026-12-23"
    assert core._save_general("router", True, True, True, None, **changed) is True
    assert config_module.load().auto_update_anchor == "2026-12-23"
    monthly = {**changed, "auto_update_cadence": "monthly"}
    assert core._save_general("router", True, True, True, None, **monthly) is True
    assert config_module.load().auto_update_anchor == ""


def test_general_save_reports_hostname_when_ssh_step_fails(root: Path, monkeypatch):
    from ezui.core.application import ApplicationError

    monkeypatch.setattr(core, "_save_hostname", lambda _name: True)

    def fail_ssh(_enabled, _password_auth):
        raise ApplicationError("SSH settings application", saved=False)

    monkeypatch.setattr(core, "_save_ssh", fail_ssh)
    with pytest.raises(ApplicationError) as caught:
        core._save_general("router", True, True, True, None)
    assert "Hostname saved and applied" in str(caught.value)
    assert caught.value.saved is False


def test_general_save_reports_ssh_when_key_write_fails(root: Path, monkeypatch):
    from ezui.core.application import ApplicationError

    monkeypatch.setattr(core, "_save_hostname", lambda _name: True)
    monkeypatch.setattr(core, "_save_ssh", lambda _enabled, _password_auth: True)

    monkeypatch.setattr(core.sshkeys, "prepare_save", lambda *a, **k: object())

    def fail_keys(_plan):
        raise OSError("key file unavailable")

    monkeypatch.setattr(core, "_save_keys", fail_keys)
    with pytest.raises(ApplicationError) as caught:
        core._save_general("router", True, True, True, [{"kind": "new"}], "version")
    assert "hostname and SSH settings processed" in str(caught.value)
    assert caught.value.saved is False


def _mock_dhcp_rebind(root: Path, monkeypatch: pytest.MonkeyPatch, domains: list[str]):
    from contextlib import nullcontext

    folder = root / "etc" / "adblock"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "adblock.allowlist").write_text("# keep\nexpert.example\n", encoding="utf-8")
    section = {".type": "dnsmasq", "rebind_domain": list(domains)}
    state = {"cfg": section}
    writes: list[tuple] = []
    applied: list[tuple] = []

    def show(_config):
        return state

    def set_option(config, name, option, value):
        writes.append((config, name, option, value))
        section[option] = list(value) if isinstance(value, list) else value

    def delete(config, name, option=None):
        writes.append(("delete", config, name, option))
        if option is not None:
            section.pop(option, None)

    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.show", show)
    monkeypatch.setattr("ezui.core.uci.set_option", set_option)
    monkeypatch.setattr("ezui.core.uci.delete", delete)
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: writes.append(("commit", config)))
    monkeypatch.setattr(
        "ezui.core.application.apply_command",
        lambda argv, action: applied.append((list(argv), action)),
    )
    return section, writes, applied


def test_rebind_domains_preserve_unrelated_expert_entries(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    section, writes, applied = _mock_dhcp_rebind(root, monkeypatch, ["expert.example", "sslip.io"])
    allowlist = root / "etc" / "adblock" / "adblock.allowlist"
    allowlist.write_text("# keep\nexpert.example\nsslip.io\n", encoding="utf-8")

    assert core._write_rebind_domains(True) == (True, True)
    assert section["rebind_domain"] == ["expert.example", "sslip.io", "nip.io"]
    assert allowlist.read_text(encoding="utf-8") == ("# keep\nexpert.example\nsslip.io\nnip.io\n")
    assert writes == [
        ("dhcp", "cfg", "rebind_domain", ["expert.example", "sslip.io", "nip.io"]),
        ("commit", "dhcp"),
    ]
    writes.clear()
    assert core._write_rebind_domains(True) == (False, False)
    assert writes == []
    assert applied == []

    assert core._write_rebind_domains(False) == (True, True)
    assert section["rebind_domain"] == ["expert.example"]
    assert allowlist.read_text(encoding="utf-8") == "# keep\nexpert.example\n"
    assert applied == []


def test_reconcile_rebind_domains_uses_saved_toggle_default_off(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    section, _writes, applied = _mock_dhcp_rebind(root, monkeypatch, ["expert.example"])
    allowlist = root / "etc" / "adblock" / "adblock.allowlist"

    assert core.reconcile_saved_rebind_domains() is False
    assert section["rebind_domain"] == ["expert.example"]
    assert allowlist.read_text(encoding="utf-8") == "# keep\nexpert.example\n"
    assert applied == []

    (root / "etc/ezui/config.yaml").write_text(
        "devel_unauth: true\ntrusted_rebind_domains: true\n", encoding="utf-8"
    )
    assert core.reconcile_saved_rebind_domains() is True
    assert section["rebind_domain"] == ["expert.example", "sslip.io", "nip.io"]
    assert allowlist.read_text(encoding="utf-8") == "# keep\nexpert.example\nsslip.io\nnip.io\n"
    assert applied == [
        (["/etc/init.d/dnsmasq", "reload"], "trusted DNS domains application"),
        (["/etc/init.d/adblock", "restart"], "adblock trusted DNS domains application"),
    ]
    applied.clear()
    assert core.reconcile_saved_rebind_domains() is False
    assert applied == []


def test_save_rebind_persists_toggle_and_applies_only_on_change(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    section, _writes, applied = _mock_dhcp_rebind(root, monkeypatch, ["expert.example"])

    assert core._save_rebind(True) is True
    assert section["rebind_domain"] == ["expert.example", "sslip.io", "nip.io"]
    assert applied == [
        (["/etc/init.d/dnsmasq", "reload"], "trusted DNS domains application"),
        (["/etc/init.d/adblock", "restart"], "adblock trusted DNS domains application"),
    ]
    assert core.config_module.load().trusted_rebind_domains is True
    applied.clear()

    assert core._save_rebind(False) is True
    assert section["rebind_domain"] == ["expert.example"]
    assert core.config_module.load().trusted_rebind_domains is False
    assert applied == [
        (["/etc/init.d/dnsmasq", "reload"], "trusted DNS domains application"),
        (["/etc/init.d/adblock", "restart"], "adblock trusted DNS domains application"),
    ]
    applied.clear()

    assert core._save_rebind(False) is False
    assert applied == []


def test_backup_roundtrip(root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.uci.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.application.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.restore.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(core, "apply_restored", lambda: None)
    sample = root / "etc" / "config" / "system"
    sample.parent.mkdir(parents=True, exist_ok=True)
    sample.write_text("config system 'main'\n", encoding="utf-8")
    blob = core.backup_archive()
    (root / "etc" / "config" / "system").write_text("changed\n", encoding="utf-8")
    core.restore_archive(blob)
    assert (root / "etc" / "config" / "system").read_text(
        encoding="utf-8"
    ) == "config system 'main'\n"


def test_backup_omits_local_and_derived_state_and_restores_only_persistent_overlay(
    root, monkeypatch
):
    monkeypatch.setattr("ezui.core.restore.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.uci.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(core, "apply_restored", lambda: None)
    directory = root / "etc/ezui"
    cache = directory / "feed_catalog.json"
    cache.write_bytes(b"old cache")
    lock = directory / "feeds.lock"
    lock.write_bytes(b"live lock")
    key = directory / "pollinations.key"
    key.write_text("sk_secret\n", encoding="utf-8")
    backup = directory / "backup/uhttpd"
    backup.parent.mkdir()
    backup.write_bytes(b"installer original")
    marker = root / "etc" / "ezui-lab.json"
    marker.write_text('{"version":1,"clients":[]}', encoding="utf-8")
    blob = core.backup_archive()
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        assert tar.getnames() == ["etc/ezui/config.yaml", "etc/ezui/pollinations.key"]
    cache.write_bytes(b"current cache")
    current_config = (directory / "config.yaml").read_bytes()
    legacy = io.BytesIO()
    with tarfile.open(fileobj=legacy, mode="w:gz") as tar:
        for name, content in (
            ("etc/ezui/config.yaml", (directory / "config.yaml").read_bytes()),
            ("etc/ezui/feed_catalog.json", b"obsolete cache"),
            ("etc/ezui/feeds.lock", b"obsolete lock"),
            ("etc/ezui/backup/uhttpd", b"obsolete installer settings"),
        ):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    with pytest.raises(ValueError, match="Unsupported backup path"):
        core.restore_archive(legacy.getvalue())
    assert cache.read_bytes() == b"current cache"
    assert lock.read_bytes() == b"live lock"
    assert key.read_text(encoding="utf-8") == "sk_secret\n"
    assert backup.read_bytes() == b"installer original"
    assert marker.read_text(encoding="utf-8") == '{"version":1,"clients":[]}'
    assert (directory / "config.yaml").read_bytes() == current_config


def test_backup_roundtrip_includes_pollinations_key(root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.uci.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.application.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.restore.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(core, "apply_restored", lambda: None)
    key = root / "etc" / "ezui" / "pollinations.key"
    key.write_text("sk_secret\n", encoding="utf-8")
    key.chmod(0o600)
    blob = core.backup_archive()
    key.write_text("sk_changed\n", encoding="utf-8")
    core.restore_archive(blob)
    assert key.read_text(encoding="utf-8") == "sk_secret\n"
    assert key.stat().st_mode & 0o777 == 0o600


def test_backup_roundtrip_includes_tailscale_state(root: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("ezui.core.uci.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.application.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr("ezui.core.restore.run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(core, "apply_restored", lambda: None)
    state = root / "etc/tailscale/tailscaled.state"
    state.parent.mkdir(parents=True)
    state.write_text("tailscale-state\n", encoding="utf-8")
    state.chmod(0o600)
    blob = core.backup_archive()
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        assert "etc/tailscale/tailscaled.state" in tar.getnames()
    state.write_text("changed\n", encoding="utf-8")
    state.chmod(0o644)
    core.restore_archive(blob)
    assert state.read_text(encoding="utf-8") == "tailscale-state\n"
    assert state.stat().st_mode & 0o777 == 0o600


def test_backup_rejects_bad_paths(root: Path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        data = b"evil"
        import tarfile as tf

        info = tf.TarInfo(name="etc/passwd")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(ValueError, match="Unexpected"):
        core.restore_archive(buf.getvalue())


def test_backup_rejects_symlink(root: Path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        import tarfile as tf

        info = tf.TarInfo(name="etc/config/evil")
        info.type = tf.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    with pytest.raises(ValueError, match="unsupported member type"):
        core.restore_archive(buf.getvalue())


def test_apply_time_keeps_inspection_cause_and_prior_timezone(root, monkeypatch):
    from ezui.core.application import ApplicationError

    fault = PermissionError("private read")
    monkeypatch.setattr("ezui.core.uci.run", lambda *args, **kwargs: "")

    def inspect(config):
        raise fault

    monkeypatch.setattr("ezui.core.uci.show", inspect)
    with pytest.raises(ApplicationError) as caught:
        core.apply_time()
    assert caught.value.__cause__ is fault and caught.value.saved is False
    assert (root / "etc/TZ").read_text() == "UTC0\n"


def test_timezone_catalog_stat_failure_uses_existing_builtin_fallback(root, monkeypatch):
    catalog = root / core._ZONEINFO_PATH.lstrip("/")
    original = Path.stat

    def stat(path, *args, **kwargs):
        if path == catalog:
            raise PermissionError("private catalog stat")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert core.load_timezones()["UTC"] == "GMT0"
