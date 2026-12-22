"""Exact one-file cleanup after known restore completion; host effects forbidden."""

import hashlib
import stat
from types import SimpleNamespace

import pytest
from tests import unit_guard
from tests.integration import restore_probe as probe


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    assert unit_guard.enabled
    monkeypatch.setattr(probe, "SYSTEM_ROOT", tmp_path)
    monkeypatch.setattr(probe, "verify_consumers", lambda spec: None)
    spec = {
        "package": "ezui_s5_" + "a" * 32,
        "original_absent": True,
        "boot": "owned-boot",
        "original_incarnation": [100, 200],
    }
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text(spec["boot"])
    source = tmp_path / "usr/lib/ezui/ezui/core/restore.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"owned source")
    spec["source_hashes"] = {
        str(source.relative_to(tmp_path)): hashlib.sha256(source.read_bytes()).hexdigest()
    }
    selected = probe.target(spec)
    selected.parent.mkdir(parents=True)
    selected.write_bytes(b"owned harmless payload")
    spec["payload_sha256"] = hashlib.sha256(selected.read_bytes()).hexdigest()
    unrelated = selected.parent / "unrelated"
    unrelated.write_bytes(b"preserve")
    state = {"old_alive": False, "new_alive": True}
    monkeypatch.setattr(probe, "servers", lambda: [(101, 201)] if state["new_alive"] else [])
    monkeypatch.setattr(
        probe,
        "incarnation_exists",
        lambda i: state["old_alive"] if i[0] == 100 else state["new_alive"],
    )
    actual_metadata = probe.metadata

    def metadata(path):
        info = actual_metadata(path)
        # CIFS modes are a modeled boundary; real POSIX primitives remain pending.
        return SimpleNamespace(
            st_mode=0o100644,
            st_uid=0,
            st_nlink=1,
            st_size=info.st_size,
            st_dev=info.st_dev,
            st_ino=info.st_ino,
            st_ctime_ns=info.st_ctime_ns,
        )

    monkeypatch.setattr(probe, "metadata", metadata)
    completion = {
        "status": 202,
        "ok": True,
        "ready_incarnation": [101, 201],
        "ready_after_incarnation": True,
        "wan_ready": True,
        "protected_state_equal": True,
        "deployed_identity_equal": True,
    }
    return spec, completion, selected, unrelated, state


def test_known_completion_removes_only_selected_and_repeated_cleanup_is_noop(scenario):
    spec, completion, selected, unrelated, state = scenario
    assert probe.cleanup(spec, completion) == {"removed": True}
    assert not selected.exists() and unrelated.read_bytes() == b"preserve"
    assert state == {"old_alive": False, "new_alive": True}
    assert probe.cleanup(spec, completion) == {"removed": False}


@pytest.mark.parametrize(
    "fault",
    [
        "lost-response",
        "bad-response",
        "active-writer",
        "changed-argv",
        "old-response",
        "new-dead",
        "reboot",
        "barrier",
        "delta",
        "override",
        "payload",
        "symlink",
        "source",
    ],
)
def test_uncertainty_keeps_selected_file_and_unrelated_state(scenario, monkeypatch, fault):
    spec, completion, selected, unrelated, state = scenario
    if fault == "lost-response":
        completion = None
    elif fault == "bad-response":
        completion["status"] = 503
    elif fault in {"active-writer", "changed-argv"}:
        state["old_alive"] = True
    elif fault == "old-response":
        completion["ready_incarnation"] = [100, 200]
    elif fault == "new-dead":
        state["new_alive"] = False
    elif fault == "reboot":
        spec["boot"] = "other-boot"
    elif fault in {"barrier", "delta", "override"}:
        path = (
            probe.SYSTEM_ROOT
            / (
                {
                    "barrier": "tmp/ezui-uci-recovery.json",
                    "delta": "tmp/.uci/" + spec["package"],
                    "override": "var/run/uci/" + spec["package"],
                }[fault]
            )
        )
        path.parent.mkdir(parents=True)
        path.write_bytes(b"keep inspection evidence")
    elif fault == "payload":
        selected.write_bytes(b"unexpected bytes")
    elif fault == "source":
        spec["source_hashes"][next(iter(spec["source_hashes"]))] = "0" * 64
    elif fault == "symlink":
        actual = type(selected).is_symlink
        monkeypatch.setattr(
            type(selected), "is_symlink", lambda path: path == selected or actual(path)
        )
    with pytest.raises(probe.InspectionRequired):
        probe.cleanup(spec, completion)
    assert selected.exists() and unrelated.read_bytes() == b"preserve"


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), [], None])
def test_malformed_completion_never_allows_cleanup(scenario, value):
    spec, completion, selected, unrelated, state = scenario
    completion["status"] = value
    with pytest.raises(probe.InspectionRequired):
        probe.cleanup(spec, completion)
    assert selected.exists() and unrelated.read_bytes() == b"preserve"


