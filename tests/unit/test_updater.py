"""Unified update checks, scheduling, durable worker handoff, and retries."""

import os
from datetime import datetime
from pathlib import Path

import pytest
from ezui.config import Config
from ezui.core import self_update, updater
from ezui.core.run import CommandError

CHECK_AVAILABLE = """Version-from   25.12.7 r33553
Version-to     25.12.8 r33999
12 packages are out-of-date
There are 0 missing and 1 modified default packages
It is safe to proceed with an upgrade
"""
CHECK_UP_TO_DATE = """Version-from   25.12.7 r33553
Version-to     25.12.7 r33553
All packages are up-to-date
There are no changes, upgrade not necessary
"""
CHECK_PACKAGES = """Version-from   25.12.7 r33553
Version-to     25.12.7 r33553
3 packages are out-of-date
It is safe to proceed with an upgrade
"""


@pytest.fixture
def updater_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "openwrt_release").write_text("DISTRIB_RELEASE='25.12.7'\n", encoding="utf-8")
    mountinfo = tmp_path / "proc/self/mountinfo"
    mountinfo.parent.mkdir(parents=True)
    mountinfo.write_text("13 1 254:2 / / rw,noatime - ext4 /dev/root rw\n", encoding="utf-8")
    link = tmp_path / "sys/dev/block/254:2"
    link.parent.mkdir(parents=True)
    os.symlink("../../devices/pci0000:00/block/vda/vda2", link)
    size = tmp_path / "sys/block/vda/size"
    size.parent.mkdir(parents=True)
    size.write_text("2097152\n", encoding="utf-8")
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-1\n", encoding="utf-8")
    yield tmp_path


def _router_result(*, available=True, target="25.12.8", packages=0, release_update=True):
    return {
        "target_version": target,
        "release_update": release_update,
        "package_updates": packages,
        "available": available,
    }


def _ezui_result(*, available=False, target=None):
    current = self_update.current_version()
    if target is None:
        target = current
    value = {
        "current_version": current,
        "target_version": target,
        "available": available,
    }
    if available:
        value.update(
            {
                "tag": f"v{target}",
                "asset": f"ezui-{target}.tar.gz",
                "sha256": "a" * 64,
                "python": "3.12",
                "commit": "b" * 64,
            }
        )
    return value


def _check_result(
    *,
    router_available=False,
    ezui_available=False,
    router_target="25.12.8",
    ezui_target=None,
    packages=0,
    release_update=None,
):
    if router_available:
        if release_update is None:
            release_update = router_target != "25.12.7"
        router = _router_result(
            available=True,
            target=router_target,
            packages=packages,
            release_update=release_update,
        )
    else:
        router = _router_result(
            available=False,
            target="25.12.7",
            packages=0,
            release_update=False,
        )
    if ezui_target is None:
        current = self_update.current_version()
        major, minor, patch = (int(part) for part in current.split("."))
        ezui_target = f"{major}.{minor}.{patch + 1}"
    ezui = _ezui_result(available=ezui_available, target=ezui_target)
    return {
        "ok": True,
        "result": {
            "router": router,
            "ezui": ezui,
            "available": router_available or ezui_available,
        },
    }


def _checked_plan(**kwargs):
    return {**_check_result(**kwargs)["result"], "checked_at_ms": 1_000_000}


class DeferredThread:
    def __init__(self, target, args, daemon, name):
        self.target = target
        self.args = args


def _install_deferred_threads(monkeypatch: pytest.MonkeyPatch) -> list:
    created = []

    class _Thread(DeferredThread):
        def __init__(self, target, args, daemon, name):
            super().__init__(target, args, daemon, name)
            created.append(self)

        def start(self):
            pass

    monkeypatch.setattr(updater.threading, "Thread", _Thread)
    return created


def _run(thread: DeferredThread) -> None:
    thread.target(*thread.args)


def test_release_helpers_rootfs_size_and_cap(updater_root, monkeypatch):
    assert updater.current_version() == "25.12.7"
    assert updater.current_ezui_version() == self_update.current_version()
    assert updater.rootfs_size_mb() == 1000
    (updater_root / "sys/block/vda/size").write_text("8388608\n", encoding="utf-8")
    assert updater.rootfs_size_mb() == updater.MAX_ROOTFS_SIZE_MB == 1024


