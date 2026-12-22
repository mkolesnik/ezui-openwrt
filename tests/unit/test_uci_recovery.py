import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from ezui.core import uci
from ezui.core.run import CommandError


@pytest.fixture
def owned_uci(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    directory = tmp_path / "etc/config"
    directory.mkdir(parents=True)
    staged = {}
    failing_revert = set()

    def cli(argv, **kwargs):
        command, config = argv[1:3]
        if command == "-X" and config == "show":
            return ""
        if command == "changes":
            if not (directory / config).exists():
                raise CommandError("uci", 1, "uci: Entry not found\n")
            return staged.get(config, "")
        if command == "revert":
            if config in failing_revert:
                raise CommandError("uci", 1, "revert failed")
            if not (directory / config).exists():
                raise CommandError("uci", 1, "uci: Entry not found\n")
            staged.pop(config, None)
            return ""
        raise AssertionError(argv)

    monkeypatch.setattr(uci, "run", cli)
    original = uci.tempfile.mkdtemp
    monkeypatch.setattr(uci.tempfile, "mkdtemp", lambda **kwargs: original(dir=tmp_path, **kwargs))
    return directory, staged, failing_revert


def test_rollback_restores_present_and_absent_files_and_staged_state(owned_uci):
    directory, staged, _ = owned_uci
    old = directory / "old"
    old.write_text("original")
    old.chmod(0o660)
    old_mode = old.stat().st_mode
    primary = ValueError("partial commit failed")
    with pytest.raises(ValueError) as error:
        with uci.transaction(["old", "new"]):
            old.write_text("committed change")
            (directory / "new").write_text("new committed config")
            staged["old"] = "leftover delta"
            staged["new"] = "leftover delta"
            raise primary
    assert error.value is primary
    assert old.read_text() == "original"
    assert old.stat().st_mode == old_mode
    assert not (directory / "new").exists()
    assert staged == {}


def test_external_staged_changes_are_not_consumed(owned_uci):
    directory, staged, _ = owned_uci
    (directory / "old").write_text("original")
    staged["old"] = "external uncommitted value"
    with pytest.raises(uci.ConflictError, match="pending external"):
        with uci.transaction(["old"]):
            (directory / "old").write_text("must not run")
    assert (directory / "old").read_text() == "original"
    assert staged == {"old": "external uncommitted value"}


def test_foreign_thread_cannot_write_under_other_threads_lock(owned_uci):
    directory, _, _ = owned_uci
    with uci.transaction(["owned"]):
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(uci.set_option, "owned", "section", "option", "value")
            with pytest.raises(RuntimeError, match="inside transaction"):
                job.result(timeout=5)
        with pytest.raises(RuntimeError, match="Nested"):
            with uci.transaction(["owned"]):
                pytest.fail("nested transaction entered")
    assert not (directory / "owned").exists()


def test_recovery_outcome_uses_known_files_and_successful_commits(tmp_path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    directory = tmp_path / "etc/config"
    directory.mkdir(parents=True)
    target = directory / "system"
    target.write_text("old")
    backup = tmp_path / "system.backup"
    backup.write_text("old")
    backups = {"system": backup}

    assert uci._recovery_outcome(backups, set(), set()) == (False, False)
    target.write_text("new")
    assert uci._recovery_outcome(backups, set(), set()) == (False, True)
    assert uci._recovery_outcome(backups, {"system"}, set()) == (True, False)
    target.write_text("old")
    assert uci._recovery_outcome(backups, {"system"}, set()) == (False, False)
    target.unlink()
    assert uci._recovery_outcome(backups, {"system"}, set()) == (False, True)

    other = directory / "dropbear"
    other.write_text("other")
    other_backup = tmp_path / "dropbear.backup"
    other_backup.write_text("other")
    mixed = {"system": backup, "dropbear": other_backup}
    target.write_text("new")
    other.write_text("changed")
    assert uci._recovery_outcome(mixed, {"system"}, set()) == (True, True)

    original = Path.read_bytes

    def unreadable(path):
        if path == target:
            raise OSError("unreadable target")
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", unreadable)
    assert uci._recovery_outcome(backups, {"system"}, set()) == (False, True)
    assert uci._recovery_outcome(backups, {"system"}, {"system"}) == (False, True)


def test_damaged_rollback_after_commit_is_uncertain(owned_uci, monkeypatch):
    directory, _staged, _ = owned_uci
    target = directory / "a"
    target.write_text("old")
    damage = {"on": False}
    original = uci.shutil.copy2

    def copy(source, destination):
        if damage["on"]:
            Path(destination).write_text("")
            raise OSError("truncated")
        return original(source, destination)

    monkeypatch.setattr(uci.shutil, "copy2", copy)
    real_run = uci.run

    def run(argv, **kwargs):
        if argv[1:3] == ["commit", "a"]:
            return ""
        return real_run(argv, **kwargs)

    monkeypatch.setattr(uci, "run", run)
    with pytest.raises(uci.RecoveryError) as error:
        with uci.transaction(["a"]):
            target.write_text("new")
            uci.commit("a")
            damage["on"] = True
            raise ValueError("apply failed")

    assert error.value.saved is False
    assert error.value.recovery_uncertain is True
    assert target.read_text() == ""


def test_incomplete_recovery_attempts_other_files_and_retains_evidence(owned_uci, monkeypatch):
    directory, staged, failing = owned_uci
    for name in ("a", "b"):
        (directory / name).write_text("original " + name)
    copy = uci.shutil.copy2

    def restore(source, destination):
        if destination == directory / "a":
            raise OSError("restore a failed")
        return copy(source, destination)

    primary = ValueError("apply failed")
    with pytest.raises(uci.RecoveryError) as error:
        with uci.transaction(["a", "b"]):
            monkeypatch.setattr(uci.shutil, "copy2", restore)
            for name in ("a", "b"):
                (directory / name).write_text("changed!!!")
                staged[name] = "delta"
            failing.add("a")
            raise primary
    assert error.value.__cause__ is primary
    assert error.value.saved is False
    assert (directory / "a").read_text() == "changed!!!"
    assert (directory / "b").read_text() == "original b"
    assert staged == {"a": "delta"}
    assert len(error.value.recovery_errors) == 2
    backup = error.value.backup
    assert (backup / "a").read_text() == "original a"
    assert (backup / "b").read_text() == "original b"
    # Recovery evidence is usable, not an existence-only claim.
    copy(backup / "a", directory / "a")
    failing.clear()
    uci.run(["uci", "revert", "a"])
    assert staged == {}
    assert (directory / "a").read_text() == "original a"
    shutil.rmtree(backup)


def test_absent_configuration_with_foreign_delta_is_refused_without_loss(owned_uci):
    directory, _staged, _ = owned_uci
    delta = directory.parents[1] / "tmp/.uci/absent"
    delta.parent.mkdir(parents=True)
    delta.write_text("absent.external='foreign'\n")
    before = delta.read_bytes()
    with pytest.raises(uci.ConflictError, match="pending external"):
        with uci.transaction(["absent"]):
            pytest.fail("orphan delta was accepted")
    assert not (directory / "absent").exists()
    assert delta.read_bytes() == before


def test_active_override_is_refused_without_mutating_primary_override_or_deltas(owned_uci):
    directory, staged, _ = owned_uci
    (directory / "owned").write_text("primary")
    override = directory.parents[1] / "var/run/uci/owned"
    override.parent.mkdir(parents=True)
    override.write_text("foreign override")
    staged["owned"] = "foreign delta"
    with pytest.raises(uci.ConflictError, match="active override"):
        with uci.transaction(["owned"]):
            pytest.fail("active override was accepted")
    assert (directory / "owned").read_text() == "primary"
    assert override.read_text() == "foreign override"
    assert staged == {"owned": "foreign delta"}


@pytest.mark.parametrize(
    "code,stderr,present",
    [
        (1, "uci: Permission denied", False),
        (1, "uci: Entry not found", True),
        (124, "timeout", False),
        (127, "not found", False),
    ],
)
def test_missing_probe_never_swallows_operational_failure(
    owned_uci, monkeypatch, code, stderr, present
):
    from ezui.core.application import ApplicationError

    directory, staged, _ = owned_uci
    if present:
        (directory / "owned").write_text("original")
    failure = CommandError("uci", code, stderr)

    def unavailable(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(uci, "run", unavailable)
    with pytest.raises(ApplicationError) as error:
        with uci.transaction(["owned"]):
            pytest.fail("operational failure was accepted as absence")
    assert error.value.saved is False and error.value.__cause__ is failure
    assert (directory / "owned").exists() is present and staged == {}


@pytest.mark.parametrize("scope", ["network", "firewall", "general", "time", "restored", "adblock"])
@pytest.mark.parametrize("foreign", ["staged", "override"])
def test_fixed_application_refuses_foreign_state_before_runtime_or_derived_write(
    owned_uci, monkeypatch, scope, foreign
):
    from ezui import paths
    from ezui.core import adblock, application, pending, settings

    directory, staged, _ = owned_uci
    config = {"general": "dropbear", "time": "system", "restored": "dhcp"}.get(scope, scope)
    target = directory / config
    target.write_text("authoritative committed bytes")
    timezone = paths.p("/etc/TZ")
    timezone.write_text("original timezone")
    if scope == "adblock":
        adblock._register_restart()
    if foreign == "staged":
        staged[config] = "foreign staged bytes"
    else:
        override = paths.p("/var/run/uci") / config
        override.parent.mkdir(parents=True)
        override.write_text("foreign override bytes")
    runtime = {"applied": False}

    def service(*args, **kwargs):
        runtime["applied"] = True
        return ""

    monkeypatch.setattr(application, "run", service)
    monkeypatch.setattr(adblock, "_restart_and_wait", service)
    actions = {
        "network": lambda: pending.apply_current(["network", "dhcp", "firewall"]),
        "firewall": lambda: pending.apply_current(["firewall"]),
        "general": settings.apply_general,
        "time": settings.apply_time,
        "restored": settings.apply_restored,
    }
    if scope == "adblock":
        adblock.restart()
        assert adblock.application_status()["state"] == "failed"
        assert not adblock.restarting()
    else:
        with pytest.raises(application.ApplicationError) as failure:
            actions[scope]()
        assert failure.value.saved is False
    assert runtime == {"applied": False}
    assert target.read_text() == "authoritative committed bytes"
    assert timezone.read_text() == "original timezone"
    if foreign == "staged":
        assert staged[config] == "foreign staged bytes"
    else:
        assert override.read_text() == "foreign override bytes"


@pytest.mark.parametrize("phase", ["foreign", "compile", "runtime", "recovery", "incomplete"])
def test_parental_firewall_transaction_validates_before_commit(owned_uci, monkeypatch, phase):
    from ezui.core import parental
    from ezui.core.application import ApplicationError
    from ezui.core.firewall import transaction

    directory, staged, failing_revert = owned_uci
    target = directory / "firewall"
    target.write_text("original generated policy")
    runtime = {"policy": "original generated policy", "snapshots": []}
    order = []
    reloads = {"count": 0}
    if phase == "foreign":
        staged["firewall"] = "foreign delta"
    if phase == "incomplete":
        failing_revert.add("firewall")
    from ezui.core.files import write_atomic

    monkeypatch.setattr("ezui.core.uci.commit", lambda *args: order.append("commit"))

    def service(argv, **kwargs):
        if argv == ["fw4", "check"]:
            order.append("check")
            if phase == "compile":
                raise CommandError("fw4", 1, "invalid generated policy")
            return ""
        assert argv == ["/etc/init.d/firewall", "reload"]
        order.append("reload")
        reloads["count"] += 1
        runtime["snapshots"].append(target.read_text())
        if phase == "recovery" and reloads["count"] == 2:
            raise CommandError("firewall", 1, "recovery reload failed")
        if phase in {"runtime", "recovery", "incomplete"} and reloads["count"] == 1:
            runtime["policy"] = target.read_text()
            raise CommandError("firewall", 1, "reload failed")
        runtime["policy"] = target.read_text()
        return ""

    monkeypatch.setattr(transaction, "run", service)
    with pytest.raises((ApplicationError, uci.ConflictError)) as error:
        with parental.firewall_transaction():
            write_atomic(target, "new policy")
    assert target.read_text() == "original generated policy"
    if phase == "foreign":
        assert order == []
        assert runtime == {"policy": "original generated policy", "snapshots": []}
    elif phase == "compile":
        assert order == ["check"]
        assert runtime == {"policy": "original generated policy", "snapshots": []}
    elif phase == "runtime":
        assert order == ["check", "commit", "reload", "check", "reload"]
        assert runtime == {
            "policy": "original generated policy",
            "snapshots": ["new policy", "original generated policy"],
        }
    elif phase == "recovery":
        assert error.value.recovery_incomplete
        assert "could not be restored" in str(error.value)
        assert order == ["check", "commit", "reload", "check", "reload"]
        assert runtime == {
            "policy": "new policy",
            "snapshots": ["new policy", "original generated policy"],
        }
        assert not uci.recovery_marker().exists()
    else:
        assert error.value.recovery_incomplete
        assert order == ["check", "commit", "reload"]
        assert runtime == {
            "policy": "new policy",
            "snapshots": ["new policy"],
        }
        assert uci.recovery_marker().exists()
        shutil.rmtree(error.value.backup)


def test_adblock_service_wait_does_not_hold_uci_ownership(owned_uci, monkeypatch):
    import threading

    from ezui.core import adblock

    entered = threading.Event()
    release = threading.Event()

    def service():
        entered.set()
        assert release.wait(5)

    monkeypatch.setattr(adblock, "_restart_and_wait", service)
    adblock._register_restart()
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(adblock.restart)
        try:
            assert entered.wait(5)
            assert adblock.application_status()["state"] == "pending"
            with uci.application_guard(["system"]):
                assert not worker.done()
        finally:
            release.set()
        worker.result(timeout=5)
    assert adblock.application_status()["state"] == "success"


def test_incomplete_recovery_blocks_ticks_fixed_apply_and_fresh_module_until_inspected(
    owned_uci, monkeypatch
):
    import importlib.util
    import json

    from ezui.core import parental, pending
    from ezui.core.application import ApplicationError
    from ezui.core.files import write_atomic
    from ezui.core.firewall import transaction

    directory, staged, failing_revert = owned_uci
    target = directory / "firewall"
    target.write_text("working saved baseline")
    failing_revert.add("firewall")
    with pytest.raises(uci.RecoveryError) as caught:
        with uci.transaction(["firewall"]):
            write_atomic(target, "failed new configuration")
            staged["firewall"] = "unresolved delta"
            raise ValueError("primary failure")
    backup = caught.value.backup
    marker = uci.recovery_marker()
    evidence = marker.read_bytes()
    assert json.loads(evidence) == {"configs": ["firewall"], "backup": str(backup)}
    monkeypatch.setattr("ezui.core.leases.read_leases", lambda: [])
    kid = parental.Child.new("Barrier")
    kid.devices = [parental.Device(label="Owned", match="mac", mac="02:00:00:00:00:01")]
    parental.control.children[kid.id] = kid
    for action in (
        parental.control.save_all,
        lambda: pending.apply_current(["firewall"]),
        lambda: pending.apply_current(["system"]),
    ):
        with pytest.raises((ApplicationError, parental.PolicyApplyError)) as failure:
            action()
        assert failure.value.recovery_incomplete
        assert marker.read_bytes() == evidence
        assert (backup / "firewall").read_text() == "working saved baseline"
    # A new module has no previous owner/flag memory, like a restarted process.
    spec = importlib.util.spec_from_file_location("fresh_uci", uci.__file__)
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    with pytest.raises(ApplicationError) as failure:
        with fresh.application_guard(["unrelated"], applying=True):
            pytest.fail("durable barrier disappeared after process-state reset")
    assert failure.value.recovery_incomplete and marker.read_bytes() == evidence
    # Deliberate operator recovery: restore retained bytes, clear verified own
    # delta, then remove the exact marker. No HTTP reset or automatic clearing.
    shutil.copy2(backup / "firewall", target)
    staged.clear()
    failing_revert.clear()
    marker.unlink()
    runtime = {"policy": "uncertain"}
    monkeypatch.setattr(
        parental,
        "_replace_sections",
        lambda *args, **kwargs: write_atomic(target, "reconciled"),
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda *args: None)

    def service(argv, **kwargs):
        if argv == ["/etc/init.d/firewall", "reload"]:
            runtime["policy"] = target.read_text()
        return ""

    monkeypatch.setattr(transaction, "run", service)
    parental.control.save_all()
    assert runtime == {"policy": "reconciled"}
    shutil.rmtree(backup)


def test_marker_publication_failure_retains_in_process_inspection_barrier(owned_uci, monkeypatch):
    from ezui.core import files
    from ezui.core.application import ApplicationError

    directory, _, failing_revert = owned_uci
    (directory / "firewall").write_text("original")
    failing_revert.add("firewall")
    monkeypatch.setattr(uci, "_UNPUBLISHED_RECOVERY", None)
    publication = PermissionError("marker cannot be written")

    def fail(*args, **kwargs):
        raise publication

    monkeypatch.setattr(files, "write_atomic", fail)
    with pytest.raises(uci.RecoveryError) as caught:
        with uci.transaction(["firewall"]):
            raise ValueError("primary")
    assert publication in caught.value.recovery_errors
    assert not uci.recovery_marker().exists()
    with pytest.raises(ApplicationError) as blocked:
        with uci.application_guard(["system"], applying=True):
            pytest.fail("unpublished inspection barrier lost")
    assert blocked.value.recovery_incomplete
    assert any("durability unavailable" in note for note in caught.value.__notes__)
    shutil.rmtree(caught.value.backup)


@pytest.mark.parametrize("phase", ["revert_io", "diagnostic_io"])
def test_operational_recovery_failure_retains_all_evidence_and_attempts_all_configs(
    owned_uci, monkeypatch, phase
):
    import json
    from pathlib import Path

    directory, staged, _ = owned_uci
    (directory / "old").write_text("original committed bytes")
    original_run = uci.run
    attempts = []
    fault = PermissionError("owned recovery IO")

    def command(argv, **kwargs):
        if argv[1] == "revert":
            attempts.append(argv[2])
            if phase == "revert_io" and argv[2] == "old":
                raise fault
        return original_run(argv, **kwargs)

    monkeypatch.setattr(uci, "run", command)
    original_stat = Path.stat
    state = {"recovering": False}
    delta = directory.parents[1] / "tmp/.uci/missing"

    def stat(path, *args, **kwargs):
        if phase == "diagnostic_io" and state["recovering"] and path == delta:
            raise fault
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    primary = ValueError("partial commit trigger")
    with pytest.raises(uci.RecoveryError) as caught:
        with uci.transaction(["old", "new", "missing"]):
            from ezui.core.files import write_atomic

            write_atomic(directory / "old", "partly committed")
            (directory / "new").write_text("new committed file")
            staged.update(old="delta", new="delta")
            state["recovering"] = True
            raise primary
    failure = caught.value
    assert failure.__cause__ is primary and fault in failure.recovery_errors
    assert attempts == ["old", "new", "missing"]
    assert (directory / "old").read_text() == "original committed bytes"
    assert not (directory / "new").exists() and not (directory / "missing").exists()
    assert "new" not in staged
    assert (failure.backup / "old").read_text() == "original committed bytes"
    assert json.loads(uci.recovery_marker().read_text())["backup"] == str(failure.backup)
    assert uci.recovery_required()
    shutil.rmtree(failure.backup)


def test_success_backup_cleanup_failure_is_nonfatal_and_required_apply_continues(
    owned_uci, monkeypatch, caplog
):
    from ezui.core import application, pending
    from ezui.core.files import write_atomic

    directory, _, _ = owned_uci
    target = directory / "network"
    target.write_text("old committed")
    runtime = {"network": "old runtime"}
    original_cleanup = uci.shutil.rmtree
    leftovers = []

    def failed_cleanup(path, *args, **kwargs):
        leftovers.append(path)
        raise PermissionError("SECRET diagnostic")

    def apply(argv, **kwargs):
        runtime["network"] = target.read_text()
        return ""

    monkeypatch.setattr(application, "run", apply)
    monkeypatch.setattr(uci.shutil, "rmtree", failed_cleanup)
    try:
        pending.commit_now(["network"], lambda: write_atomic(target, "new committed"))
        assert target.read_text() == "new committed" and runtime == {"network": "new committed"}
        assert len(leftovers) == 1 and (leftovers[0] / "network").read_text() == "old committed"
        assert not uci.recovery_required()
        with uci.application_guard(["network"]):
            assert not uci._OWNER.active
        assert str(leftovers[0]) in caplog.text and "PermissionError" in caplog.text
        assert "SECRET" not in caplog.text
    finally:
        for path in leftovers:
            original_cleanup(path)


@pytest.mark.parametrize("phase", ["marker", "override", "delta", "runner_permission", "runner_io"])
def test_complete_guard_inspection_translates_io_without_catching_yielded_body(
    owned_uci, monkeypatch, phase
):
    from pathlib import Path

    from ezui.core.application import ApplicationError

    directory, _, _ = owned_uci
    fault = PermissionError("private inspection") if phase != "runner_io" else OSError("private IO")
    original_stat = Path.stat
    paths = {
        "marker": uci.recovery_marker(),
        "override": directory.parents[1] / "var/run/uci/missing",
        "delta": directory.parents[1] / "tmp/.uci/missing",
    }
    original_run = uci.run

    def command(argv, **kwargs):
        if phase.startswith("runner"):
            raise fault
        return original_run(argv, **kwargs)

    def stat(path, *args, **kwargs):
        if path == paths.get(phase):
            raise fault
        return original_stat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(uci, "run", command)
        patch.setattr(Path, "stat", stat)
        with pytest.raises(ApplicationError) as caught:
            with uci.application_guard(["missing"], applying=True):
                pytest.fail("inspection failed but body ran")
        assert caught.value.saved is False and caught.value.__cause__ is fault
        assert "private" not in str(caught.value)
    body_fault = PermissionError("yielded operation")
    with pytest.raises(PermissionError) as caught:
        with uci.application_guard(["missing"], applying=True):
            raise body_fault
    assert caught.value is body_fault


@pytest.mark.parametrize(
    "fault", [PermissionError("private allocation"), OSError(28, "private ENOSPC")]
)
def test_backup_allocation_failure_is_precommit_and_releases_ownership(
    owned_uci, monkeypatch, fault
):
    from ezui.core.application import ApplicationError

    directory, staged, _ = owned_uci
    target = directory / "old"
    target.write_text("authoritative")
    before = {path.name: path.read_bytes() for path in directory.iterdir()}

    def allocation(**kwargs):
        raise fault

    with monkeypatch.context() as patch:
        patch.setattr(uci.tempfile, "mkdtemp", allocation)
        with pytest.raises(ApplicationError) as caught:
            with uci.transaction(["old"]):
                target.write_text("must never run")
        assert caught.value.saved is False and caught.value.__cause__ is fault
        assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
        assert staged == {} and not uci.recovery_required()
    with uci.transaction(["old"]):
        target.write_text("retry succeeded")
    assert target.read_text() == "retry succeeded" and not uci.recovery_required()
