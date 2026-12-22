"""EZUI self-update checks, verified bundles, and detached update execution."""

from __future__ import annotations

import copy
import errno
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from ezui import __version__, paths
from ezui.core import bundle, files, system
from ezui.core import run as runner

log = logging.getLogger(__name__)

REPO = "mkolesnik/ezui-openwrt"
LATEST_MANIFEST_URL = f"https://github.com/{REPO}/releases/latest/download/ezui-release.json"
DOWNLOAD_BASE = f"https://github.com/{REPO}/releases/download"
RELEASE_PUBLIC_KEY = Path(__file__).with_name("release_pubkey.pem")
ALLOWED_HOSTS = frozenset(
    {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
)
REQUEST_TIMEOUT_SECONDS = 30
DOWNLOAD_TIMEOUT_SECONDS = 300
INSTALL_TIMEOUT_SECONDS = 600
MAX_MANIFEST_BYTES = 16 * 1024
MAX_SIGNATURE_BYTES = 1024
MAX_BUNDLE_BYTES = 32 * 1024 * 1024
MAX_BUNDLE_MEMBERS = 20000
MAX_BUNDLE_UNPACKED = 128 * 1024 * 1024
MAX_BUNDLE_GZIP = MAX_BUNDLE_UNPACKED + MAX_BUNDLE_MEMBERS * bundle.MAX_UNPACKED_PER_MEMBER
RETRY_DELAYS_SECONDS = (300, 600, 1200)
MAX_RETRY_WINDOW_SECONDS = 3600
BUSY_RETRY_SECONDS = 30
TERMINAL_STATE_TTL_MS = 300_000
STATE_VERSION = 1

_ID = re.compile(r"^[0-9a-f]{32}$")
_CAPABILITY = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_PYTHON = re.compile(r"^\d+\.\d+$")
_STATUSES = {"active", "retrying", "complete", "failed"}
_STAGES = {"", "ezui_download", "ezui_install", "router_update", "router_restart"}
_MANIFEST_FIELDS = ("tag", "asset", "sha256", "python", "commit")


class UpdateError(ValueError):
    """An update check or verification failed."""


class _UpdateFailure(Exception):
    def __init__(self, error: str):
        self.error = error
        super().__init__(error)


def _mono() -> float:
    return time.monotonic()


def _epoch_ms() -> int:
    return int(time.time() * 1000)


def _boot_id() -> str:
    return system.boot_id() or "unknown"


def current_version() -> str:
    return __version__


def _version_tuple(value: str) -> tuple[int, int, int]:
    if not isinstance(value, str):
        raise UpdateError("invalid release version")
    match = _VERSION.fullmatch(value)
    if not match:
        raise UpdateError("invalid release version")
    return tuple(int(part) for part in match.groups())


def _validate_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.hostname.lower() not in ALLOWED_HOSTS:
        raise UpdateError("release URL is not trusted")


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, timeout: int):
    _validate_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": f"EZUI/{__version__}",
        },
    )
    response = urllib.request.build_opener(_RedirectHandler()).open(request, timeout=timeout)
    try:
        _validate_url(response.geturl())
    except BaseException:
        response.close()
        raise
    return response


def _read_bounded(response, limit: int, deadline: float) -> bytes:
    length = response.headers.get("Content-Length")
    if length is not None:
        try:
            declared = int(length)
        except ValueError as exc:
            raise UpdateError("invalid release download length") from exc
        if declared > limit:
            raise UpdateError("release download exceeds size limit")
    data = bytearray()
    while chunk := response.read(64 * 1024):
        if _mono() >= deadline:
            raise UpdateError("release download timed out")
        data.extend(chunk)
        if len(data) > limit:
            raise UpdateError("release download exceeds size limit")
    return bytes(data)


def _fetch_bytes(url: str, *, limit: int, timeout: int = REQUEST_TIMEOUT_SECONDS) -> bytes:
    deadline = _mono() + timeout
    try:
        with _open(url, timeout) as response:
            return _read_bounded(response, limit, deadline)
    except UpdateError:
        raise
    except (OSError, EOFError, ValueError, urllib.error.URLError) as exc:
        raise UpdateError("release download failed") from exc


