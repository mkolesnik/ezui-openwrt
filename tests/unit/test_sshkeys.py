"""Authorized-key parsing, draft saves, and expiry enforcement."""

from __future__ import annotations

import base64
import struct
from pathlib import Path

import pytest
from ezui.core import sshkeys


def _wire(key_type: bytes, material: bytes) -> str:
    payload = struct.pack(">I", len(key_type)) + key_type + material
    return base64.b64encode(payload).decode("ascii")


def _key(seed: bytes, comment: str = "key@host", key_type: str = "ssh-ed25519") -> str:
    blob = _wire(key_type.encode(), seed)
    suffix = f" {comment}" if comment else ""
    return f"{key_type} {blob}{suffix}"


KEY_A = _key(b"a" * 32, "a@laptop")
KEY_B = _key(b"b" * 32, "b@desktop")
KEY_RSA = _key(b"r" * 64, "rsa@host", "ssh-rsa")
KEY_FUTURE = _key(b"f" * 32, "future@host", "ssh-future@example.com")


@pytest.fixture
def keys_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    path = tmp_path / "etc" / "dropbear" / "authorized_keys"
    path.parent.mkdir(parents=True)
    return path


def _rows(snapshot, overrides: dict[int, dict] | None = None) -> list[dict]:
    rows = []
    for line in snapshot.lines:
        if line.key is None or line.kind not in {sshkeys.KIND_KEY, sshkeys.KIND_DISABLED}:
            continue
        row = {
            "kind": "existing",
            "index": line.index,
            "fingerprint": line.key.fingerprint,
            "enabled": line.enabled,
            "expiry": "keep" if line.key.expires_at else "none",
        }
        row.update((overrides or {}).get(line.index, {}))
        rows.append(row)
    return rows


def test_parse_key_supports_options_and_future_types():
    key = sshkeys.parse_key_text(KEY_A)
    assert key.key_type == "ssh-ed25519"
    assert key.comment == "a@laptop"
    assert key.fingerprint.startswith("SHA256:")
    assert key.render() == KEY_A

    options = 'no-pty,command="echo hi"'
    with_options = f"{options} {KEY_A}"
    parsed = sshkeys.parse_key_text(with_options)
    assert parsed.options == options
    assert parsed.comment == "a@laptop"
    assert parsed.render() == with_options

    future = sshkeys.parse_key_text(KEY_FUTURE)
    assert future.key_type == "ssh-future@example.com"
    assert future.comment == "future@host"


@pytest.mark.parametrize(
    "value",
    [
        "ssh-ed25519 not-base64",
        f"ssh-rsa {KEY_A.split()[1]} mismatched@host",
        "ssh-ed25519 " + _wire(b"ssh-ed25519", b""),
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----",
        "PuTTY-User-Key-File-3: ssh-ed25519",
    ],
)
def test_parse_rejects_invalid_and_private_inputs(value: str):
    with pytest.raises(ValueError, match="public key|private key"):
        sshkeys.parse_key_text(value, strict=False)


def test_parse_key_strict_limits_comments_and_expiry_tokens():
    with pytest.raises(ValueError, match="200"):
        sshkeys.parse_key_text(_key(b"c" * 32, "x" * 201))
    with pytest.raises(ValueError, match="expiry"):
        sshkeys.parse_key_text(_key(b"d" * 32, "x [ezui-exp=1900000000]"))
    with pytest.raises(ValueError, match="public key"):
        sshkeys.parse_key_text(KEY_A.replace("a@laptop", "line\nbreak"))
    with pytest.raises(ValueError, match="public key"):
        sshkeys.parse_key_text("ssh-ed25519 " + KEY_A.split()[1] + " " + "y" * 10000)

    malformed = sshkeys.parse_key_text(KEY_A + " [ezui-exp=soon]", strict=False)
    assert malformed.expires_at == 0
    assert malformed.comment == "a@laptop [ezui-exp=soon]"


def test_parse_line_preserves_comments_and_external_lines(keys_file: Path):
    long_comment = "x" * 220
    long_key = _key(b"l" * 32, long_comment)
    content = (
        "# my keys\n\n"
        + "no-pty "
        + KEY_A
        + "\n"
        + "# "
        + KEY_B
        + "\n"
        + "garbage line\n"
        + long_key
        + "\n"
    )
    snapshot = sshkeys.snapshot()
    keys_file.write_text(content, encoding="utf-8")
    snapshot = sshkeys.snapshot()
    assert [line.kind for line in snapshot.lines] == [
        sshkeys.KIND_COMMENT,
        sshkeys.KIND_BLANK,
        sshkeys.KIND_KEY,
        sshkeys.KIND_DISABLED,
        sshkeys.KIND_INVALID,
        sshkeys.KIND_KEY,
    ]
    assert snapshot.lines[2].key.options == "no-pty"
    assert snapshot.lines[3].key.comment == "b@desktop"
    assert snapshot.lines[5].key.comment == long_comment
    assert len(snapshot.lines[5].key.display_comment) == 200


