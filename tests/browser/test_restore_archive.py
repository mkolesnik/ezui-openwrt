"""S3 one-file restore and real refusals, with fail-closed LAB ownership."""

import gzip
import io
import json
import tarfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect
from tests.browser.support import lab_router
from tests.browser.support.navigation import goto
from tests.integration import restore_probe
from tests.timeouts import E2E_SERVICE_TIMEOUT_MS, E2E_SERVICE_TIMEOUT_S

_RESTORE_EVIDENCE = Path(".local/browser-restore")


@pytest.fixture
def rejected_restore_state(ezui):
    state = _restore_admission(ezui)
    state.rejected = False
    try:
        yield state
    finally:
        if not state.rejected:
            _abort_restore_inspection()
        try:
            after = restore_probe.remote("inspect_saved", state.spec)
            assert after["selected"] is None
            assert after["maintenance"] is None
            assert after["boot"] == state.before["boot"]
            assert after["incarnation"] == state.before["incarnation"]
            assert after["state"] == state.before["state"]
            assert lab_router.protected_state() == state.protected
        except BaseException:
            _abort_restore_inspection()


def _invalid_archive(kind, package):
    if kind == "gzip":
        return b"invalid gzip, no configuration payload"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as output:
        # Earlier valid member must never publish when later schema validation fails.
        for name, payload in (
            ("etc/config/" + package, b"config proof 'owned'\n option value 'harmless'\n"),
            ("etc/ezui/config.yaml", b"version: 99999\n"),
        ):
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            member.mode = 0o644
            output.addfile(member, io.BytesIO(payload))
    return gzip.compress(buffer.getvalue())


@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.parametrize("kind", ["gzip", "schema"])
def test_real_restore_rejection_retains_editable_upload_and_zero_mutation(
    ezui, rejected_restore_state, kind
):
    goto(ezui.page, ezui.config, "/settings")
    upload = ezui.page.locator("#backup-file")
    button = ezui.page.locator("#backup-restore")
    upload.set_input_files(
        {
            "name": "rejected.tar.gz",
            "mimeType": "application/gzip",
            "buffer": _invalid_archive(kind, rejected_restore_state.package),
        }
    )
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and urlsplit(response.url).path == "/settings/restore"
        )
    ) as response:
        button.click()
        button.click()
    assert response.value.status == 400
    payload = response.value.json()
    assert payload["ok"] is False and not payload.get("saved")
    rejected_restore_state.rejected = True
    expect(button).to_be_enabled()
    expect(upload).to_be_enabled()
    expect(ezui.page.locator("[data-restore-outcome]")).to_have_count(0)
    expected = {"kind": "http_resource", "status": 400, "path": "other"}
    assert ezui.console.metadata == [expected]
    assert len(ezui.console.errors) == 1
    ezui.console._errors.clear()
    ezui.console._metadata.clear()


def _one_member_archive(package, payload):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as output:
        member = tarfile.TarInfo("etc/config/" + package)
        member.mode = 0o644
        member.size = len(payload)
        output.addfile(member, io.BytesIO(payload))
    return gzip.compress(stream.getvalue())


def _abort_restore_inspection(reason="restore outcome/cleanup uncertain"):
    try:
        lab_router.require_inspection()
    finally:
        pytest.exit(f"{reason}; inspect retained ownership over SSH", returncode=1)


def _restore_evidence(path, value, *, create=False):
    import os

    flags = os.O_WRONLY | (os.O_CREAT | os.O_EXCL if create else os.O_TRUNC)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "w") as output:
        json.dump(value, output, indent=2)
        output.flush()
        os.fsync(output.fileno())


def _restore_admission(ezui):
    import hashlib
    import subprocess
    from pathlib import Path
    from types import SimpleNamespace

    assert lab_router._active
    assert urlsplit(ezui.config.base_url).hostname == lab_router._router().rsplit("@", 1)[-1]
    inventory = json.loads(Path("tests/integration/restore_consumers.json").read_text())
    names = subprocess.check_output(
        [
            "git",
            "-c",
            f"safe.directory={Path.cwd()}",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "ezui",
        ],
        text=True,
    ).splitlines()
    hashes = {
        "usr/lib/ezui/" + name: hashlib.sha256(Path(name).read_bytes()).hexdigest()
        for name in names
        if Path(name).is_file()
    }
    package = "ezui_s5_" + uuid.uuid4().hex
    payload = b"config proof 'owned'\n option value 'harmless'\n"
    spec = {
        "package": package,
        "original_absent": True,
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "source_hashes": hashes,
        "consumers": inventory,
        "repo_hashes": {
            name: hashlib.sha256(Path(source).read_bytes()).hexdigest()
            for name, source in inventory["repo_sources"].items()
        },
    }
    # LAB script writes this heredoc verbatim; derive it from checkout rather
    # than pinning a mutable repo script's generated bytes as a golden hash.
    lab_source = Path("tests/lab/lab-clients.sh").read_text()
    ping_source = lab_source.split("<< 'EOF'\n", 1)[1].split("\nEOF\n", 1)[0] + "\n"
    spec["repo_hashes"]["/tmp/ezui-mock-ping"] = hashlib.sha256(ping_source.encode()).hexdigest()
    try:
        before = restore_probe.remote("inspect_saved", spec)
        if before["maintenance"] is not None:
            raise restore_probe.InspectionRequired(
                "maintenance record present before restore; inspect the lab"
            )
        assert before["selected"] is None
        spec.update(boot=before["boot"], original_incarnation=before["incarnation"])
        restore_probe.remote("admit", spec)
        protected = lab_router.protected_state()
    except restore_probe.InspectionRequired as exc:
        _abort_restore_inspection(str(exc))
    except BaseException:
        _abort_restore_inspection()
    folder = _RESTORE_EVIDENCE
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    evidence = folder / (package + ".json")
    _restore_evidence(evidence, {"spec": spec, "baseline": before}, create=True)
    state = SimpleNamespace(
        package=package,
        attempted=False,
        completion=None,
        spec=spec,
        before=before,
        protected=protected,
        archive=_one_member_archive(package, payload),
        evidence=evidence,
    )
    return state