def validate_manifest(data: object) -> dict:
    if not isinstance(data, dict):
        raise UpdateError("release manifest is not an object")
    expected = {"schema", "version", "tag", "asset", "sha256", "python", "commit"}
    if set(data) != expected:
        raise UpdateError("release manifest has unexpected fields")
    if type(data.get("schema")) is not int or data["schema"] != 1:
        raise UpdateError("unsupported release manifest schema")
    version = data.get("version")
    _version_tuple(version)
    if data.get("tag") != f"v{version}":
        raise UpdateError("release tag does not match version")
    if data.get("asset") != f"ezui-{version}.tar.gz":
        raise UpdateError("release asset does not match version")
    if not isinstance(data.get("sha256"), str) or not _SHA256.fullmatch(data["sha256"]):
        raise UpdateError("invalid release checksum")
    if not isinstance(data.get("python"), str) or not _PYTHON.fullmatch(data["python"]):
        raise UpdateError("invalid release Python version")
    if not isinstance(data.get("commit"), str) or not _COMMIT.fullmatch(data["commit"]):
        raise UpdateError("invalid release commit")
    return {key: data[key] for key in sorted(expected)}


def verify_manifest_signature(
    manifest_bytes: bytes, signature: bytes, *, public_key: bytes | None = None
) -> None:
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise UpdateError("invalid release signature")
    key = public_key if public_key is not None else RELEASE_PUBLIC_KEY.read_bytes()
    with tempfile.TemporaryDirectory(prefix="ezui-verify-") as work:
        folder = Path(work)
        manifest = folder / "manifest.json"
        sig = folder / "manifest.sig"
        pub = folder / "release.pem"
        manifest.write_bytes(manifest_bytes)
        sig.write_bytes(signature)
        pub.write_bytes(key)
        try:
            runner.run(
                [
                    "openssl",
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-inkey",
                    str(pub),
                    "-rawin",
                    "-in",
                    str(manifest),
                    "-sigfile",
                    str(sig),
                ],
                timeout=10,
            )
        except (runner.CommandError, OSError) as exc:
            raise UpdateError("release signature verification failed") from exc


def _manifest_candidate() -> tuple[dict, bytes]:
    manifest_bytes = _fetch_bytes(LATEST_MANIFEST_URL, limit=MAX_MANIFEST_BYTES)
    try:
        data = json.loads(manifest_bytes)
    except (UnicodeError, ValueError) as exc:
        raise UpdateError("release manifest is invalid JSON") from exc
    return validate_manifest(data), manifest_bytes


def _authenticate_manifest(manifest: dict, manifest_bytes: bytes) -> dict:
    signature = _fetch_bytes(LATEST_MANIFEST_URL + ".sig", limit=MAX_SIGNATURE_BYTES)
    verify_manifest_signature(manifest_bytes, signature)
    expected_python = f"{sys.version_info[0]}.{sys.version_info[1]}"
    if manifest["python"] != expected_python:
        raise UpdateError("release requires a different Python version")
    return manifest


def fetch_verified_manifest() -> dict:
    manifest, manifest_bytes = _manifest_candidate()
    return _authenticate_manifest(manifest, manifest_bytes)


def check_latest() -> dict:
    current = current_version()
    manifest, manifest_bytes = _manifest_candidate()
    # An older or current release is never offered as an update, so it cannot
    # affect installation. Every newer candidate must be authenticated first.
    if _version_tuple(manifest["version"]) <= _version_tuple(current):
        return {
            "current_version": current,
            "target_version": current,
            "available": False,
        }
    manifest = _authenticate_manifest(manifest, manifest_bytes)
    return {
        "current_version": current,
        "target_version": manifest["version"],
        "available": True,
        **{key: manifest[key] for key in _MANIFEST_FIELDS},
    }


def manifest_from_plan(ezui_plan: dict) -> dict:
    if not isinstance(ezui_plan, dict) or ezui_plan.get("available") is not True:
        raise UpdateError("no EZUI update is planned")
    data = {
        "schema": 1,
        "version": ezui_plan.get("target_version"),
        **{key: ezui_plan.get(key) for key in _MANIFEST_FIELDS},
    }
    return validate_manifest(data)