def test_check_and_router_update_commands_and_results(updater_root, monkeypatch):
    calls = []
    outputs = [CHECK_AVAILABLE, CHECK_UP_TO_DATE]
    ezui_check = _ezui_result(available=False)

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs["timeout"]))
        return outputs.pop(0)

    monkeypatch.setattr(updater, "run", fake_run)
    monkeypatch.setattr(self_update, "check_latest", lambda: ezui_check)
    check = updater._execute_check()
    assert check == {
        "ok": True,
        "result": {
            "router": _router_result(target="25.12.8", packages=12),
            "ezui": ezui_check,
            "available": True,
        },
    }
    packages = updater._parse_check(CHECK_PACKAGES, "25.12.7")
    assert packages == {
        "target_version": "25.12.7",
        "release_update": False,
        "package_updates": 3,
        "available": True,
    }
    up_to_date = updater._parse_check(CHECK_UP_TO_DATE, "25.12.7")
    assert up_to_date["available"] is False
    assert updater.execute_router_update() == {"state": "up-to-date"}
    assert calls == [
        (["owut", "check", "--version-to", "25.12"], updater.CHECK_TIMEOUT_SECONDS),
        (
            ["owut", "upgrade", "--version-to", "25.12", "--rootfs-size", "1000"],
            updater.UPDATE_TIMEOUT_SECONDS,
        ),
    ]


def test_check_fails_when_either_component_check_fails(updater_root, monkeypatch):
    monkeypatch.setattr(updater, "run", lambda *_args, **_kwargs: CHECK_AVAILABLE)

    def failed_ezui():
        raise self_update.UpdateError("release signature verification failed")

    monkeypatch.setattr(self_update, "check_latest", failed_ezui)
    assert updater._execute_check() == {"ok": False}


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (CommandError("owut", 1, "Build failed with status 529"), "overloaded"),
        (
            CommandError(
                "owut",
                1,
                "",
                stdout="Status: server overload, queue too long\nstatus 529",
            ),
            "overloaded",
        ),
        (CommandError("owut", 124, "timeout"), "timeout"),
        (CommandError("owut", 1, "other failure"), "failed"),
    ],
)
def test_router_update_classifies_overload_timeout_and_failure(
    updater_root, monkeypatch: pytest.MonkeyPatch, error, state
):
    def fail_run(_argv, **_kwargs):
        raise error

    monkeypatch.setattr(updater, "run", fail_run)
    assert updater.execute_router_update() == {"state": state}


def test_daily_weekly_and_monthly_schedule_math():
    daily = Config(auto_update=True, auto_update_time="04:00")
    assert updater.scheduled_slot(datetime(2026, 12, 21, 4, 0), daily)
    assert updater.scheduled_slot(datetime(2026, 12, 21, 4, 1), daily) is None
    assert updater.next_run(datetime(2026, 12, 21, 4, 0), daily) == datetime(2026, 12, 22, 4, 0)
    weekly = Config(
        auto_update=True,
        auto_update_cadence="weekly",
        auto_update_time="04:00",
        auto_update_weekday="sat",
    )
    assert updater.scheduled_slot(datetime(2026, 12, 26, 4, 0), weekly)
    assert updater.scheduled_slot(datetime(2026, 12, 25, 4, 0), weekly) is None
    assert updater.next_run(datetime(2026, 12, 21, 20, 0), weekly) == datetime(2026, 12, 26, 4, 0)
    monthly_last = Config(
        auto_update=True,
        auto_update_cadence="monthly",
        auto_update_time="04:00",
        auto_update_month_day="last",
    )
    assert updater.scheduled_slot(datetime(2026, 2, 28, 4, 0), monthly_last)
    assert updater.scheduled_slot(datetime(2026, 2, 27, 4, 0), monthly_last) is None
    assert updater.next_run(datetime(2026, 2, 1, 0, 0), monthly_last) == datetime(2026, 2, 28, 4, 0)
    monthly_15 = Config(
        auto_update=True,
        auto_update_cadence="monthly",
        auto_update_time="04:00",
        auto_update_month_day="15",
    )
    assert updater.scheduled_slot(datetime(2026, 12, 15, 4, 0), monthly_15)
    assert updater.next_run(datetime(2026, 12, 21, 4, 0), monthly_15) == datetime(2027, 1, 15, 4, 0)
    assert updater.next_run(datetime(2026, 12, 21, 4, 0), Config()) is None


