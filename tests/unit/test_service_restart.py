"""Bounded service inventory, conflict, and completion evidence tests."""

import email.message
import urllib.error
from pathlib import Path

import pytest
from ezui.core import lan_transition, settings
from ezui.core import service_restart as core
from ezui.core.application import ApplicationError


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    (tmp_path / "etc/ezui").mkdir(parents=True)
    (tmp_path / "etc/ezui/config.yaml").write_text(
        "devel_unauth: true\nlisten_interfaces: [lan]\n", encoding="utf-8"
    )
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("old-boot\n", encoding="utf-8")
    yield tmp_path


def test_inventory_is_explicit_and_preserves_management_order(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    assert [name for name, _argv in core._services()] == [
        "network",
        "firewall",
        "dnsmasq",
        "dropbear",
        "uhttpd",
        "ezui",
    ]


def test_request_reserves_service_restart_and_blocks_duplicates(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    first = core.request("a" * 32, "c" * 32)
    assert first["state"] == "accepted"
    assert first["services"][-2:] == ["uhttpd", "ezui"]
    assert core.authorize(first["id"], first["capability"])
    assert not core.authorize(first["id"], "wrong")
    with pytest.raises(ApplicationError, match="service restart is already in progress"):
        core.request("b" * 32, "d" * 32)


def test_operation_uses_one_maintenance_admission(root, monkeypatch):
    calls = []
    real = core._ensure_idle_state

    def counted(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(core, "_ensure_idle_state", counted)
    with lan_transition.operation(["network"], blocking=False):
        pass

    assert calls == [{"include_maintenance": False}]


def test_lan_transition_is_blocked_while_service_restart_is_active(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    core.request("a" * 32, "c" * 32)
    with pytest.raises(ApplicationError, match="maintenance operation is in progress"):
        with lan_transition.operation(["network"], blocking=False):
            pass


def test_shared_reservation_blocks_reboot_and_service_in_both_directions(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    reboot = core.reserve_reboot("old-boot")
    with pytest.raises(ApplicationError, match="maintenance operation is already in progress"):
        core.request("a" * 32, "c" * 32)
    core.clear_reboot(reboot)
    core.request("a" * 32, "c" * 32)
    with pytest.raises(ApplicationError, match="service restart is in progress"):
        core.reserve_reboot("old-boot")


def test_boot_change_retires_reboot_reservation_before_next_service_request(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    reboot = core.reserve_reboot("old-boot")
    (root / "proc/sys/kernel/random/boot_id").write_text("new-boot\n", encoding="utf-8")
    core.settle()
    assert core._read_maintenance_locked() is None
    assert not core._maintenance_path().exists()
    operation = core.request("a" * 32, "c" * 32)
    assert operation["state"] == "accepted"
    assert operation["id"] != reboot


def test_request_requires_boot_identity_before_reservation(root, monkeypatch):
    monkeypatch.setattr(core, "_boot_id", lambda: "")
    with pytest.raises(ApplicationError, match="boot identity is unavailable"):
        core.request("a" * 32, "c" * 32)
    assert not core._maintenance_path().exists()


def test_startup_settle_does_not_wait_for_running_service_worker(root):
    with core._lock("maintenance"):
        core.settle()


def test_startup_replays_stranded_service_and_reboot_reservations(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    launches = []
    monkeypatch.setattr(core, "run_detached", lambda argv: launches.append(argv) or 123)
    service = core.request("a" * 32, "c" * 32)
    core.replay()
    assert launches == [["/usr/bin/python3", "-m", "ezui.core.service_restart", service["id"]]]

    core._update(service["id"], lambda state: state.update(state="failed"))
    core.settle()
    assert core._read_maintenance_locked() is None

    reboot = core.reserve_reboot("old-boot")
    core.replay()
    assert launches[-1] == [
        "/usr/bin/python3",
        "-m",
        "ezui.core.service_restart",
        "--reboot",
        reboot,
    ]


@pytest.mark.parametrize("active_state", ["running", "waiting"])
def test_startup_replays_same_boot_active_service_state(root, monkeypatch, active_state):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    launches = []
    monkeypatch.setattr(core, "run_detached", lambda argv: launches.append(argv) or 123)
    operation = core.request("a" * 32, "c" * 32)
    core._update(operation["id"], lambda state: state.update(state=active_state))
    core.replay()
    assert launches == [["/usr/bin/python3", "-m", "ezui.core.service_restart", operation["id"]]]


def test_reboot_dispatch_validates_reservation_and_clears_refusal(root):
    reboot = core.reserve_reboot("old-boot")
    called = []
    assert not core.run_reboot("b" * 32, lambda: called.append("wrong"))
    with core._lock("worker"):
        assert core.run_reboot(reboot, lambda: called.append("duplicate")) is None
    assert core._read_maintenance_locked()["state"] == "pending"
    assert core.run_reboot(reboot, lambda: called.append("ok"))
    assert called == ["ok"]
    assert core._read_maintenance_locked() is None
    core.clear_reboot(reboot)

    refused = core.reserve_reboot("old-boot")

    def reject():
        raise ApplicationError("router restart request", saved=False)

    with pytest.raises(ApplicationError, match="router restart request"):
        core.run_reboot(refused, reject)
    assert core._read_maintenance_locked() is None


def test_expired_reboot_reservation_cannot_dispatch_and_releases_mutations(root, monkeypatch):
    operation = core.reserve_reboot("old-boot")
    monkeypatch.setattr(core, "_clock", lambda: 10_000_000.0)
    assert core._read_maintenance_locked() is None
    assert not core._maintenance_path().exists()
    called = []
    assert core.run_reboot(operation, lambda: called.append("reboot")) is False
    with core.mutation_guard():
        pass
    assert called == []


def test_terminal_service_state_retires_matching_maintenance_reservation(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    operation = core.request("a" * 32, "c" * 32)
    core._update(operation["id"], lambda state: state.update(state="complete"))
    core.settle()
    assert core._read_maintenance_locked() is None
    assert not core._maintenance_path().exists()


def test_adblock_runtime_mutation_is_blocked_by_service_reservation(root, monkeypatch):
    from ezui.core import adblock

    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    core.request("a" * 32, "c" * 32)
    monkeypatch.setattr(adblock, "_restart_checked", lambda: pytest.fail("runtime restart ran"))
    with pytest.raises(ApplicationError, match="maintenance operation is in progress"):
        adblock.restart()


def test_adblock_runtime_reservation_reenters_outer_mutation_guard(root):
    from ezui.core import adblock

    with core.mutation_guard():
        with adblock._maintenance_guard():
            assert core._read_maintenance_locked(recover_adblock=False)["kind"] == "adblock"
    assert core._read_maintenance_locked() is None
    with core._lock("maintenance", blocking=False) as owned:
        assert owned


def test_adblock_reservation_cleanup_never_creates_failed_recovery(root, monkeypatch):
    from ezui.core import adblock

    with adblock._maintenance_guard():
        pass
    monkeypatch.setattr(
        core,
        "_adblock_runtime_identity",
        lambda: {"known": True, "pid": "123", "start": "7", "cmdline": "/sbin/adblock"},
    )
    assert core._read_maintenance_locked() is None
    assert not core._maintenance_path().exists()


def test_adblock_reservation_does_not_expire_during_long_runtime(root, monkeypatch):
    from ezui.core import adblock

    with adblock._maintenance_guard():
        monkeypatch.setattr(core, "_clock", lambda: 10_000_000.0)
        assert core._read_maintenance_locked()["state"] == "pending"
        with pytest.raises(ApplicationError, match="adblock restart is in progress"):
            core.request("a" * 32, "c" * 32)


def test_startup_reconciles_stale_adblock_marker_and_queue(root):
    from ezui.core import adblock
    from ezui.core.files import write_atomic

    flag = adblock.paths.p("/tmp/ezui-adblock.restart")
    write_atomic(flag, "1")
    write_atomic(
        core._maintenance_path(),
        '{"version":1,"kind":"adblock","id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
        '"boot":"old-boot","state":"pending","deadline":0,"error":""}',
    )
    core.settle()
    assert adblock.settle() is False
    assert not flag.exists()
    assert core._read_maintenance_locked() is None
    assert adblock.application_status()["state"] == "failed"


def test_adblock_admission_retires_stale_marker_without_startup(root):
    from ezui.core import adblock
    from ezui.core.files import write_atomic

    write_atomic(
        core._maintenance_path(),
        '{"version":1,"kind":"adblock","id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
        '"boot":"old-boot","state":"pending","deadline":0,"error":""}',
    )
    with adblock._maintenance_guard():
        assert core._read_maintenance_locked()["kind"] == "adblock"
    assert core._read_maintenance_locked() is None


def test_stale_or_reused_adblock_pid_is_not_treated_as_runtime(root, monkeypatch):
    from ezui.core import adblock

    pid_file = root / "var/run/adblock/adblock.pid"
    pid_file.parent.mkdir(parents=True)
    pid_file.write_text("123\n", encoding="utf-8")
    proc = root / "proc/123"
    proc.mkdir(parents=True)
    (proc / "cmdline").write_bytes(b"/usr/bin/unrelated\0")
    (proc / "stat").write_text("123 (unrelated) S " + "0 " * 20, encoding="utf-8")
    assert adblock.runtime_identity() is None

    from ezui.core.files import write_atomic

    write_atomic(
        core._maintenance_path(),
        '{"version":1,"kind":"adblock","id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
        '"boot":"old-boot","state":"pending","deadline":0,"error":""}',
    )
    record = core._read_maintenance_locked()
    assert record["state"] == "failed"
    assert "reservation expired" in record["error"]
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    operation = core.request("a" * 32, "c" * 32)
    assert operation["state"] == "accepted"


def test_expired_owned_adblock_runtime_is_stopped_before_admission(root, monkeypatch):
    from ezui.core.files import write_atomic

    write_atomic(
        core._maintenance_path(),
        '{"version":1,"kind":"adblock","id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
        '"boot":"old-boot","state":"pending","deadline":0,"error":""}',
    )
    running = True
    runtime = {"known": True, "pid": "123", "start": "7", "cmdline": "/sbin/adblock"}
    commands = []
    signals = []

    def stop(argv, **kwargs):
        nonlocal running
        commands.append((argv, kwargs))
        assert kwargs["timeout"] == 30
        raise core.CommandError(argv[0], 1, "stop refused")

    def kill(pid, signum):
        nonlocal running
        signals.append((pid, signum))
        running = False

    core.record_adblock_runtime("a" * 32, runtime)
    monkeypatch.setattr(core, "_adblock_runtime_identity", lambda: runtime if running else None)
    monkeypatch.setattr(core, "run", stop)
    monkeypatch.setattr(core.os, "kill", kill)
    record = core._read_maintenance_locked()
    assert record is None
    assert commands == [(["/etc/init.d/adblock", "stop"], {"timeout": 30})]
    assert signals == [(123, core.signal.SIGTERM)]
    assert not core._adblock_runtime_path().exists()
    assert not core._maintenance_path().exists()

    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    operation = core.request("a" * 32, "c" * 32)
    assert operation["state"] == "accepted"


def test_expired_owned_adblock_runtime_failure_keeps_h13_blocked(root, monkeypatch):
    from ezui.core import adblock
    from ezui.core.files import write_atomic

    write_atomic(
        core._maintenance_path(),
        '{"version":1,"kind":"adblock","id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
        '"boot":"old-boot","state":"pending","deadline":0,"error":""}',
    )

    runtime = {"known": True, "pid": "123", "start": "7", "cmdline": "/sbin/adblock"}
    core.record_adblock_runtime("a" * 32, runtime)
    monkeypatch.setattr(core, "_adblock_runtime_identity", lambda: runtime)
    signals = []

    def refuse(argv, **_kwargs):
        raise core.CommandError(argv[0], 1, "stop refused")

    monkeypatch.setattr(core, "run", refuse)
    monkeypatch.setattr(core.os, "kill", lambda pid, signum: signals.append((pid, signum)))
    monkeypatch.setattr(core, "_wait_adblock_gone", lambda *_args: False)
    record = core._read_maintenance_locked()
    assert record["state"] == "failed"
    assert "did not stop" in record["error"]
    assert signals == [(123, core.signal.SIGTERM), (123, core.signal.SIGKILL)]
    assert adblock.settle() is False
    assert not adblock.restarting()
    assert adblock.application_status()["state"] == "failed"
    with pytest.raises(ApplicationError, match="did not stop"):
        with adblock._maintenance_guard():
            pass
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    with pytest.raises(ApplicationError, match="did not stop"):
        core.request("a" * 32, "c" * 32)


def test_identity_mismatch_never_signals_reused_pid_and_keeps_ordinary_mutations(root, monkeypatch):
    from ezui.core import adblock
    from ezui.core.files import write_atomic

    write_atomic(
        core._maintenance_path(),
        '{"version":1,"kind":"adblock","id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
        '"boot":"old-boot","state":"failed","deadline":0,"error":"old"}',
    )
    runtime = {"known": True, "pid": "123", "start": "7", "cmdline": "/sbin/adblock"}
    current = {"known": True, "pid": "123", "start": "8", "cmdline": "/usr/bin/unrelated"}
    core.record_adblock_runtime("a" * 32, runtime)
    monkeypatch.setattr(core, "_adblock_runtime_identity", lambda: current)
    stop = []
    signals = []
    monkeypatch.setattr(core, "run", lambda argv, **_kwargs: stop.append(argv))
    monkeypatch.setattr(core.os, "kill", lambda pid, signum: signals.append((pid, signum)))
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})

    with core.mutation_guard():
        pass
    with lan_transition.operation(["network"], blocking=False):
        pass
    assert stop == []
    assert signals == []
    with pytest.raises(ApplicationError, match="identity changed"):
        with adblock._maintenance_guard():
            pass
    assert stop == []
    assert signals == []
    with pytest.raises(ApplicationError, match="identity changed"):
        core.request("a" * 32, "c" * 32)
    assert stop == []
    assert signals == []


def test_pending_reboot_blocks_lan_transition(root):
    core.reserve_reboot("old-boot")
    with pytest.raises(lan_transition.TransitionError, match="maintenance operation"):
        with lan_transition.operation(["network"], blocking=False):
            pass


def test_reboot_reservation_blocks_existing_lan_operation(root):
    with lan_transition._file_lock("operation"):
        with pytest.raises(lan_transition.TransitionError, match="Network application"):
            core.reserve_reboot("old-boot")


def test_worker_failure_is_durable_and_never_claims_success(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    operation = core.request("a" * 32, "c" * 32)
    monkeypatch.setattr(core, "_local_urls", lambda: None)
    core.run_worker(operation["id"])
    result = core.status(operation["id"])
    assert result["state"] == "failed"
    assert result["error"]
    assert result["completed"] == []


def test_worker_runs_only_explicit_services_without_machine_reboot(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    operation = core.request("a" * 32, "c" * 32)
    commands = []
    monkeypatch.setattr(core, "run", lambda argv, **_kwargs: commands.append(argv) or "")
    monkeypatch.setattr(
        core, "_local_urls", lambda: ("http://10.0.0.1/healthz", "http://10.0.0.1:8080/")
    )
    monkeypatch.setattr(core, "_services", lambda: pytest.fail("worker re-read service inventory"))
    monkeypatch.setattr(core, "_health", lambda _url, _operation, _boot, _deadline: {"pid": 1})
    monkeypatch.setattr(
        core,
        "_readiness",
        lambda *_args: (
            {name: True for name in core._REQUIRED_READINESS},
            {"pid": 2},
        ),
    )
    core.run_worker(operation["id"])
    assert commands == [
        ["/etc/init.d/network", "reload"],
        ["/etc/init.d/firewall", "reload"],
        ["/etc/init.d/dnsmasq", "restart"],
        ["/etc/init.d/dropbear", "restart"],
        ["/etc/init.d/uhttpd", "restart"],
        ["/etc/init.d/ezui", "restart"],
    ]
    assert all(argv[0] != "/sbin/reboot" for argv in commands)
    assert core.status(operation["id"])["state"] == "complete"


def test_settings_service_mutation_is_blocked_by_maintenance_reservation(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    core.request("a" * 32, "c" * 32)
    with pytest.raises(ApplicationError, match="maintenance operation is in progress"):
        settings.save_general_action("hostname", {"value": "router"})


def test_final_completion_refuses_changed_boot_or_expired_deadline(root, monkeypatch):
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: {"main": {"enable": "1"}})
    operation = core.request("a" * 32, "c" * 32)
    core._claim(operation["id"])
    core._update(operation["id"], lambda state: state.update(state="waiting"))
    readiness = {name: True for name in core._REQUIRED_READINESS}
    evidence = {"ezui_pid_changed": True}
    monkeypatch.setattr(core, "_boot_id", lambda: "new-boot")
    assert (
        core._finish_if_ready(operation["id"], "old-boot", core._clock() + 30, readiness, evidence)
        == "failed"
    )
    assert core.status(operation["id"])["state"] == "failed"
    core._clear_maintenance(operation["id"])

    monkeypatch.setattr(core, "_boot_id", lambda: "old-boot")
    second = core.request("b" * 32, "d" * 32)
    core._claim(second["id"])
    core._update(second["id"], lambda state: state.update(state="waiting"))
    assert core._finish_if_ready(second["id"], "old-boot", 0, readiness, evidence) == "failed"
    assert core.status(second["id"])["state"] == "failed"


def test_luci_login_required_response_counts_as_reachable(monkeypatch):
    headers = email.message.Message()
    headers["X-LuCI-Login-Required"] = "1"
    error = urllib.error.HTTPError("http://router:8080/", 403, "login", headers, None)

    def refuse(_request, timeout):
        assert timeout == core.REQUEST_TIMEOUT_SECONDS
        raise error

    monkeypatch.setattr(core.urllib.request, "urlopen", refuse)
    assert core._http_ready("http://router:8080/") is True