def download_bundle(manifest: dict, destination: Path) -> None:
    manifest = validate_manifest(manifest)
    url = f"{DOWNLOAD_BASE}/{manifest['tag']}/{manifest['asset']}"
    deadline = _mono() + DOWNLOAD_TIMEOUT_SECONDS
    digest = hashlib.sha256()
    total = 0
    try:
        with _open(url, REQUEST_TIMEOUT_SECONDS) as response:
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    declared = int(length)
                except ValueError as exc:
                    raise UpdateError("invalid release bundle length") from exc
                if declared > MAX_BUNDLE_BYTES:
                    raise UpdateError("release bundle exceeds size limit")
            with destination.open("xb") as output:
                while chunk := response.read(64 * 1024):
                    if _mono() >= deadline:
                        raise UpdateError("release bundle download timed out")
                    total += len(chunk)
                    if total > MAX_BUNDLE_BYTES:
                        raise UpdateError("release bundle exceeds size limit")
                    output.write(chunk)
                    digest.update(chunk)
        if total == 0:
            raise UpdateError("release bundle is empty")
        if digest.hexdigest() != manifest["sha256"]:
            raise UpdateError("release bundle checksum mismatch")
    except UpdateError:
        destination.unlink(missing_ok=True)
        raise
    except (OSError, EOFError, ValueError, urllib.error.URLError) as exc:
        destination.unlink(missing_ok=True)
        raise UpdateError("release bundle download failed") from exc


def _state_path() -> Path:
    return paths.p("/tmp/ezui-update-state.json")


def _lock_path() -> Path:
    return paths.p("/tmp/ezui-update.lock")


@contextmanager
def _lock():
    path = _lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        os.fchmod(handle.fileno(), 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EAGAIN, errno.EACCES}:
                raise
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def worker_running() -> bool:
    with _lock() as owned:
        return not owned


