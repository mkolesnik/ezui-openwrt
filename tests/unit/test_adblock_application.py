import json

import pytest
from ezui.core import adblock, files
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.run", lambda argv, **kw: "")
    runtime_file = tmp_path / "var/run/adblock/adblock.runtime.json"
    runtime_file.parent.mkdir(parents=True)
    runtime_file.write_text('{"active_feeds": [], "blocked_domains": "0"}', encoding="utf-8")
    state = {"time": 0.0, "pid": "", "runtime": "disabled", "enabled": True}
    monkeypatch.setattr(adblock.time, "monotonic", lambda: state["time"])
    monkeypatch.setattr(adblock, "_live_pid", lambda: state["pid"])
    monkeypatch.setattr(adblock, "is_enabled", lambda: state["enabled"])
    monkeypatch.setattr(adblock, "status_text", lambda: f" + adblock_status : {state['runtime']}\n")

    def sleep(seconds):
        state["time"] += seconds
        if state["pid"] == "old" and state["time"] >= 1:
            state["pid"] = ""
        elif state["pid"] == "new" and state["time"] >= 3:
            state.update(pid="", runtime="enabled")

    monkeypatch.setattr(adblock.time, "sleep", sleep)
    return state


def test_busy_restart_waits_then_applies_and_clears_pending(runtime, monkeypatch):
    runtime["pid"] = "old"

    def command(argv, **kwargs):
        assert kwargs.get("check", True)
        if runtime["pid"]:
            raise CommandError(argv[0], 1, "busy")
        runtime.update(pid="new", runtime="processing")
        return ""

    monkeypatch.setattr(adblock, "run", command)
    adblock._register_restart()
    assert adblock.application_status()["state"] == "pending"
    adblock.restart()
    assert runtime["runtime"] == "enabled" and runtime["pid"] == ""
    assert adblock.application_status() == {"state": "success", "error": ""}
    assert not adblock.restarting()


def test_operational_restart_failure_survives_busy_clear_and_is_retryable(runtime, monkeypatch):
    def fail(argv, **kwargs):
        raise CommandError(argv[0], 2, "sensitive operational detail")

    monkeypatch.setattr(adblock, "run", fail)
    adblock._register_restart()
    adblock.restart()
    failed = adblock.application_status()
    assert adblock._RESTART_CAUSE.__cause__.returncode == 2
    assert failed["state"] == "failed" and "sensitive" not in failed["error"]
    assert not adblock.restarting() and runtime["runtime"] == "disabled"
    assert adblock.application_status() == failed

    def succeed(argv, **kwargs):
        runtime.update(pid="new", runtime="processing")
        return ""

    monkeypatch.setattr(adblock, "run", succeed)
    adblock._register_restart()
    assert adblock.application_status()["state"] == "pending"
    adblock.restart()
    assert runtime["runtime"] == "enabled"
    assert adblock.application_status() == {"state": "success", "error": ""}
    assert adblock._RESTART_CAUSE is None


def test_duplicate_registration_while_pending_is_idempotent(runtime):
    assert adblock._register_restart() is True
    assert adblock._register_restart() is False
    assert adblock._PENDING is True
    assert adblock.application_status()["state"] == "pending"
    assert adblock.paths.p("/tmp/ezui-adblock.restart").read_text() == "1"


def test_busy_completion_timeout_remains_failed(runtime, monkeypatch):
    runtime["pid"] = "stuck"

    def busy(argv, **kwargs):
        raise CommandError(argv[0], 1, "busy")

    monkeypatch.setattr(adblock, "run", busy)
    adblock._register_restart()
    adblock.restart()
    assert runtime["time"] >= 300 and runtime["pid"] == "stuck"
    assert adblock.application_status()["state"] == "failed"
    assert not adblock.restarting()


def test_successful_command_with_failed_runtime_is_not_application_success(runtime, monkeypatch):
    monkeypatch.setattr(adblock, "run", lambda *_args, **_kwargs: "")
    adblock._register_restart()
    adblock.restart()
    assert runtime["runtime"] == "disabled"
    assert adblock.application_status()["state"] == "failed"


def test_registration_failure_never_leaves_phantom_pending_work(runtime, monkeypatch):
    flag = adblock.paths.p("/tmp/ezui-adblock.restart")
    original_atomic = files.write_atomic
    failure = OSError("owned queue publication failure")

    def write_atomic(path, *args, **kwargs):
        if path == flag:
            raise failure
        return original_atomic(path, *args, **kwargs)

    monkeypatch.setattr(files, "write_atomic", write_atomic)
    with pytest.raises((ApplicationError, OSError)) as error:
        adblock._register_restart()
    assert adblock._PENDING is False
    assert not flag.exists()
    assert adblock.application_status()["state"] == "failed"
    assert isinstance(error.value, ApplicationError) and error.value.saved is True
    assert error.value.__cause__ is failure


@pytest.mark.parametrize("action_fails", [False, True])
def test_status_cleanup_failure_is_visible_and_preserves_primary_action_failure(
    runtime, monkeypatch, action_fails
):
    from pathlib import Path

    flag = adblock.paths.p("/tmp/ezui-adblock.restart")
    adblock._register_restart()
    original_unlink = Path.unlink
    cleanup_failure = OSError("owned status cleanup failure")

    def cleanup(path, *args, **kwargs):
        if path == flag:
            raise cleanup_failure
        return original_unlink(path, *args, **kwargs)

    def command(argv, **kwargs):
        if action_fails:
            raise CommandError(argv[0], 2, "owned action failure")
        runtime.update(pid="new", runtime="processing")
        return ""

    monkeypatch.setattr(Path, "unlink", cleanup)
    monkeypatch.setattr(adblock, "run", command)
    raised = None
    try:
        adblock.restart()
    except OSError as exc:
        raised = exc
    assert adblock._PENDING is False
    assert adblock.application_status()["state"] == "failed"
    assert adblock._RESTART_SUCCEEDED is False
    assert adblock.restarting() is False
    assert raised is None
    if action_fails:
        assert adblock._RESTART_CAUSE.__cause__.returncode == 2
        assert "cleanup" in " ".join(adblock._RESTART_CAUSE.__notes__)
    else:
        assert runtime["runtime"] == "enabled"
        assert adblock._RESTART_CAUSE is cleanup_failure