def test_custom_schedule_anchor_intervals_and_clamped_months():
    days = Config(
        auto_update=True,
        auto_update_cadence="custom",
        auto_update_time="04:00",
        auto_update_unit="days",
        auto_update_interval=2,
        auto_update_anchor="2026-12-21",
    )
    assert updater.next_run(datetime(2026, 12, 21, 3, 0), days) == datetime(2026, 12, 21, 4, 0)
    assert updater.next_run(datetime(2026, 12, 21, 20, 0), days) == datetime(2026, 12, 23, 4, 0)
    assert updater.scheduled_slot(datetime(2026, 12, 23, 4, 0), days)
    assert updater.scheduled_slot(datetime(2026, 12, 22, 4, 0), days) is None
    weeks = Config(
        auto_update=True,
        auto_update_cadence="custom",
        auto_update_time="04:00",
        auto_update_unit="weeks",
        auto_update_interval=2,
        auto_update_anchor="2026-12-21",
    )
    assert updater.next_run(datetime(2026, 12, 21, 20, 0), weeks) == datetime(2027, 1, 4, 4, 0)
    assert updater.scheduled_slot(datetime(2027, 1, 4, 4, 0), weeks)
    assert updater.scheduled_slot(datetime(2027, 1, 11, 4, 0), weeks) is None
    months = Config(
        auto_update=True,
        auto_update_cadence="custom",
        auto_update_time="04:00",
        auto_update_unit="months",
        auto_update_interval=1,
        auto_update_anchor="2026-01-31",
    )
    assert updater.next_run(datetime(2026, 1, 31, 5, 0), months) == datetime(2026, 2, 28, 4, 0)
    assert updater.scheduled_slot(datetime(2026, 2, 28, 4, 0), months)
    assert updater.scheduled_slot(datetime(2026, 3, 30, 4, 0), months) is None
    assert updater.scheduled_slot(datetime(2026, 3, 31, 4, 0), months)
    every_two = Config(
        auto_update=True,
        auto_update_cadence="custom",
        auto_update_time="04:00",
        auto_update_unit="months",
        auto_update_interval=2,
        auto_update_anchor="2026-01-31",
    )
    assert updater.next_run(datetime(2026, 1, 31, 5, 0), every_two) == datetime(2026, 3, 31, 4, 0)


def test_check_cache_single_flight_and_one_hour_ttl(updater_root, monkeypatch):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    monkeypatch.setattr(
        updater,
        "_execute_check",
        lambda: _check_result(router_available=True, packages=12),
    )
    manager = updater.UpdateManager()

    first = manager.status(trigger_auto=True)
    assert first["checking"] is True and len(created) == 1
    assert manager.status(trigger_auto=True)["checking"] is True
    assert len(created) == 1
    _run(created[-1])
    done = manager.status(trigger_auto=False)
    assert done["checking"] is False
    assert done["check_error"] == ""
    assert done["last_check"]["available"] is True
    assert done["last_check"]["router"]["package_updates"] == 12
    assert done["last_check"]["ezui"]["current_version"] == self_update.current_version()
    assert done["last_check"]["checked_at_ms"] == 1_000_000
    assert done["cache_remaining_ms"] == updater.CHECK_TTL_SECONDS * 1000
    assert manager.status(trigger_auto=True)["checking"] is False
    assert len(created) == 1
    clock[0] += updater.CHECK_TTL_SECONDS - 1
    epoch[0] += (updater.CHECK_TTL_SECONDS - 1) * 1000
    assert manager.status(trigger_auto=True)["checking"] is False
    assert len(created) == 1
    clock[0] += 2
    epoch[0] += 2000
    assert manager.status(trigger_auto=True)["checking"] is True
    assert len(created) == 2