def test_admission_refuses_preexisting_file_and_requires_original_identity(scenario, monkeypatch):
    spec, completion, selected, unrelated, state = scenario
    with pytest.raises(probe.InspectionRequired, match="pre-existing"):
        probe.admit(spec)
    selected.unlink()
    with pytest.raises(probe.InspectionRequired, match="original server"):
        probe.admit(spec)
    state["old_alive"] = True
    monkeypatch.setattr(probe, "servers", lambda: [(100, 200)])
    probe.admit(spec)
    assert not selected.exists() and unrelated.read_bytes() == b"preserve"


def test_changed_inode_during_cleanup_does_not_authorize_unlink(scenario, monkeypatch):
    spec, completion, selected, unrelated, state = scenario
    actual = probe.metadata
    calls = {"count": 0}

    def metadata(path):
        info = actual(path)
        calls["count"] += 1
        if calls["count"] >= 3:
            info.st_ino += 1
        return info

    monkeypatch.setattr(probe, "metadata", metadata)
    with pytest.raises(probe.InspectionRequired):
        probe.cleanup(spec, completion)
    assert selected.exists() and unrelated.read_bytes() == b"preserve"


def test_transport_boundary_is_independently_guarded(scenario, monkeypatch):
    from tests.browser.support import lab_router

    # Supply a local synthetic target; never require or trust developer lab configuration.
    monkeypatch.setenv("EZUI_ROUTER", "root@synthetic.invalid")
    monkeypatch.setenv("EZUI_LAB_SSH_COMMAND", "false")
    monkeypatch.delenv("EZUI_LAB_SSH_IDENTITY", raising=False)
    monkeypatch.setattr(lab_router, "_inspection_required", False)
    spec, completion, selected, unrelated, state = scenario
    with pytest.raises(unit_guard.UnitEffectError, match="process launch"):
        probe.remote("admit", spec)
    assert selected.exists() and unrelated.read_bytes() == b"preserve"


def test_unrelated_staged_state_refuses_cleanup_without_touching_it(scenario):
    spec, completion, selected, unrelated, state = scenario
    delta = probe.SYSTEM_ROOT / "tmp/.uci/other_config"
    delta.parent.mkdir(parents=True)
    delta.write_bytes(b"foreign pending change")
    with pytest.raises(probe.InspectionRequired):
        probe.cleanup(spec, completion)
    assert delta.read_bytes() == b"foreign pending change" and selected.exists()
    assert unrelated.read_bytes() == b"preserve"


