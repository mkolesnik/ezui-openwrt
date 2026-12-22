"""Bounded OpenWrt runtime-service restart with durable completion evidence."""

import errno
import fcntl
import hmac
import json
import logging
import os
import re
import secrets
import signal
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from ezui import config as config_module
from ezui import paths
from ezui.core import files, uci
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError, command_budget, run, run_detached

SERVICE_RESTART_SECONDS = 75
REQUEST_TIMEOUT_SECONDS = 2
POLL_SECONDS = 0.5
_ID = re.compile(r"^[a-f0-9]{32}$")
_CAPABILITY = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_ACTIVE = {"accepted", "running", "waiting"}
_MAINTENANCE_KINDS = {"service", "reboot", "adblock"}
_H13_KINDS = {"service", "reboot"}
ADBLOCK_RECOVERY_SECONDS = 360
_LOG = logging.getLogger(__name__)
_LOCAL = threading.local()

# Keep this inventory explicit. Restarting arbitrary init scripts would include
# user services and can remove the only management path during recovery.
_BASE_STEPS = (
    ("network", ("/etc/init.d/network", "reload")),
    ("firewall", ("/etc/init.d/firewall", "reload")),
    ("dnsmasq", ("/etc/init.d/dnsmasq", "restart")),
)
_MANAGEMENT_STEPS = (
    ("dropbear", ("/etc/init.d/dropbear", "restart")),
    ("uhttpd", ("/etc/init.d/uhttpd", "restart")),
    ("ezui", ("/etc/init.d/ezui", "restart")),
)
_REQUIRED_READINESS = ("network", "firewall", "dnsmasq", "ssh", "uhttpd", "ezui")


def _state_path() -> Path:
    return paths.p("/tmp/ezui-service-restart.json")


def _maintenance_path() -> Path:
    return paths.p("/tmp/ezui-maintenance.json")


def _adblock_runtime_path() -> Path:
    return paths.p("/tmp/ezui-adblock-runtime.json")


def _lock_path(name: str) -> Path:
    if name not in {"state", "worker", "maintenance", "adblock"}:
        raise ValueError("bad service restart lock")
    return paths.p(
        "/tmp/ezui-maintenance.lock"
        if name == "maintenance"
        else "/tmp/ezui-adblock.lock"
        if name == "adblock"
        else f"/tmp/ezui-service-restart-{name}.lock"
    )


@contextmanager
def _lock(name: str, *, blocking: bool = True) -> Iterator[bool]:
    path = _lock_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        os.fchmod(handle.fileno(), 0o600)
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(handle, flags)
        except OSError as exc:
            if blocking or exc.errno not in {errno.EAGAIN, errno.EACCES}:
                raise
            yield False
            return
        yield True


def _clock() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _boot_id() -> str:
    from ezui.core import system

    return system.boot_id()


def _new_state(
    operation_id: str,
    capability: str,
    boot: str,
    steps: list[tuple[str, tuple[str, ...]]],
) -> dict:
    now = _clock()
    return {
        "version": 1,
        "id": operation_id,
        "capability": capability,
        "boot": boot,
        "state": "accepted",
        "started": now,
        "deadline": now + SERVICE_RESTART_SECONDS,
        "services": [name for name, _argv in steps],
        "commands": [{"name": name, "argv": list(argv)} for name, argv in steps],
        "completed": [],
        "current": "",
        "error": "",
        "readiness": {name: False for name in _REQUIRED_READINESS},
        "evidence": {
            "ezui_pid_before": None,
            "ezui_pid_after": None,
            "ezui_pid_changed": False,
            "saw_ezui_down": False,
        },
    }


