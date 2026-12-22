"""DHCP option-60 hook metadata and one-time dnsmasq configuration."""

from __future__ import annotations

import re
from contextlib import nullcontext
from pathlib import Path

import pytest
from ezui import paths
from ezui.core.dhcp import vendor

ROOT = Path(__file__).resolve().parents[2]


def test_hook_script_is_bounded_and_jail_compatible():
    text = (ROOT / "ezui/dhcp_hook.sh").read_text(encoding="utf-8")
    assert "DNSMASQ_VENDOR_CLASS" in text
    assert "add|old" in text
    assert "/var/run/dnsmasq/ezui-dhcp-vendor." in text
    assert "-lt 120" in text
    assert "${vendor#?}" in text
    assert not re.search(r"^\s*exit\b", text, re.M)
    assert "_ezui_dhcp_hook()" in text and '_ezui_dhcp_hook "$@"' in text


def test_read_hint_is_sanitized_and_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    hint_dir = tmp_path / "tmp/run/dnsmasq"
    hint_dir.mkdir(parents=True)
    path = hint_dir / "ezui-dhcp-vendor.001122334455"
    path.write_text("Roku/DVP-12\n", encoding="utf-8")
    assert vendor.read_hint("00:11:22:33:44:55") == "Roku/DVP-12"
    path.write_text("bad\x00value\n", encoding="utf-8")
    assert vendor.read_hint("00:11:22:33:44:55") == ""
    path.write_text("x" * 121, encoding="utf-8")
    assert vendor.read_hint("00:11:22:33:44:55") == ""
    assert vendor.read_hint("not-a-mac") == ""
    assert vendor.read_hint("00:11:22:33:44:66") == ""
    target = tmp_path / "outside"
    target.write_text("Roku/DVP-12\n", encoding="utf-8")
    path.unlink()
    path.symlink_to(target)
    assert vendor.read_hint("00:11:22:33:44:55") == ""


@pytest.fixture
def hook_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    path = paths.p(vendor.HOOK_PATH)
    path.parent.mkdir(parents=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    return path


def test_reconcile_hook_configures_once_when_no_expert_script(
    hook_file: Path, monkeypatch: pytest.MonkeyPatch
):
    state = {"cfg": {".type": "dnsmasq"}}
    writes = []
    applied = []

    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"cfg": state["cfg"]})
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda config, section, option, value: (
            writes.append((config, section, option, value)),
            state["cfg"].__setitem__(option, value),
        ),
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: writes.append(("commit", config)))
    monkeypatch.setattr(
        "ezui.core.application.apply_command",
        lambda argv, action: applied.append((list(argv), action)),
    )

    assert vendor.reconcile_hook() is True
    assert state["cfg"]["dhcpscript"] == vendor.HOOK_PATH
    assert writes == [
        ("dhcp", "cfg", "dhcpscript", vendor.HOOK_PATH),
        ("commit", "dhcp"),
    ]
    assert applied == [(["/etc/init.d/dnsmasq", "restart"], "DHCP vendor hint hook application")]
    writes.clear()
    applied.clear()
    assert vendor.reconcile_hook() is False
    assert writes == [] and applied == []


def test_reconcile_hook_preserves_expert_dhcpscript(
    hook_file: Path, monkeypatch: pytest.MonkeyPatch
):
    state = {".type": "dnsmasq", "dhcpscript": "/usr/local/expert.sh"}
    writes = []
    applied = []
    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"cfg": state})
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda *args: writes.append(args),
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda *args: writes.append(args))
    monkeypatch.setattr(
        "ezui.core.application.apply_command",
        lambda argv, action: applied.append((list(argv), action)),
    )

    assert vendor.reconcile_hook() is False
    assert state["dhcpscript"] == "/usr/local/expert.sh"
    assert writes == [] and applied == []


def test_reconcile_hook_requires_hook_file_and_dnsmasq(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "ezui.core.uci.transaction", lambda _configs: pytest.fail("unexpected UCI use")
    )
    assert vendor.reconcile_hook() is False