def test_save_preserves_untouched_lines_and_toggle_state(keys_file: Path):
    content = "# note\n\n" + "no-pty " + KEY_A + "\n  # " + KEY_B + "\nweird external\n"
    keys_file.write_text(content, encoding="utf-8")
    snapshot = sshkeys.snapshot()
    rows = _rows(snapshot, {2: {"enabled": False}, 3: {"enabled": True}})
    plan = sshkeys.prepare_save(rows, snapshot.version)
    assert plan.changed is True
    assert sshkeys.commit_save(plan) is True
    lines = keys_file.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "# note",
        "",
        "# no-pty " + KEY_A,
        KEY_B,
        "weird external",
    ]
    updated = sshkeys.snapshot()
    again = _rows(updated)
    unchanged = sshkeys.prepare_save(again, updated.version)
    assert unchanged.changed is False
    assert sshkeys.commit_save(unchanged) is False
    assert keys_file.read_text(encoding="utf-8").splitlines() == lines


def test_expiry_timer_enables_cancels_and_expires(keys_file: Path):
    keys_file.write_text("# " + KEY_B + "\n" + KEY_A + "\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    rows = _rows(
        snapshot,
        {
            0: {"enabled": True, "expiry": "1h"},
            1: {"enabled": False, "expiry": "none"},
        },
    )
    plan = sshkeys.prepare_save(rows, snapshot.version, now=1000)
    sshkeys.commit_save(plan)
    timed = sshkeys.snapshot()
    assert timed.lines[0].enabled and timed.lines[0].key.expires_at == 4600
    assert timed.lines[1].raw == "# " + KEY_A

    # Overwriting an existing timer requires cancelling it first.
    with pytest.raises(ValueError, match="Cancel the existing timer"):
        sshkeys.prepare_save(
            _rows(timed, {0: {"enabled": True, "expiry": "4h"}}),
            timed.version,
            now=1000,
        )
    assert sshkeys.expire_due(4599) == []
    due = sshkeys.expire_due(4600)
    assert len(due) == 1 and not due[0].enabled
    expired = keys_file.read_text(encoding="utf-8")
    assert expired.splitlines() == ["# " + KEY_B, "# " + KEY_A]

    # Disabled lines with leftover tokens lose the token on scan.
    keys_file.write_text("# " + KEY_B + " [ezui-exp=4600]\n" + KEY_A + "\n", encoding="utf-8")
    assert sshkeys.expire_due(500) == []
    assert keys_file.read_text(encoding="utf-8").splitlines()[0] == "# " + KEY_B


def test_parse_line_marks_oversized_external_line_invalid():
    raw = "ssh-ed25519 " + "A" * (sshkeys.MAX_LINE_LENGTH + 1)
    line = sshkeys.parse_line(raw, 4)
    assert line.kind == sshkeys.KIND_INVALID
    assert line.raw == raw


