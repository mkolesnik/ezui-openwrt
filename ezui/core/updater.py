"""Unified EZUI and OpenWrt software update checks, scheduling, and installs."""

from __future__ import annotations

import calendar
import copy
import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path

from ezui import config as config_module
from ezui import paths
from ezui.core import self_update
from ezui.core.run import CommandError, run

log = logging.getLogger(__name__)

MAX_ROOTFS_SIZE_MB = 1024
_ROOTFS_HEADROOM_MB = 24
CHECK_TTL_SECONDS = 3600
CHECK_TIMEOUT_SECONDS = 120
UPDATE_TIMEOUT_SECONDS = 3600
RETRY_DELAYS_SECONDS = self_update.RETRY_DELAYS_SECONDS
MAX_RETRY_WINDOW_SECONDS = self_update.MAX_RETRY_WINDOW_SECONDS
_BUSY_RETRY_SECONDS = self_update.BUSY_RETRY_SECONDS
POLL_SECONDS = 15
_RELEASE = re.compile(r"^DISTRIB_RELEASE=['\"]?([^'\"\n]+)['\"]?\s*$", re.MULTILINE)
_VERSION = re.compile(r"^(\d+)\.(\d+)(?:\.\d+)?$")
_CHECK_FROM = re.compile(r"^Version-from\s+(\S+)", re.MULTILINE)
_CHECK_TO = re.compile(r"^Version-to\s+(\S+)", re.MULTILINE)
_CHECK_CHANGES = re.compile(r"^(\d+) packages are out-of-date\s*$", re.MULTILINE)
_WEEKDAY_INDEX = {name: index for index, name in enumerate(config_module.WEEKDAYS)}
_STOP = threading.Event()


def _mono() -> float:
    return time.monotonic()


def _epoch_ms() -> int:
    return int(time.time() * 1000)


def current_version() -> str:
    try:
        text = paths.p("/etc/openwrt_release").read_text(encoding="utf-8")
    except OSError:
        return ""
    match = _RELEASE.search(text)
    return match.group(1).strip() if match else ""


def current_ezui_version() -> str:
    return self_update.current_version()


def _release_branch() -> str:
    version = _VERSION.fullmatch(current_version())
    if not version:
        raise ValueError("OpenWrt release is unavailable")
    return f"{version.group(1)}.{version.group(2)}"


