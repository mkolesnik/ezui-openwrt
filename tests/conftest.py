"""Shared pytest hooks for EZUI."""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from ezui.core import auth
from ezui.main import create_app
from fastapi.testclient import TestClient
from tests import unit_guard
from tests.auth_state import reset_auth_state

# pytest-bdd step definitions (must be registered from a top-level conftest).
pytest_plugins = [
    "tests.browser.steps.chrome_steps",
    "tests.browser.steps.setup_steps",
    "tests.browser.steps.device_steps",
    "tests.browser.steps.dashboard_steps",
    "tests.browser.steps.network_steps",
    "tests.browser.steps.network_lifecycle_steps",
    "tests.browser.steps.firewall_steps",
    "tests.browser.steps.adblock_steps",
    "tests.browser.steps.parental_steps",
    "tests.browser.steps.settings_steps",
]


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Keep browser/integ out of default discovery; Make passes those paths explicitly."""
    path = Path(collection_path).resolve()
    for name in ("browser", "integration"):
        if name not in path.parts:
            continue
        for arg in config.args:
            try:
                argp = Path(arg).resolve()
            except OSError:
                continue
            if name in argp.parts:
                return None
        return True
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    unit_guard.configure(config)


def pytest_unconfigure(config: pytest.Config) -> None:
    unit_guard.cleanup()


@pytest.fixture(autouse=True)
def _reset_parental_control(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import parental

    monkeypatch.setattr(parental, "control", parental.ParentalControl())


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    config = tmp_path / "etc/ezui/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("devel_unauth: true\n", encoding="utf-8")
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("old-boot\n", encoding="utf-8")
    with TestClient(create_app()) as client:
        yield SimpleNamespace(client=client, boot=boot)


@pytest.fixture
def protected_app_client(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    config = tmp_path / "etc/ezui/config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("devel_unauth: false\n", encoding="utf-8")
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("old-boot\n", encoding="utf-8")
    shadow = tmp_path / "etc/shadow"
    shadow.parent.mkdir(parents=True, exist_ok=True)
    hashed = auth._crypt("secret", "$6$testsalt")
    assert hashed
    shadow.write_text(f"root:{hashed}:19000:0:99999:7:::\n", encoding="utf-8")
    token = auth.create("root")
    session = auth.get(token)
    assert session is not None
    with TestClient(create_app()) as client:
        client.cookies.set("ezui_session", token)
        yield SimpleNamespace(client=client, boot=boot, session=session)


@pytest.fixture(autouse=True)
def _restore_process_timezone():
    import time

    original = os.environ.get("TZ")
    yield
    if original is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = original
    if hasattr(time, "tzset"):
        time.tzset()
    else:
        import ctypes

        ctypes.CDLL(None).tzset()


@pytest.fixture(autouse=True)
def _unit_state(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if not unit_guard.enabled:
        yield
        return
    from ezui.core import adblock, auth, feeds

    root = request.getfixturevalue("tmp_path")
    monkeypatch.setenv("EZUI_ROOT", str(root))

    # Keep real password hashing without ctypes discovery spawning ldconfig.
    library = ctypes.CDLL(None)
    if not hasattr(library, "crypt"):
        library = ctypes.CDLL("libcrypt.so.1")
    monkeypatch.setattr(auth, "_libcrypt", lambda: library)

    reset_auth_state()
    feeds._cache = None
    feeds._bound_root = None
    feeds._stage_blocked = False
    feeds._llm_started = 0.0
    feeds._llm_models = []
    feeds._llm_model_at = 0.0
    feeds._llm_model_failed_at = 0.0
    feeds._busy = False
    feeds._stop.clear()
    feeds._wake.clear()
    monkeypatch.setattr(adblock, "_PENDING", False)
    monkeypatch.setattr(adblock, "_RESTART_ERROR", "")
    monkeypatch.setattr(adblock, "_RESTART_CAUSE", None)
    monkeypatch.setattr(adblock, "_RESTART_SUCCEEDED", False)
    yield
    feeds.stop_catalog_daemon()
    if feeds._worker is not None and feeds._worker.is_alive():
        feeds._worker.join(timeout=15)
        assert not feeds._worker.is_alive(), "unit worker failed to stop"
    feeds._worker = None
    if feeds._flock_fd is not None:
        os.close(feeds._flock_fd)
    feeds._flock_fd = None
    feeds._flock_root = None
    feeds._wake.clear()
    feeds._cache = None
    feeds._bound_root = None
    feeds._stage_blocked = False
    feeds._llm_started = 0.0
    feeds._llm_models = []
    feeds._llm_model_at = 0.0
    feeds._llm_model_failed_at = 0.0
    feeds._busy = False
    reset_auth_state()


@pytest.fixture
def reachable_feed_hosts(monkeypatch: pytest.MonkeyPatch):
    hosts = {("github.com", 443), ("example", 443)}
    monkeypatch.setattr("ezui.core.feeds._probe_host", lambda host, port: (host, port) in hosts)
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
