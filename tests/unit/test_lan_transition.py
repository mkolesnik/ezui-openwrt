"""LAN protocol boundaries use isolated files, clocks, UCI and service substitutes."""

import hashlib
import json
import logging
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from ezui.core import lan_transition as lan
from ezui.core.application import ApplicationError


@pytest.fixture
def record(monkeypatch):
    monkeypatch.setattr(lan, "now", lambda: 100.0)
    monkeypatch.setattr(lan, "boot_id", lambda: "test-boot")
    value = lan.Transition(
        id="a" * 32,
        state="awaiting",
        boot="test-boot",
        prepared_at=90,
        activated_at=100,
        deadline=160,
        old_ip="10.20.0.1",
        new_ip="10.20.0.2",
        old_prefix=24,
        new_prefix=24,
        port=80,
        origin="http://old-router",
        owner="owner",
        proof="proof-secret",
        capability="capability-secret",
        edits=[],
    )
    lan._publish(value)
    return value


@pytest.fixture
def stable_metadata(monkeypatch):
    """Supply stable metadata; the workspace filesystem refreshes metadata asynchronously."""
    actual = lan._regular_metadata
    overrides = {}

    def metadata(path):
        value = actual(path)
        if value is not None:
            value.update(mode=0o640, uid=0, gid=0)
            value.update(overrides.get(path, {}))
        return value

    monkeypatch.setattr(lan, "_regular_metadata", metadata)
    return overrides


def _build_journal(record, configs=("network",), *, before=True, candidate=True, manifest=True):
    root = lan.journal_path(record.id)
    root.mkdir(mode=0o700, parents=True)
    for area in ("before", "candidate", "override", "delta"):
        (root / area).mkdir(mode=0o700)
    entries = []
    for config in configs:
        if before:
            (root / "before" / config).write_bytes(f"{config}-before\n".encode())
        if candidate:
            (root / "candidate" / config).write_bytes(f"{config}-candidate\n".encode())
        (root / "delta" / config).write_bytes(b"")
        entries.append(
            lan.JournalEntry(
                config=config,
                before_present=before,
                candidate_present=candidate,
            )
        )
    if manifest:
        (root / "manifest.json").write_text(
            json.dumps({"version": 1, "change": record.id, "entries": []})
        )
    record.journal = entries
    lan._publish(record)
    return root


@pytest.mark.parametrize("elapsed,allowed", [(59, True), (60, False), (61, False)])
def test_confirmation_has_exact_deadline(record, monkeypatch, elapsed, allowed):
    monkeypatch.setattr(lan, "now", lambda: 100.0 + elapsed)
    if allowed:
        result = lan.confirm(record.id, record.capability, record.origin, record.new_ip)
        assert result["state"] == "confirmed"
        assert lan.read().deadline == 160
    else:
        with pytest.raises(ValueError, match="window has ended"):
            lan.confirm(record.id, record.capability, record.origin, record.new_ip)
        assert lan.read().state == "awaiting"


def test_old_destination_and_wrong_capability_cannot_confirm(record):
    with pytest.raises(PermissionError, match="new LAN"):
        lan.confirm(record.id, record.capability, record.origin, record.old_ip)
    with pytest.raises(PermissionError, match="authorization"):
        lan.confirm(record.id, "wrong", record.origin, record.new_ip)
    with pytest.raises(PermissionError, match="authorization"):
        lan.confirm(record.id, record.capability, "http://other", record.new_ip)
    assert lan.read().state == "awaiting"


def test_probe_is_destination_scoped_and_never_confirms(record):
    with pytest.raises(ValueError):
        lan.probe(record.id, record.origin, record.old_ip)
    result = lan.probe(record.id, record.origin, record.new_ip)
    assert result == {
        "id": record.id,
        "address": record.new_ip,
        "proof": record.proof,
        "state": "awaiting",
    }
    assert lan.read().state == "awaiting"


def test_duplicate_confirmation_is_idempotent_after_expiry(record, monkeypatch):
    lan.confirm(record.id, record.capability, record.origin, record.new_ip)
    monkeypatch.setattr(lan, "now", lambda: 170.0)
    assert (
        lan.confirm(record.id, record.capability, record.origin, record.new_ip)["state"]
        == "confirmed"
    )
    assert lan.read().deadline == 160