def test_save_ignores_special_keys_for_last_login_guard(keys_file: Path):
    special = "@cert-authority,no-pty " + KEY_A
    keys_file.write_text(special + "\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    assert snapshot.lines[0].key.special is True
    assert snapshot.lines[0].counts_as_login is False
    plan = sshkeys.prepare_save([], snapshot.version)
    assert sshkeys.commit_save(plan) is True
    assert keys_file.read_text(encoding="utf-8") == ""


def test_special_option_after_quoted_option_is_recognized():
    line = 'command="echo hi",@cert-authority ' + KEY_A
    key = sshkeys.parse_key_text(line)
    assert key.options == 'command="echo hi",@cert-authority'
    assert key.special is True


def test_save_disables_key_and_clears_timer(keys_file: Path):
    keys_file.write_text(KEY_A + " [ezui-exp=4600]\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    rows = _rows(snapshot, {0: {"enabled": False, "expiry": "keep"}})
    plan = sshkeys.prepare_save(rows, snapshot.version, confirm_last=True, now=1000)
    sshkeys.commit_save(plan)
    assert keys_file.read_text(encoding="utf-8").splitlines() == ["# " + KEY_A]
    assert "ezui-exp" not in keys_file.read_text(encoding="utf-8")


def test_commit_rejects_external_key_file_change_without_overwrite(keys_file: Path):
    keys_file.write_text(KEY_A + "\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    plan = sshkeys.prepare_save(
        _rows(snapshot)
        + [
            {
                "kind": "new",
                "line": KEY_B,
                "enabled": True,
                "expiry": "none",
            }
        ],
        snapshot.version,
        confirm_last=True,
    )
    external = KEY_A + "\n# external edit\n"
    keys_file.write_text(external, encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        sshkeys.commit_save(plan)
    assert keys_file.read_text(encoding="utf-8") == external


def test_save_new_key_creates_file_and_timer_enables_it(keys_file: Path):
    if keys_file.exists():
        keys_file.unlink()
    absent = sshkeys.snapshot()
    rows = [
        {
            "kind": "new",
            "line": "no-pty " + KEY_RSA,
            "enabled": False,
            "expiry": "4h",
        }
    ]
    plan = sshkeys.prepare_save(rows, absent.version, now=1000)
    assert sshkeys.commit_save(plan) is True
    line = sshkeys.snapshot().lines[0]
    assert line.enabled
    assert line.key.options == "no-pty"
    assert line.key.comment == "rsa@host"
    assert line.key.expires_at == 1000 + 4 * 3600


def test_save_rejects_stale_duplicate_and_unconfirmed_last_key(keys_file: Path):
    keys_file.write_text(KEY_A + "\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    with pytest.raises(ValueError, match="changed"):
        sshkeys.prepare_save([], "stale", confirm_last=True)

    with pytest.raises(ValueError, match="already listed"):
        sshkeys.prepare_save(
            _rows(snapshot)
            + [
                {
                    "kind": "new",
                    "line": _key(b"a" * 32, "duplicate@host"),
                    "enabled": True,
                    "expiry": "none",
                }
            ],
            snapshot.version,
            confirm_last=True,
        )

    with pytest.raises(ValueError, match="Confirm disabling"):
        sshkeys.prepare_save([], snapshot.version)
    assert keys_file.read_text(encoding="utf-8") == KEY_A + "\n"
    plan = sshkeys.prepare_save([], snapshot.version, confirm_last=True)
    sshkeys.commit_save(plan)
    assert keys_file.read_text(encoding="utf-8") == ""


def test_expiry_loop_scans_each_interval(monkeypatch: pytest.MonkeyPatch):
    calls: list[int] = []
    sleeps: list[float] = []

    def sleep(interval: float) -> None:
        sleeps.append(interval)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(sshkeys, "expire_due", lambda: calls.append(1))
    monkeypatch.setattr(sshkeys.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        sshkeys.expiry_loop(interval=0.25)
    assert sleeps == [0.25, 0.25]
    assert calls == [1]


def test_save_edits_comment_and_combines_day_hour_expiry(keys_file: Path):
    keys_file.write_text(KEY_A + "\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    rows = _rows(snapshot, {0: {"comment": "renamed@host", "expiry": "1d2h"}})
    plan = sshkeys.prepare_save(rows, snapshot.version, now=1000)
    assert sshkeys.commit_save(plan) is True
    line = sshkeys.snapshot().lines[0]
    assert line.enabled
    assert line.key.comment == "renamed@host"
    assert line.key.expires_at == 1000 + 24 * 3600 + 2 * 3600

    current = sshkeys.snapshot()
    with pytest.raises(ValueError, match="200"):
        sshkeys.prepare_save(
            _rows(current, {0: {"comment": "x" * 201}}),
            current.version,
        )
    with pytest.raises(ValueError, match="expiry tokens"):
        sshkeys.prepare_save(
            _rows(current, {0: {"comment": "bad [ezui-exp=123]"}}),
            current.version,
        )


def test_immediate_key_actions_prepare_only_target_state(keys_file: Path):
    keys_file.write_text(KEY_A + "\n")
    snapshot = sshkeys.snapshot()
    line = snapshot.lines[0]
    assert line.key is not None
    fingerprint = line.key.fingerprint

    with pytest.raises(ValueError, match="Confirm disabling"):
        sshkeys.prepare_action("disable", 0, fingerprint, snapshot.version)
    plan = sshkeys.prepare_action("disable", 0, fingerprint, snapshot.version, confirm_last=True)
    assert sshkeys.commit_save(plan) is True
    disabled = sshkeys.snapshot()
    assert not disabled.lines[0].enabled

    plan = sshkeys.prepare_action("enable", 0, fingerprint, disabled.version)
    assert sshkeys.commit_save(plan) is True
    enabled = sshkeys.snapshot()
    assert enabled.lines[0].enabled and enabled.lines[0].key.expires_at == 0

    plan = sshkeys.prepare_action("timer", 0, fingerprint, enabled.version, preset="1h", now=1000)
    assert sshkeys.commit_save(plan) is True
    timed = sshkeys.snapshot()
    assert timed.lines[0].enabled
    assert timed.lines[0].key.expires_at == 4600
    with pytest.raises(ValueError, match="Cancel the existing timer"):
        sshkeys.prepare_action("timer", 0, fingerprint, timed.version, preset="2h")

    plan = sshkeys.prepare_action("cancel_timer", 0, fingerprint, timed.version)
    assert sshkeys.commit_save(plan) is True
    cleared = sshkeys.snapshot()
    assert cleared.lines[0].enabled and cleared.lines[0].key.expires_at == 0

    with pytest.raises(ValueError, match="changed"):
        sshkeys.prepare_action("enable", 0, fingerprint, "stale")
    with pytest.raises(ValueError, match="changed"):
        sshkeys.prepare_action("enable", 0, "SHA256:wrong", cleared.version)
    with pytest.raises(ValueError, match="public key|changed|invalid"):
        sshkeys.prepare_action("enable", 9, fingerprint, cleared.version)


def test_immediate_key_add_comment_and_delete_actions(keys_file: Path):
    key_c = _key(b"c" * 32, "c@host")
    keys_file.write_text(f"# note\n\n{KEY_A}\n# {KEY_B}\nnot a key\n", encoding="utf-8")
    snapshot = sshkeys.snapshot()
    plan = sshkeys.prepare_action("add", -1, "", snapshot.version, line=f"no-pty {key_c}")
    assert sshkeys.commit_save(plan) is True
    assert len(sshkeys.snapshot().lines) == 6
    assert keys_file.read_text(encoding="utf-8").splitlines()[5] == f"no-pty {key_c}"

    added = sshkeys.snapshot()
    with pytest.raises(ValueError, match="already listed"):
        sshkeys.prepare_action("add", -1, "", added.version, line=key_c)
    with pytest.raises(ValueError, match="full public key"):
        sshkeys.prepare_action("add", -1, "", added.version, line="  ")

    index_a = next(
        line.index for line in added.lines if line.key and line.key.comment == "a@laptop"
    )
    fingerprint_a = added.lines[index_a].key.fingerprint
    commented = sshkeys.prepare_action(
        "comment", index_a, fingerprint_a, added.version, comment="renamed@host"
    )
    assert sshkeys.commit_save(commented) is True
    lines = keys_file.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# note" and lines[4] == "not a key"
    assert "renamed@host" in lines[2]
    before = keys_file.read_bytes()
    with pytest.raises(ValueError, match="changed"):
        sshkeys.prepare_action(
            "comment", index_a, fingerprint_a, added.version, comment="stale@host"
        )
    assert keys_file.read_bytes() == before

    current = sshkeys.snapshot()
    index_b = next(
        line.index for line in current.lines if line.key and line.key.comment == "b@desktop"
    )
    plan = sshkeys.prepare_action(
        "delete", index_b, current.lines[index_b].key.fingerprint, current.version
    )
    assert sshkeys.commit_save(plan) is True
    assert KEY_B not in keys_file.read_text(encoding="utf-8")

    current = sshkeys.snapshot()
    index_a = next(
        line.index for line in current.lines if line.key and line.key.comment == "renamed@host"
    )
    with pytest.raises(ValueError, match="changed"):
        sshkeys.prepare_action("delete", index_a, "SHA256:wrong", current.version)
    plan = sshkeys.prepare_action(
        "delete", index_a, current.lines[index_a].key.fingerprint, current.version
    )
    assert sshkeys.commit_save(plan) is True

    current = sshkeys.snapshot()
    index_c = next(
        line.index for line in current.lines if line.key and line.key.comment == "c@host"
    )
    before = keys_file.read_bytes()
    with pytest.raises(ValueError, match="Confirm disabling"):
        sshkeys.prepare_action(
            "delete", index_c, current.lines[index_c].key.fingerprint, current.version
        )
    assert keys_file.read_bytes() == before
    plan = sshkeys.prepare_action(
        "delete",
        index_c,
        current.lines[index_c].key.fingerprint,
        current.version,
        confirm_last=True,
    )
    assert sshkeys.commit_save(plan) is True
    assert keys_file.read_text(encoding="utf-8").splitlines() == ["# note", "", "not a key"]