def rootfs_size_mb() -> int:
    """Largest safe rootfs MB for this disk, capped at the ASU maximum."""
    mountinfo = paths.p("/proc/self/mountinfo").read_text(encoding="utf-8")
    major_minor = ""
    for line in mountinfo.splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[4] == "/":
            major_minor = fields[2]
            break
    if not major_minor or ":" not in major_minor:
        raise ValueError("root block device is unavailable")
    target = os.readlink(paths.p(f"/sys/dev/block/{major_minor}"))
    parts = Path(target).parts
    try:
        block = parts.index("block")
    except ValueError:
        raise ValueError("root block device is unavailable") from None
    if block + 1 >= len(parts):
        raise ValueError("root block device is unavailable")
    disk = parts[block + 1]
    sectors = int(paths.p(f"/sys/block/{disk}/size").read_text(encoding="utf-8").strip())
    if sectors <= 0:
        raise ValueError("root disk size is unavailable")
    size = min(MAX_ROOTFS_SIZE_MB, sectors * 512 // (1024 * 1024) - _ROOTFS_HEADROOM_MB)
    if size < 104:
        raise ValueError("root disk is too small for an update image")
    return size


def _parse_check(output: str, current: str) -> dict:
    if "There are no changes" in output:
        available = False
    elif "It is safe to proceed with an upgrade" in output:
        available = True
    else:
        raise ValueError("update check result unavailable")
    from_match = _CHECK_FROM.search(output)
    to_match = _CHECK_TO.search(output)
    source = from_match.group(1) if from_match else current
    target = to_match.group(1) if to_match else source
    changes = _CHECK_CHANGES.search(output)
    packages = int(changes.group(1)) if changes else 0
    return {
        "target_version": target,
        "release_update": bool(source and target and target != source),
        "package_updates": packages,
        "available": available,
    }


def _execute_router_check() -> dict | None:
    try:
        branch = _release_branch()
    except (OSError, ValueError) as exc:
        log.warning("update check preparation failed (%s)", type(exc).__name__)
        return None
    try:
        output = run(["owut", "check", "--version-to", branch], timeout=CHECK_TIMEOUT_SECONDS)
    except CommandError as exc:
        log.warning("router update check failed (%s code=%s)", exc.argv0, exc.returncode)
        return None
    except OSError as exc:
        log.warning("router update check failed (%s)", type(exc).__name__)
        return None
    try:
        result = _parse_check(output, current_version())
    except ValueError as exc:
        log.warning("router update check result invalid (%s)", type(exc).__name__)
        return None
    log.info(
        "router update check: %s -> %s, package updates=%d, available=%s",
        current_version(),
        result["target_version"],
        result["package_updates"],
        result["available"],
    )
    return result


def _execute_check() -> dict:
    ezui_result = None
    try:
        ezui_result = self_update.check_latest()
    except Exception as exc:
        log.warning("EZUI update check failed (%s)", type(exc).__name__)
    router_result = _execute_router_check()
    if ezui_result is None or router_result is None:
        return {"ok": False}
    result = {
        "router": router_result,
        "ezui": ezui_result,
        "available": bool(router_result["available"] or ezui_result["available"]),
    }
    log.info(
        "update check: EZUI %s -> %s available=%s, router available=%s",
        ezui_result["current_version"],
        ezui_result["target_version"],
        ezui_result["available"],
        router_result["available"],
    )
    return {"ok": True, "result": result}


def execute_router_update() -> dict:
    try:
        target = _release_branch()
        size = rootfs_size_mb()
    except (OSError, ValueError) as exc:
        log.warning("software update preparation failed (%s)", type(exc).__name__)
        return {"state": "failed"}
    argv = ["owut", "upgrade", "--version-to", target, "--rootfs-size", str(size)]
    log.info("router software update: target %s rootfs %d MB", target, size)
    try:
        output = run(argv, timeout=UPDATE_TIMEOUT_SECONDS)
    except CommandError as exc:
        if exc.returncode == 124:
            log.warning("router software update failed: timeout")
            return {"state": "timeout"}
        detail = f"{exc.stderr or ''}\n{exc.stdout or ''}"
        if "status 529" in detail or "server overload" in detail:
            log.warning("router software update deferred: update server is busy")
            return {"state": "overloaded"}
        log.warning("router software update failed (%s code=%s)", exc.argv0, exc.returncode)
        return {"state": "failed"}
    except OSError as exc:
        log.warning("router software update failed (%s)", type(exc).__name__)
        return {"state": "failed"}
    if "There are no changes" in output:
        log.info("router software update: router software is up to date")
        return {"state": "up-to-date"}
    log.info("router software update image installed; router restart follows")
    return {"state": "started"}


def _slot_date_matches(day: date, cfg) -> bool:
    cadence = cfg.auto_update_cadence
    if cadence == "daily":
        return True
    if cadence == "weekly":
        return day.weekday() == _WEEKDAY_INDEX.get(cfg.auto_update_weekday, -1)
    if cadence == "monthly":
        if cfg.auto_update_month_day == "last":
            expected = calendar.monthrange(day.year, day.month)[1]
        else:
            expected = int(cfg.auto_update_month_day)
        return day.day == expected
    if cadence == "custom":
        if not cfg.auto_update_anchor:
            return False
        try:
            anchor = date.fromisoformat(cfg.auto_update_anchor)
        except ValueError:
            return False
        if day < anchor:
            return False
        interval = cfg.auto_update_interval
        if cfg.auto_update_unit == "days":
            return (day - anchor).days % interval == 0
        if cfg.auto_update_unit == "weeks":
            return (day - anchor).days % (7 * interval) == 0
        months = (day.year - anchor.year) * 12 + day.month - anchor.month
        if months < 0 or months % interval != 0:
            return False
        expected = min(anchor.day, calendar.monthrange(day.year, day.month)[1])
        return day.day == expected
    return False


def scheduled_slot(now: datetime, cfg) -> str | None:
    if not cfg.auto_update or now.strftime("%H:%M") != cfg.auto_update_time:
        return None
    if not _slot_date_matches(now.date(), cfg):
        return None
    return f"{now.date().isoformat()} {cfg.auto_update_time}"


def next_run(now: datetime, cfg) -> datetime | None:
    if not cfg.auto_update:
        return None
    try:
        hours, minutes = (int(item) for item in cfg.auto_update_time.split(":"))
    except (TypeError, ValueError):
        return None
    for offset in range(0, 400):
        day = now.date() + timedelta(days=offset)
        if not _slot_date_matches(day, cfg):
            continue
        candidate = datetime.combine(day, dt_time(hours, minutes))
        if candidate > now:
            return candidate
    return None


class UpdateManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._op_lock = threading.Lock()
        self._checking = False
        self._last_check: dict | None = None
        self._check_error = ""
        self._check_retry: dict | None = None
        self._scheduled_retry: dict | None = None
        self._auto_check_due_mono = 0.0
        self._last_slot = ""

    def _schedule_check_retry_locked(self, window_start: float, attempt: int) -> None:
        if attempt >= len(RETRY_DELAYS_SECONDS):
            self._check_retry = None
            return
        delay = RETRY_DELAYS_SECONDS[attempt]
        deadline = _mono() + delay
        if deadline > window_start + MAX_RETRY_WINDOW_SECONDS:
            self._check_retry = None
            return
        self._check_retry = {
            "attempt": attempt + 1,
            "window_start": window_start,
            "deadline_mono": deadline,
            "deadline_ms": _epoch_ms() + delay * 1000,
        }
        log.warning(
            "update check failed; retry %d/%d in %d minutes",
            attempt + 1,
            len(RETRY_DELAYS_SECONDS),
            delay // 60,
        )

    def _schedule_scheduled_retry_locked(self, window_start: float, attempt: int) -> None:
        if attempt >= len(RETRY_DELAYS_SECONDS):
            self._scheduled_retry = None
            return
        delay = RETRY_DELAYS_SECONDS[attempt]
        deadline = _mono() + delay
        if deadline > window_start + MAX_RETRY_WINDOW_SECONDS:
            self._scheduled_retry = None
            return
        self._scheduled_retry = {
            "attempt": attempt + 1,
            "window_start": window_start,
            "deadline_mono": deadline,
            "deadline_ms": _epoch_ms() + delay * 1000,
        }
        log.warning(
            "automatic update check failed; retry %d/%d in %d minutes",
            attempt + 1,
            len(RETRY_DELAYS_SECONDS),
            delay // 60,
        )

    def _start_check(
        self,
        *,
        manual: bool,
        retry_attempt: int = 0,
        window_start: float | None = None,
        auto_cycle: bool = False,
    ) -> bool:
        previous_due = self._auto_check_due_mono
        with self._lock:
            state = self_update.read_state()
            if self._checking or (state and state["status"] == "active"):
                return False
            if not self._op_lock.acquire(blocking=False):
                return False
            self._checking = True
            self._check_error = ""
            if manual:
                self._check_retry = None
            if auto_cycle:
                self._auto_check_due_mono = _mono() + CHECK_TTL_SECONDS
        try:
            thread = threading.Thread(
                target=self._check_worker,
                args=(manual, retry_attempt, window_start),
                daemon=True,
                name="ezui-update-check",
            )
            thread.start()
        except BaseException:
            with self._lock:
                self._checking = False
                if auto_cycle:
                    self._auto_check_due_mono = previous_due
            self._op_lock.release()
            raise
        return True

    def _check_worker(self, manual: bool, retry_attempt: int, window_start: float | None) -> None:
        start = _mono()
        if window_start is None:
            window_start = start
        try:
            result = {"ok": False}
            try:
                result = _execute_check()
            except Exception as exc:
                log.warning("update check worker failed (%s)", type(exc).__name__)
            with self._lock:
                self._checking = False
                if result.get("ok"):
                    self._last_check = {
                        **result["result"],
                        "checked_at_ms": _epoch_ms(),
                    }
                    self._check_error = ""
                    self._check_retry = None
                    self._auto_check_due_mono = _mono() + CHECK_TTL_SECONDS
                    state = self_update.read_state()
                    if state and state["status"] in {"complete", "failed"}:
                        self_update.remove_state(state["id"])
                else:
                    self._check_error = "failed"
                    if manual:
                        self._check_retry = None
                    else:
                        self._schedule_check_retry_locked(window_start, retry_attempt)
                    self._auto_check_due_mono = _mono() + CHECK_TTL_SECONDS
        finally:
            self._op_lock.release()

    def _clear_check_retries_locked(self) -> None:
        self._check_retry = None
        self._scheduled_retry = None

    def _launch_update_locked(
        self,
        plan: dict,
        *,
        automatic: bool,
        window_start: float | None = None,
        attempt: int = 0,
    ) -> bool:
        state = None
        try:
            state = self_update.new_state(
                plan,
                automatic=automatic,
                window_start=window_start,
                attempt=attempt,
            )
            self_update.launch(state["id"])
            return True
        except Exception as exc:
            log.warning("software update launch failed (%s)", type(exc).__name__)
            if state is not None:
                try:
                    state["status"] = "failed"
                    state["stage"] = ""
                    state["error"] = "failed"
                    state["retry"] = None
                    state["updated_ms"] = _epoch_ms()
                    self_update.write_state(state)
                except Exception:
                    log.warning("software update failure state could not be recorded")
            return False

    def _start_scheduled_cycle(
        self, *, retry_attempt: int = 0, window_start: float | None = None
    ) -> bool:
        with self._lock:
            state = self_update.read_state()
            if self._checking or (state and state["status"] == "active"):
                return False
            if not self._op_lock.acquire(blocking=False):
                return False
            self._checking = True
            self._check_error = ""
        try:
            thread = threading.Thread(
                target=self._scheduled_worker,
                args=(retry_attempt, window_start),
                daemon=True,
                name="ezui-update-scheduled",
            )
            thread.start()
        except BaseException:
            with self._lock:
                self._checking = False
            self._op_lock.release()
            raise
        return True

    def _scheduled_worker(self, retry_attempt: int, window_start: float | None) -> None:
        start = _mono()
        if window_start is None:
            window_start = start
        try:
            result = {"ok": False}
            try:
                result = _execute_check()
            except Exception as exc:
                log.warning("scheduled update check failed (%s)", type(exc).__name__)
            if not result.get("ok"):
                with self._lock:
                    self._checking = False
                    self._check_error = "failed"
                    self._auto_check_due_mono = _mono() + CHECK_TTL_SECONDS
                    self._schedule_scheduled_retry_locked(window_start, retry_attempt)
                return
            plan = {
                **result["result"],
                "checked_at_ms": _epoch_ms(),
            }
            with self._lock:
                self._last_check = plan
                self._check_error = ""
                self._auto_check_due_mono = _mono() + CHECK_TTL_SECONDS
                self._scheduled_retry = None
                available = bool(plan["available"])
                if available:
                    self._launch_update_locked(
                        copy.deepcopy(plan),
                        automatic=True,
                        window_start=window_start,
                        attempt=retry_attempt,
                    )
                else:
                    state = self_update.read_state()
                    if state and state["status"] in {"complete", "failed"}:
                        self_update.remove_state(state["id"])
                self._checking = False
        finally:
            self._op_lock.release()

    def trigger_auto_check(self) -> None:
        now = _mono()
        with self._lock:
            if self._checking:
                return
            if self_update.read_state() is not None:
                return
            if self._check_retry is not None or self._scheduled_retry is not None:
                return
            if now < self._auto_check_due_mono:
                return
        try:
            self._start_check(manual=False, auto_cycle=True)
        except Exception as exc:
            log.warning("automatic update check launch failed (%s)", type(exc).__name__)

    def _launch_due_retry(self, state: dict) -> None:
        retry = state.get("retry")
        if not retry:
            return
        with self._lock:
            if self._checking:
                return
            fresh = self_update.read_state()
            if (
                fresh is None
                or fresh["id"] != state["id"]
                or fresh["status"] != "retrying"
                or fresh["retry"] is None
                or _mono() < fresh["retry"]["deadline"]
            ):
                return
            attempt = fresh["retry"]["attempt"]
            fresh["status"] = "active"
            fresh["stage"] = ""
            fresh["retry"] = None
            fresh["attempt"] = attempt
            fresh["updated_ms"] = _epoch_ms()
            self_update.write_state(fresh)
            try:
                self_update.launch(fresh["id"])
            except Exception as exc:
                log.warning("software update retry launch failed (%s)", type(exc).__name__)
                self_update.reschedule_busy_retry(fresh)
                self_update.write_state(fresh)

    def poll(self, now: datetime | None = None) -> None:
        try:
            cfg = config_module.load()
        except Exception as exc:
            log.warning("automatic update settings unavailable (%s)", type(exc).__name__)
            return
        now = now or datetime.now()
        mono = _mono()
        state = self_update.read_state()
        if (
            state
            and state["status"] == "active"
            and state["stage"] != "router_restart"
            and _epoch_ms() - state["updated_ms"] > 10_000
            and not self_update.worker_running()
        ):
            self_update.schedule_retry(state, "failed")
            self_update.write_state(state)
            log.warning("software update worker stopped before completion")
        if state and state["status"] == "retrying":
            if not cfg.auto_update:
                state["status"] = "failed"
                state["retry"] = None
                state["updated_ms"] = _epoch_ms()
                self_update.write_state(state)
            elif state["retry"] and mono >= state["retry"]["deadline"] and not self._checking:
                self._launch_due_retry(state)
        due_scheduled = None
        due_check = None
        with self._lock:
            if not cfg.auto_update:
                self._scheduled_retry = None
            elif self._scheduled_retry and mono >= self._scheduled_retry["deadline_mono"]:
                due_scheduled = self._scheduled_retry
                self._scheduled_retry = None
            if self._check_retry and mono >= self._check_retry["deadline_mono"]:
                due_check = self._check_retry
                self._check_retry = None
        if due_scheduled is not None:
            try:
                started = self._start_scheduled_cycle(
                    retry_attempt=due_scheduled["attempt"],
                    window_start=due_scheduled["window_start"],
                )
            except Exception:
                started = False
            if not started:
                with self._lock:
                    self._scheduled_retry = {
                        **due_scheduled,
                        "deadline_mono": _mono() + _BUSY_RETRY_SECONDS,
                        "deadline_ms": _epoch_ms() + _BUSY_RETRY_SECONDS * 1000,
                    }
        if due_check is not None:
            try:
                started = self._start_check(
                    manual=False,
                    retry_attempt=due_check["attempt"],
                    window_start=due_check["window_start"],
                )
            except Exception:
                started = False
            if not started:
                with self._lock:
                    self._check_retry = {
                        **due_check,
                        "deadline_mono": _mono() + _BUSY_RETRY_SECONDS,
                        "deadline_ms": _epoch_ms() + _BUSY_RETRY_SECONDS * 1000,
                    }
        if not cfg.auto_update:
            return
        slot = scheduled_slot(now, cfg)
        if slot and slot != self._last_slot:
            current = self_update.read_state()
            if current and current["status"] in {"active", "retrying"}:
                self._last_slot = slot
                return
            try:
                started = self._start_scheduled_cycle()
            except Exception:
                started = False
            if started:
                self._last_slot = slot

    def replay(self) -> None:
        state = self_update.read_state()
        if state and state["status"] == "retrying" and state["automatic"] and state["retry"]:
            if _mono() >= state["retry"]["deadline"]:
                self._launch_due_retry(state)

    def status(self, *, trigger_auto: bool = True) -> dict:
        if trigger_auto:
            self.trigger_auto_check()
        now_ms = _epoch_ms()
        now_mono = _mono()
        try:
            cfg = config_module.load()
            next_ms = None
            if cfg.auto_update:
                upcoming = next_run(datetime.now(), cfg)
                if upcoming is not None:
                    next_ms = int(upcoming.timestamp() * 1000)
            auto = {"enabled": bool(cfg.auto_update), "next_run_ms": next_ms}
        except Exception as exc:
            log.warning("automatic update settings unavailable (%s)", type(exc).__name__)
            auto = {"enabled": False, "next_run_ms": None}
        state = self_update.read_state()
        with self._lock:
            if state:
                self._last_check = copy.deepcopy(state["plan"])
            last_check = copy.deepcopy(state["plan"] if state else self._last_check)
            if state:
                base = {
                    "operation": state["id"],
                    "capability": state["capability"],
                    "stage": state["stage"],
                }
                if state["status"] == "active":
                    update = {"state": "updating", "error": "", **base}
                elif state["status"] == "retrying":
                    update = {
                        "state": "failed",
                        "error": state["error"],
                        **base,
                    }
                elif state["status"] == "failed":
                    update = {"state": "failed", "error": state["error"], **base}
                else:
                    update = {
                        "state": "complete",
                        "error": "",
                        "operation": state["id"],
                        "capability": state["capability"],
                        "stage": "",
                        "version": state["result_version"],
                    }
            else:
                update = {"state": "idle", "error": ""}
            if state and state["status"] == "retrying" and state["retry"]:
                schedule_retry_at_ms = state["retry"]["deadline_ms"]
            elif self._scheduled_retry:
                schedule_retry_at_ms = self._scheduled_retry["deadline_ms"]
            else:
                schedule_retry_at_ms = None
            return {
                "current_version": current_version(),
                "ezui_version": current_ezui_version(),
                "checking": self._checking,
                "check_error": self._check_error,
                "checked_at_ms": last_check["checked_at_ms"] if last_check else None,
                "last_check": last_check,
                "update": update,
                "check_retry_at_ms": (
                    self._check_retry["deadline_ms"] if self._check_retry else None
                ),
                "schedule_retry_at_ms": schedule_retry_at_ms,
                "auto_update": auto,
                "cache_remaining_ms": max(0, int((self._auto_check_due_mono - now_mono) * 1000)),
                "now_ms": now_ms,
            }

    def manual_check(self) -> dict:
        try:
            self._start_check(manual=True)
        except Exception as exc:
            log.warning("manual update check launch failed (%s)", type(exc).__name__)
        return self.status(trigger_auto=False)

    def manual_update(self) -> dict:
        with self._lock:
            state = self_update.read_state()
            if self._checking or (state and state["status"] == "active"):
                return self.status(trigger_auto=False)
            if state and state["plan"]["available"]:
                plan = state["plan"]
            elif self._last_check and self._last_check["available"]:
                plan = self._last_check
            else:
                return self.status(trigger_auto=False)
            self._clear_check_retries_locked()
            self._launch_update_locked(copy.deepcopy(plan), automatic=False)
        return self.status(trigger_auto=False)


_manager = UpdateManager()


def loop(stop: threading.Event | None = None) -> None:
    stop = stop or _STOP
    while not stop.wait(POLL_SECONDS):
        try:
            _manager.poll()
        except Exception as exc:
            log.warning("update scheduler failed (%s)", type(exc).__name__)


def status(*, trigger_auto: bool = True) -> dict:
    return _manager.status(trigger_auto=trigger_auto)


def manual_check() -> dict:
    return _manager.manual_check()


def manual_update() -> dict:
    return _manager.manual_update()


def authorize(operation_id: str, capability: str) -> bool:
    return self_update.authorize(operation_id, capability)


def replay() -> None:
    _manager.replay()
