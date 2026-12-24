"""Auth-mode ownership and teardown guards for the disposable browser VM."""

from __future__ import annotations

import pytest
from tests.browser.support import lab_router


def _auth_vm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EZUI_E2E_MODE", "auth")
    monkeypatch.setenv("EZUI_ROUTER", "root@127.9.8.7")
    monkeypatch.setenv("EZUI_BASE_URL", "http://127.9.8.7:1234")


def test_auth_mode_requires_runner_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EZUI_E2E_MODE", raising=False)
    with pytest.raises(RuntimeError, match="disposable E2E auth VM"):
        lab_router._require_disposable_auth_vm()


def test_auth_mode_rejects_non_loopback_target(monkeypatch: pytest.MonkeyPatch) -> None:
    _auth_vm_env(monkeypatch)
    monkeypatch.setenv("EZUI_ROUTER", "root@192.168.1.1")
    with pytest.raises(RuntimeError, match="loopback"):
        lab_router._require_disposable_auth_vm()


def test_auth_mode_accepts_loopback_target(monkeypatch: pytest.MonkeyPatch) -> None:
    _auth_vm_env(monkeypatch)
    lab_router._require_disposable_auth_vm()


def test_auth_password_reset_requires_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EZUI_E2E_MODE", raising=False)
    monkeypatch.setattr(lab_router, "_active", True)
    with pytest.raises(RuntimeError, match="disposable E2E auth VM"):
        lab_router.reset_auth_root_password()


def test_auth_password_reset_clears_only_the_marked_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    _auth_vm_env(monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(lab_router, "_active", True)
    monkeypatch.setattr(lab_router, "ssh_run", calls.append)
    lab_router.reset_auth_root_password()
    assert len(calls) == 1
    assert calls[0].startswith("hash=$(sed -n")
    assert "passwd -d root" in calls[0]
