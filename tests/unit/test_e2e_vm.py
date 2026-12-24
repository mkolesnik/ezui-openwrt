"""Disposable QEMU E2E VM support: template manifest and stale-run cleanup."""

from __future__ import annotations

import fcntl
import json
import os
import stat
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from tests.e2e import vm


def test_shared_temp_root_created_private_and_tightened(monkeypatch, tmp_path):
    root = tmp_path / "shared"
    monkeypatch.setattr(vm, "TMP_E2E_ROOT", root)

    assert vm._ensure_temp_root() == root
    assert stat.S_IMODE(root.stat().st_mode) == 0o700

    root.chmod(0o755)
    assert vm._ensure_temp_root() == root
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_template_valid_checks_manifest_identity_and_checksum(tmp_path):
    directory = tmp_path / "template"
    directory.mkdir()
    disk = directory / "disk.qcow2"
    disk.write_bytes(b"template disk")
    (directory / "id_ed25519").write_bytes(b"key")
    manifest = {
        "schema": vm.TEMPLATE_SCHEMA,
        "version": "25.12.7",
        "disk_sha256": vm._sha256(disk),
        "packages": list(vm.TEMPLATE_PACKAGES),
        "recipe": vm._template_recipe(),
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert vm._template_valid(directory, "25.12.7")
    assert not vm._template_valid(directory, "25.12.5")

    manifest["schema"] += 1
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert not vm._template_valid(directory, "25.12.7")

    manifest["schema"] = vm.TEMPLATE_SCHEMA
    manifest["packages"] = ["wrong-recipe"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert not vm._template_valid(directory, "25.12.7")

    manifest["packages"] = list(vm.TEMPLATE_PACKAGES)
    manifest["recipe"] = "stale-recipe"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert not vm._template_valid(directory, "25.12.7")

    manifest["recipe"] = vm._template_recipe()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    disk.write_bytes(b"corrupt disk")
    assert not vm._template_valid(directory, "25.12.7")


def test_dynamic_port_allocators_skip_excluded_and_duplicate_ports(monkeypatch):
    def check(function, sequence):
        ports = iter(sequence)

        class FakeSocket:
            def __init__(self, *_args):
                self.port = 0

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def bind(self, _address):
                self.port = next(ports)

            def getsockname(self):
                return "127.0.0.1", self.port

        monkeypatch.setattr(vm.socket, "socket", FakeSocket)
        assert function("127.0.0.1", exclude={8080}) == 50000
        assert function("127.0.0.1", exclude={8080, 50000}) == 50001

    check(vm._free_port, [8080, 50000, 8080, 50000, 50001])
    check(vm._free_udp_port, [8080, 50000, 8080, 50000, 50001])


def test_vm_profiles_keep_main_bypass_and_auth_real_login():
    assert vm.PROFILES["main"].devel_unauth is True
    assert vm.PROFILES["auth"].devel_unauth is False
    with pytest.raises(SystemExit):
        vm._profile("staging")


def test_password_baseline_only_clears_for_auth_profile():
    assert vm._password_baseline(vm.PROFILES["main"]) == ""
    auth = vm._password_baseline(vm.PROFILES["auth"])
    assert "/etc/shadow" in auth
    assert "passwd -d root" in auth


def test_browser_suites_separate_main_and_auth_targets():
    suites = {suite.profile: suite for suite in vm._browser_suites(1)}
    assert suites["main"].target == "tests/browser"
    assert suites["main"].ignore == ("tests/browser/auth",)
    assert suites["main"].shard == ""
    assert suites["auth"].target == "tests/browser/auth"
    assert suites["auth"].ignore == ()

    sharded = vm._browser_suites(3)
    main = [suite for suite in sharded if suite.profile == "main"]
    assert [suite.shard for suite in main] == ["1/3", "2/3", "3/3"]
    assert [suite.label for suite in main] == ["main-1", "main-2", "main-3"]
    assert sharded[-1].profile == "auth"


def test_suite_argv_carries_profile_host_and_selection():
    suite = vm.BrowserSuite("auth", "tests/browser/auth")
    argv = vm._suite_argv(suite, "127.9.8.7")
    assert argv[:3] == [vm.sys.executable, "-m", "tests.e2e.vm"]
    assert argv[3:] == [
        "browser-suite",
        "--profile",
        "auth",
        "--host",
        "127.9.8.7",
        "--target",
        "tests/browser/auth",
    ]
    shard = vm.BrowserSuite("main", "tests/browser", ("tests/browser/auth",), "2/3")
    assert vm._suite_argv(shard, "127.9.8.8")[-2:] == ["--shard", "2/3"]


def test_pytest_env_never_inherits_auth_marker(monkeypatch):
    monkeypatch.setenv("EZUI_E2E_MODE", "auth")
    monkeypatch.setenv("EZUI_E2E_SHARD", "2/3")
    monkeypatch.setenv("EZUI_ADMIN_PASSWORD", "secret")
    monkeypatch.setenv("EZUI_E2E_HELPER", "1")
    monkeypatch.setenv("EZUI_E2E_HELPER_URL", "http://stale")
    instance = vm.E2EVM(
        run_dir=Path("/tmp/run"),
        host="127.0.0.1",
        key=Path("/tmp/key"),
        ssh_port=2222,
        http_port=8081,
        helper_port=8099,
        qemu=None,
    )
    env = instance.pytest_env()
    assert "EZUI_E2E_MODE" not in env
    assert "EZUI_E2E_SHARD" not in env
    assert "EZUI_ADMIN_PASSWORD" not in env
    assert "EZUI_E2E_HELPER" not in env
    assert "EZUI_E2E_HELPER_URL" not in env
    assert env["EZUI_ROUTER"] == "root@127.0.0.1"

    with_helper = vm.E2EVM(
        run_dir=Path("/tmp/run"),
        host="127.0.0.1",
        key=Path("/tmp/key"),
        ssh_port=2222,
        http_port=8081,
        helper_port=8099,
        helper=True,
        qemu=None,
    ).pytest_env()
    assert with_helper["EZUI_E2E_HELPER"] == "1"
    assert with_helper["EZUI_E2E_HELPER_URL"] == "http://127.0.0.1:8099"


def test_browser_suite_marks_only_the_auth_runner(monkeypatch):
    captured = []
    run_vm_calls = []
    monkeypatch.setattr(vm, "terminate_browser_processes", lambda *_a, **_kw: None)

    @contextmanager
    def fake_run_vm(**kwargs):
        run_vm_calls.append(kwargs)

        class FakeVM:
            def pytest_env(self):
                return {}

        yield FakeVM()

    monkeypatch.setattr(vm, "run_vm", fake_run_vm)
    monkeypatch.setattr(
        vm, "_run_pytest", lambda targets, env: captured.append((targets, env)) or 0
    )

    assert vm.run_browser_suite("auth", "127.1.2.3", "tests/browser/auth", []) == 0
    assert captured[-1] == (
        ["tests/browser/auth"],
        {
            "EZUI_E2E_MODE": "auth",
            "EZUI_E2E_BROWSER_TAG": "auth@127.1.2.3:0",
        },
    )

    assert (
        vm.run_browser_suite("main", "127.1.2.4", "tests/browser", ["tests/browser/auth"], "1/3")
        == 0
    )
    assert captured[-1] == (
        ["tests/browser", "--ignore=tests/browser/auth"],
        {
            "EZUI_E2E_SHARD": "1/3",
            "EZUI_E2E_BROWSER_TAG": "main@127.1.2.4:0",
        },
    )
    assert all(call["helper"] is True for call in run_vm_calls)


def test_loopback_host_check_rejects_non_loopback():
    assert vm._check_loopback_host("127.9.8.7") == "127.9.8.7"
    with pytest.raises(SystemExit):
        vm._check_loopback_host("192.168.1.1")
    with pytest.raises(SystemExit):
        vm._check_loopback_host("localhost")


def test_loopback_address_skips_excluded_host(monkeypatch):
    values = iter([0, 1, 2, 0, 1, 3])

    class FakeSocket:
        def __init__(self, *_args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def bind(self, _address):
            pass

    monkeypatch.setattr(vm.secrets, "randbelow", lambda _limit: next(values))
    monkeypatch.setattr(vm.socket, "socket", FakeSocket)
    assert vm._loopback_address(exclude={"127.1.2.3"}) == "127.1.2.4"


def test_stale_run_sweep_removes_dead_and_temporary_runs_only(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    dead = runs / "run-dead"
    dead.mkdir()
    (dead / "meta.json").write_text('{"owner": "dead"}', encoding="utf-8")
    active = runs / "run-active"
    active.mkdir()
    (active / "meta.json").write_text('{"owner": "active"}', encoding="utf-8")
    stale_temp = runs / ".tmp-stale"
    stale_temp.mkdir()
    recent_temp = runs / ".tmp-recent"
    recent_temp.mkdir()
    old = time.time() - 7200
    os.utime(stale_temp, (old, old))
    killed = []
    monkeypatch.setattr(vm, "RUN_ROOT", runs)
    monkeypatch.setattr(vm, "_owner_alive", lambda meta: meta.get("owner") == "active")
    monkeypatch.setattr(vm, "_matching_qemu", lambda path: [123] if path == dead else [])
    monkeypatch.setattr(vm, "_terminate_process", lambda pid, _needle=None: killed.append(pid))

    vm.sweep_stale_runs()

    assert killed == [123]
    assert not dead.exists()
    assert active.exists()
    assert not stale_temp.exists()
    assert recent_temp.exists()


def test_runtime_helper_starts_by_default_for_browser_vm():
    calls = []

    class FakeVM:
        def scp_stdin(self, data, remote):
            calls.append(("scp", data, remote))

        def ssh(self, script):
            calls.append(("ssh", script))

    vm._start_helper(FakeVM())
    assert calls[0][0] == "scp"
    assert calls[0][2] == "/tmp/e2e-helper.py"
    assert b"ThreadingHTTPServer" in calls[0][1]
    assert calls[1][0] == "ssh"
    assert "ezui_lab_8099" in calls[1][1]
    assert "python3 /tmp/e2e-helper.py --address 192.168.1.1" in calls[1][1]


def test_shared_vm_slot_pool_caps_concurrency_and_releases(monkeypatch, tmp_path):
    shared = tmp_path / "shared"
    monkeypatch.setattr(vm, "TMP_E2E_ROOT", shared)
    monkeypatch.setattr(vm, "SLOT_ROOT", shared / "slots")
    monkeypatch.setattr(vm, "MAX_VMS", 2)
    first = vm._acquire_vm_slot(timeout=0)
    second = vm._acquire_vm_slot(timeout=0)
    with pytest.raises(SystemExit, match="free E2E VM slot"):
        vm._acquire_vm_slot(timeout=0)
    vm._release_vm_slot(first)
    third = vm._acquire_vm_slot(timeout=0.1)
    vm._release_vm_slot(second)
    vm._release_vm_slot(third)


def test_stale_run_sweep_respects_live_run_flock(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    dead = runs / "run-dead"
    dead.mkdir()
    (dead / ".lock").write_text("dead\n", encoding="utf-8")
    live = runs / "run-live"
    live.mkdir()
    lock_handle = (live / ".lock").open("a+", encoding="utf-8")
    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
    killed = []
    monkeypatch.setattr(vm, "RUN_ROOT", runs)
    monkeypatch.setattr(vm, "_matching_qemu", lambda path: [321] if path == dead else [])
    monkeypatch.setattr(vm, "_terminate_process", lambda pid, _needle=None: killed.append(pid))
    try:
        vm.sweep_stale_runs()
        assert killed == [321]
        assert not dead.exists()
        assert live.exists()
    finally:
        lock_handle.close()


def test_ensure_template_populates_shared_cache_once(monkeypatch, tmp_path):
    shared = tmp_path / "shared"
    template_root = shared / "templates"
    build_root = shared / "builds"
    lock_path = shared / "locks" / "template-build.lock"
    monkeypatch.setattr(vm, "TMP_E2E_ROOT", shared)
    monkeypatch.setattr(vm, "TEMPLATE_ROOT", template_root)
    monkeypatch.setattr(vm, "BUILD_ROOT", build_root)
    monkeypatch.setattr(vm, "TEMPLATE_LOCK", lock_path)
    builds = []

    def fake_build(version):
        builds.append(version)
        directory = vm._template_dir(version)
        directory.mkdir(parents=True)
        disk = directory / "disk.qcow2"
        disk.write_bytes(b"built template")
        (directory / "id_ed25519").write_bytes(b"key")
        manifest = {
            "schema": vm.TEMPLATE_SCHEMA,
            "version": version,
            "disk_sha256": vm._sha256(disk),
            "packages": list(vm.TEMPLATE_PACKAGES),
            "recipe": vm._template_recipe(),
        }
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return directory

    monkeypatch.setattr(vm, "_build_template", fake_build)
    first = vm.ensure_template("25.12.7")
    second = vm.ensure_template("25.12.7")
    assert builds == ["25.12.7"]
    assert first == second == template_root / "openwrt-25.12.7-x86-64"


def test_flock_wait_logs_heartbeat_and_acquires(monkeypatch, tmp_path, capsys):
    lock_path = tmp_path / "shared.lock"
    holder = lock_path.open("a+", encoding="utf-8")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
    clock = {"now": 0.0, "released": False}

    def fake_monotonic():
        return clock["now"]

    def fake_sleep(_seconds):
        clock["now"] += 0.1
        if clock["now"] >= 0.5 and not clock["released"]:
            holder.close()
            clock["released"] = True

    monkeypatch.setattr(vm, "WAIT_HEARTBEAT", 0.2)
    monkeypatch.setattr(vm.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(vm.time, "sleep", fake_sleep)
    try:
        with lock_path.open("a+", encoding="utf-8") as handle:
            vm._acquire_flock(handle, "template build lock", timeout=3)
    finally:
        if not clock["released"]:
            holder.close()
    err = capsys.readouterr().err
    assert err.count("waiting for template build lock...") == 1
    assert "still waiting for template build lock after" in err
    assert "acquired template build lock after" in err


def test_tail_status_lines_forwards_markers_and_partial_lines(tmp_path, capsys):
    log_path = tmp_path / "suite.log"
    log_path.write_text("dots....\n", encoding="utf-8")
    state = {"offset": 0, "partial": ""}
    vm._tail_status_lines("main-1", log_path, state)
    assert capsys.readouterr().out == ""

    with log_path.open("a", encoding="utf-8") as log:
        log.write("[noise] waiting for E2E")
        log.write(" VM slot (all 5 slots busy)...\nbuilding OpenWrt 25.12.7 E2E template...\n")
    vm._tail_status_lines("main-1", log_path, state)
    out = capsys.readouterr().out
    assert "[main-1] [noise] waiting for E2E VM slot (all 5 slots busy)..." not in out
    assert "[main-1] building OpenWrt 25.12.7 E2E template..." in out


def test_browser_marker_process_groups_are_scoped_and_terminated(monkeypatch, tmp_path):
    marker = vm.new_browser_marker("main@127.1.2.3:8080")
    argv = vm.browser_marker_arg(marker)
    proc = tmp_path / "proc"
    proc.mkdir()
    for pid, state, group, cmd in [
        (100, "S", 100, ["chrome", argv]),
        (101, "Z", 100, ["chrome", "--type=zygote"]),
        (200, "S", 200, ["chrome", "--type=renderer"]),
        (300, "S", 300, ["python", "run_pytest"]),
    ]:
        pid_dir = proc / str(pid)
        pid_dir.mkdir()
        (pid_dir / "cmdline").write_bytes("\0".join(cmd).encode())
        (pid_dir / "stat").write_text(
            f"{pid} (cmd) {state} 1 {group} {group} 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n"
        )
    prefixes = ("main@127.1.2.3:8080:",)
    assert vm.browser_process_groups(prefixes, proc_root=proc) == [100]
    assert vm.browser_process_groups(("other:",), proc_root=proc) == []
    signals = []
    monkeypatch.setattr(vm, "_signal_process_group", lambda g, s: signals.append((g, s)))
    monkeypatch.setattr(vm, "_live_group_pids", lambda pgid: [])
    vm.terminate_browser_groups([100, 200])
    assert signals == [
        (100, vm.signal.SIGTERM),
        (200, vm.signal.SIGTERM),
    ]


def test_cleanup_on_signals_interrupts_and_restores_handlers(monkeypatch):
    calls = []

    def getsignal(signum):
        return f"old-{signum}"

    def install(signum, handler):
        calls.append((signum, handler))

    monkeypatch.setattr(vm.signal, "getsignal", getsignal)
    monkeypatch.setattr(vm.signal, "signal", install)
    with pytest.raises(KeyboardInterrupt, match="signal 15"):
        with vm._cleanup_on_signals():
            handler = calls[0][1]
            handler(15, None)

    installed = {signum for signum, handler in calls if callable(handler)}
    assert installed == {vm.signal.SIGINT, vm.signal.SIGTERM, vm.signal.SIGHUP}
    assert calls[-3:] == [
        (vm.signal.SIGINT, f"old-{vm.signal.SIGINT}"),
        (vm.signal.SIGTERM, f"old-{vm.signal.SIGTERM}"),
        (vm.signal.SIGHUP, f"old-{vm.signal.SIGHUP}"),
    ]
