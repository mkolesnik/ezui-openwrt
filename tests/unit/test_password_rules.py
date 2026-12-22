"""Password strength rules shared by first-run setup and Settings change."""

from pathlib import Path

import pytest
from ezui.core import auth
from ezui.core import settings as settings_core
from ezui.web.auth import SetupForm
from pydantic import ValidationError


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    etc = tmp_path / "etc"
    (etc / "ezui").mkdir(parents=True)
    (etc / "ezui" / "config.yaml").write_text("devel_unauth: true\n", encoding="utf-8")
    (etc / "config").mkdir()
    (etc / "dropbear").mkdir()
    (etc / "TZ").write_text("UTC0\n", encoding="utf-8")
    hashed = auth._crypt("old-pass-1!", "$6$testsalt")
    assert hashed
    (etc / "shadow").write_text(f"root:{hashed}:19000:0:99999:7:::\n", encoding="utf-8")
    yield tmp_path


@pytest.mark.parametrize(
    "password",
    [
        "short1!",  # too short
        "abcdefgh",  # letters only
        "abcdefg1",  # no special
        "abcdefg!",  # no digit
        "a" * 127 + "1",  # 128 chars, digit, no special
    ],
)
def test_change_password_rejects_weak(root: Path, password: str):
    with pytest.raises(ValueError, match="password does not meet the rules"):
        settings_core.change_password("old-pass-1!", password)


@pytest.mark.parametrize(
    "control", ["\x00", "\r", "\n", "\t", "\x0b", "\x1f", "\x7f", "\u0085", "\u2028", "\u2029"]
)
def test_password_controls_are_rejected_before_strength_or_command(
    root: Path, monkeypatch: pytest.MonkeyPatch, control: str
):
    password = f"Good-pass-1{control}!"
    monkeypatch.setattr(auth, "_crypt", lambda *_args: pytest.fail("verification ran"))
    with pytest.raises(ValueError, match="control"):
        auth.validate_new_password(password)
    assert not auth.verify("root", password)
    with pytest.raises(ValueError, match="control"):
        auth.set_root_password(password)


def test_change_password_rejects_over_max_length(root: Path):
    long_ok_shape = ("a" * 127) + "1!"  # 129 chars with digit+special
    assert len(long_ok_shape) == 129
    with pytest.raises(ValueError, match="password does not meet the rules"):
        settings_core.change_password("old-pass-1!", long_ok_shape)


def test_change_password_accepts_strong_and_checks_current(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    with pytest.raises(ValueError, match="current password is wrong"):
        settings_core.change_password("nope-pass-1!", "Good-pass-1!")

    written: list[str] = []

    def fake_set(password: str) -> None:
        written.append(password)

    monkeypatch.setattr("ezui.core.settings.auth.set_root_password", fake_set)
    settings_core.change_password("old-pass-1!", "Good-pass-1!")
    assert written == ["Good-pass-1!"]


@pytest.mark.parametrize(
    "password,confirm,expect",
    [
        ("abcdefgh", "abcdefgh", "rules"),
        ("abcdefg1", "abcdefg1", "rules"),
        ("abcdefg!", "abcdefg!", "rules"),
        ("Good-pass-1\x00!", "Good-pass-1\x00!", "control"),
        ("Good-pass-1!", "other-pass-1!", "match"),
        ("Good-pass-1!", "Good-pass-1!", "ok"),
    ],
)
def test_setup_form_same_rules_as_change_password(password: str, confirm: str, expect: str):
    if expect == "ok":
        SetupForm(password=password, confirm=confirm, csrf="x")
        return
    with pytest.raises(ValidationError) as raised:
        SetupForm(password=password, confirm=confirm, csrf="x")
    text = str(raised.value).lower()
    assert expect in text


def test_setup_form_rejects_over_max_length():
    long_ok_shape = ("a" * 127) + "1!"  # 129 chars
    assert len(long_ok_shape) == 129
    with pytest.raises(ValidationError):
        SetupForm(password=long_ok_shape, confirm=long_ok_shape, csrf="x")
