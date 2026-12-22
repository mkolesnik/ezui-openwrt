"""Guard regressions use harmless sentinels, never host credentials."""

import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from ezui import paths
from ezui.core import auth
from ezui.core.files import write_atomic
from ezui.core.run import run
from tests.unit_guard import UnitEffectError

# Exercise the early guard during collection, before autouse fixtures run.
with pytest.raises(UnitEffectError, match="process launch"):
    subprocess.run(["never-executed-collection-command"])


_collection_effects = []


def _harmless_worker():
    _collection_effects.append("ran")


_harmless_worker.__module__ = "ezui.unit_guard_regression"
_collection_worker = threading.Thread(target=_harmless_worker, daemon=True)
try:
    with pytest.raises(UnitEffectError, match="production worker"):
        _collection_worker.start()
finally:
    if _collection_worker.ident is not None:
        _collection_worker.join(timeout=1)
assert _collection_effects == []
assert not _collection_worker.is_alive()


def test_password_command_cannot_reach_process_launch():
    with pytest.raises(UnitEffectError, match="process launch"):
        auth.set_root_password("unused-test-value-1!")


def test_imported_command_alias_has_no_real_fallback():
    with pytest.raises(UnitEffectError, match="process launch"):
        run(["uci", "show", "network"])
    with pytest.raises(UnitEffectError, match="process launch"):
        subprocess.run(["never-executed-test-command"])


def test_outbound_connection_is_blocked_before_dns():
    with pytest.raises(UnitEffectError, match="network"):
        socket.create_connection(("unit-test.invalid", 443))


def test_tcp_socket_is_blocked_but_event_loop_socketpair_works():
    with pytest.raises(UnitEffectError, match="network"):
        socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    left, right = socket.socketpair()
    try:
        left.send(b"x")
        assert right.recv(1) == b"x"
    finally:
        left.close()
        right.close()


def test_writes_and_atomic_operations_stay_in_test_tree(tmp_path: Path):
    path = paths.p("/etc/ezui/example")
    assert path == tmp_path / "etc/ezui/example"
    write_atomic(path, "first")
    write_atomic(path, "second")
    assert path.read_text() == "second"
    assert not path.with_name("example.tmp").exists()
    path.unlink()
    assert not path.exists()


@pytest.mark.parametrize("operation", ["open", "rename", "unlink"], ids=str)
def test_outside_write_is_blocked_before_effect(tmp_path: Path, operation: str):
    outside = Path(__file__).resolve().parents[2] / ".local/unit-guard-sentinel"
    assert not outside.exists()
    source = tmp_path / "owned"
    source.write_text("preserved")
    with pytest.raises(UnitEffectError, match="outside temporary root"):
        if operation == "open":
            outside.write_text("forbidden")
        elif operation == "rename":
            os.replace(source, outside)
        else:
            outside.unlink(missing_ok=True)
    assert not outside.exists()
    assert source.read_text() == "preserved"


def test_production_worker_does_not_start():
    worker = threading.Thread(target=_harmless_worker, daemon=True)
    try:
        with pytest.raises(UnitEffectError, match="production worker"):
            worker.start()
    finally:
        if worker.ident is not None:
            worker.join(timeout=1)
    assert _collection_effects == []
    assert not worker.is_alive()


def test_nonproduction_threads_still_run():
    results = []
    worker = threading.Thread(target=lambda: results.append("finished"))
    worker.start()
    worker.join(timeout=1)
    assert not worker.is_alive()
    assert results == ["finished"]


@pytest.mark.parametrize(
    "event,args",
    [
        ("socket.getaddrinfo", ("unit-test.invalid", 443, 0, 0, 0)),
        ("socket.gethostbyname", ("unit-test.invalid",)),
        ("socket.gethostbyaddr", ("192.0.2.1",)),
        ("socket.getnameinfo", (("192.0.2.1", 443),)),
        ("socket.getservbyname", ("https", "tcp")),
        ("socket.getservbyport", (443, "tcp")),
    ],
    ids=["address-info", "host-name", "host-address", "name-info", "service-name", "service-port"],
)
def test_resolver_audit_events_fail_before_any_lookup(event, args):
    with pytest.raises(UnitEffectError, match=event):
        sys.audit(event, *args)


def test_relative_open_cannot_hide_a_directory_descriptor(tmp_path: Path):
    directory = os.open(Path(__file__).resolve().parents[2] / ".local", os.O_RDONLY)
    try:
        with pytest.raises(UnitEffectError, match="absolute temporary path"):
            os.open("unit-guard-sentinel", os.O_WRONLY | os.O_CREAT, dir_fd=directory)
    finally:
        os.close(directory)
    assert not (Path(__file__).resolve().parents[2] / ".local/unit-guard-sentinel").exists()


@pytest.mark.parametrize("event", ["os.kill", "os.killpg"])
def test_signal_delivery_audit_events_are_blocked(event):
    # Emit audit event directly; regression never sends a signal to any PID/group.
    with pytest.raises(UnitEffectError, match="signal delivery blocked"):
        sys.audit(event, 123456, 9)