def _validate_router_plan(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("invalid router plan")
    keys = {"target_version", "release_update", "package_updates", "available"}
    if set(value) != keys:
        raise ValueError("invalid router plan fields")
    if not isinstance(value["target_version"], str):
        raise ValueError("invalid router target")
    if type(value["release_update"]) is not bool or type(value["available"]) is not bool:
        raise ValueError("invalid router flags")
    if type(value["package_updates"]) is not int or value["package_updates"] < 0:
        raise ValueError("invalid package count")
    return value


def _validate_ezui_plan(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("invalid EZUI plan")
    required = {"current_version", "target_version", "available"}
    if not required <= set(value):
        raise ValueError("invalid EZUI plan fields")
    if type(value["available"]) is not bool:
        raise ValueError("invalid EZUI availability")
    _version_tuple(value["current_version"])
    _version_tuple(value["target_version"])
    if value["available"] is True:
        manifest_from_plan(value)
    elif not set(value) <= required | set(_MANIFEST_FIELDS):
        raise ValueError("invalid EZUI plan fields")
    return value


def _validate_plan(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {
        "router",
        "ezui",
        "available",
        "checked_at_ms",
    }:
        raise ValueError("invalid update plan")
    router = _validate_router_plan(value["router"])
    ezui = _validate_ezui_plan(value["ezui"])
    if type(value["available"]) is not bool or type(value["checked_at_ms"]) is not int:
        raise ValueError("invalid update plan flags")
    if value["available"] != (router["available"] or ezui["available"]):
        raise ValueError("inconsistent update plan availability")
    return value


def _validate_state(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("update state is not an object")
    expected = {
        "version",
        "id",
        "capability",
        "boot",
        "automatic",
        "window_start",
        "attempt",
        "status",
        "stage",
        "error",
        "plan",
        "retry",
        "result_version",
        "updated_ms",
    }
    if (
        set(value) != expected
        or type(value.get("version")) is not int
        or value["version"] != STATE_VERSION
    ):
        raise ValueError("invalid update state fields")
    if not isinstance(value["id"], str) or not _ID.fullmatch(value["id"]):
        raise ValueError("invalid update operation id")
    if not isinstance(value["capability"], str) or not _CAPABILITY.fullmatch(value["capability"]):
        raise ValueError("invalid update capability")
    if not isinstance(value["boot"], str) or not value["boot"]:
        raise ValueError("invalid update boot identity")
    if type(value["automatic"]) is not bool:
        raise ValueError("invalid automatic update flag")
    if (
        type(value["window_start"]) not in {int, float}
        or type(value["attempt"]) is not int
        or not 0 <= value["attempt"] <= 100
    ):
        raise ValueError("invalid update retry state")
    if value["status"] not in _STATUSES or value["stage"] not in _STAGES:
        raise ValueError("invalid update status")
    if not isinstance(value["error"], str) or not isinstance(value["result_version"], str):
        raise ValueError("invalid update result")
    _validate_plan(value["plan"])
    retry = value["retry"]
    if retry is not None:
        if not isinstance(retry, dict) or set(retry) != {
            "attempt",
            "window_start",
            "deadline",
            "deadline_ms",
        }:
            raise ValueError("invalid update retry")
        if (
            type(retry["attempt"]) is not int
            or not 1 <= retry["attempt"] <= 100
            or type(retry["window_start"]) not in {int, float}
            or type(retry["deadline"]) not in {int, float}
            or type(retry["deadline_ms"]) is not int
        ):
            raise ValueError("invalid update retry")
    if type(value["updated_ms"]) is not int:
        raise ValueError("invalid update timestamp")
    return value


def read_state() -> dict | None:
    path = _state_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        log.warning("EZUI update state is unreadable")
        return None
    try:
        state = _validate_state(json.loads(raw))
    except (ValueError, TypeError, KeyError) as exc:
        log.warning("EZUI update state is invalid (%s)", type(exc).__name__)
        return None
    if state["boot"] != _boot_id():
        path.unlink(missing_ok=True)
        return None
    if (
        state["status"] in {"complete", "failed"}
        and _epoch_ms() - state["updated_ms"] > TERMINAL_STATE_TTL_MS
    ):
        path.unlink(missing_ok=True)
        return None
    return state


def write_state(state: dict) -> None:
    validated = _validate_state(state)
    files.write_atomic(_state_path(), json.dumps(validated, separators=(",", ":")), mode=0o600)


def remove_state(operation_id: str | None = None) -> None:
    if operation_id:
        state = read_state()
        if state is None or state["id"] != operation_id:
            return
    _state_path().unlink(missing_ok=True)


def new_state(
    plan: dict,
    *,
    automatic: bool,
    window_start: float | None = None,
    attempt: int = 0,
) -> dict:
    plan = _validate_plan(copy.deepcopy(plan))
    state = {
        "version": STATE_VERSION,
        "id": secrets.token_hex(16),
        "capability": secrets.token_urlsafe(32),
        "boot": _boot_id(),
        "automatic": bool(automatic),
        "window_start": _mono() if window_start is None else float(window_start),
        "attempt": int(attempt),
        "status": "active",
        "stage": "",
        "error": "",
        "plan": plan,
        "retry": None,
        "result_version": "",
        "updated_ms": _epoch_ms(),
    }
    write_state(state)
    return state


def authorize(operation_id: str, capability: str) -> bool:
    if not operation_id or not capability:
        return False
    state = read_state()
    return bool(
        state
        and state["id"] == operation_id
        and hmac.compare_digest(state["capability"], capability)
    )


def launch(operation_id: str) -> None:
    if not _ID.fullmatch(operation_id):
        raise UpdateError("invalid update operation")
    try:
        runner.run_detached(["/usr/bin/python3", "-m", "ezui.core.self_update", operation_id])
    except (runner.CommandError, OSError) as exc:
        raise UpdateError("update worker launch failed") from exc


def schedule_retry(state: dict, error: str) -> dict:
    state["error"] = error
    state["retry"] = None
    state["stage"] = ""
    attempt = state["attempt"]
    now = _mono()
    now_ms = _epoch_ms()
    if state["automatic"] and attempt < len(RETRY_DELAYS_SECONDS):
        delay = RETRY_DELAYS_SECONDS[attempt]
        if now + delay <= state["window_start"] + MAX_RETRY_WINDOW_SECONDS:
            state["status"] = "retrying"
            state["retry"] = {
                "attempt": attempt + 1,
                "window_start": state["window_start"],
                "deadline": now + delay,
                "deadline_ms": now_ms + delay * 1000,
            }
            state["updated_ms"] = now_ms
            return state
    state["status"] = "failed"
    state["updated_ms"] = now_ms
    return state


def reschedule_busy_retry(state: dict) -> dict:
    now = _mono()
    now_ms = _epoch_ms()
    state["status"] = "retrying"
    state["retry"] = {
        "attempt": state["attempt"],
        "window_start": state["window_start"],
        "deadline": now + BUSY_RETRY_SECONDS,
        "deadline_ms": now_ms + BUSY_RETRY_SECONDS * 1000,
    }
    state["updated_ms"] = now_ms
    return state


def _set_stage(state: dict, stage: str) -> None:
    state["status"] = "active"
    state["stage"] = stage
    state["error"] = ""
    state["updated_ms"] = _epoch_ms()
    write_state(state)


def _install_bundle(extracted: Path) -> None:
    environment = {
        "PYTHONPATH": f"{extracted}:{extracted / 'site'}",
    }
    runner.run(
        ["/usr/bin/python3", "-m", "ezui.setup", "install", str(extracted)],
        timeout=INSTALL_TIMEOUT_SECONDS,
        env=environment,
    )


def _perform_update(state: dict) -> None:
    plan = state["plan"]
    if plan["ezui"]["available"]:
        planned = manifest_from_plan(plan["ezui"])
        manifest = fetch_verified_manifest()
        if any(manifest[key] != planned[key] for key in _MANIFEST_FIELDS):
            log.warning("EZUI release changed or plan does not match the signed manifest")
            raise _UpdateFailure("failed")
        _set_stage(state, "ezui_download")
        with tempfile.TemporaryDirectory(prefix="ezui-update-") as work:
            folder = Path(work)
            bundle_path = folder / manifest["asset"]
            try:
                download_bundle(manifest, bundle_path)
            except UpdateError as exc:
                if "timed out" in str(exc):
                    raise _UpdateFailure("timeout") from exc
                raise _UpdateFailure("failed") from exc
            _set_stage(state, "ezui_install")
            extracted = folder / "bundle"
            try:
                info = bundle.extract(
                    bundle_path,
                    extracted,
                    max_members=MAX_BUNDLE_MEMBERS,
                    max_bytes=MAX_BUNDLE_UNPACKED,
                    max_unpacked=MAX_BUNDLE_GZIP,
                    python=manifest["python"],
                )
            except bundle.BundleError as exc:
                log.warning("EZUI bundle verification failed (%s)", type(exc).__name__)
                raise _UpdateFailure("failed") from exc
            if (
                info["version"] != manifest["version"]
                or info["python"] != manifest["python"]
                or info["commit"] != manifest["commit"]
                or info["dirty"] is not False
            ):
                log.warning("EZUI bundle metadata does not match release manifest")
                raise _UpdateFailure("failed")
            from ezui.core import service_restart
            from ezui.core.application import ApplicationError

            try:
                with service_restart.operation_lock():
                    _install_bundle(extracted)
            except runner.CommandError as exc:
                log.warning("EZUI install failed (%s code=%s)", exc.argv0, exc.returncode)
                raise _UpdateFailure("timeout" if exc.returncode == 124 else "failed") from exc
            except (ApplicationError, OSError) as exc:
                log.warning("EZUI install failed (%s)", type(exc).__name__)
                raise _UpdateFailure("failed") from exc
            plan["ezui"].update(
                current_version=manifest["version"],
                target_version=manifest["version"],
                available=False,
            )
            for field in _MANIFEST_FIELDS:
                plan["ezui"].pop(field, None)
            plan["available"] = plan["router"]["available"]
            state["plan"] = plan
            state["result_version"] = manifest["version"]
            state["updated_ms"] = _epoch_ms()
            write_state(state)
    if plan["router"]["available"]:
        _set_stage(state, "router_update")
        from ezui.core import updater as updater_module

        result = updater_module.execute_router_update()
        outcome = result.get("state", "failed")
        if outcome == "started":
            state["status"] = "active"
            state["stage"] = "router_restart"
            state["error"] = ""
            state["updated_ms"] = _epoch_ms()
            write_state(state)
            return
        if outcome == "up-to-date":
            plan["router"]["available"] = False
            plan["available"] = False
            state["plan"] = plan
            state["updated_ms"] = _epoch_ms()
            write_state(state)
        else:
            raise _UpdateFailure(outcome)
    state["status"] = "complete"
    state["stage"] = ""
    state["error"] = ""
    state["retry"] = None
    plan["available"] = False
    state["plan"] = plan
    state["updated_ms"] = _epoch_ms()
    write_state(state)


def run_worker(operation_id: str) -> None:
    if not _ID.fullmatch(operation_id):
        return
    with _lock() as owned:
        if not owned:
            return
        state = read_state()
        if state is None or state["id"] != operation_id or state["status"] != "active":
            return
        try:
            _perform_update(state)
        except _UpdateFailure as exc:
            schedule_retry(state, exc.error)
            write_state(state)
        except Exception as exc:
            log.warning("EZUI update worker failed (%s)", type(exc).__name__)
            schedule_retry(state, "failed")
            write_state(state)


def main() -> None:
    if len(sys.argv) == 2:
        run_worker(sys.argv[1])


if __name__ == "__main__":
    main()