def test_automatic_check_retries_are_bounded_with_exponential_backoff(
    updater_root, monkeypatch: pytest.MonkeyPatch
):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    monkeypatch.setattr(updater, "_execute_check", lambda: {"ok": False})
    manager = updater.UpdateManager()

    manager.status(trigger_auto=True)
    assert len(created) == 1
    _run(created[-1])
    expected_delays = [300_000, 600_000, 1_200_000]
    for index, delay in enumerate(expected_delays):
        state = manager.status(trigger_auto=False)
        assert state["check_error"] == "failed"
        assert state["check_retry_at_ms"] == epoch[0] + delay
        assert manager._check_retry["attempt"] == index + 1
        clock[0] += delay / 1000
        epoch[0] += delay
        manager.poll(now=datetime(2026, 12, 21, 4, 0))
        assert len(created) == index + 2
        _run(created[-1])
    final = manager.status(trigger_auto=False)
    assert final["check_error"] == "failed"
    assert final["check_retry_at_ms"] is None
    assert final["cache_remaining_ms"] == updater.CHECK_TTL_SECONDS * 1000
    assert manager._check_retry is None
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    assert len(created) == 4
    clock[0] += updater.CHECK_TTL_SECONDS - 100
    epoch[0] += (updater.CHECK_TTL_SECONDS - 100) * 1000
    assert manager.status(trigger_auto=True)["checking"] is False
    assert len(created) == 4
    clock[0] += 200
    epoch[0] += 200_000
    assert manager.status(trigger_auto=True)["checking"] is True
    assert len(created) == 5


def test_manual_check_cancels_pending_retry_and_does_not_schedule_one(
    updater_root, monkeypatch: pytest.MonkeyPatch
):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    monkeypatch.setattr(updater, "_execute_check", lambda: {"ok": False})
    manager = updater.UpdateManager()
    manager.status(trigger_auto=True)
    _run(created[-1])
    assert manager.status(trigger_auto=False)["check_retry_at_ms"] == 1_300_000
    state = manager.manual_check()
    assert state["checking"] is True
    assert state["check_retry_at_ms"] is None
    assert len(created) == 2
    _run(created[-1])
    state = manager.status(trigger_auto=False)
    assert state["check_error"] == "failed"
    assert state["check_retry_at_ms"] is None
    assert manager._check_retry is None


def test_manual_update_clears_retries_and_starts_durable_operation(
    updater_root, monkeypatch: pytest.MonkeyPatch
):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    monkeypatch.setattr(self_update, "_mono", lambda: clock[0])
    monkeypatch.setattr(self_update, "_epoch_ms", lambda: epoch[0])
    launches = []
    monkeypatch.setattr(self_update, "launch", lambda operation: launches.append(operation))
    manager = updater.UpdateManager()
    manager._last_check = {
        **_check_result(router_available=True, ezui_available=True)["result"],
        "checked_at_ms": epoch[0],
    }
    manager._check_retry = {
        "attempt": 1,
        "window_start": 0.0,
        "deadline_mono": 2000.0,
        "deadline_ms": 9,
    }
    manager._scheduled_retry = {
        "attempt": 1,
        "window_start": 0.0,
        "deadline_mono": 2000.0,
        "deadline_ms": 9,
    }

    state = manager.manual_update()
    assert state["check_retry_at_ms"] is None
    assert state["schedule_retry_at_ms"] is None
    assert state["update"]["state"] == "updating"
    assert launches == [state["update"]["operation"]]
    durable = self_update.read_state()
    assert durable["id"] == state["update"]["operation"]
    assert durable["automatic"] is False
    assert durable["plan"]["available"] is True
    assert manager._check_retry is None and manager._scheduled_retry is None


def test_manual_update_launch_failure_is_reported(updater_root, monkeypatch):
    monkeypatch.setattr(
        self_update,
        "launch",
        lambda operation: (_ for _ in ()).throw(self_update.UpdateError("launch failed")),
    )
    manager = updater.UpdateManager()
    manager._last_check = {
        **_check_result(ezui_available=True)["result"],
        "checked_at_ms": 1,
    }
    state = manager.manual_update()
    assert state["update"]["state"] == "failed"
    assert state["update"]["error"] == "failed"
    assert self_update.read_state()["status"] == "failed"