def test_missing_leader_stat_does_not_hide_observable_thread_group(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "SYSTEM_ROOT", tmp_path)
    root = tmp_path / "proc/100/task/101"
    root.mkdir(parents=True)
    assert probe.incarnation_exists([100, 200]) is True
    root.rmdir()
    root.parent.rmdir()
    root.parent.parent.rmdir()
    assert probe.incarnation_exists([100, 200]) is False


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "extra-hook",
        "active-hook",
        "cron-hook",
        "stock-body",
        "repo-body",
        "mode",
        "owner",
        "release",
    ],
)
def test_reviewed_consumer_admission_preserves_unknown_or_changed_sources(
    tmp_path, monkeypatch, fault
):
    monkeypatch.setattr(probe, "SYSTEM_ROOT", tmp_path)
    monkeypatch.setattr(probe, "configured_extensions", lambda: {})
    hook = tmp_path / "etc/hotplug.d/iface/00-stock"
    hook.parent.mkdir(parents=True)
    hook.write_bytes(b"fixed named network handler")
    service = tmp_path / "etc/init.d/ezui"
    service.parent.mkdir(parents=True)
    service.write_bytes(b"repo service")
    (tmp_path / "etc/rc.d").mkdir()
    (tmp_path / "etc/crontabs").mkdir()
    release = tmp_path / "etc/openwrt_release"
    release.write_text("DISTRIB_RELEASE='25.12.5'\n")
    name = "/etc/hotplug.d/iface/00-stock"
    spec = {
        "consumers": {
            "release": "25.12.5",
            "directories": {"/etc/hotplug.d": [name]},
            "active_init_links": {},
            "cron_files": [],
            "configured_extensions": {},
            "dnsmasq_passive_inputs": {},
            "absent_sources": [],
            "files": {
                name: {"sha256": hashlib.sha256(hook.read_bytes()).hexdigest(), "mode": 0o644}
            },
        },
        "repo_hashes": {"/etc/init.d/ezui": hashlib.sha256(service.read_bytes()).hexdigest()},
    }

    def metadata(path):
        return SimpleNamespace(
            st_mode=0o100600 if fault == "mode" else (0o100755 if path == service else 0o100644),
            st_uid=123 if fault == "owner" else 0,
        )

    monkeypatch.setattr(probe, "metadata", metadata)
    if fault == "extra-hook":
        (hook.parent / "99-unknown").write_bytes(b"unknown consumer")
    elif fault == "active-hook":
        (tmp_path / "etc/rc.d/S99unknown").write_bytes(b"unknown active consumer")
    elif fault == "cron-hook":
        (tmp_path / "etc/crontabs/root").write_bytes(b"unknown cron entry")
    elif fault == "stock-body":
        hook.write_bytes(b"changed stock consumer")
    elif fault == "repo-body":
        service.write_bytes(b"changed repo service")
    elif fault == "release":
        release.write_text("DISTRIB_RELEASE='other'\n")
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    if fault is None:
        probe.verify_consumers(spec)
    else:
        with pytest.raises(probe.InspectionRequired):
            probe.verify_consumers(spec)
    assert before == {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


@pytest.mark.parametrize("outcome", ["known", "lost", "modified-init", "maintenance"])
def test_browser_fixture_preserves_unknown_create_and_only_cleans_known_completion(
    tmp_path, monkeypatch, outcome
):
    import copy
    from pathlib import Path

    from ezui.setup import with_debug_log
    from tests.browser import test_restore_archive as browser
    from tests.browser.support import lab_router
    from tests.browser.support.console import ConsoleErrorCollector

    monkeypatch.setattr(lab_router, "_active", True)
    monkeypatch.setattr(lab_router, "_inspection_required", False)
    monkeypatch.setattr(lab_router, "_INSPECTION_NOTE", tmp_path / "inspection-note")
    monkeypatch.setattr(lab_router, "_router", lambda: "owned-router")
    monkeypatch.setattr(lab_router, "protected_state", lambda: {"baseline": "preserve"})
    monkeypatch.setattr(browser, "_RESTORE_EVIDENCE", tmp_path / "evidence")
    # Only git's read boundary is replaced; the global process audit remains active.
    monkeypatch.setattr("subprocess.check_output", lambda *a, **kw: "ezui/core/restore.py\n")
    selected = tmp_path / "remote-owned-file"
    unrelated = tmp_path / "remote-unrelated"
    unrelated.write_bytes(b"preserve")
    installed_init = tmp_path / "installed-init"
    installed_init.write_text(with_debug_log(Path("packaging/ezui.init").read_text()))
    if outcome == "modified-init":
        installed_init.write_text(installed_init.read_text() + "# unrelated change\n")
    baseline = {
        "boot": "owned-boot",
        "incarnation": [100, 200],
        "selected": None,
        "maintenance": None,
        "state": {"files": {"unrelated": "preserve"}},
    }
    if outcome == "maintenance":
        baseline["maintenance"] = [stat.S_IFREG, 0o644, "owned-residue"]

    def remote(function, spec, completion=None):
        if (
            spec["repo_hashes"]["/etc/init.d/ezui"]
            != hashlib.sha256(installed_init.read_bytes()).hexdigest()
        ):
            raise probe.InspectionRequired("repo service source identity changed")
        if function == "inspect_saved":
            result = copy.deepcopy(baseline)
            result["selected"] = [1, 2] if selected.exists() else None
            return result
        if function == "admit":
            assert not selected.exists()
        elif function == "cleanup":
            assert completion["status"] == 202
            selected.unlink()

    monkeypatch.setattr(probe, "remote", remote)
    ezui = SimpleNamespace(
        config=SimpleNamespace(base_url="http://owned-router"), console=ConsoleErrorCollector()
    )
    fixture = browser.one_file_restore.__wrapped__(ezui)
    if outcome == "maintenance":
        with pytest.raises(pytest.exit.Exception):
            next(fixture)
        assert not selected.exists() and lab_router.inspection_required() and lab_router._active
        assert (tmp_path / "inspection-note").exists()
        assert unrelated.read_bytes() == b"preserve"
        return
    if outcome == "modified-init":
        with pytest.raises(pytest.exit.Exception):
            next(fixture)
        assert not selected.exists() and lab_router.inspection_required() and lab_router._active
        assert unrelated.read_bytes() == b"preserve"
        assert installed_init.read_text().endswith("# unrelated change\n")
        return
    state = next(fixture)
    selected.write_bytes(b"published owned package")
    state.attempted = True
    if outcome == "known":
        state.completion = {"status": 202}
        with pytest.raises(StopIteration):
            next(fixture)
        assert not selected.exists() and not lab_router.inspection_required()
        evidence = list((tmp_path / "evidence").glob("*.json"))
        assert len(evidence) == 1 and '"clean": true' in evidence[0].read_text()
    else:
        with pytest.raises(pytest.exit.Exception):
            next(fixture)
        assert selected.read_bytes() == b"published owned package"
        assert lab_router.inspection_required() and lab_router._active
        assert (tmp_path / "inspection-note").exists()
    assert unrelated.read_bytes() == b"preserve"


def test_extension_metadata_uses_actual_uhttpd_config_key_without_exposing_other_values(
    monkeypatch,
):
    from ezui.core import uci

    rows = {
        "uhttpd": {"main": {"config": "/etc/httpd.conf", "password": "do-not-return"}},
        "network": {"lan": {"proto": "static", "ipaddr": "not-returned"}},
        "dhcp": {},
        "firewall": {},
    }
    monkeypatch.setattr(uci, "show", lambda name: rows[name])
    result = probe.configured_extensions()
    assert result == {
        "uhttpd": {"main": {"config": "/etc/httpd.conf"}},
        "network": {"lan": {"proto": "static"}},
        "dhcp": {},
        "firewall": {},
    }
    assert rows["uhttpd"]["main"]["password"] == "do-not-return"


@pytest.mark.parametrize("fault", [None, "control", "path", "bytes", "line", "missing"])
def test_dns_admission_bounds_and_control_refusal_preserve_inputs(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(probe, "SYSTEM_ROOT", tmp_path)
    (tmp_path / "etc").mkdir()
    folder = tmp_path / "tmp/dnsmasq.owned.d"
    folder.mkdir(parents=True)
    config = tmp_path / "etc/dnsmasq.conf"
    config.write_bytes(b"# passive stock config\n")
    data = folder / "adb_list.overall"
    data.write_bytes(b"local=/owned.invalid/\naddress=/owned.invalid/#\n")
    expected = {
        "/etc/dnsmasq.conf": {"allowed_kinds": [], "optional": False},
        "/tmp/dnsmasq.owned.d/adb_list.overall": {
            "allowed_kinds": ["local", "address"],
            "optional": True,
        },
    }
    if fault == "control":
        data.write_bytes(b"local=/owned.invalid/\nconf-script=/unreviewed/command\n")
    elif fault == "path":
        (folder / "unknown.conf").write_bytes(b"local=/unknown.invalid/\n")
    elif fault == "bytes":
        monkeypatch.setattr(probe, "_SCAN_BYTES", 8)
    elif fault == "line":
        monkeypatch.setattr(probe, "_SCAN_LINE", 8)
    elif fault == "missing":
        config.unlink()
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    if fault is None:
        probe.verify_dns_inputs(expected)
        data.unlink()
        probe.verify_dns_inputs(expected)  # volatile passive cache absence is allowed
    else:
        with pytest.raises(probe.InspectionRequired):
            probe.verify_dns_inputs(expected)
        assert before == {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_policy_oracle_ignores_handles_counters_but_retains_enforcement():
    first = {
        "handle": 1,
        "expr": [{"counter": {"packets": 2, "bytes": 30}}, {"reject": {"type": "icmpx"}}],
    }
    later = {
        "handle": 999,
        "expr": [{"counter": {"packets": 90, "bytes": 3000}}, {"reject": {"type": "icmpx"}}],
    }
    assert probe._policy_shape(first) == probe._policy_shape(later)
    later["expr"][-1] = {"accept": None}
    assert probe._policy_shape(first) != probe._policy_shape(later)


def test_lab_process_oracle_accepts_owned_child_churn_but_detects_owner_replacement():
    owners = [
        (10, 1, 100, b"/bin/sh\x00/tmp/ezui-mock-ping\x00"),
        (20, 1, 200, b"udhcpc\x00-i\x00veth0\x00"),
        (30, 1, 300, b"unrelated-process\x00"),
    ]
    before = owners + [(11, 10, 110, b"sleep\x0030\x00")]
    later = owners + [
        (12, 10, 120, b"/bin/sh\x00"),
        (13, 12, 130, b"ping\x00"),
        (21, 20, 210, b"/usr/share/udhcpc/default.script\x00"),
    ]
    assert probe._namespace_processes(before) == probe._namespace_processes(later)
    replaced = [(99, 1, 999, owners[0][3]), *owners[1:]]
    assert probe._namespace_processes(before) != probe._namespace_processes(replaced)
    assert probe._namespace_processes(before) != probe._namespace_processes(owners[:-1])


def test_fixed_nft_adapter_normalizes_real_policy_without_production_runner(monkeypatch):
    import json

    state = {"handle": 1, "packets": 0, "verdict": "reject"}

    def boundary(argv, **kwargs):
        assert argv == ["nft", "-j", "list", "ruleset"]
        assert kwargs == {"check": True, "capture_output": True, "timeout": 10}
        body = {
            "nftables": [
                {
                    "chain": {
                        "family": "inet",
                        "table": "fw4",
                        "name": "forward",
                        "handle": state["handle"],
                    }
                },
                {
                    "rule": {
                        "family": "inet",
                        "table": "fw4",
                        "chain": "forward",
                        "handle": state["handle"],
                        "expr": [
                            {"counter": {"packets": state["packets"], "bytes": 100}},
                            {state["verdict"]: None},
                        ],
                    }
                },
            ]
        }
        return SimpleNamespace(stdout=json.dumps(body).encode())

    monkeypatch.setattr(probe.subprocess, "run", boundary)
    original = probe.firewall_policy()
    state.update(handle=999, packets=100)
    assert probe.firewall_policy() == original
    state["verdict"] = "accept"
    assert probe.firewall_policy() != original


@pytest.mark.parametrize(
    "failure", ["nonzero", "timeout", "permission", "io", "json", "shape", "size"]
)
def test_fixed_nft_adapter_fails_closed_with_safe_classification(monkeypatch, failure):
    import json

    causes = {
        "nonzero": probe.subprocess.CalledProcessError(2, ["nft"], stderr=b"private diagnostics"),
        "timeout": probe.subprocess.TimeoutExpired(["nft"], 10),
        "permission": PermissionError("private diagnostics"),
        "io": OSError("private diagnostics"),
    }

    def boundary(*args, **kwargs):
        if failure in causes:
            raise causes[failure]
        return SimpleNamespace(
            stdout={
                "json": b"not json",
                "shape": json.dumps([]).encode(),
                "size": b"x" * (8 * 1024 * 1024 + 1),
            }[failure]
        )

    monkeypatch.setattr(probe.subprocess, "run", boundary)
    with pytest.raises(probe.InspectionRequired) as caught:
        probe.firewall_policy()
    assert "private diagnostics" not in str(caught.value)
    if failure in causes:
        assert caught.value.__cause__ is causes[failure]


def test_nft_adapter_without_fake_is_stopped_by_offline_effect_guard():
    assert unit_guard.enabled
    with pytest.raises(unit_guard.UnitEffectError):
        probe.firewall_policy()


def test_maintenance_state_hashes_only_a_regular_record(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "SYSTEM_ROOT", tmp_path)
    assert probe.maintenance_state() is None
    path = tmp_path / "tmp/ezui-maintenance.json"
    path.parent.mkdir()
    path.write_text("pending")
    info = path.lstat()
    assert probe.maintenance_state() == [
        stat.S_IFMT(info.st_mode),
        stat.S_IMODE(info.st_mode),
        hashlib.sha256(b"pending").hexdigest(),
    ]
    path.write_text("failed")
    assert probe.maintenance_state()[2] == hashlib.sha256(b"failed").hexdigest()


def test_maintenance_state_treats_a_linked_record_as_uncertain(tmp_path, monkeypatch):
    monkeypatch.setattr(probe, "SYSTEM_ROOT", tmp_path)
    path = tmp_path / "tmp/ezui-maintenance.json"
    path.parent.mkdir()
    target = tmp_path / "target"
    target.write_text("record")
    try:
        path.symlink_to(target)
    except OSError:
        # The shared workspace may not support symlinks; prove the lstat branch.
        info = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777)
        original_is_symlink = type(path).is_symlink
        original_lstat = type(path).lstat
        monkeypatch.setattr(
            type(path),
            "is_symlink",
            lambda candidate: candidate == path or original_is_symlink(candidate),
        )
        monkeypatch.setattr(
            type(path),
            "lstat",
            lambda candidate: info if candidate == path else original_lstat(candidate),
        )
    result = probe.maintenance_state()
    assert result is not None
    assert stat.S_ISLNK(result[0]) and result[2] is None


@pytest.mark.parametrize(
    "kind",
    [
        "clean",
        "nonempty",
        "orphan",
        "selected",
        "override",
        "cli-pending",
        "cli-failure",
        "unsafe",
        "symlink",
    ],
)
def test_empty_delta_placeholder_requires_safe_config_and_actual_clean_changes(
    scenario, monkeypatch, kind
):
    spec, completion, selected, unrelated, state = scenario
    config = probe.SYSTEM_ROOT / "etc/config/system"
    config.write_bytes(b"authoritative state")
    delta = probe.SYSTEM_ROOT / "tmp/.uci/system"
    if kind == "selected":
        delta = delta.with_name(spec["package"])
    if kind == "override":
        delta = probe.SYSTEM_ROOT / "var/run/uci/system"
    delta.parent.mkdir(parents=True)
    delta.write_bytes(b"pending change" if kind == "nonempty" else b"")
    if kind == "orphan":
        config.unlink()

    if kind == "unsafe":
        actual = probe.metadata

        def unsafe_metadata(path):
            info = actual(path)
            if path == delta:
                info.st_mode |= 0o022
            return info

        monkeypatch.setattr(probe, "metadata", unsafe_metadata)
    elif kind == "symlink":
        actual_link = type(delta).is_symlink
        monkeypatch.setattr(
            type(delta), "is_symlink", lambda path: path == delta or actual_link(path)
        )

    def changes(name):
        if kind == "cli-failure":
            raise probe.InspectionRequired("UCI saved-state inspection failed")
        return "system.pending=value" if kind == "cli-pending" else ""

    monkeypatch.setattr(probe, "uci_changes", changes)
    before = delta.read_bytes()
    if kind == "clean":
        assert probe.cleanup(spec, completion) == {"removed": True}
        assert not selected.exists() and config.read_bytes() == b"authoritative state"
    else:
        with pytest.raises(probe.InspectionRequired):
            probe.cleanup(spec, completion)
        assert selected.exists()
    assert delta.read_bytes() == before and unrelated.read_bytes() == b"preserve"