def test_status_does_not_take_operation_gate_or_confirm(record, monkeypatch):
    monkeypatch.setattr(lan, "operation", lambda *_a, **_k: pytest.fail("long gate acquired"))
    assert lan.status(record.id, record.capability, record.origin)["state"] == "awaiting"
    assert lan.read().state == "awaiting"


@pytest.mark.parametrize(
    "state,boot,current,restored",
    [
        ("awaiting", "test-boot", 159, False),
        ("awaiting", "test-boot", 160, True),
        ("awaiting", "another-boot", 110, True),
        ("applying", "test-boot", 110, True),
        ("rolling_back", "test-boot", 110, True),
    ],
    ids=["same-boot-restart", "expiry", "reboot", "abandoned-apply", "interrupted-restore"],
)
def test_worker_restart_never_extends_window(record, monkeypatch, state, boot, current, restored):
    record.state = state
    record.boot = boot
    lan._publish(record)
    monkeypatch.setattr(lan, "now", lambda: float(current))
    outcomes = []
    monkeypatch.setattr(lan, "_restore", lambda value: outcomes.append(value.state))
    lan.step("new-worker")
    assert outcomes == (["rolling_back"] if restored else [])
    assert lan.read().deadline == 160


def test_confirmed_transition_cannot_be_rolled_back_by_late_worker(record, monkeypatch):
    lan.confirm(record.id, record.capability, record.origin, record.new_ip)
    monkeypatch.setattr(lan, "now", lambda: 170.0)
    monkeypatch.setattr(lan, "_restore", lambda _value: pytest.fail("confirmed rollback"))
    lan.step("different-generation")
    assert lan.read().state == "confirmed"


def test_corrupt_record_retains_barrier_and_bytes(tmp_path):
    path = lan.record_path()
    path.parent.mkdir(parents=True)
    path.write_text('{"version":99}')
    with pytest.raises(lan.TransitionError) as caught:
        with lan.operation(["network"]):
            pytest.fail("unsafe mutation")
    assert caught.value.recovery_incomplete is True
    assert path.read_text() == '{"version":99}'


def test_operation_blocks_affected_work_but_not_unrelated_work(record):
    with pytest.raises(lan.TransitionError, match="pending"):
        with lan.operation(["firewall"]):
            pytest.fail("overlapping mutation")
    with lan.operation(["system"]):
        assert lan.read().state == "awaiting"


def test_scoped_delta_omits_unchanged_fields():
    before = {
        "network": {"lan": {".type": "interface", "ipaddr": "10.20.0.1", "extra": "keep"}},
        "dhcp": {},
        "firewall": {},
    }
    after = json.loads(json.dumps(before))
    after["network"]["lan"]["ipaddr"] = "10.20.0.2"
    edits = lan.edits_between(before, after)
    assert [edit.model_dump() for edit in edits] == [
        {
            "config": "network",
            "section": "lan",
            "option": "ipaddr",
            "before": "10.20.0.1",
            "after": "10.20.0.2",
            "index": 0,
        }
    ]
    after["firewall"]["ezui_lab_22"] = {".type": "redirect"}
    edits = lan.edits_between(before, after)
    assert any(edit.config == "firewall" and edit.section == "ezui_lab_22" for edit in edits)


def test_candidate_semantics_allow_native_anonymous_name_drift_but_keep_order():
    expected = {
        "named": {".type": "host", "name": "fixed"},
        "cfg001": {".type": "host", "marker": "one"},
        "cfg002": {".type": "host", "marker": "two"},
    }
    renamed = {
        "named": {".type": "host", "name": "fixed"},
        "cfgabc": {".type": "host", "marker": "one"},
        "cfgdef": {".type": "host", "marker": "two"},
    }
    reordered = {
        "named": {".type": "host", "name": "fixed"},
        "cfgabc": {".type": "host", "marker": "two"},
        "cfgdef": {".type": "host", "marker": "one"},
    }
    assert lan._snapshot_equivalent(expected, renamed)
    assert not lan._snapshot_equivalent(expected, reordered)