def test_worker_io_failure_is_not_success_and_saved_retry_recovers(runtime, monkeypatch):
    failure = OSError("IO failure")

    def command(argv, **kwargs):
        raise failure

    monkeypatch.setattr(adblock, "run", command)
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status()["state"] == "failed"
    assert adblock._RESTART_CAUSE is failure
    assert "IO failure" not in adblock.application_status()["error"]
    assert not adblock.restarting() and adblock._PENDING is False
    runtime.update(runtime="enabled")
    monkeypatch.setattr(adblock, "run", lambda argv, **kwargs: "")
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status() == {"state": "success", "error": ""}


@pytest.mark.parametrize("action", ["suspend", "resume", "status_text"])
def test_checked_adblock_action_io_is_safe_action_failure(monkeypatch, action):
    if action != "status_text":
        monkeypatch.setattr(
            adblock,
            "status_text",
            lambda: " + adblock_status : " + ("paused" if action == "resume" else "enabled"),
        )

    fault = OSError("private IO")

    def command(*args, **kwargs):
        raise fault

    monkeypatch.setattr(adblock, "run", command)
    with pytest.raises(ApplicationError) as caught:
        getattr(adblock, action)()
    assert caught.value.saved is False and caught.value.__cause__ is fault
    assert "private" not in str(caught.value)


def test_restart_reconciles_applied_feeds_and_state(runtime, tmp_path, monkeypatch, caplog):
    import logging

    from ezui.core import adblock

    backup = tmp_path / "tmp/adblock-backup"
    backup.mkdir(parents=True)
    cache = backup / "adb_list.adguard.gz"
    cache.write_bytes(b"cached")
    runtime_file = tmp_path / "var/run/adblock/adblock.runtime.json"
    runtime_file.parent.mkdir(parents=True, exist_ok=True)
    runtime["enabled"] = True
    monkeypatch.setattr(
        adblock.uci,
        "show",
        lambda config: {"global": {"adb_feed": ["adguard"]}} if config == "adblock" else {},
    )
    monkeypatch.setattr(adblock, "is_enabled", lambda: True)

    def command(argv, **kwargs):
        assert argv == ["/etc/init.d/adblock", "restart"]
        runtime.update(pid="new", runtime="processing")
        return ""

    monkeypatch.setattr(adblock, "run", command)
    runtime_file.write_text(
        json.dumps({"active_feeds": ["adguard"], "blocked_domains": "1 234 567"}),
        encoding="utf-8",
    )
    caplog.set_level(logging.INFO, logger="ezui.core.adblock")
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status() == {"state": "success", "error": ""}
    assert any(
        "config applied: adblock feeds=adguard blocked_domains=1 234 567" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    runtime_file.write_text(
        json.dumps({"active_feeds": ["other"], "blocked_domains": "1 234 567"}),
        encoding="utf-8",
    )
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status()["state"] == "failed"
    assert any(
        "config apply failed: adblock feed reconciliation expected=adguard active=other"
        in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    runtime_file.write_text(
        json.dumps({"active_feeds": ["adguard", "adguard"], "blocked_domains": "1 234 567"}),
        encoding="utf-8",
    )
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status() == {"state": "success", "error": ""}

    caplog.clear()
    runtime_file.write_text(
        json.dumps({"active_feeds": ["adguard"], "blocked_domains": "1 234 567"}),
        encoding="utf-8",
    )
    cache.unlink()
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status()["state"] == "failed"
    assert any(
        "config apply failed: adblock cached list missing for adguard" in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    monkeypatch.setattr(adblock.uci, "show", lambda config: {"global": {}})
    runtime_file.write_text(
        json.dumps({"active_feeds": ["stale"], "blocked_domains": "1 234 567"}),
        encoding="utf-8",
    )
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status()["state"] == "failed"
    assert any(
        "config apply failed: adblock feed reconciliation expected=none active=stale"
        in record.getMessage()
        for record in caplog.records
    )

    caplog.clear()
    runtime_file.write_text(
        json.dumps({"active_feeds": [], "blocked_domains": "0"}),
        encoding="utf-8",
    )
    adblock._register_restart()
    adblock.restart()
    assert adblock.application_status() == {"state": "success", "error": ""}
    assert any(
        "config applied: adblock feeds=none blocked_domains=0" in record.getMessage()
        for record in caplog.records
    )


def test_restart_waits_for_processing_worker_after_early_pidfile_clear(runtime, monkeypatch):
    polls = {"count": 0}

    def status_text():
        polls["count"] += 1
        if polls["count"] >= 3:
            runtime["runtime"] = "enabled"
        return f" + adblock_status : {runtime['runtime']}\n"

    def command(argv, **kwargs):
        assert argv == ["/etc/init.d/adblock", "restart"]
        runtime.update(pid="", runtime="processing")
        return ""

    monkeypatch.setattr(adblock, "status_text", status_text)
    monkeypatch.setattr(adblock, "run", command)
    adblock._register_restart()
    adblock.restart()
    assert polls["count"] >= 3
    assert runtime["runtime"] == "enabled"
    assert adblock.application_status() == {"state": "success", "error": ""}
    assert not adblock.restarting()
