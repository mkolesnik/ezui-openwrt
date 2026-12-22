"""Disposable QEMU E2E VM support: template manifest and stale-run cleanup."""

from __future__ import annotations

import json
import os
import time

from tests.e2e import vm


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
    }
    manifest_path = directory / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert vm._template_valid(directory, "25.12.7")
    assert not vm._template_valid(directory, "25.12.5")

    manifest["schema"] += 1
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert not vm._template_valid(directory, "25.12.7")

    manifest["schema"] = vm.TEMPLATE_SCHEMA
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
    monkeypatch.setattr(vm, "_terminate_process", killed.append)

    vm.sweep_stale_runs()

    assert killed == [123]
    assert not dead.exists()
    assert active.exists()
    assert not stale_temp.exists()
    assert recent_temp.exists()