def test_restore_validates_every_field_before_writing_and_preserves_foreign_fields(
    record, monkeypatch
):
    from ezui.core import uci

    record.edits = [
        lan.Edit(
            config="network", section="lan", option="ipaddr", before="10.20.0.1", after="10.20.0.2"
        )
    ]
    state = {"lan": {".type": "interface", "ipaddr": "10.20.0.2", "foreign": "new"}}
    monkeypatch.setattr(uci, "transaction", lambda _configs: nullcontext())
    monkeypatch.setattr(uci, "show", lambda _config: state)
    monkeypatch.setattr(
        uci, "set_option", lambda _cfg, section, key, value: state[section].update({key: value})
    )
    monkeypatch.setattr(uci, "commit", lambda _config: None)
    assert lan.write_edits(record, restoring=True) == ["network"]
    assert state == {"lan": {".type": "interface", "ipaddr": "10.20.0.1", "foreign": "new"}}
    assert lan.write_edits(record, restoring=True) == ["network"]
    state["lan"]["ipaddr"] = "10.20.0.9"
    with pytest.raises(lan.TransitionError, match="external"):
        lan.write_edits(record, restoring=True)
    assert state["lan"]["ipaddr"] == "10.20.0.9"


@pytest.mark.parametrize(
    "value",
    [
        "http://user:secret@router",
        "http://@router",
        "https://router",
        "http://router/path",
        "http://router?x=1",
        "http://router#fragment",
        "http://router:0",
        "http://router:65536",
        "http://router\\evil",
    ],
    ids=[
        "credentials",
        "empty-user",
        "scheme",
        "path",
        "query",
        "fragment",
        "zero-port",
        "port",
        "backslash",
    ],
)
def test_origin_rejects_untrusted_url_parts(value):
    with pytest.raises(ValueError):
        lan.canonical_origin(value)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("http://router.lan", "http://router.lan"),
        ("http://Router.LAN:8088", "http://router.lan:8088"),
        ("http://10.20.0.1:80", "http://10.20.0.1"),
    ],
    ids=["hostname", "hostname-port", "literal-default-port"],
)
def test_existing_origin_supports_hostnames_and_ports(value, expected):
    assert lan.canonical_origin(value) == expected


def test_transient_runtime_read_errors_reset_stability_and_converge(record, monkeypatch):
    clock = {"now": 0.0, "attempts": 0}
    monkeypatch.setattr(lan, "now", lambda: clock["now"])
    monkeypatch.setattr(lan.time, "sleep", lambda seconds: clock.update(now=clock["now"] + seconds))

    def ready(*_args, **_kwargs):
        clock["attempts"] += 1
        if clock["attempts"] in {1, 4}:
            raise OSError("runtime file replaced")
        return True

    monkeypatch.setattr(lan, "_runtime_ready", ready)
    lan._apply_runtime(record, [], restoring=True, deadline=3)
    assert 1.3 <= clock["now"] < 3
    assert clock["attempts"] > 10


