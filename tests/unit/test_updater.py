"""Update scheduling, checks, installs, cache, single-flight, and retries."""

import os
from datetime import datetime
from pathlib import Path

import pytest
from ezui.config import Config
from ezui.core import updater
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
    yield tmp_path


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
    assert updater.rootfs_size_mb() == 1000
    (updater_root / "sys/block/vda/size").write_text("8388608\n", encoding="utf-8")
    assert updater.rootfs_size_mb() == updater.MAX_ROOTFS_SIZE_MB == 1024
    assert updater.MAX_ROOTFS_SIZE_MB == 1024


def test_check_and_update_commands_and_results(updater_root, monkeypatch: pytest.MonkeyPatch):
    calls = []
    outputs = [CHECK_AVAILABLE, CHECK_UP_TO_DATE]

    def fake_run(argv, **kwargs):
        calls.append((list(argv), kwargs["timeout"]))
        return outputs.pop(0)

    monkeypatch.setattr(updater, "run", fake_run)
    check = updater._execute_check()
    assert check == {
        "ok": True,
        "result": {
            "target_version": "25.12.8",
            "release_update": True,
            "package_updates": 12,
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
    assert updater._execute_update() == {"state": "up-to-date"}
    assert calls == [
        (["owut", "check", "--version-to", "25.12"], updater.CHECK_TIMEOUT_SECONDS),
        (
            ["owut", "upgrade", "--version-to", "25.12", "--rootfs-size", "1000"],
            updater.UPDATE_TIMEOUT_SECONDS,
        ),
    ]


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
def test_update_classifies_overload_timeout_and_failure(
    updater_root, monkeypatch: pytest.MonkeyPatch, error, state
):
    def fail_run(_argv, **_kwargs):
        raise error

    monkeypatch.setattr(updater, "run", fail_run)
    assert updater._execute_update() == {"state": state}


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
    assert updater.next_run(datetime(2026, 12, 15, 4, 0), monthly_15) == datetime(2027, 1, 15, 4, 0)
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


def test_check_cache_single_flight_and_one_hour_ttl(updater_root, monkeypatch: pytest.MonkeyPatch):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    check = {
        "ok": True,
        "result": {
            "target_version": "25.12.8",
            "release_update": True,
            "package_updates": 12,
            "available": True,
        },
    }
    monkeypatch.setattr(updater, "_execute_check", lambda: check)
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
    assert done["last_check"]["package_updates"] == 12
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


def test_manual_update_clears_pending_check_retry_and_reports_failure(
    updater_root, monkeypatch: pytest.MonkeyPatch
):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    monkeypatch.setattr(updater, "_execute_check", lambda: {"ok": False})
    monkeypatch.setattr(updater, "_execute_update", lambda: {"state": "overloaded"})
    manager = updater.UpdateManager()
    manager.status(trigger_auto=True)
    _run(created[-1])
    assert manager.status(trigger_auto=False)["check_retry_at_ms"] is not None
    state = manager.manual_update(wait_seconds=0)
    assert state["check_retry_at_ms"] is None
    assert state["update"]["state"] == "updating"
    assert len(created) == 2
    _run(created[-1])
    state = manager.status(trigger_auto=False)
    assert state["update"] == {"state": "failed", "error": "overloaded"}
    assert state["schedule_retry_at_ms"] is None
    assert state["check_retry_at_ms"] is None


def test_scheduled_cadence_checks_then_installs_or_retries(
    updater_root, monkeypatch: pytest.MonkeyPatch
):
    clock = [1000.0]
    epoch = [1_000_000]
    monkeypatch.setattr(updater, "_mono", lambda: clock[0])
    monkeypatch.setattr(updater, "_epoch_ms", lambda: epoch[0])
    created = _install_deferred_threads(monkeypatch)
    cfg = Config(auto_update=True, auto_update_time="04:00")
    monkeypatch.setattr(updater.config_module, "load", lambda: cfg)
    check = {
        "ok": True,
        "result": {
            "target_version": "25.12.8",
            "release_update": True,
            "package_updates": 0,
            "available": True,
        },
    }
    checks = []
    updates = []

    def fake_check():
        checks.append(1)
        return check

    def fake_update():
        updates.append(1)
        return {"state": "overloaded"}

    monkeypatch.setattr(updater, "_execute_check", fake_check)
    monkeypatch.setattr(updater, "_execute_update", fake_update)
    manager = updater.UpdateManager()
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    assert len(created) == 1
    _run(created[-1])
    assert checks == [1] and updates == [1]
    state = manager.status(trigger_auto=False)
    assert state["update"] == {"state": "failed", "error": "overloaded"}
    assert state["schedule_retry_at_ms"] == 1_300_000
    manager.poll(now=datetime(2026, 12, 21, 4, 0))
    assert len(created) == 1
    clock[0] += 300
    epoch[0] += 300_000
    manager.poll(now=datetime(2026, 12, 21, 4, 5))
    assert len(created) == 2
    monkeypatch.setattr(
        updater, "_execute_update", lambda: updates.append(1) or {"state": "started"}
    )
    _run(created[-1])
    state = manager.status(trigger_auto=False)
    assert state["update"]["state"] == "updating"
    assert state["schedule_retry_at_ms"] is None
    assert updates == [1, 1]
