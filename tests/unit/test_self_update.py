"""EZUI self-update release verification, durable state, and worker sequencing."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import tarfile
from contextlib import nullcontext
from pathlib import Path

import pytest
from ezui.core import self_update, updater
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError


@pytest.fixture
def update_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "openwrt_release").write_text("DISTRIB_RELEASE='25.12.7'\n", encoding="utf-8")
    boot = tmp_path / "proc/sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-1\n", encoding="utf-8")
    monkeypatch.setattr(self_update, "fetch_verified_manifest", lambda: _manifest(NEWER))
    yield tmp_path


def _python() -> str:
    return f"{sys.version_info[0]}.{sys.version_info[1]}"


def _version_parts(value: str) -> tuple[int, int, int]:
    return tuple(int(part) for part in value.split("."))


CURRENT = self_update.current_version()
_MAJOR, _MINOR, _PATCH = _version_parts(CURRENT)
NEWER = f"{_MAJOR}.{_MINOR}.{_PATCH + 1}"
OLDER = (
    f"{_MAJOR}.{_MINOR}.{_PATCH - 1}"
    if _PATCH
    else (f"{_MAJOR}.{_MINOR - 1}.0" if _MINOR else CURRENT)
)


def _manifest(version: str = NEWER, **overrides) -> dict:
    value = {
        "schema": 1,
        "version": version,
        "tag": f"v{version}",
        "asset": f"ezui-{version}.tar.gz",
        "sha256": "a" * 64,
        "python": _python(),
        "commit": "b" * 64,
    }
    value.update(overrides)
    return value


def _plan(*, ezui: bool = False, router: bool = False) -> dict:
    ezui_plan = {
        "current_version": CURRENT,
        "target_version": NEWER if ezui else CURRENT,
        "available": ezui,
    }
    if ezui:
        ezui_plan.update(
            {
                "tag": f"v{NEWER}",
                "asset": f"ezui-{NEWER}.tar.gz",
                "sha256": "a" * 64,
                "python": _python(),
                "commit": "b" * 64,
            }
        )
    router_plan = {
        "target_version": "25.12.8" if router else "25.12.7",
        "release_update": router,
        "package_updates": 0,
        "available": router,
    }
    return {
        "router": router_plan,
        "ezui": ezui_plan,
        "available": ezui or router,
        "checked_at_ms": 1_700_000_000_000,
    }


def _bundle_bytes(*, version=NEWER, commit="b" * 64, dirty=False) -> bytes:
    buffer = io.BytesIO()
    metadata = {
        "python": _python(),
        "version": version,
        "commit": commit,
        "dirty": dirty,
    }
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in (
            ("build_info.json", json.dumps(metadata).encode()),
            ("ezui/__init__.py", b""),
            ("site/", None),
        ):
            member = tarfile.TarInfo(name)
            if data is None:
                member.type = tarfile.DIRTYPE
            else:
                member.size = len(data)
            archive.addfile(member, io.BytesIO(data) if data is not None else None)
    return buffer.getvalue()


class _Response:
    def __init__(self, data: bytes, *, length: str | None = None):
        self.data = data
        self.offset = 0
        self.headers = {} if length is None else {"Content-Length": length}
        self.closed = False

    def read(self, size: int) -> bytes:
        chunk = self.data[self.offset : self.offset + size]
        self.offset += len(chunk)
        return chunk

    def geturl(self) -> str:
        return self_update.LATEST_MANIFEST_URL

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_manifest_validation_and_version_comparison(monkeypatch):
    assert self_update.validate_manifest(_manifest()) == _manifest()
    for change in (
        {"schema": True},
        {"tag": "v9.9.9"},
        {"asset": f"ezui-{NEWER}.zip"},
        {"sha256": "A" * 64},
        {"python": "3"},
        {"commit": "c" * 39},
        {"extra": "no"},
    ):
        with pytest.raises(self_update.UpdateError):
            self_update.validate_manifest(_manifest(**change))

    authenticated = []
    monkeypatch.setattr(
        self_update,
        "_authenticate_manifest",
        lambda manifest, raw: authenticated.append(manifest["version"]) or manifest,
    )
    monkeypatch.setattr(self_update, "_manifest_candidate", lambda: (_manifest(NEWER), b"manifest"))
    newer = self_update.check_latest()
    assert newer["available"] is True and newer["target_version"] == NEWER
    assert newer["sha256"] == "a" * 64 and newer["commit"] == "b" * 64
    assert authenticated == [NEWER]

    for version in (CURRENT, OLDER):
        monkeypatch.setattr(
            self_update, "_manifest_candidate", lambda version=version: (_manifest(version), b"m")
        )
        assert self_update.check_latest() == {
            "current_version": CURRENT,
            "target_version": CURRENT,
            "available": False,
        }
    assert authenticated == [NEWER]


def test_check_latest_requires_signature_only_for_newer_version(monkeypatch):
    calls = []

    def fetched(url, *, limit):
        calls.append(url)
        if url == self_update.LATEST_MANIFEST_URL:
            return json.dumps(_manifest(CURRENT)).encode()
        raise AssertionError("unsigned current release must not fetch a signature")

    def verify(*args):
        raise AssertionError("unsigned current release must not be verified")

    monkeypatch.setattr(self_update, "_fetch_bytes", fetched)
    monkeypatch.setattr(self_update, "verify_manifest_signature", verify)
    current = self_update.check_latest()
    assert current["available"] is False
    assert calls == [self_update.LATEST_MANIFEST_URL]

    calls.clear()
    manifest_bytes = json.dumps(_manifest(NEWER)).encode()

    def fetched_newer(url, *, limit):
        calls.append(url)
        if url == self_update.LATEST_MANIFEST_URL:
            return manifest_bytes
        return b"s" * 64

    verified = []
    monkeypatch.setattr(self_update, "_fetch_bytes", fetched_newer)
    monkeypatch.setattr(
        self_update,
        "verify_manifest_signature",
        lambda manifest, signature: verified.append((manifest, signature)),
    )
    newer = self_update.check_latest()
    assert newer["available"] is True and newer["target_version"] == NEWER
    assert calls == [self_update.LATEST_MANIFEST_URL, self_update.LATEST_MANIFEST_URL + ".sig"]
    assert verified == [(manifest_bytes, b"s" * 64)]

    def bad_json(url, *, limit):
        return b"{"

    monkeypatch.setattr(self_update, "_fetch_bytes", bad_json)
    with pytest.raises(self_update.UpdateError, match="JSON"):
        self_update.check_latest()


def test_verify_signature_uses_openssl_and_rejects_malformed(update_root, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return "Signature Verified Successfully"

    monkeypatch.setattr(self_update.runner, "run", run)
    with pytest.raises(self_update.UpdateError, match="signature"):
        self_update.verify_manifest_signature(b"manifest", b"short")
    assert calls == []
    self_update.verify_manifest_signature(b"manifest", b"s" * 64, public_key=b"pub")
    argv, kwargs = calls[0]
    assert argv[:3] == ["openssl", "pkeyutl", "-verify"]
    assert "-pubin" in argv and "-rawin" in argv
    manifest_path = argv[argv.index("-in") + 1]
    assert Path(manifest_path).name == "manifest.json"
    assert kwargs == {"timeout": 10}

    def fail(argv, **kwargs):
        raise CommandError("openssl", 1, "bad signature")

    monkeypatch.setattr(self_update.runner, "run", fail)
    with pytest.raises(self_update.UpdateError, match="verification failed"):
        self_update.verify_manifest_signature(b"manifest", b"s" * 64, public_key=b"pub")


def test_release_urls_require_https_and_trusted_hosts():
    self_update._validate_url("https://github.com/mkolesnik/ezui-openwrt/releases")
    for url in (
        "http://github.com/release",
        "https://example.com/release",
        "https://github.com.evil.test/release",
    ):
        with pytest.raises(self_update.UpdateError, match="trusted"):
            self_update._validate_url(url)


def test_download_bundle_verifies_checksum_and_bounds(update_root, monkeypatch):
    data = b"bundle-bytes"
    manifest = _manifest(sha256=hashlib.sha256(data).hexdigest())
    destination = update_root / "bundle.tar.gz"

    monkeypatch.setattr(self_update, "_open", lambda *args: _Response(data))
    self_update.download_bundle(manifest, destination)
    assert destination.read_bytes() == data

    destination.unlink()
    bad = _manifest(sha256="c" * 64)
    with pytest.raises(self_update.UpdateError, match="checksum"):
        self_update.download_bundle(bad, destination)
    assert not destination.exists()

    monkeypatch.setattr(
        self_update,
        "_open",
        lambda *args: _Response(data, length=str(self_update.MAX_BUNDLE_BYTES + 1)),
    )
    with pytest.raises(self_update.UpdateError, match="size limit"):
        self_update.download_bundle(manifest, destination)
    assert not destination.exists()


def test_state_authorization_and_missing_state(update_root):
    assert self_update.read_state() is None
    assert self_update.authorize("a" * 32, "c" * 32) is False
    state = self_update.new_state(_plan(ezui=True), automatic=False)
    loaded = self_update.read_state()
    assert loaded == state
    assert self_update.authorize(state["id"], state["capability"]) is True
    assert self_update.authorize(state["id"], "wrong") is False
    assert self_update.worker_running() is False
    self_update.remove_state(state["id"])
    assert self_update.read_state() is None


def test_install_bundle_runs_extracted_setup_with_pythonpath(update_root, monkeypatch):
    calls = []
    monkeypatch.setattr(
        self_update.runner,
        "run",
        lambda argv, **kwargs: calls.append((argv, kwargs)) or "",
    )
    extracted = update_root / "bundle"
    self_update._install_bundle(extracted)
    assert calls == [
        (
            ["/usr/bin/python3", "-m", "ezui.setup", "install", str(extracted)],
            {
                "timeout": self_update.INSTALL_TIMEOUT_SECONDS,
                "env": {"PYTHONPATH": f"{extracted}:{extracted / 'site'}"},
            },
        )
    ]


def test_worker_installs_ezui_then_router_and_continues_after_restart(update_root, monkeypatch):
    bundle_bytes = _bundle_bytes()
    order = []

    def download(manifest, destination):
        assert manifest["version"] == NEWER
        order.append("download")
        destination.write_bytes(bundle_bytes)

    def install(extracted):
        assert (extracted / "build_info.json").is_file()
        assert self_update.read_state()["stage"] == "ezui_install"
        order.append("install")

    def router_update():
        assert self_update.read_state()["stage"] == "router_update"
        order.append("router")
        return {"state": "started"}

    monkeypatch.setattr(self_update, "download_bundle", download)
    monkeypatch.setattr(self_update, "_install_bundle", install)
    monkeypatch.setattr(updater, "execute_router_update", router_update)
    monkeypatch.setattr("ezui.core.service_restart.operation_lock", lambda: nullcontext())
    state = self_update.new_state(_plan(ezui=True, router=True), automatic=False)
    self_update.run_worker(state["id"])

    assert order == ["download", "install", "router"]
    final = self_update.read_state()
    assert final["status"] == "active" and final["stage"] == "router_restart"
    assert final["plan"]["ezui"]["available"] is False
    assert final["plan"]["ezui"]["current_version"] == NEWER
    assert final["plan"]["router"]["available"] is True
    assert final["result_version"] == NEWER
    assert final["plan"]["available"] is True
    assert self_update.worker_running() is False


def test_worker_requires_signed_manifest_to_match_checked_plan(update_root, monkeypatch):
    downloads = []
    monkeypatch.setattr(
        self_update,
        "fetch_verified_manifest",
        lambda: _manifest(NEWER, sha256="c" * 64),
    )
    monkeypatch.setattr(
        self_update,
        "download_bundle",
        lambda manifest, destination: downloads.append(manifest),
    )
    state = self_update.new_state(_plan(ezui=True), automatic=False)
    self_update.run_worker(state["id"])
    final = self_update.read_state()
    assert final["status"] == "failed"
    assert final["plan"]["ezui"]["available"] is True
    assert downloads == []


def test_worker_ezui_only_completes_and_clears_pending_plan(update_root, monkeypatch):
    bundle_bytes = _bundle_bytes()
    monkeypatch.setattr(
        self_update,
        "download_bundle",
        lambda manifest, destination: destination.write_bytes(bundle_bytes),
    )
    monkeypatch.setattr(self_update, "_install_bundle", lambda extracted: None)
    monkeypatch.setattr("ezui.core.service_restart.operation_lock", lambda: nullcontext())
    state = self_update.new_state(_plan(ezui=True), automatic=False)
    self_update.run_worker(state["id"])
    final = self_update.read_state()
    assert final["status"] == "complete"
    assert final["stage"] == ""
    assert final["plan"]["available"] is False
    assert final["plan"]["ezui"]["available"] is False
    assert final["plan"]["ezui"]["current_version"] == NEWER
    assert final["result_version"] == NEWER


def test_worker_failure_skips_router_and_schedules_only_automatic_retry(update_root, monkeypatch):
    def broken_download(manifest, destination):
        raise self_update.UpdateError("release bundle checksum mismatch")

    router_calls = []
    monkeypatch.setattr(self_update, "download_bundle", broken_download)
    monkeypatch.setattr(
        updater,
        "execute_router_update",
        lambda: router_calls.append(1) or {"state": "started"},
    )
    manual = self_update.new_state(_plan(ezui=True, router=True), automatic=False)
    self_update.run_worker(manual["id"])
    final = self_update.read_state()
    assert final["status"] == "failed" and final["retry"] is None
    assert final["error"] == "failed"
    assert router_calls == []

    self_update.remove_state()
    window = self_update._mono()
    automatic = self_update.new_state(
        _plan(ezui=True, router=True), automatic=True, window_start=window
    )
    self_update.run_worker(automatic["id"])
    final = self_update.read_state()
    assert final["status"] == "retrying"
    assert final["error"] == "failed"
    assert final["retry"]["attempt"] == 1
    assert final["retry"]["deadline"] > window
    assert router_calls == []


def test_worker_router_only_outcomes(update_root, monkeypatch):
    monkeypatch.setattr(updater, "execute_router_update", lambda: {"state": "started"})
    state = self_update.new_state(_plan(router=True), automatic=False)
    self_update.run_worker(state["id"])
    final = self_update.read_state()
    assert final["status"] == "active" and final["stage"] == "router_restart"
    assert final["plan"]["router"]["available"] is True

    self_update.remove_state()
    monkeypatch.setattr(updater, "execute_router_update", lambda: {"state": "up-to-date"})
    state = self_update.new_state(_plan(router=True), automatic=False)
    self_update.run_worker(state["id"])
    final = self_update.read_state()
    assert final["status"] == "complete"
    assert final["plan"]["router"]["available"] is False
    assert final["plan"]["available"] is False


def test_ezui_install_failure_records_router_untouched(update_root, monkeypatch):
    monkeypatch.setattr(
        self_update,
        "download_bundle",
        lambda manifest, destination: destination.write_bytes(_bundle_bytes()),
    )
    router_calls = []

    def fail_install(extracted):
        raise CommandError("/usr/bin/python3", 1, "install failed")

    monkeypatch.setattr(self_update, "_install_bundle", fail_install)
    monkeypatch.setattr("ezui.core.service_restart.operation_lock", lambda: nullcontext())
    monkeypatch.setattr(
        updater,
        "execute_router_update",
        lambda: router_calls.append(1) or {"state": "started"},
    )
    state = self_update.new_state(_plan(ezui=True, router=True), automatic=False)
    self_update.run_worker(state["id"])
    final = self_update.read_state()
    assert final["status"] == "failed" and final["error"] == "failed"
    assert final["plan"]["ezui"]["available"] is True
    assert final["plan"]["router"]["available"] is True
    assert router_calls == []


def test_bundle_metadata_must_match_release_manifest(update_root, monkeypatch):
    monkeypatch.setattr(
        self_update,
        "download_bundle",
        lambda manifest, destination: destination.write_bytes(_bundle_bytes(commit="c" * 64)),
    )
    monkeypatch.setattr("ezui.core.service_restart.operation_lock", lambda: nullcontext())
    state = self_update.new_state(_plan(ezui=True), automatic=False)
    self_update.run_worker(state["id"])
    final = self_update.read_state()
    assert final["status"] == "failed"
    assert final["plan"]["ezui"]["available"] is True


def test_worker_is_blocked_by_service_maintenance_lock(update_root, monkeypatch):
    monkeypatch.setattr(
        self_update,
        "download_bundle",
        lambda manifest, destination: destination.write_bytes(_bundle_bytes()),
    )

    def busy():
        raise ApplicationError("maintenance operation is in progress", saved=False)

    monkeypatch.setattr("ezui.core.service_restart.operation_lock", busy)
    state = self_update.new_state(_plan(ezui=True), automatic=False)
    self_update.run_worker(state["id"])
    final = self_update.read_state()
    assert final["status"] == "failed"
    assert final["plan"]["ezui"]["available"] is True


def test_dashboard_update_status_accepts_operation_capability_after_session_loss(
    protected_app_client, monkeypatch
):
    client = protected_app_client.client
    state = self_update.new_state(_plan(ezui=True), automatic=False)
    client.cookies.delete("ezui_session")
    response = client.get("/dashboard/update.json", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    response = client.get(
        "/dashboard/update.json",
        headers={
            "X-EZUI-Update-Operation": state["id"],
            "X-EZUI-Update-Token": state["capability"],
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["update"]["state"] == "updating"
    assert payload["update"]["operation"] == state["id"]
    assert payload["update"]["capability"] == state["capability"]