def test_permanent_readiness_failure_exhausts_same_budget_and_retains_record(record, monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(lan, "now", lambda: clock["now"])
    monkeypatch.setattr(lan.time, "sleep", lambda seconds: clock.update(now=clock["now"] + seconds))
    monkeypatch.setattr(lan, "write_edits", lambda *_a, **_k: [])

    def unavailable(*_args, **_kwargs):
        raise OSError("runtime unavailable")

    monkeypatch.setattr(lan, "_runtime_ready", unavailable)
    with pytest.raises(lan.TransitionError, match="budget"):
        lan._restore(record)
    assert clock["now"] == 126.0
    assert lan.read().state == "recovery_failed"
    assert lan.read().deadline == 160


def test_prefix_only_runtime_proof_requires_new_actual_prefix_and_change_receipt(
    record, monkeypatch
):
    import ezui.core.run as runner

    record.new_ip = record.old_ip
    record.new_prefix = 23
    observed = {"prefix": 24, "change": "stale-change"}

    def command(argv, **_kwargs):
        if argv[0] == "ifstatus":
            return json.dumps(
                {
                    "up": True,
                    "device": "br-lan",
                    "ipv4-address": [
                        {"address": record.old_ip, "mask": observed["prefix"]},
                    ],
                }
            )
        return f"    inet {record.old_ip}/{observed['prefix']} scope global br-lan\n"

    monkeypatch.setattr(runner, "run", command)
    monkeypatch.setattr(
        lan,
        "_receipt",
        lambda _name: {
            "change": observed["change"],
            "listeners": [[record.old_ip, 80]],
        },
    )
    monkeypatch.setattr(lan, "_dhcp_ready", lambda *_args: True)
    assert lan._runtime_ready(record, restoring=False) is False
    observed["prefix"] = 23
    assert lan._runtime_ready(record, restoring=False) is False
    observed["change"] = record.id
    assert lan._runtime_ready(record, restoring=False) is True


@pytest.mark.parametrize(
    "ip,mask,start,transition",
    [
        ("10.20.0.1", "255.255.255.0", 100, False),
        ("10.20.0.1", "255.255.255.0", 110, False),
        ("10.20.0.2", "255.255.255.0", 100, True),
        ("10.20.0.1", "255.255.254.0", 100, True),
    ],
    ids=["no-op", "dhcp-only", "ip-change", "same-ip-prefix"],
)
def test_prepare_is_pure_and_only_selected_address_changes_arm_recovery(
    record,
    monkeypatch,
    ip,
    mask,
    start,
    transition,
):
    from ezui.core import uci
    from ezui.core.network.recovery import project_lan

    lan.record_path().unlink()
    snapshot = {
        "network": {
            "lan": {
                ".type": "interface",
                "proto": "static",
                "ipaddr": record.old_ip,
                "netmask": "255.255.255.0",
            }
        },
        "dhcp": {
            "lan": {
                ".type": "dhcp",
                "interface": "lan",
                "start": "100",
                "limit": "50",
                "leasetime": "12h",
                "dhcpv4": "server",
            }
        },
        "firewall": {},
    }
    before = json.dumps(snapshot, sort_keys=True)
    prefix = 23 if mask == "255.255.254.0" else 24
    after = project_lan(
        snapshot,
        ipaddr=ip,
        netmask=mask,
        start=start,
        limit=50,
        leasetime="12h",
        dhcp_enabled=True,
        internet=None,
        host_plan=None,
        wan_zone="wan",
        ipv6_enabled=False,
    )
    monkeypatch.setattr(uci, "run", lambda _argv, **_kwargs: "")
    monkeypatch.setattr(lan, "_receipt", lambda _name: {"generation": "ready-worker"})
    monkeypatch.setattr(
        lan,
        "_prepare_journal",
        lambda _change, _after, edits: [
            lan.JournalEntry(config=config, before_present=True, candidate_present=True)
            for config in sorted({edit.config for edit in edits})
        ],
    )
    result = lan.prepare(
        snapshot,
        after,
        old_ip=record.old_ip,
        old_prefix=24,
        new_ip=ip,
        new_prefix=prefix,
        origin="http://router.lan:8088",
        owner="owner",
        wan_networks=set(),
    )
    assert (result is not None) is transition
    assert json.dumps(snapshot, sort_keys=True) == before
    if transition:
        assert result.state == "prepared"
        assert result.deadline is None
        assert result.origin == "http://router.lan:8088"
        assert result.new_prefix == prefix
    else:
        assert lan.record_path().exists() is False


def _prepare_context(monkeypatch, journal):
    from ezui.core import uci

    monkeypatch.setattr(
        "ezui.config.load",
        lambda: SimpleNamespace(listen_interfaces=["lan"], port=80, wan_zone="wan"),
    )
    monkeypatch.setattr(lan, "operation", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(lan, "boot_id", lambda: "test-boot")
    monkeypatch.setattr(lan, "_receipt", lambda _name: {"generation": "ready-worker"})
    monkeypatch.setattr(lan, "_prepare_journal", journal)
    monkeypatch.setattr(uci, "_check_clean", lambda _configs: None)


def _create_unpublished_root(change):
    root = lan.journal_path(change)
    root.mkdir(mode=0o700, parents=True)
    for area in ("before", "candidate", "override", "delta"):
        (root / area).mkdir(mode=0o700)
    return root


def test_prepare_journal_failure_removes_unpublished_root(monkeypatch):
    from ezui import paths
    from ezui.core import uci

    config_dir = paths.uci_config_dir()
    config_dir.mkdir(parents=True)
    public = config_dir / "network"
    public.write_bytes(b"public configuration\n")
    change = "b" * 32
    monkeypatch.setattr(
        uci, "_check_clean", lambda _configs: (_ for _ in ()).throw(RuntimeError("failure"))
    )
    with pytest.raises(RuntimeError, match="failure"):
        lan._prepare_journal(change, {"network": {}}, [])
    assert not lan.journal_path(change).exists()
    assert public.read_bytes() == b"public configuration\n"


def test_prepare_cleanup_failure_after_journal_creation_is_reported(monkeypatch, caplog):
    from ezui import paths
    from ezui.core import uci

    config_dir = paths.uci_config_dir()
    config_dir.mkdir(parents=True)
    public = config_dir / "network"
    public.write_bytes(b"public configuration\n")
    change = "c" * 32
    monkeypatch.setattr(uci, "_check_clean", lambda _configs: None)
    monkeypatch.setattr(
        lan, "_private_edit", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("failure"))
    )
    monkeypatch.setattr(lan, "_private_command", lambda *_args, **_kwargs: "")
    edit = lan.Edit(
        config="network",
        section="lan",
        option="ipaddr",
        before="10.0.0.1",
        after="10.0.0.2",
    )
    with pytest.raises(OSError, match="failure"):
        lan._prepare_journal(change, {"network": {}}, [edit])
    assert not lan.journal_path(change).exists()
    assert public.read_bytes() == b"public configuration\n"


def _journal_factory(created):
    def journal(change, *_args):
        created.append(change)
        _create_unpublished_root(change)
        return []

    return journal


def test_prepare_failure_after_journal_removes_only_unpublished_root(monkeypatch):
    from ezui.core import uci

    created = []
    _prepare_context(monkeypatch, _journal_factory(created))
    monkeypatch.setattr(
        uci, "_check_clean", lambda _configs: (_ for _ in ()).throw(RuntimeError("failure"))
    )
    with pytest.raises(RuntimeError, match="failure"):
        lan.prepare(
            {"network": {}, "dhcp": {}, "firewall": {}},
            {"network": {}, "dhcp": {}, "firewall": {}},
            old_ip="10.0.0.1",
            old_prefix=24,
            new_ip="10.0.0.2",
            new_prefix=24,
            origin="http://router.lan",
            owner="owner",
            wan_networks=set(),
        )
    assert len(created) == 1 and not lan.journal_path(created[0]).exists()


def test_prepare_publish_failure_removes_journal_without_record(monkeypatch):
    created = []
    _prepare_context(monkeypatch, _journal_factory(created))
    monkeypatch.setattr(lan, "_publish", lambda _record: (_ for _ in ()).throw(OSError("publish")))
    with pytest.raises(OSError, match="publish"):
        lan.prepare(
            {"network": {}, "dhcp": {}, "firewall": {}},
            {"network": {}, "dhcp": {}, "firewall": {}},
            old_ip="10.0.0.1",
            old_prefix=24,
            new_ip="10.0.0.2",
            new_prefix=24,
            origin="http://router.lan",
            owner="owner",
            wan_networks=set(),
        )
    assert len(created) == 1 and not lan.journal_path(created[0]).exists()


def test_prepare_publish_uncertainty_keeps_published_journal(monkeypatch):
    real_publish = lan._publish

    def publish_then_fail(record):
        real_publish(record)
        raise OSError("fsync")

    created = []
    _prepare_context(monkeypatch, _journal_factory(created))
    monkeypatch.setattr(lan, "_publish", publish_then_fail)
    result = lan.prepare(
        {"network": {}, "dhcp": {}, "firewall": {}},
        {"network": {}, "dhcp": {}, "firewall": {}},
        old_ip="10.0.0.1",
        old_prefix=24,
        new_ip="10.0.0.2",
        new_prefix=24,
        origin="http://router.lan",
        owner="owner",
        wan_networks=set(),
    )
    assert result is not None and result.id == created[0]
    assert lan.read().id == result.id
    assert lan.journal_path(result.id).exists()


def test_prepare_cleanup_refusal_keeps_error_and_journal(monkeypatch, caplog):
    created = []
    _prepare_context(monkeypatch, _journal_factory(created))
    monkeypatch.setattr(lan, "_publish", lambda _record: (_ for _ in ()).throw(OSError("publish")))
    monkeypatch.setattr(lan, "_cleanup_unpublished_journal", lambda *_args: False)
    with pytest.raises(OSError, match="publish"):
        lan.prepare(
            {"network": {}, "dhcp": {}, "firewall": {}},
            {"network": {}, "dhcp": {}, "firewall": {}},
            old_ip="10.0.0.1",
            old_prefix=24,
            new_ip="10.0.0.2",
            new_prefix=24,
            origin="http://router.lan",
            owner="owner",
            wan_networks=set(),
        )
    assert len(created) == 1 and lan.journal_path(created[0]).exists()
    assert "cleanup requires inspection" in caplog.text


def test_preexisting_recovery_evidence_refuses_prepare_without_replacing_it(record, monkeypatch):
    from ezui.core import uci

    monkeypatch.setattr(lan, "_receipt", lambda _name: {"generation": "ready-worker"})
    from ezui import paths

    paths.uci_config_dir().mkdir(parents=True, exist_ok=True)
    lan.record_path().unlink()
    marker = uci.recovery_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("existing H7 recovery evidence")
    empty = {"network": {}, "dhcp": {}, "firewall": {}}
    with pytest.raises(ApplicationError, match="inspection"):
        lan.prepare(
            empty,
            empty,
            old_ip=record.old_ip,
            old_prefix=24,
            new_ip=record.new_ip,
            new_prefix=24,
            origin="http://router.lan",
            owner="owner",
            wan_networks=set(),
        )
    assert marker.read_text() == "existing H7 recovery evidence"
    assert lan.record_path().exists() is False


def test_prepare_refuses_lan_in_wan_zone(record, monkeypatch):
    from ezui.core import uci

    lan.record_path().unlink()
    empty = {"network": {}, "dhcp": {}, "firewall": {}}
    monkeypatch.setattr(uci, "run", lambda _argv, **_kwargs: "")
    with pytest.raises(ValueError, match="Refusing WAN-zone LAN listener"):
        lan.prepare(
            empty,
            empty,
            old_ip=record.old_ip,
            old_prefix=24,
            new_ip=record.new_ip,
            new_prefix=24,
            origin="http://router.lan",
            owner="owner",
            wan_networks={"lan"},
        )


def test_new_listener_failure_rolls_back_early_without_extending_confirmation(
    record, monkeypatch, caplog
):
    clock = {"now": 100.0}
    configuration = {"ip": record.old_ip}
    record.state = "activated"
    record.worker = "worker"
    lan._publish(record)
    monkeypatch.setattr(lan, "now", lambda: clock["now"])
    monkeypatch.setattr(lan.time, "sleep", lambda seconds: clock.update(now=clock["now"] + seconds))

    def write(_record, *, restoring):
        configuration["ip"] = record.old_ip if restoring else record.new_ip
        return []

    monkeypatch.setattr(lan, "write_edits", write)
    monkeypatch.setattr(lan, "_runtime_ready", lambda _record, *, restoring: restoring)
    caplog.set_level(logging.INFO, logger="ezui.core.lan_transition")
    lan.step("worker")
    assert configuration["ip"] == record.old_ip
    assert lan.read().state == "rolled_back"
    assert lan.read().deadline == 160
    assert 126 <= clock["now"] < 129
    assert any(
        "config change rolled back: LAN transition" in item.getMessage() for item in caplog.records
    )


def test_delayed_activation_dispatch_cancels_without_applying(record, monkeypatch):
    record.state = "activated"
    record.worker = "worker"
    record.activated_at = 98
    record.deadline = None
    lan._publish(record)
    monkeypatch.setattr(lan, "write_edits", lambda *_a, **_k: pytest.fail("late application"))
    lan.step("worker")
    assert lan.read().state == "rolled_back"
    assert lan.read().deadline is None


def test_backup_excludes_transition_capability_and_before_image(record):
    import io
    import tarfile

    from ezui.core.settings import backup_archive

    (lan.record_path().parent / "config.yaml").write_text("version: 1\n")
    with tarfile.open(fileobj=io.BytesIO(backup_archive()), mode="r:gz") as tar:
        assert tar.getnames() == ["etc/ezui/config.yaml"]


def test_byte_journal_recovers_partial_publication_without_shared_uci_state(
    record, monkeypatch, stable_metadata, caplog
):
    from ezui import paths
    from ezui.core import uci

    config_dir = paths.uci_config_dir()
    config_dir.mkdir(parents=True)
    journal = lan.journal_path(record.id)
    (journal / "before").mkdir(mode=0o700, parents=True)
    (journal / "candidate").mkdir(mode=0o700)
    (journal / "override").mkdir(mode=0o700)
    (journal / "delta").mkdir(mode=0o700)
    entries = []
    for config in ("network", "dhcp"):
        before = f"{config}-before\n".encode()
        candidate = f"{config}-candidate\n".encode()
        target = config_dir / config
        target.write_bytes(candidate if config == "network" else before)
        before_path = journal / "before" / config
        candidate_path = journal / "candidate" / config
        before_path.write_bytes(before)
        candidate_path.write_bytes(candidate)
        entries.append(
            lan.JournalEntry(
                config=config,
                before_present=True,
                before_sha256=hashlib.sha256(before).hexdigest(),
                before_mode=0o640,
                before_uid=0,
                before_gid=0,
                before_dev=target.lstat().st_dev,
                before_ino=before_path.lstat().st_ino,
                candidate_present=True,
                candidate_sha256=hashlib.sha256(candidate).hexdigest(),
                candidate_mode=0o640,
                candidate_uid=0,
                candidate_gid=0,
            )
        )
    record.journal = entries
    record.state = "rolling_back"
    lan._publish(record)
    # The journal path must not consult or mutate shared UCI staging during recovery.
    monkeypatch.setattr(uci, "run", lambda _argv, **_kwargs: "")
    partial = journal / "publish-before-network"
    partial.write_bytes(b"interrupted temp")

    caplog.set_level(logging.INFO, logger="ezui.core.lan_transition")
    assert lan._publish_journal(record, restoring=True) == ["network", "dhcp"]
    assert (config_dir / "network").read_bytes() == b"network-before\n"
    assert (config_dir / "dhcp").read_bytes() == b"dhcp-before\n"
    assert not partial.exists()
    assert any(
        "config change rolled back: LAN transition" in item.getMessage() for item in caplog.records
    )

    (config_dir / "network").write_bytes(b"network-before\n")
    (config_dir / "dhcp").write_bytes(b"external edit\n")
    with pytest.raises(lan.TransitionError, match="external"):
        lan._publish_journal(record, restoring=True)
    assert (config_dir / "network").read_bytes() == b"network-before\n"
    assert (config_dir / "dhcp").read_bytes() == b"external edit\n"

    (config_dir / "dhcp").write_bytes(b"dhcp-before\n")
    caplog.clear()
    assert lan._publish_journal(record, restoring=False) == ["network", "dhcp"]
    assert (config_dir / "network").read_bytes() == b"network-candidate\n"
    assert (config_dir / "dhcp").read_bytes() == b"dhcp-candidate\n"
    assert any("config saved: LAN transition" in item.getMessage() for item in caplog.records)


@pytest.mark.parametrize(
    "field,value",
    [("mode", 0o600), ("uid", 123), ("gid", 456)],
    ids=["mode", "uid", "gid"],
)
@pytest.mark.parametrize("location", ["public", "source"], ids=["public", "source"])
def test_synthetic_metadata_mismatch_blocks_journal_recovery(
    record, monkeypatch, stable_metadata, location, field, value
):
    from ezui import paths
    from ezui.core import uci

    config_dir = paths.uci_config_dir()
    config_dir.mkdir(parents=True)
    target = config_dir / "network"
    before = b"network-before\n"
    candidate = b"network-candidate\n"
    target.write_bytes(before)
    journal = lan.journal_path(record.id)
    source = journal / "candidate" / "network"
    source.parent.mkdir(mode=0o700, parents=True)
    source.write_bytes(candidate)
    record.journal = [
        lan.JournalEntry(
            config="network",
            before_present=True,
            before_sha256=hashlib.sha256(before).hexdigest(),
            before_mode=0o640,
            before_uid=0,
            before_gid=0,
            before_dev=target.lstat().st_dev,
            before_ino=target.lstat().st_ino,
            candidate_present=True,
            candidate_sha256=hashlib.sha256(candidate).hexdigest(),
            candidate_mode=0o640,
            candidate_uid=0,
            candidate_gid=0,
        )
    ]
    monkeypatch.setattr(uci, "run", lambda _argv, **_kwargs: "")
    stable_metadata[source if location == "source" else target] = {field: value}
    with pytest.raises(lan.TransitionError, match="external configuration|source changed"):
        lan._publish_journal(record, restoring=False)
    assert target.read_bytes() == before
    assert source.read_bytes() == candidate


def test_terminal_cleanup_removes_exact_journal_and_is_idempotent(record):
    root = _build_journal(record)
    outside = root.parent / "keep-me"
    outside.write_text("unrelated")
    assert lan._cleanup_journal(record) is True
    assert not root.exists()
    assert outside.read_text() == "unrelated"
    assert lan._cleanup_journal(record) is True


def test_terminal_cleanup_accepts_a_partially_retired_manifest(record):
    root = _build_journal(record, manifest=False)
    assert lan._cleanup_journal(record) is True
    assert not root.exists()


def test_terminal_cleanup_refuses_a_missing_expected_area(record):
    root = _build_journal(record)
    delta = root / "delta"
    (delta / "network").unlink()
    delta.rmdir()
    assert lan._cleanup_journal(record) is False
    assert (root / "before" / "network").exists()
    delta.mkdir(mode=0o700)
    (delta / "network").write_bytes(b"")
    assert lan._cleanup_journal(record) is True
    assert not root.exists()


def test_terminal_cleanup_accepts_removed_root_after_fsync_failure(record, monkeypatch):
    root = _build_journal(record)

    def fail(_path):
        raise OSError("fsync unavailable")

    monkeypatch.setattr(lan, "_fsync_directory", fail)
    assert lan._cleanup_journal(record) is True
    assert not root.exists()


def test_terminal_cleanup_preserves_unknown_children_and_links(record):
    root = _build_journal(record)
    before_file = root / "before" / "network"
    unknown = root / "unknown"
    unknown.write_text("keep")
    assert lan._cleanup_journal(record) is False
    assert before_file.exists() and unknown.exists()
    unknown.unlink()
    outside = root.parent / "linked-outside"
    outside.write_text("keep")
    link = root / "before" / "linked"
    os.symlink(outside, link)
    assert lan._cleanup_journal(record) is False
    assert before_file.exists() and outside.read_text() == "keep"
    link.unlink()
    assert lan._cleanup_journal(record) is True
    assert not root.exists()
    assert outside.read_text() == "keep"


def test_confirmation_retires_journal_after_success(record):
    root = _build_journal(record)
    result = lan.confirm(record.id, record.capability, record.origin, record.new_ip)
    assert result["state"] == "confirmed"
    assert not root.exists()
    assert lan.read().journal == []


def test_rollback_retires_journal_after_success(record, monkeypatch):
    root = _build_journal(record)
    record.state = "rolling_back"
    lan._publish(record)
    monkeypatch.setattr(lan, "_publish_journal", lambda _record, *, restoring: [])
    monkeypatch.setattr(lan, "_apply_runtime", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(lan, "_worker_operation", lambda _change: nullcontext())
    lan._restore(record)
    assert lan.read().state == "rolled_back"
    assert not root.exists()


def test_expired_preparation_retires_journal(record):
    root = _build_journal(record)
    record.state = "prepared"
    record.prepared_at = 0
    lan._publish(record)
    lan.step("worker")
    assert lan.read().state == "rolled_back"
    assert not root.exists()


def test_cleanup_failure_is_visible_without_failing_confirmation(record, monkeypatch):
    root = _build_journal(record)
    attempts = []

    def cleanup(_record):
        attempts.append(1)
        return False

    monkeypatch.setattr(lan, "_cleanup_journal", cleanup)
    result = lan.confirm(record.id, record.capability, record.origin, record.new_ip)
    assert result["state"] == "confirmed"
    current = lan.read()
    assert current.state == "confirmed"
    assert current.error == lan._CLEANUP_ERROR
    assert root.exists()
    lan.step("worker")
    assert attempts == [1]


def test_lan_readiness_uses_static_pool_fact(tmp_path, monkeypatch):
    from ezui.core.dhcp import pools

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    etc = tmp_path / "var/etc"
    etc.mkdir(parents=True)
    (etc / "dnsmasq.conf.cfg").write_text(
        "dhcp-range=set:lan,10.0.0.100,static,255.255.255.0,12h\n"
    )
    run = tmp_path / "var/run/dnsmasq"
    run.mkdir(parents=True)
    (run / "dnsmasq.123.pid").write_text("123\n")
    (tmp_path / "proc/123").mkdir(parents=True)
    monkeypatch.setattr(
        pools,
        "get",
        lambda _network: {
            "enabled": True,
            "dynamic": False,
            "start": 100,
            "limit": 150,
            "leasetime": "12h",
        },
    )

    assert lan._dhcp_ready("10.0.0.1", 24)

    monkeypatch.setattr(
        pools,
        "get",
        lambda _network: {
            "enabled": True,
            "dynamic": True,
            "start": 100,
            "limit": 150,
            "leasetime": "12h",
        },
    )
    (etc / "dnsmasq.conf.cfg").write_text(
        "dhcp-range=set:lan,10.0.0.100,10.0.0.249,255.255.255.0,12h\n"
    )
    assert lan._dhcp_ready("10.0.0.1", 24)