@pytest.fixture
def one_file_restore(ezui):
    state = _restore_admission(ezui)
    spec, before, protected = state.spec, state.before, state.protected
    evidence = state.evidence
    try:
        yield state
    finally:
        if state.attempted:
            try:
                if state.completion is None:
                    raise restore_probe.InspectionRequired("no conclusive completion")
                ezui.console.diagnostic_stage("cleanup", ezui.config.base_url)
                restore_probe.remote("cleanup", spec, state.completion)
                after = restore_probe.remote("inspect_saved", spec)
                assert after["selected"] is None and after["maintenance"] is None
                assert after["state"] == before["state"]
                assert after["boot"] == before["boot"]
                assert lab_router.protected_state() == protected
                _restore_evidence(
                    evidence,
                    {
                        "spec": spec,
                        "baseline": before,
                        "clean": True,
                        "console_events": ezui.console.metadata,
                    },
                )
            except BaseException:
                _abort_restore_inspection()


@pytest.mark.browser
@pytest.mark.slow
def test_single_unused_package_restore_restarts_then_cleans_only_owned_file(ezui, one_file_restore):
    import hashlib
    import time

    from tests.integration import restore_probe

    state = one_file_restore
    goto(ezui.page, ezui.config, "/settings")
    ezui.page.locator("#backup-file").set_input_files(
        {"name": "owned.tar.gz", "mimeType": "application/gzip", "buffer": state.archive}
    )
    _drain_browser_events(ezui.page)
    ezui.console.begin_restore_restart(ezui.config.base_url)
    with ezui.page.expect_response(
        lambda response: (
            response.request.method == "POST" and urlsplit(response.url).path == "/settings/restore"
        ),
        # Cold restore applies bounded network/DNS/firewall/UHTTPD and adblock
        # work synchronously; normal lab latency has exceeded 120 seconds.
        timeout=E2E_SERVICE_TIMEOUT_MS * 3,
    ) as response:
        ezui.console.diagnostic_stage("posting", ezui.config.base_url)
        state.attempted = True
        ezui.page.locator("#backup-restore").click()
        ezui.page.locator("#backup-restore").click()
    assert response.value.status == 202
    body = response.value.json()
    assert body["ok"] is True and body["pending"] is True
    ezui.console.diagnostic_stage("restart_wait", ezui.config.base_url)
    expect(ezui.page.locator("[data-restore-outcome]")).to_contain_text("requested")
    deadline = time.monotonic() + E2E_SERVICE_TIMEOUT_S
    ready = None
    while time.monotonic() < deadline:
        process = restore_probe.remote("process_state", state.spec)
        assert process["boot"] == state.before["boot"]
        if process["old_alive"] or not process["servers"]:
            time.sleep(0.25)
            continue
        assert len(process["servers"]) == 1
        identity = process["servers"][0]
        assert identity != state.before["incarnation"]
        candidate = restore_probe.remote("inspect_saved", state.spec)
        assert candidate["incarnation"] == identity
        try:
            response = ezui.page.request.get(ezui.config.base_url + "/healthz", timeout=3000)
            health = response.json()
            asset = ezui.page.request.get(
                ezui.config.base_url + "/static/ui.js",
                timeout=3000,
                headers={"Cache-Control": "no-cache"},
            )
        except PlaywrightError:
            time.sleep(0.25)
            continue
        assert (
            response.ok
            and health["ok"] is True
            and health["ready"] is True
            and health["service"] == "ezui"
            and health["boot"] == state.before["boot"]
        )
        assert asset.ok
        assert (
            hashlib.sha256(asset.body()).digest()
            == hashlib.sha256(Path("ezui/static/ui.js").read_bytes()).digest()
        )
        confirmed = restore_probe.remote("inspect_saved", state.spec)
        assert confirmed["incarnation"] == identity and confirmed["boot"] == state.before["boot"]
        assert confirmed["selected"] is not None
        assert confirmed["maintenance"] is None
        assert confirmed["state"] == state.before["state"]
        assert lab_router.protected_state() == state.protected
        ready = identity
        ezui.console.diagnostic_stage("ready", ezui.config.base_url)
        break
    assert ready is not None, "new-incarnation readiness not proven"
    state.completion = {
        "status": 202,
        "ok": True,
        "ready_incarnation": ready,
        "ready_after_incarnation": True,
        "wan_ready": True,
        "protected_state_equal": True,
        "deployed_identity_equal": True,
    }
    _finish_restart_console(ezui)


def _drain_browser_events(page):
    page.evaluate(
        "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )


def _finish_restart_console(ezui):
    _drain_browser_events(ezui.page)
    clock = ezui.page.evaluate("""async () => {
      const response = await fetch('/settings/clock.json', {cache: 'no-store'});
      return {ok: response.ok, body: await response.json()};
    }""")
    assert clock["ok"] is True and isinstance(clock["body"].get("now"), int)
    _drain_browser_events(ezui.page)
    ezui.console.end_restore_restart()
    # A focus event samples router time again with strict collection.
    with ezui.page.expect_response(
        lambda response: (
            urlsplit(response.url).path == "/settings/clock.json"
            and response.request.method == "GET"
        )
    ) as polled:
        ezui.page.evaluate("window.dispatchEvent(new Event('focus'))")
    assert polled.value.ok and isinstance(polled.value.json().get("now"), int)
    ezui.console.assert_clean()
