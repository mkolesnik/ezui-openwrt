"""User configuration saves are logged with changes, outcomes, and no secrets."""

from __future__ import annotations

import base64
import logging
import struct
from pathlib import Path

import pytest
from ezui import config
from ezui.core import adblock, application, auth, parental, restore, sshkeys, uci
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError


@pytest.fixture
def save_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    (tmp_path / "etc/config").mkdir(parents=True)
    return tmp_path


def test_uci_commit_logs_old_new_changes_and_redacts_secret_values(
    save_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    target = save_root / "etc/config/network"
    target.write_text(
        "config interface 'lan'\n\toption ipaddr '10.0.0.1'\n\toption password 'old-secret-value'\n"
    )

    def fake_run(argv, **_kwargs):
        if argv[1] == "changes":
            return ""
        if argv[1] == "set":
            key, value = argv[2].split("=", 1)
            _config, _section, option = key.split(".")
            lines = target.read_text().splitlines()
            for index, line in enumerate(lines):
                if line.strip().startswith(f"option {option} "):
                    lines[index] = f"\toption {option} '{value}'"
                    break
            else:
                lines.append(f"\toption {option} '{value}'")
            target.write_text("\n".join(lines) + "\n")
            return ""
        if argv[1] == "commit":
            return ""
        if argv[1] == "revert":
            return ""
        raise AssertionError(argv)

    monkeypatch.setattr(uci, "run", fake_run)
    caplog.set_level(logging.INFO, logger="ezui.core.uci")
    with uci.transaction(["network"]):
        uci.set_option("network", "lan", "ipaddr", "10.0.0.2")
        uci.set_option("network", "lan", "password", "new-secret-value")
        uci.commit("network")

    records = [record for record in caplog.records if record.name == "ezui.core.uci"]
    message = " ".join(record.getMessage() for record in records)
    assert "config saved: network.lan.ipaddr" in message
    assert '"10.0.0.1" -> "10.0.0.2"' in message
    assert "network.lan.password: <redacted> -> <redacted>" in message
    assert "old-secret-value" not in message and "new-secret-value" not in message
    assert all(record.levelno == logging.INFO for record in records)

    caplog.clear()
    with pytest.raises(ValueError, match="apply failed"):
        with uci.transaction(["network"]):
            uci.set_option("network", "lan", "ipaddr", "10.0.0.3")
            uci.commit("network")
            raise ValueError("apply failed")
    rollback_records = [record for record in caplog.records if record.name == "ezui.core.uci"]
    assert any(
        record.levelno == logging.WARNING
        and "config save failed: rolled back network" in record.getMessage()
        for record in rollback_records
    )
    assert target.read_text().count("10.0.0.2") == 1
    assert "10.0.0.3" not in target.read_text()


def test_config_save_logs_field_changes_and_write_failure(
    save_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    cfg = config.load()
    config.save(cfg)
    cfg.week_start = "sun"
    caplog.set_level(logging.INFO, logger="ezui.config")
    config.save(cfg)
    assert any(
        record.levelno == logging.INFO and "week_start: 'mon' -> 'sun'" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()

    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(config.files, "write_yaml_atomic", fail)
    with pytest.raises(OSError, match="disk full"):
        config.save(cfg)
    assert any(
        record.levelno == logging.WARNING
        and "config save failed" in record.getMessage()
        and "disk full" not in record.getMessage()
        for record in caplog.records
    )


def test_apply_command_logs_applied_and_failed_outcomes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="ezui.core.application")
    monkeypatch.setattr(application, "run", lambda *_args, **_kwargs: "")
    application.apply_command(["/bin/true"], "test application")
    assert any(
        record.levelno == logging.INFO and "config applied: test application" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()

    def fail(*_args, **_kwargs):
        raise CommandError("true", 1, "private diagnostic")

    monkeypatch.setattr(application, "run", fail)
    with pytest.raises(ApplicationError):
        application.apply_command(["/bin/true"], "test application")
    assert any(
        record.levelno == logging.WARNING
        and "config apply failed: test application" in record.getMessage()
        and "private diagnostic" not in record.getMessage()
        for record in caplog.records
    )


def test_adblock_list_and_managed_allowlist_saves_log_domain_changes(
    save_root: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.INFO, logger="ezui.core.adblock")
    assert adblock._save_names("block", ["ads.example.com"])
    assert any(
        "config saved: /etc/adblock/adblock.blocklist" in record.getMessage()
        and "added ads.example.com" in record.getMessage()
        for record in caplog.records
    )
    caplog.clear()
    assert adblock._save_names("block", ["other.example.com"])
    message = " ".join(record.getMessage() for record in caplog.records)
    assert "added other.example.com" in message and "removed ads.example.com" in message

    caplog.clear()
    assert adblock.sync_managed_allowlist(["sslip.io", "nip.io"], True)
    assert any(
        "config saved: /etc/adblock/adblock.allowlist" in record.getMessage()
        and "added sslip.io, nip.io" in record.getMessage()
        for record in caplog.records
    )
    caplog.clear()
    assert adblock.sync_managed_allowlist(["sslip.io", "nip.io"], False)
    assert any("removed sslip.io, nip.io" in record.getMessage() for record in caplog.records)


def _key(seed: bytes, comment: str) -> str:
    key_type = b"ssh-ed25519"
    payload = struct.pack(">I", len(key_type)) + key_type + seed
    blob = base64.b64encode(payload).decode("ascii")
    return f"ssh-ed25519 {blob} {comment}"


def test_ssh_key_save_logs_fingerprint_and_actions_without_key_blob(
    save_root: Path, caplog: pytest.LogCaptureFixture
):
    path = save_root / "etc/dropbear/authorized_keys"
    path.parent.mkdir(parents=True)
    existing = _key(b"a" * 32, "laptop@home")
    added = _key(b"b" * 32, "desktop@home")
    path.write_text(existing + "\n")
    snapshot = sshkeys.snapshot()
    line = snapshot.lines[0]
    assert line.key is not None
    rows = [
        {
            "kind": "existing",
            "index": 0,
            "fingerprint": line.key.fingerprint,
            "enabled": True,
            "expiry": "none",
        },
        {"kind": "new", "line": added, "enabled": True, "expiry": "1h"},
    ]
    plan = sshkeys.prepare_save(rows, snapshot.version, now=1000)
    caplog.set_level(logging.INFO, logger="ezui.core.sshkeys")
    assert sshkeys.commit_save(plan)
    message = " ".join(record.getMessage() for record in caplog.records)
    assert "config saved: SSH keys (save)" in message
    assert "added ssh-ed25519 SHA256:" in message
    assert added.split()[1] not in message
    assert existing.split()[1] not in message
    assert "desktop@home" not in message


def test_parental_profile_save_logs_changed_fields(
    save_root: Path, caplog: pytest.LogCaptureFixture
):
    kid = parental.Child.new("Kid")
    caplog.set_level(logging.INFO, logger="ezui.core.parental")
    kid._save_to_disk()
    message = " ".join(record.getMessage() for record in caplog.records)
    assert f"config saved: parental child {kid.id}" in message
    assert "name='Kid'" in message and "mode='schedule'" in message
    caplog.clear()
    kid.mode = "deny"
    kid._save_to_disk()
    assert any("mode: 'schedule' -> 'deny'" in record.getMessage() for record in caplog.records)


def test_restore_save_logs_changed_paths_and_rollback_failure(
    save_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(uci, "run", lambda *_args, **_kwargs: "")
    target = save_root / "etc/ezui/config.yaml"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"original")
    staged = save_root / "staged"
    staged.write_bytes(b"new")
    entries = [("etc/ezui/config.yaml", staged)]
    caplog.set_level(logging.INFO, logger="ezui.core.restore")
    restore.publish(entries, [], lambda: None)
    assert any(
        record.levelno == logging.INFO
        and "config saved: restore published: etc/ezui/config.yaml" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    original_replace = restore.os.replace

    def fail_late(source, destination):
        if Path(destination).name == "extra":
            raise OSError("late failure")
        return original_replace(source, destination)

    late = save_root / "late"
    late.write_bytes(b"more")
    monkeypatch.setattr(restore.os, "replace", fail_late)
    with pytest.raises(ApplicationError):
        restore.publish([*entries, ("etc/ezui/extra", late)], [], lambda: None)
    assert any(
        record.levelno == logging.WARNING
        and "config save failed: restore rolled back" in record.getMessage()
        for record in caplog.records
    )


def test_root_password_change_logs_without_password_value(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    captured = {}

    def fake_run(argv, *, input):
        captured["argv"] = argv
        captured["input"] = input
        return ""

    monkeypatch.setattr(auth, "run", fake_run)
    caplog.set_level(logging.INFO, logger="ezui.core.auth")
    auth.set_root_password("Sup3rSecret!Password")
    assert captured["argv"] == ["passwd", "root"]
    assert "config saved: root password changed" in caplog.text
    assert "Sup3rSecret" not in caplog.text


def test_uci_anonymous_sections_pair_after_deletion_and_type_change():
    old = {
        "@rule[0]": {".type": "rule", "name": "deleted", "src": "lan"},
        "@rule[1]": {".type": "rule", "name": "keep", "src": "lan", "dest_port": "80"},
    }
    new = {
        "@rule[0]": {".type": "rule", "name": "keep", "src": "lan", "dest_port": "8080"},
    }
    changes = uci.describe_changes("firewall", old, new)
    joined = " | ".join(changes)
    assert "firewall.@rule[0]" in joined and 'name="deleted"' in joined
    assert "removed" in joined
    assert "8080" in joined and '"80" -> "8080"' in joined
    assert 'name="keep"' not in joined

    renamed_type = uci.describe_changes(
        "firewall",
        {"s": {".type": "zone", "name": "x"}},
        {"s": {".type": "rule", "name": "x"}},
    )
    assert any(
        "firewall.s (type)" in change and "zone" in change and "rule" in change
        for change in renamed_type
    )

    unrelated = uci.describe_changes(
        "firewall",
        {"@rule[0]": {".type": "rule", "name": "old-name", "src": "lan"}},
        {"@rule[0]": {".type": "rule", "name": "new-name", "dest": "wan"}},
    )
    joined_unrelated = " | ".join(unrelated)
    assert "removed" in joined_unrelated and "added" in joined_unrelated
    assert " -> " not in joined_unrelated


def test_time_apply_and_password_validation_failures_are_logged(
    save_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    from ezui.core import settings

    monkeypatch.setattr(uci, "run", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(
        uci,
        "show",
        lambda _config: {"cfg01": {".type": "system", "timezone": "GMT0"}},
    )

    def fail_write(*_args, **_kwargs):
        raise OSError("readonly")

    monkeypatch.setattr(settings.files, "write_atomic", fail_write)
    caplog.set_level(logging.INFO, logger="ezui.core.settings")
    with pytest.raises(ApplicationError):
        settings.apply_time()
    assert any(
        record.levelno == logging.WARNING
        and "config apply failed: saved timezone file" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    with pytest.raises(ValueError, match="password"):
        settings.change_password("", "short")
    assert any(
        record.levelno == logging.WARNING
        and "config save failed: root password change" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    with pytest.raises(ValueError, match="control"):
        auth.set_root_password("bad\nvalue")
    assert any(
        record.levelno == logging.WARNING
        and "config save failed: root password change" in record.getMessage()
        for record in caplog.records
    )


def test_network_firewall_validation_failure_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    from ezui.core.network import logic

    def fail(*_args, **_kwargs):
        raise CommandError("fw4", 1, "private validation detail")

    monkeypatch.setattr(logic, "run", fail)
    caplog.set_level(logging.INFO, logger="ezui.core.network.logic")
    with pytest.raises(CommandError):
        logic._check_firewall()
    assert any(
        record.levelno == logging.WARNING
        and "config apply failed: firewall validation" in record.getMessage()
        and "private validation detail" not in record.getMessage()
        for record in caplog.records
    )


def test_restore_validation_failure_is_logged(
    save_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(uci, "run", lambda *_args, **_kwargs: "")
    caplog.set_level(logging.INFO, logger="ezui.core.restore")

    def invalid():
        raise ValueError("Invalid backup UCI configuration")

    with pytest.raises(ValueError, match="Invalid backup"):
        restore.publish([], [], invalid)
    assert any(
        record.levelno == logging.WARNING
        and "config save failed: restore validation" in record.getMessage()
        and "Invalid backup UCI" not in record.getMessage()
        for record in caplog.records
    )


def test_application_guard_rejections_are_logged(
    save_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    monkeypatch.setattr(uci, "run", lambda *_args, **_kwargs: "")

    def conflict(_configs):
        raise uci.ConflictError("UCI configuration has pending external changes")

    monkeypatch.setattr(uci, "_check_clean", conflict)
    caplog.set_level(logging.INFO, logger="ezui.core.uci")
    with pytest.raises(ApplicationError):
        with uci.application_guard(["network"], applying=True):
            pytest.fail("terminal check must refuse")
    assert any(
        record.levelno == logging.WARNING
        and "config apply rejected: network (ConflictError)" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()

    def inspect_failure(_configs):
        raise OSError("private inspection detail")

    monkeypatch.setattr(uci, "_check_clean", inspect_failure)
    with pytest.raises(ApplicationError):
        with uci.application_guard(["network"], applying=False):
            pytest.fail("terminal check must refuse")
    assert any(
        record.levelno == logging.WARNING
        and "config save inspection failed: network (OSError)" in record.getMessage()
        and "private inspection detail" not in record.getMessage()
        for record in caplog.records
    )


def test_lan_transition_edit_logging_redacts_sensitive_options():
    from ezui.core import lan_transition

    assert lan_transition._edit_value("password", "secret-value") == "<redacted>"
    assert lan_transition._edit_value("ipaddr", "10.0.0.2") == '"10.0.0.2"'