def test_scheduled_cycle_launches_automatic_update_worker(updater_root, monkeypatch):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    monkeypatch.setattr(self_update, "_mono", lambda: clock[0])
    monkeypatch.setattr(self_update, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    cfg = Config(auto_update=True, auto_update_time="04:00")
    monkeypatch.setattr(updater.config_module, "load", lambda: cfg)
    monkeypatch.setattr(
        updater,
        "_execute_check",
        lambda: _check_result(router_available=True, ezui_available=True),
    )
    launches = []
    monkeypatch.setattr(self_update, "launch", lambda operation: launches.append(operation))
    manager = updater.UpdateManager()
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    assert len(created) == 1
    _run(created[-1])
    assert len(launches) == 1
    state = self_update.read_state()
    assert state["id"] == launches[0]
    assert state["automatic"] is True
    assert state["attempt"] == 0
    assert state["window_start"] == 1000.0
    status = manager.status(trigger_auto=False)
    assert status["update"]["state"] == "updating"
    assert status["last_check"]["router"]["available"] is True
    assert status["last_check"]["ezui"]["available"] is True
    assert manager._scheduled_retry is None


def test_scheduled_check_failure_retries_with_backoff(updater_root, monkeypatch):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    cfg = Config(auto_update=True, auto_update_time="04:00")
    monkeypatch.setattr(updater.config_module, "load", lambda: cfg)
    monkeypatch.setattr(updater, "_execute_check", lambda: {"ok": False})
    manager = updater.UpdateManager()
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    assert len(created) == 1
    _run(created[-1])
    state = manager.status(trigger_auto=False)
    assert state["check_error"] == "failed"
    assert state["schedule_retry_at_ms"] == epoch[0] + 300_000
    assert manager._scheduled_retry["attempt"] == 1
    clock[0] += 300
    epoch[0] += 300_000
    manager.poll(now=datetime(2026, 12, 21, 4, 5))
    assert len(created) == 2


def test_durable_automatic_retry_is_resumed_and_cancelled(updater_root, monkeypatch):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    monkeypatch.setattr(self_update, "_mono", lambda: clock[0])
    monkeypatch.setattr(self_update, "_epoch_ms", lambda: epoch[0])
    cfg = Config(auto_update=True, auto_update_time="04:00")
    monkeypatch.setattr(updater.config_module, "load", lambda: cfg)
    state = self_update.new_state(
        _checked_plan(router_available=True),
        automatic=True,
        window_start=1000.0,
        attempt=0,
    )
    self_update.schedule_retry(state, "overloaded")
    self_update.write_state(state)
    launches = []
    monkeypatch.setattr(self_update, "launch", lambda operation: launches.append(operation))
    manager = updater.UpdateManager()

    clock[0] += 299
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    assert launches == []
    clock[0] += 1
    epoch[0] += 300_000
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    assert launches == [state["id"]]
    active = self_update.read_state()
    assert active["status"] == "active"
    assert active["attempt"] == 1
    assert active["retry"] is None

    self_update.remove_state()
    state = self_update.new_state(
        _checked_plan(router_available=True),
        automatic=True,
        window_start=1000.0,
        attempt=1,
    )
    self_update.schedule_retry(state, "timeout")
    self_update.write_state(state)
    cfg.auto_update = False
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    failed = self_update.read_state()
    assert failed["status"] == "failed"
    assert failed["error"] == "timeout"
    assert failed["retry"] is None


def test_status_uses_durable_plan_and_capability_after_restart(updater_root, monkeypatch):
    monkeypatch.setattr(self_update, "launch", lambda operation: None)
    plan = _checked_plan(router_available=True, ezui_available=True)
    state = self_update.new_state(plan, automatic=False)
    manager = updater.UpdateManager()
    snapshot = manager.status(trigger_auto=True)
    assert snapshot["update"]["state"] == "updating"
    assert snapshot["update"]["operation"] == state["id"]
    assert snapshot["update"]["capability"] == state["capability"]
    assert snapshot["last_check"]["ezui"]["available"] is True
    assert self_update.authorize(state["id"], state["capability"]) is True
    assert updater.authorize(state["id"], state["capability"]) is True
    assert updater.authorize(state["id"], "wrong") is False


def test_stale_active_update_becomes_failed_after_worker_disappears(updater_root, monkeypatch):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    monkeypatch.setattr(self_update, "_mono", lambda: clock[0])
    monkeypatch.setattr(self_update, "_epoch_ms", lambda: epoch[0])
    monkeypatch.setattr(self_update, "worker_running", lambda: False)
    cfg = Config(auto_update=False)
    monkeypatch.setattr(updater.config_module, "load", lambda: cfg)
    self_update.new_state(_checked_plan(ezui_available=True), automatic=False)
    epoch[0] += 11_000
    updater.UpdateManager().poll(now=datetime(2026, 12, 21, 4, 0))
    failed = self_update.read_state()
    assert failed["status"] == "failed"
    assert failed["error"] == "failed"