def _validate_state(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("service restart record is not an object")
    if value.get("version") != 1 or not _ID.fullmatch(str(value.get("id") or "")):
        raise ValueError("service restart record has an invalid identity")
    if not isinstance(value.get("capability"), str) or not _CAPABILITY.fullmatch(
        value["capability"]
    ):
        raise ValueError("service restart record has invalid authorization")
    if not isinstance(value.get("boot"), str) or not value["boot"]:
        raise ValueError("service restart record has no boot identity")
    if value.get("state") not in _ACTIVE | {"complete", "failed"}:
        raise ValueError("service restart record has an invalid state")
    if (
        isinstance(value.get("started"), bool)
        or not isinstance(value.get("started"), (int, float))
        or isinstance(value.get("deadline"), bool)
        or not isinstance(value.get("deadline"), (int, float))
        or value["deadline"] < value["started"]
    ):
        raise ValueError("service restart record has invalid timing")
    if not isinstance(value.get("services"), list) or not all(
        isinstance(item, str) and item for item in value["services"]
    ):
        raise ValueError("service restart record has invalid services")
    commands = value.get("commands")
    if not isinstance(commands, list) or len(commands) != len(value["services"]):
        raise ValueError("service restart record has invalid commands")
    for command, name in zip(commands, value["services"]):
        if (
            not isinstance(command, dict)
            or command.get("name") != name
            or not isinstance(command.get("argv"), list)
            or not command["argv"]
            or not all(isinstance(item, str) and item for item in command["argv"])
        ):
            raise ValueError("service restart record has invalid commands")
    if not isinstance(value.get("completed"), list) or not all(
        isinstance(item, str) for item in value["completed"]
    ):
        raise ValueError("service restart record has invalid completion")
    if not isinstance(value.get("readiness"), dict) or not all(
        isinstance(item, bool) for item in value["readiness"].values()
    ):
        raise ValueError("service restart record has invalid readiness")
    if not isinstance(value.get("evidence"), dict):
        raise ValueError("service restart record has invalid evidence")
    return value


def _read_locked() -> dict | None:
    try:
        value = json.loads(_state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ApplicationError("service restart state requires inspection", saved=False) from exc
    try:
        state = _validate_state(value)
    except ValueError as exc:
        raise ApplicationError("service restart state requires inspection", saved=False) from exc
    if state["state"] in _ACTIVE and _clock() >= float(state["deadline"]):
        state["state"] = "failed"
        state["current"] = ""
        state["error"] = "Service restart timed out before completion."
        _write_locked(state)
    return state


def _write_locked(state: dict) -> None:
    files.write_atomic(_state_path(), json.dumps(state, separators=(",", ":")))


def _read_maintenance_locked(
    *, repair_service_state: bool = True, recover_adblock: bool = True
) -> dict | None:
    try:
        value = json.loads(_maintenance_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ApplicationError("maintenance state requires inspection", saved=False) from exc
    if (
        not isinstance(value, dict)
        or value.get("version") != 1
        or value.get("kind") not in _MAINTENANCE_KINDS
        or not _ID.fullmatch(str(value.get("id") or ""))
        or not isinstance(value.get("boot"), str)
        or not value.get("boot")
        or isinstance(value.get("deadline"), bool)
        or not isinstance(value.get("deadline"), (int, float))
        or value.get("state") not in {"pending", "failed"}
    ):
        raise ApplicationError("maintenance state requires inspection", saved=False)
    if value["state"] == "failed" and value["kind"] in _H13_KINDS:
        _maintenance_path().unlink(missing_ok=True)
        return None
    if value["kind"] == "adblock" and value["state"] == "failed" and recover_adblock:
        return _recover_adblock_locked(value)
    if (
        value["state"] == "pending"
        and _clock() >= float(value["deadline"])
        and not (value["kind"] == "adblock" and _adblock_owner_active())
    ):
        if value["kind"] == "adblock":
            if recover_adblock:
                return _recover_adblock_locked(value)
            value["state"] = "failed"
            value["error"] = "Adblock recovery exceeded its bounded window; retry."
            _write_maintenance_locked(value)
        else:
            _maintenance_path().unlink(missing_ok=True)
            return None
    elif value["state"] == "pending" and value["kind"] in {"service", "reboot"}:
        current_boot = _boot_id()
        if not current_boot:
            raise ApplicationError("machine boot identity is unavailable", saved=False)
        if current_boot != value["boot"]:
            if value["kind"] == "service" and repair_service_state:
                with _lock("state"):
                    state = _read_locked()
                    if state and state["id"] == value["id"] and state["state"] in _ACTIVE:
                        state["state"] = "failed"
                        state["current"] = ""
                        state["error"] = "Machine reboot detected during service restart."
                        _write_locked(state)
            _maintenance_path().unlink(missing_ok=True)
            return None
        elif value["kind"] == "service" and repair_service_state:
            # The detached worker writes the terminal state before releasing
            # its maintenance lock. If it dies in that small window, startup
            # must retire only the reservation belonging to that terminal op.
            with _lock("state"):
                state = _read_locked()
                if (
                    state
                    and state["id"] == value["id"]
                    and state["state"]
                    in (
                        "complete",
                        "failed",
                    )
                ):
                    _maintenance_path().unlink(missing_ok=True)
                    return None
    return value


def _write_maintenance_locked(value: dict) -> None:
    files.write_atomic(_maintenance_path(), json.dumps(value, separators=(",", ":")))


def _read_adblock_runtime() -> dict | None:
    try:
        value = json.loads(_adblock_runtime_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    if (
        not isinstance(value, dict)
        or not _ID.fullmatch(str(value.get("id") or ""))
        or not isinstance(value.get("runtime"), dict)
        or not isinstance(value["runtime"].get("pid"), str)
        or not value["runtime"]["pid"].isdigit()
        or int(value["runtime"]["pid"]) <= 0
        or not isinstance(value["runtime"].get("start"), str)
        or not isinstance(value["runtime"].get("cmdline"), str)
    ):
        return None
    return value


def record_adblock_runtime(operation_id: str, runtime: dict) -> None:
    if (
        not _ID.fullmatch(operation_id)
        or runtime.get("known") is not True
        or not isinstance(runtime.get("pid"), str)
        or not isinstance(runtime.get("start"), str)
        or not isinstance(runtime.get("cmdline"), str)
        or not runtime["pid"]
        or not runtime["start"]
        or not runtime["cmdline"]
    ):
        return
    files.write_atomic(
        _adblock_runtime_path(),
        json.dumps(
            {
                "id": operation_id,
                "runtime": {
                    "pid": runtime["pid"],
                    "start": runtime["start"],
                    "cmdline": runtime["cmdline"],
                },
            },
            separators=(",", ":"),
        ),
    )


def clear_adblock_runtime(operation_id: str) -> None:
    value = _read_adblock_runtime()
    if value and value["id"] == operation_id:
        _adblock_runtime_path().unlink(missing_ok=True)


def current_adblock_operation() -> str | None:
    operation_id = getattr(_LOCAL, "adblock_operation", "")
    return operation_id or None


def _clear_maintenance_locked(operation_id: str) -> None:
    value = _read_maintenance_locked(recover_adblock=False)
    if value and value["id"] == operation_id:
        _maintenance_path().unlink(missing_ok=True)


def _retire_stale_service_state_locked(state: dict | None, current_boot: str) -> dict | None:
    if state and state["state"] in _ACTIVE and state["boot"] != current_boot:
        state["state"] = "failed"
        state["current"] = ""
        state["error"] = "Machine reboot detected during service restart."
        _write_locked(state)
    return state


def _clear_maintenance(operation_id: str) -> None:
    if getattr(_LOCAL, "maintenance", False):
        _clear_maintenance_locked(operation_id)
        return
    with _lock("maintenance"):
        _clear_maintenance_locked(operation_id)


def _adblock_runtime_running() -> bool:
    return _adblock_runtime_identity() is not None


def _adblock_runtime_identity() -> dict | None:
    try:
        from ezui.core import adblock as adblock_core

        return adblock_core.runtime_identity()
    except (OSError, RuntimeError):
        return None


def _adblock_owner_active() -> bool:
    with _lock("adblock", blocking=False) as owner:
        return not owner


def _adblock_busy() -> bool:
    with _lock("adblock", blocking=False) as owned:
        if not owned:
            return True
    return _adblock_runtime_running()


def _adblock_runtime_owned() -> bool:
    record = _read_adblock_runtime()
    if not record:
        return False
    return _adblock_runtime_matches(record, _adblock_runtime_identity())


def _adblock_runtime_matches(record: dict | None, current: dict | None) -> bool:
    return bool(
        record
        and current
        and current.get("known") is True
        and current.get("pid") == record["runtime"]["pid"]
        and current.get("start") == record["runtime"]["start"]
        and current.get("cmdline") == record["runtime"]["cmdline"]
    )


def _clear_adblock_recovery_locked(value: dict) -> None:
    clear_adblock_runtime(value["id"])
    _maintenance_path().unlink(missing_ok=True)


def _fail_adblock_recovery_locked(value: dict, error: str) -> dict:
    value["state"] = "failed"
    value["error"] = error
    _write_maintenance_locked(value)
    return value


def _wait_adblock_gone(runtime: dict, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        current = _adblock_runtime_identity()
        if current is None:
            return True
        if not _adblock_runtime_matches({"runtime": runtime}, current):
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.05, remaining))


def _signal_owned_adblock(runtime: dict, signum: int) -> bool:
    current = _adblock_runtime_identity()
    if not _adblock_runtime_matches({"runtime": runtime}, current):
        return False
    try:
        os.kill(int(runtime["pid"]), signum)
    except ProcessLookupError:
        return _adblock_runtime_identity() is None
    except OSError:
        return False
    return _wait_adblock_gone(runtime)


def _force_stop_adblock(runtime: dict) -> bool:
    if _signal_owned_adblock(runtime, signal.SIGTERM):
        return True
    # Re-check the full identity before escalating. A reused PID is never
    # allowed to receive SIGKILL from this recovery path.
    if not _adblock_runtime_matches({"runtime": runtime}, _adblock_runtime_identity()):
        return False
    return _signal_owned_adblock(runtime, signal.SIGKILL)


def _recover_adblock_locked(value: dict) -> dict | None:
    """Retry and, only with exact identity proof, terminate orphaned adblock."""
    record = _read_adblock_runtime()
    current = _adblock_runtime_identity()
    if current is None:
        if value["state"] == "failed":
            _clear_adblock_recovery_locked(value)
            return None
        value["state"] = "failed"
        value["error"] = "Adblock reservation expired."
        _write_maintenance_locked(value)
        return value
    if not _adblock_runtime_matches(record, current):
        return _fail_adblock_recovery_locked(
            value, "Adblock runtime identity changed; inspect and retry."
        )
    try:
        run(["/etc/init.d/adblock", "stop"], timeout=30)
    except (CommandError, OSError) as exc:
        _LOG.error("adblock stop failed (%s)", type(exc).__name__)
    current = _adblock_runtime_identity()
    if current is None:
        _clear_adblock_recovery_locked(value)
        return None
    if not _adblock_runtime_matches(record, current):
        return _fail_adblock_recovery_locked(
            value, "Adblock runtime identity changed; inspect and retry."
        )
    runtime = record["runtime"]
    if _force_stop_adblock(runtime):
        _clear_adblock_recovery_locked(value)
        return None
    return _fail_adblock_recovery_locked(value, "Adblock runtime did not stop; inspect and retry.")


def reconcile_adblock() -> bool:
    """Keep an adblock reservation while its owner or init process is alive."""
    with _lock("maintenance", blocking=False) as owned:
        if not owned:
            return True
        record = _read_maintenance_locked(recover_adblock=True)
        if not record or record["kind"] != "adblock":
            with _lock("adblock", blocking=False) as owner:
                return not owner
        if record["state"] == "failed":
            return False
        with _lock("adblock", blocking=False) as owner:
            if owner and not _adblock_runtime_running():
                _clear_maintenance_locked(record["id"])
                return False
        return True


def adblock_recovery_error() -> str:
    """Return a durable adblock recovery failure without making it active."""
    with _lock("maintenance", blocking=False) as owned:
        if not owned:
            return ""
        record = _read_maintenance_locked(recover_adblock=False)
        if record and record["kind"] == "adblock" and record["state"] == "failed":
            return str(record.get("error") or "Adblock recovery requires inspection.")
    return ""


def _blocks_mutation(record: dict | None) -> bool:
    return bool(record and record["state"] == "pending" and record["kind"] in _H13_KINDS)


def _ensure_idle_state(*, include_maintenance: bool = True, allow_reboot: bool = False) -> None:
    if include_maintenance and not getattr(_LOCAL, "maintenance", False):
        with _lock("maintenance"):
            record = _read_maintenance_locked(recover_adblock=False)
            if record and record["state"] == "pending":
                if not (allow_reboot and record["kind"] == "reboot"):
                    raise ApplicationError(
                        "maintenance operation is in progress; retry when recovery completes",
                        saved=False,
                    )
    with _lock("state"):
        state = _read_locked()
        if state and state["state"] in _ACTIVE:
            raise ApplicationError(
                "service restart is in progress; retry when service recovery completes", saved=False
            )


@contextmanager
def mutation_guard() -> Iterator[None]:
    """Block settings/service mutations while a maintenance operation owns the stack."""
    reentrant = bool(getattr(_LOCAL, "maintenance", False))
    with operation_lock():
        if reentrant:
            _ensure_idle_state(include_maintenance=False)
        yield


@contextmanager
def operation_lock() -> Iterator[None]:
    """Acquire maintenance ownership before LAN/UCI mutation ownership."""
    if getattr(_LOCAL, "maintenance", False):
        yield
        return
    with _lock("maintenance", blocking=False) as owned:
        if not owned:
            raise ApplicationError(
                "maintenance operation is in progress; retry when recovery completes",
                saved=False,
            )
        _LOCAL.maintenance = True
        try:
            if _blocks_mutation(_read_maintenance_locked(recover_adblock=False)):
                raise ApplicationError(
                    "maintenance operation is in progress; retry when recovery completes",
                    saved=False,
                )
            _ensure_idle_state(include_maintenance=False)
            yield
        finally:
            _LOCAL.maintenance = False


def _public_state(state: dict | None) -> dict:
    if state is None:
        return {
            "ok": True,
            "id": "",
            "state": "idle",
            "boot": "",
            "services": [],
            "completed": [],
            "current": "",
            "readiness": {},
            "evidence": {},
            "error": "",
        }
    return {
        "ok": True,
        "id": state["id"],
        "state": state["state"],
        "boot": state["boot"],
        "services": list(state["services"]),
        "completed": list(state["completed"]),
        "current": state["current"],
        "readiness": dict(state["readiness"]),
        "evidence": dict(state["evidence"]),
        "error": state["error"],
    }


def status(operation_id: str | None = None) -> dict:
    with _lock("state"):
        state = _read_locked()
        if operation_id and (state is None or state["id"] != operation_id):
            return {
                "ok": False,
                "id": operation_id,
                "state": "unknown",
                "error": "Unknown service restart operation.",
            }
        return _public_state(state)


def authorize(operation_id: str, capability: str) -> bool:
    if not operation_id or not capability:
        return False
    with _lock("state"):
        state = _read_locked()
        return bool(
            state
            and state["id"] == operation_id
            and hmac.compare_digest(state["capability"], capability)
        )


def active() -> bool:
    with _lock("state"):
        state = _read_locked()
        return bool(state and state["state"] in _ACTIVE)


def ensure_not_active(*, allow_reboot: bool = False) -> None:
    _ensure_idle_state(
        include_maintenance=not getattr(_LOCAL, "maintenance", False),
        allow_reboot=allow_reboot,
    )


def _dropbear_enabled() -> bool:
    try:
        body = uci.show("dropbear").get("main", {})
    except (CommandError, OSError):
        # Dropbear is the management path on the supported image. If its UCI
        # section cannot be inspected, fail the operation instead of guessing.
        raise ApplicationError("SSH service inventory", saved=False)
    return str(body.get("enable") or "1") not in {"0", "false", "no"}


def _services() -> list[tuple[str, tuple[str, ...]]]:
    steps = list(_BASE_STEPS)
    if _dropbear_enabled():
        steps.append(_MANAGEMENT_STEPS[0])
    steps.extend(_MANAGEMENT_STEPS[1:])
    return steps


def _validate_identity(operation_id: str, capability: str) -> None:
    if not _ID.fullmatch(operation_id) or not _CAPABILITY.fullmatch(capability):
        raise ApplicationError("invalid maintenance operation identity", saved=False)


def _reserve_maintenance_locked(kind: str, operation_id: str, boot: str, deadline: float) -> None:
    # Service/reboot callers have already performed one recovery pass while
    # holding the reservation gate; do not repeat a bounded adblock stop here.
    current = _read_maintenance_locked(repair_service_state=False, recover_adblock=False)
    if kind in _H13_KINDS and _adblock_busy():
        if current and current["kind"] == "adblock" and current["state"] == "failed":
            raise ApplicationError(current["error"], saved=False)
        raise ApplicationError("adblock restart is in progress; retry when complete", saved=False)
    if (
        current
        and current["state"] == "pending"
        and current["kind"] == "adblock"
        and not _adblock_busy()
    ):
        current["state"] = "failed"
        current["error"] = "Stale adblock reservation retired."
        _write_maintenance_locked(current)
    if current and current["state"] == "pending":
        raise ApplicationError(
            "maintenance operation is already in progress; retry when complete", saved=False
        )
    _write_maintenance_locked(
        {
            "version": 1,
            "kind": kind,
            "id": operation_id,
            "boot": boot,
            "state": "pending",
            "deadline": deadline,
            "error": "",
        }
    )


def request(operation_id: str, capability: str) -> dict:
    """Reserve one service restart before its post-response worker starts."""
    from ezui.core import lan_transition

    _validate_identity(operation_id, capability)
    boot = _boot_id()
    if not boot:
        raise ApplicationError("machine boot identity is unavailable", saved=False)
    # The LAN operation gate makes reservation atomic with an already-running
    # address transition. LAN callers inspect this durable record after taking
    # that same gate, so no new transition can race the reservation.
    with _lock("maintenance", blocking=False) as owned:
        if not owned:
            raise ApplicationError(
                "maintenance operation is in progress; retry when complete", saved=False
            )
        _LOCAL.maintenance = True
        try:
            with lan_transition.operation(["network"], blocking=False):
                with _lock("state"):
                    maintenance = _read_maintenance_locked(
                        repair_service_state=False, recover_adblock=True
                    )
                    if (
                        maintenance
                        and maintenance["state"] == "pending"
                        and maintenance["kind"] == "adblock"
                    ):
                        if _adblock_busy():
                            raise ApplicationError(
                                "adblock restart is in progress; retry when complete", saved=False
                            )
                        maintenance["state"] = "failed"
                        maintenance["error"] = "Stale adblock reservation retired."
                        _write_maintenance_locked(maintenance)
                    state = _read_locked()
                    state = _retire_stale_service_state_locked(state, boot)
                    if state and state["state"] in _ACTIVE:
                        raise ApplicationError(
                            "service restart is already in progress; retry when complete",
                            saved=False,
                        )
                    steps = _services()
                    deadline = _clock() + SERVICE_RESTART_SECONDS
                    _reserve_maintenance_locked("service", operation_id, boot, deadline)
                    state = _new_state(operation_id, capability, boot, steps)
                    state["deadline"] = deadline
                    _write_locked(state)
                    result = _public_state(state)
                    result["capability"] = state["capability"]
                    return result
        finally:
            _LOCAL.maintenance = False


def reserve_reboot(boot: str) -> str:
    from ezui.core import lan_transition

    current_boot = _boot_id()
    if not boot or not current_boot or boot != current_boot:
        raise ApplicationError("machine boot identity is unavailable", saved=False)
    operation_id = secrets.token_hex(16)
    with _lock("maintenance", blocking=False) as owned:
        if not owned:
            raise ApplicationError(
                "maintenance operation is in progress; retry when complete", saved=False
            )
        _LOCAL.maintenance = True
        try:
            with lan_transition.operation(["network"], blocking=False):
                with _lock("state"):
                    _read_maintenance_locked(repair_service_state=False, recover_adblock=True)
                    state = _read_locked()
                    state = _retire_stale_service_state_locked(state, current_boot)
                    if state and state["state"] in _ACTIVE:
                        raise ApplicationError(
                            "service restart is in progress; retry when recovery completes",
                            saved=False,
                        )
                    _reserve_maintenance_locked("reboot", operation_id, boot, _clock() + 120)
        finally:
            _LOCAL.maintenance = False
    return operation_id


def settle() -> None:
    """Release maintenance reservations left by a completed machine reboot."""
    # The detached worker deliberately keeps this reservation while EZUI is
    # being replaced. Startup must bind and serve first; waiting here would
    # deadlock the worker's readiness probe.
    with _lock("maintenance", blocking=False) as owned:
        if owned:
            _read_maintenance_locked(recover_adblock=True)


def clear_reboot(operation_id: str) -> None:
    _clear_maintenance(operation_id)


@contextmanager
def adblock_reservation() -> Iterator[None]:
    """Reserve adblock runtime work without holding the global flock while it converges."""
    operation_id = secrets.token_hex(16)
    boot = _boot_id() or "unknown"
    maintenance = _lock("maintenance", blocking=False)
    adblock = _lock("adblock", blocking=False)
    maintenance_reentrant = bool(getattr(_LOCAL, "maintenance", False))
    maintenance_owned = maintenance_reentrant
    maintenance_acquired = False
    adblock_owned = False
    try:
        if not maintenance_reentrant:
            maintenance_owned = maintenance.__enter__()
            maintenance_acquired = maintenance_owned
        if not maintenance_owned:
            raise ApplicationError(
                "maintenance operation is in progress; retry when recovery completes",
                saved=False,
            )
        adblock_owned = adblock.__enter__()
        if not adblock_owned:
            raise ApplicationError("adblock restart is already in progress", saved=False)
        record = _read_maintenance_locked(recover_adblock=True)
        if record and record["kind"] == "adblock":
            if _adblock_runtime_running():
                raise ApplicationError(
                    record["error"] or "Adblock runtime recovery requires inspection; retry later.",
                    saved=False,
                )
            _clear_adblock_recovery_locked(record)
            record = None
        if record and record["state"] == "pending":
            raise ApplicationError(
                "maintenance operation is in progress; retry when recovery completes",
                saved=False,
            )
        with _lock("state"):
            state = _read_locked()
            if state and state["state"] in _ACTIVE:
                raise ApplicationError(
                    "service restart is in progress; retry when recovery completes",
                    saved=False,
                )
        _write_maintenance_locked(
            {
                "version": 1,
                "kind": "adblock",
                "id": operation_id,
                "boot": boot,
                "state": "pending",
                "deadline": _clock() + ADBLOCK_RECOVERY_SECONDS,
                "error": "",
            }
        )
    except BaseException:
        if adblock_owned:
            adblock.__exit__(None, None, None)
        if maintenance_acquired:
            maintenance.__exit__(None, None, None)
        raise
    if maintenance_acquired:
        maintenance.__exit__(None, None, None)
    _LOCAL.adblock_operation = operation_id
    try:
        yield
    finally:
        # A failed owner may leave the init child alive after its Python
        # wrapper exits. Keep the pending reservation and already-recorded
        # identity so the bounded expiry path can stop that owned child later;
        # an unverified PID is never claimed by this operation.
        runtime_owned = _adblock_runtime_owned()
        if not runtime_owned:
            clear_adblock_runtime(operation_id)
        _LOCAL.adblock_operation = ""
        adblock.__exit__(None, None, None)
        if not runtime_owned:
            _clear_maintenance(operation_id)


def reserve_adblock_recovery() -> bool:
    """Publish a marker for a live adblock child after its owner process died."""
    boot = _boot_id() or "unknown"
    with _lock("maintenance", blocking=False) as owned:
        if not owned:
            return False
        current = _read_maintenance_locked(recover_adblock=True)
        if current and current["state"] == "pending":
            return current["kind"] == "adblock"
        runtime = _adblock_runtime_identity()
        if runtime is None:
            return False
        operation_id = secrets.token_hex(16)
        _write_maintenance_locked(
            {
                "version": 1,
                "kind": "adblock",
                "id": operation_id,
                "boot": boot,
                "state": "pending",
                "deadline": _clock() + ADBLOCK_RECOVERY_SECONDS,
                "error": "",
            }
        )
        record_adblock_runtime(operation_id, runtime)
        return True


def run_reboot(operation_id: str, action=None) -> bool | None:
    """Run one reserved reboot, validating the durable reservation first."""
    if not _ID.fullmatch(operation_id):
        return False
    with _lock("worker", blocking=False) as worker_owned:
        if not worker_owned:
            return None
        with _lock("maintenance") as maintenance_owned:
            if not maintenance_owned:
                return False
            record = _read_maintenance_locked(recover_adblock=True)
            if (
                not record
                or record["state"] != "pending"
                or record["kind"] != "reboot"
                or record["id"] != operation_id
            ):
                if record and record["id"] == operation_id and record["state"] == "pending":
                    _clear_maintenance_locked(operation_id)
                return False
            _LOCAL.maintenance = True
            try:
                if action is None:
                    from ezui.core import settings as settings_core

                    action = settings_core.reboot
                action()
            except Exception:
                _clear_maintenance_locked(operation_id)
                raise
            else:
                _clear_maintenance_locked(operation_id)
            finally:
                _LOCAL.maintenance = False
    return True


def launch(operation_id: str) -> None:
    if not _ID.fullmatch(operation_id):
        raise ValueError("invalid service restart operation")
    try:
        run_detached(["/usr/bin/python3", "-m", "ezui.core.service_restart", operation_id])
    except (CommandError, OSError) as exc:
        _fail(operation_id, "service restart worker could not start")
        _clear_maintenance(operation_id)
        raise ApplicationError("service restart worker launch", saved=False) from exc


def replay() -> None:
    """Replay accepted reservations stranded before their background task ran."""
    with _lock("maintenance", blocking=False) as owned:
        if not owned:
            return
        record = _read_maintenance_locked(recover_adblock=True)
        if not record or record["state"] != "pending":
            return
        operation_id = record["id"]
        if record["kind"] == "service":
            with _lock("state"):
                state = _read_locked()
                if (
                    not state
                    or state["id"] != operation_id
                    or state["state"] not in _ACTIVE
                    or state["boot"] != record["boot"]
                ):
                    return
            argv = ["/usr/bin/python3", "-m", "ezui.core.service_restart", operation_id]
        elif record["kind"] == "reboot":
            argv = [
                "/usr/bin/python3",
                "-m",
                "ezui.core.service_restart",
                "--reboot",
                operation_id,
            ]
        else:
            return
        try:
            run_detached(argv)
        except (CommandError, OSError) as exc:
            if record["kind"] == "service":
                _fail(operation_id, "service restart worker could not start")
            _clear_maintenance_locked(operation_id)
            _LOG.error("maintenance replay failed (%s)", type(exc).__name__)


def _update(operation_id: str, update) -> dict | None:
    with _lock("state"):
        state = _read_locked()
        if state is None or state["id"] != operation_id:
            return None
        update(state)
        _write_locked(state)
        return state


def _fail(operation_id: str, message: str) -> None:
    def update(state: dict) -> None:
        if state["state"] not in {"complete", "failed"}:
            state["state"] = "failed"
            state["current"] = ""
            state["error"] = message

    _update(operation_id, update)


def _claim(operation_id: str) -> dict | None:
    def update(state: dict) -> None:
        if state["state"] not in _ACTIVE:
            return
        if state["boot"] != _boot_id():
            state["state"] = "failed"
            state["error"] = "Machine reboot detected before service restart began."
            return
        if state["state"] == "accepted":
            state["state"] = "running"

    state = _update(operation_id, update)
    if state is None or state["state"] not in {"running", "waiting"}:
        return None
    return state


def _set_current(operation_id: str, name: str) -> None:
    _update(operation_id, lambda state: state.update(current=name))


def _complete_step(operation_id: str, name: str) -> None:
    def update(state: dict) -> None:
        if name not in state["completed"]:
            state["completed"].append(name)
        state["current"] = ""

    _update(operation_id, update)


def _assert_owner(operation_id: str) -> None:
    with _lock("state"):
        state = _read_locked()
        if state is None or state["id"] != operation_id or state["state"] not in _ACTIVE:
            raise RuntimeError("service restart ownership changed")


def _finish_if_ready(
    operation_id: str,
    expected_boot: str,
    deadline: float,
    readiness: dict,
    evidence: dict,
) -> str:
    with _lock("state"):
        state = _read_locked()
        if state is None or state["id"] != operation_id or state["state"] != "waiting":
            return "failed"
        if _clock() >= deadline or _boot_id() != expected_boot:
            state["state"] = "failed"
            state["current"] = ""
            state["error"] = "Service restart boot or deadline proof failed."
            _write_locked(state)
            return "failed"
        if not all(readiness.values()) or not evidence["ezui_pid_changed"]:
            return "wait"
        state["state"] = "complete"
        state["current"] = ""
        state["error"] = ""
        _write_locked(state)
        return "complete"


def _local_urls() -> tuple[str, str] | None:
    cfg = config_module.load()
    from ezui.core.firewall import zones

    blocked = zones.networks(cfg.wan_zone)
    network = uci.show("network")
    addresses = []
    for interface in cfg.listen_interfaces:
        if interface in blocked:
            continue
        body = network.get(interface) or {}
        value = body.get("ipaddr")
        values = value if isinstance(value, list) else [value]
        for item in values:
            text = str(item or "").split("/", 1)[0]
            if text and ":" not in text:
                addresses.append(text)
                break
    if not addresses:
        return None
    address = addresses[0]
    return (
        f"http://{address}:{cfg.port}/healthz",
        f"http://{address}:{cfg.luci_port}/cgi-bin/luci/",
    )


def _timeout(deadline: float | None) -> float:
    if deadline is None:
        return REQUEST_TIMEOUT_SECONDS
    return min(REQUEST_TIMEOUT_SECONDS, max(0.0, deadline - _clock()))


def _health(
    url: str, operation_id: str, expected_boot: str, deadline: float | None = None
) -> dict | None:
    separator = "&" if "?" in url else "?"
    target = f"{url}{separator}service_restart={operation_id}"
    request = urllib.request.Request(target, headers={"Accept": "application/json"})
    timeout = _timeout(deadline)
    if timeout <= 0:
        return None
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                return None
            value = json.loads(response.read(4096))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("ok") is not True
        or value.get("service") != "ezui"
        or value.get("ready") is not True
        or value.get("boot") != expected_boot
    ):
        return None
    pid = value.get("pid")
    return {"pid": pid} if isinstance(pid, int) and pid > 0 else {"pid": None}


def _http_ready(url: str, deadline: float | None = None) -> bool:
    request = urllib.request.Request(url, headers={"Accept": "text/html"})
    timeout = _timeout(deadline)
    if timeout <= 0:
        return False
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 400
    except urllib.error.HTTPError as exc:
        # LuCI may require its own login and answer 403 while still proving
        # that uhttpd and the backup UI are serving requests.
        headers = exc.headers or {}
        return exc.code in {401, 403} and bool(headers.get("X-LuCI-Login-Required"))
    except (OSError, urllib.error.URLError):
        return False


def _command_ready(argv: tuple[str, ...]) -> bool:
    try:
        run(list(argv), timeout=5)
    except (CommandError, OSError):
        return False
    return True


def _tcp_ready(url: str, port: int, deadline: float | None = None) -> bool:
    host = urlsplit(url).hostname
    if not host:
        return False
    timeout = _timeout(deadline)
    if timeout <= 0:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _network_ready() -> bool:
    cfg = config_module.load()
    if not cfg.listen_interfaces:
        return False
    for interface in cfg.listen_interfaces:
        try:
            raw = run(["ifstatus", interface], timeout=5)
            value = json.loads(raw)
        except (CommandError, OSError, ValueError):
            return False
        if not isinstance(value, dict) or value.get("up") is not True:
            return False
    return True


def _readiness(
    operation_id: str,
    expected_boot: str,
    health_url: str,
    luci_url: str,
    ssh_enabled: bool,
    deadline: float,
) -> tuple[dict, dict]:
    readiness = {
        "network": _network_ready(),
        "firewall": _command_ready(("fw4", "print")),
        "dnsmasq": _command_ready(("/etc/init.d/dnsmasq", "status")),
        "ssh": not ssh_enabled
        or (
            _command_ready(("/etc/init.d/dropbear", "status"))
            and _tcp_ready(health_url, 22, deadline)
        ),
        "uhttpd": _command_ready(("/etc/init.d/uhttpd", "status"))
        and _http_ready(luci_url, deadline),
        "ezui": False,
    }
    health = _health(health_url, operation_id, expected_boot, deadline)
    readiness["ezui"] = health is not None
    return readiness, health or {}


def _run(operation_id: str, state: dict) -> None:
    # Keep the durable deadline as the parent budget even when this helper is
    # exercised directly; the detached worker also applies the same bound.
    with command_budget(float(state["deadline"])):
        _run_sequence(operation_id, state)


def _run_sequence(operation_id: str, state: dict) -> None:
    urls = _local_urls()
    if urls is None:
        raise RuntimeError("LAN service addresses are unavailable")
    health_url, luci_url = urls
    before = None
    while before is None and _clock() < float(state["deadline"]):
        if _boot_id() != state["boot"]:
            raise RuntimeError("Machine reboot detected before service restart")
        before = _health(health_url, operation_id, state["boot"], float(state["deadline"]))
        if before is None:
            time.sleep(min(POLL_SECONDS, max(0.0, float(state["deadline"]) - _clock())))
    if before is None:
        raise RuntimeError("EZUI is not ready before service restart")
    ssh_enabled = "dropbear" in state["services"]

    for command in state["commands"]:
        name = command["name"]
        argv = tuple(command["argv"])
        _assert_owner(operation_id)
        if _clock() >= float(state["deadline"]):
            raise TimeoutError("service restart deadline expired")
        if _boot_id() != state["boot"]:
            raise RuntimeError("Machine reboot detected during service restart")
        _set_current(operation_id, name)
        run(list(argv), timeout=15)
        _complete_step(operation_id, name)

    def waiting(current: dict) -> None:
        current["state"] = "waiting"
        current["current"] = ""
        current["evidence"]["ezui_pid_before"] = before.get("pid") if before else None

    _update(operation_id, waiting)
    while _clock() < float(state["deadline"]):
        _assert_owner(operation_id)
        if _boot_id() != state["boot"]:
            raise RuntimeError("Machine reboot detected during service recovery")
        readiness, health = _readiness(
            operation_id,
            state["boot"],
            health_url,
            luci_url,
            ssh_enabled,
            float(state["deadline"]),
        )
        current = _update(
            operation_id,
            lambda value: value.update(
                readiness=readiness,
                evidence={
                    **value["evidence"],
                    "ezui_pid_after": health.get("pid"),
                    "ezui_pid_changed": bool(
                        before
                        and before.get("pid")
                        and health.get("pid")
                        and before["pid"] != health["pid"]
                    ),
                    "saw_ezui_down": value["evidence"]["saw_ezui_down"]
                    or (before is not None and not health),
                },
            ),
        )
        if current is None:
            return
        result = _finish_if_ready(
            operation_id, state["boot"], float(state["deadline"]), readiness, current["evidence"]
        )
        if result == "complete" or result == "failed":
            return
        time.sleep(min(POLL_SECONDS, max(0.0, float(state["deadline"]) - _clock())))
    raise TimeoutError("service readiness did not complete")


def run_worker(operation_id: str) -> None:
    """Run one detached sequence and retain a safe result after EZUI restarts."""
    if not _ID.fullmatch(operation_id):
        return
    with _lock("worker", blocking=False) as owned:
        if not owned:
            return
        with _lock("maintenance") as maintenance_owned:
            if not maintenance_owned:
                return
            _LOCAL.maintenance = True
            try:
                state = _claim(operation_id)
                if state is None:
                    return
                try:
                    with command_budget(float(state["deadline"])):
                        _run(operation_id, state)
                except Exception as exc:
                    _LOG.error("service restart failed (%s)", type(exc).__name__)
                    _fail(
                        operation_id,
                        "Service restart did not complete. Check services and retry.",
                    )
            finally:
                _clear_maintenance_locked(operation_id)
                _LOCAL.maintenance = False


def main() -> None:
    import sys

    if len(sys.argv) == 2:
        run_worker(sys.argv[1])
    elif len(sys.argv) == 3 and sys.argv[1] == "--reboot":
        operation_id = sys.argv[2]
        try:
            dispatched = run_reboot(operation_id)
        except ApplicationError:
            _LOG.error("reboot replay failed")
        else:
            if dispatched is False:
                clear_reboot(operation_id)


if __name__ == "__main__":
    main()
