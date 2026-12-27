"""Child schedules and firewall rule generation."""

import logging
import re
import secrets
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from datetime import datetime, time
from functools import wraps
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator

from ezui import paths
from ezui.core import files
from ezui.core import leases as lease_store
from ezui.core.firewall import rules
from ezui.core.firewall.transaction import firewall_transaction
from ezui.core.firewall.types import EzuiType
from ezui.core.leases import Lease
from ezui.core.text import has_control

log = logging.getLogger(__name__)
_POLICY_LOCK = threading.RLock()

MODES = {"schedule", "allow", "deny"}

_HOST = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
_CHILD_ID = re.compile(r"^[0-9a-f]{8}$")


@contextmanager
def policy_ownership():
    """Coordinate child/config publication before acquiring UCI ownership."""
    with _POLICY_LOCK:
        yield


def _policy_locked(function):
    """Serialize parental mutations/enforcement. Lock order: policy, then UCI."""

    @wraps(function)
    def locked(*args, **kwargs):
        with _POLICY_LOCK:
            return function(*args, **kwargs)

    return locked


def _parse_clock(value: str) -> time:
    if value == "24:00":
        return time()
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


def _minutes(value: time, *, end: bool = False) -> int:
    if end and value == time():
        return 1440
    return value.hour * 60 + value.minute


@dataclass(frozen=True)
class Window:
    start: time
    end: time

    def __post_init__(self) -> None:
        if _minutes(self.start) >= _minutes(self.end, end=True):
            raise ValueError("start must be before end")

    @classmethod
    def parse(cls, start: str, end: str) -> "Window":
        if start == "24:00" or end == "00:00" or start == end:
            raise ValueError("start must be before end")
        return cls(_parse_clock(start), _parse_clock(end))

    def allowed(self, at: time) -> bool:
        return _minutes(self.start) <= _minutes(at) < _minutes(self.end, end=True)

    def wire(self) -> list[str]:
        return [
            self.start.strftime("%H:%M"),
            "24:00" if self.end == time() else self.end.strftime("%H:%M"),
        ]

    def rule_times(self) -> tuple[str, str]:
        total = _minutes(self.end, end=True) * 60 - 1
        hour, rem = divmod(total, 3600)
        minute, second = divmod(rem, 60)
        return self.start.strftime("%H:%M:00"), f"{hour:02d}:{minute:02d}:{second:02d}"

    def __str__(self) -> str:
        start, end = self.wire()
        return f"{start} - {end}"


def schedule_to_rows(schedule: dict[int, list[Window]]) -> list[dict]:
    buckets: dict[Window, set[int]] = {}
    for day, windows in schedule.items():
        for window in windows:
            buckets.setdefault(window, set()).add(day)
    rows = []
    for window, days in buckets.items():
        start, end = window.wire()
        rows.append({"days": sorted(days), "start": start, "end": end})
    return rows


def schedule_from_rows(rows: list[dict]) -> dict[int, list[Window]]:
    schedule: dict[int, list[Window]] = {}
    for row in rows:
        days = [int(day) for day in row.get("days") or []]
        start = str(row.get("start") or "")
        end = str(row.get("end") or "")
        if not start or not end:
            continue
        window = Window.parse(start, end)
        for day in days:
            schedule.setdefault(day, []).append(window)
    return schedule


class Device(BaseModel):
    model_config = {"extra": "forbid"}

    label: str = Field(min_length=1)
    match: str
    mac: str | None = None
    hostname: str | None = None

    @field_validator("match")
    @classmethod
    def match_kind(cls, value: str) -> str:
        if value not in {"mac", "hostname"}:
            raise ValueError("match must be mac or hostname")
        return value

    @field_validator("label")
    @classmethod
    def label_ok(cls, value: str) -> str:
        if has_control(value):
            raise ValueError("bad label")
        text = value.strip()
        if not text:
            raise ValueError("bad label")
        return text

    @field_validator("mac")
    @classmethod
    def mac_ok(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        return lease_store.normalize_mac(value)

    @field_validator("hostname")
    @classmethod
    def host_ok(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if has_control(value):
            raise ValueError("bad hostname")
        text = value.lower()
        if not _HOST.fullmatch(text):
            raise ValueError("bad hostname")
        return text

    @model_validator(mode="after")
    def required(self) -> "Device":
        if self.match == "mac" and not self.mac:
            raise ValueError("MAC is required")
        if self.match == "hostname" and not self.hostname:
            raise ValueError("hostname is required")
        return self


class Status:
    def __init__(self, blocked: bool, reason: str, until: int | None):
        self.blocked = blocked
        self.reason = reason
        self.until = until


class PolicyApplyError(RuntimeError):
    def __init__(
        self,
        child_id: str,
        *,
        message: str,
        recovery_incomplete: bool = False,
        saved: bool = False,
        recovery_uncertain: bool = False,
    ):
        self.child_id = child_id
        self.recovery_incomplete = recovery_incomplete
        self.saved = saved
        self.recovery_uncertain = recovery_uncertain
        super().__init__(message)


def _policy_error(
    exc: Exception, child_id: str, default: str, *, saved: bool | None = None
) -> PolicyApplyError:
    recovery = bool(getattr(exc, "recovery_incomplete", False))
    if saved is None:
        saved = bool(getattr(exc, "saved", False))
    uncertain = bool(getattr(exc, "recovery_uncertain", False))
    if not recovery:
        message = default
    elif uncertain:
        message = (
            "Some settings may have been saved, but recovery is incomplete. "
            "Check the router before retrying."
        )
    elif saved:
        message = (
            "Some settings were saved but could not be fully applied. "
            "Check the router before retrying."
        )
    elif getattr(exc, "action", "") == "firewall runtime recovery":
        message = (
            "Settings were rolled back, but the running firewall could not be restored. "
            "Check the router before retrying."
        )
    else:
        message = (
            "Settings were not saved, and recovery is incomplete. Check the router before retrying."
        )
    return PolicyApplyError(
        child_id,
        message=message,
        recovery_incomplete=recovery,
        saved=saved,
        recovery_uncertain=uncertain,
    )


def child_path(child_id: str):
    if not isinstance(child_id, str) or not _CHILD_ID.fullmatch(child_id):
        raise ValueError("bad child id")
    return paths.profiles_dir() / f"{child_id}.yaml"


def _write_rule(section: str, body: dict) -> None:
    rules.write(
        section,
        name=str(body.get("name") or "rule"),
        ezui_type=EzuiType(body.get("ezui_type") or EzuiType.PARENTAL),
        src=str(body.get("src") or ""),
        dest=str(body.get("dest") or ""),
        proto=str(body.get("proto") or "all"),
        target=str(body.get("target") or ""),
        src_mac=body.get("src_mac") or (),
        enabled=rules.enabled_flag(body.get("enabled")),
        weekdays=str(body.get("weekdays") or ""),
        start_time=str(body.get("start_time") or ""),
        stop_time=str(body.get("stop_time") or ""),
    )


def _replace_sections(
    config: str, prefix: str, sections: dict[str, dict], *, exact: bool = False
) -> None:
    if config != "firewall":
        raise ValueError("bad config")
    if not re.fullmatch(r"[A-Za-z0-9_]+", prefix):
        raise ValueError("bad prefix")
    current = {
        name: body
        for name, body in rules.list(EzuiType.PARENTAL).items()
        if (name == prefix if exact else name.startswith(prefix))
    }
    for name in current:
        rules.delete(name)
    for name, body in sections.items():
        _write_rule(name, body)


def _profile_field(field: str, value) -> str:
    if field == "devices":
        items = []
        for item in value or []:
            label = str(item.get("label") or "")
            match = str(item.get("mac") or item.get("hostname") or "")
            items.append(f"{label}({match})" if label else match)
        text = "[" + ", ".join(items) + "]"
    elif field == "schedule":
        parts = []
        for day in sorted((value or {}), key=lambda key: int(key)):
            windows = ", ".join(f"{start}-{end}" for start, end in (value[day] or []))
            parts.append(f"{day}:{windows}")
        text = "[" + "; ".join(parts) + "]"
    else:
        text = repr(value)
    return text if len(text) <= 300 else text[:297] + "..."


def _profile_changes(old: dict, new: dict) -> list[str]:
    fields = ("name", "mode", "devices", "schedule", "applied")
    changes = []
    for name in fields:
        before = old.get(name)
        after = new.get(name)
        if before == after:
            continue
        if old == {}:
            changes.append(f"{name}={_profile_field(name, after)}")
        elif name not in new:
            changes.append(f"{name}: {_profile_field(name, before)} -> (none)")
        elif name not in old:
            changes.append(f"{name}: (none) -> {_profile_field(name, after)}")
        else:
            changes.append(
                f"{name}: {_profile_field(name, before)} -> {_profile_field(name, after)}"
            )
    return changes


@dataclass
class Child:
    id: str
    name: str
    mode: str
    devices: list[Device]
    schedule: dict[int, list[Window]]
    _device_macs: set[str] = field(default_factory=set)
    _last_blocked: bool = False
    _policy_applied: bool = True
    _persisted: dict | None = None
    _path: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not _CHILD_ID.fullmatch(self.id):
            raise ValueError("bad child id")
        if self.mode not in MODES:
            raise ValueError("bad mode")
        if not isinstance(self.name, str):
            raise ValueError("bad child name")
        if has_control(self.name):
            raise ValueError("bad child name")
        name = self.name.strip()
        if not name or len(name) > 32:
            raise ValueError("bad child name")
        self.name = name

    @classmethod
    def new(cls, name: str) -> "Child":
        return cls(
            id=secrets.token_hex(4),
            name=name,
            mode="schedule",
            devices=[],
            schedule={},
        )

    @classmethod
    def from_dict(cls, data: dict, *, expected_id: str | None = None) -> "Child":
        child_id = data["id"]
        if not isinstance(child_id, str) or not _CHILD_ID.fullmatch(child_id):
            raise ValueError("bad child id")
        if expected_id is not None and child_id != expected_id:
            raise ValueError("child id does not match filename")
        applied = data.get("applied", True)
        if not isinstance(applied, bool):
            raise ValueError("bad applied state")
        schedule: dict[int, list[Window]] = {}
        for day, windows in data.get("schedule", {}).items():
            key = int(day)
            if key not in range(7):
                raise ValueError("bad schedule day")
            if windows:
                schedule[key] = [Window.parse(item[0], item[1]) for item in windows]
        return cls(
            id=child_id,
            name=data["name"],
            mode=data["mode"],
            devices=[Device.model_validate(item) for item in data.get("devices", [])],
            schedule=schedule,
            _policy_applied=applied,
            _persisted=data,
        )

    @classmethod
    def load(cls, path: Path) -> "Child | None":
        data = files.read_yaml(path)
        if not data:
            return None
        child = cls.from_dict(data, expected_id=path.stem)
        child._path = path
        return child

    @property
    def path(self) -> Path:
        return self._path or child_path(self.id)

    @property
    def applied(self) -> bool:
        return self._policy_applied

    @property
    def _schedule_prefix(self) -> str:
        return f"ezui_pc_schedule_{self.id}_"

    @property
    def _block_prefix(self) -> str:
        return f"ezui_pc_block_{self.id}"

    def status(self) -> Status:
        if not self._policy_applied:
            return Status(False, "unapplied", None)
        if self.mode == "allow":
            return Status(False, "allow", None)
        if self.mode == "deny":
            return Status(True, "manual", None)
        now = datetime.now()
        at = now.time()
        windows = self.schedule.get(now.weekday(), [])
        current = [window for window in windows if window.allowed(at)]
        if current:
            end = max(_minutes(window.end, end=True) for window in current)
            while True:
                later = [
                    window
                    for window in windows
                    if _minutes(window.end, end=True) > end and _minutes(window.start) <= end
                ]
                if not later:
                    break
                end = max(_minutes(window.end, end=True) for window in later)
            return Status(False, "none", end)
        upcoming = [_minutes(window.start) for window in windows if window.start > at]
        if upcoming:
            return Status(True, "schedule", min(upcoming))
        for offset in range(1, 8):
            upcoming = [
                _minutes(window.start)
                for window in self.schedule.get((now.weekday() + offset) % 7, [])
            ]
            if upcoming:
                return Status(True, "schedule", min(upcoming))
        return Status(True, "schedule", None)

    def save(self, leases: list[Lease]) -> None:
        was_applied = self._policy_applied
        macs = self._resolved_device_macs(leases)
        try:
            schedule, block = self._policy_sections(macs)
        except Exception as exc:
            log.warning("config save failed: parental child %s (%s)", self.id, type(exc).__name__)
            raise _policy_error(
                exc,
                self.id,
                "Could not apply this child's policy. Nothing was saved. Retry.",
            ) from exc
        try:
            self._save_to_disk()
        except Exception as exc:
            log.warning("config save failed: parental child %s (%s)", self.id, type(exc).__name__)
            raise PolicyApplyError(
                self.id,
                message="Could not save this child. Nothing was changed. Retry.",
            ) from exc
        try:
            self._apply_policy(schedule, block)
        except Exception as exc:
            log.warning(
                "config apply failed: parental child %s restrictions (%s)",
                self.id,
                type(exc).__name__,
            )
            self._policy_applied = False
            self._persist_applied()
            raise _policy_error(
                exc,
                self.id,
                "Child saved, but its restrictions could not be applied. Try again.",
                saved=True,
            ) from exc
        self._device_macs = macs
        self._last_blocked = False
        self._policy_applied = True
        if not was_applied:
            self._persist_applied()
        self._update_blocked(leases)

    def set_mode(self, mode: str, leases: list[Lease]) -> bool:
        if mode not in MODES:
            raise ValueError("bad mode")
        if self.mode == mode and self._policy_applied:
            return False
        if not self._policy_applied:
            previous = self.mode
            self.mode = mode
            try:
                self.save(leases)
            except PolicyApplyError as exc:
                if not exc.saved:
                    self.mode = previous
                raise
            return True
        previous = self.mode
        self.mode = mode
        try:
            self._save_to_disk()
        except Exception as exc:
            self.mode = previous
            log.warning(
                "config save failed: parental child %s mode (%s)", self.id, type(exc).__name__
            )
            raise PolicyApplyError(
                self.id,
                message="Could not save this child's mode. Nothing was changed. Retry.",
            ) from exc
        try:
            with firewall_transaction():
                self._set_mode_options(mode)
        except Exception as exc:
            log.warning(
                "config apply failed: parental child %s mode (%s)", self.id, type(exc).__name__
            )
            self._policy_applied = False
            self._persist_applied()
            raise _policy_error(
                exc,
                self.id,
                "Mode saved, but its restrictions could not be applied. Try again.",
                saved=True,
            ) from exc
        self._policy_applied = True
        self._update_blocked(leases)
        return True

    def delete_rules(self) -> None:
        try:
            with firewall_transaction():
                _replace_sections("firewall", self._schedule_prefix, {})
                _replace_sections("firewall", self._block_prefix, {}, exact=True)
        except Exception as exc:
            log.warning(
                "config apply failed: parental child %s rule removal (%s)",
                self.id,
                type(exc).__name__,
            )
            raise _policy_error(
                exc,
                self.id,
                "Could not remove this child's policy. Nothing was deleted. Retry.",
            ) from exc

    def tick(self, leases: list[Lease]) -> None:
        resolved = self._resolved_device_macs(leases)
        if resolved != self._device_macs:
            try:
                self.save(leases)
                return
            except Exception:
                log.warning("child %s policy refresh failed", self.id, exc_info=True)
        self._update_blocked(leases)

    def _resolved_device_macs(self, leases: list[Lease]) -> set[str]:
        found: set[str] = set()
        for device in self.devices:
            if device.match == "mac":
                found.add(device.mac)
                continue
            matches = [lease for lease in leases if lease.hostname == device.hostname]
            if not matches:
                continue
            found.add(max(matches, key=lambda item: item.expires).mac)
        return found

    def _policy_sections(self, macs: set[str]) -> tuple[dict[str, dict], dict[str, dict]]:
        from ezui import config as config_module

        schedule: dict[str, dict] = {}
        block: dict[str, dict] = {}
        if macs:
            mac_list = sorted(macs)
            base = {
                ".type": "rule",
                "ezui_type": "parental",
                "src": "*",
                "dest": config_module.load().wan_zone,
                "proto": "all",
            }
            groups: dict[Window, set[int]] = {}
            for day, windows in self.schedule.items():
                for window in windows:
                    groups.setdefault(window, set()).add(day)
            weekdays = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
            ordered = sorted(
                groups.items(),
                key=lambda item: (
                    _minutes(item[0].start),
                    _minutes(item[0].end, end=True),
                ),
            )
            for number, (window, days) in enumerate(ordered):
                names = " ".join(weekdays[day] for day in sorted(days))
                start_time, stop_time = window.rule_times()
                rule = {
                    **base,
                    "name": rules.fit_display_name(
                        self.name, prefix="EZUI ", suffix=f" allow {names}"
                    ),
                    "target": "ACCEPT",
                    "src_mac": list(mac_list),
                    "weekdays": names,
                    "start_time": start_time,
                    "stop_time": stop_time,
                }
                if self.mode == "deny":
                    rule["enabled"] = "0"
                schedule[f"{self._schedule_prefix}s{number}"] = rule
            block[self._block_prefix] = {
                **base,
                "name": rules.fit_display_name(self.name, prefix="EZUI ", suffix=" block"),
                "target": "REJECT",
                "src_mac": list(mac_list),
                "enabled": "0" if self.mode == "allow" else "1",
            }
        for body in (*schedule.values(), *block.values()):
            rules.validate_rule({**body, "enabled": rules.enabled_flag(body.get("enabled"))})
        return schedule, block

    def _apply_policy(self, schedule: dict[str, dict], block: dict[str, dict]) -> None:
        with firewall_transaction():
            _replace_sections("firewall", self._schedule_prefix, schedule)
            _replace_sections("firewall", self._block_prefix, block, exact=True)

    def _set_mode_options(self, mode: str) -> None:
        current = rules.list(EzuiType.PARENTAL)
        if self._block_prefix in current:
            body = dict(current[self._block_prefix])
            body["enabled"] = "0" if mode == "allow" else "1"
            _write_rule(self._block_prefix, body)
        for name, body in current.items():
            if not name.startswith(self._schedule_prefix):
                continue
            updated = dict(body)
            if mode == "deny":
                updated["enabled"] = "0"
            else:
                updated.pop("enabled", None)
            _write_rule(name, updated)

    def _persist_applied(self) -> None:
        try:
            self._save_to_disk()
        except Exception:
            log.warning("child %s applied state could not be saved", self.id, exc_info=True)

    def _save_to_disk(self) -> None:
        data = {
            "id": self.id,
            "name": self.name,
            "mode": self.mode,
            "devices": [device.model_dump() for device in self.devices],
            "schedule": {
                day: [window.wire() for window in windows]
                for day, windows in sorted(self.schedule.items())
                if windows
            },
        }
        if not self._policy_applied:
            data["applied"] = False
        if data == self._persisted:
            return
        previous = self._persisted or {}
        try:
            files.write_yaml_atomic(self.path, data)
        except OSError:
            log.warning("config save failed: parental child %s profile", self.id)
            raise
        self._persisted = data
        changes = _profile_changes(previous, data)
        if changes:
            log.info("config saved: parental child %s: %s", self.id, "; ".join(changes))

    def _update_blocked(self, leases: list[Lease]) -> None:
        if not self.status().blocked:
            self._last_blocked = False
            return
        if self._last_blocked:
            return
        macs = self._device_macs
        if not macs:
            self._last_blocked = True
            return
        try:
            flush(macs, leases)
        except Exception:
            log.warning("child %s flow flush failed", self.id, exc_info=True)
            return
        self._last_blocked = True


def _valid_days(days: list[int]) -> list[int]:
    if not isinstance(days, list) or not days:
        raise ValueError("bad schedule days")
    clean = []
    for day in days:
        if type(day) is not int or day not in range(7):
            raise ValueError("bad schedule days")
        if day in clean:
            raise ValueError("bad schedule days")
        clean.append(day)
    return sorted(clean)


def _schedule_target(days: list[int], start: str, end: str) -> tuple[str, str, list[int]]:
    clean = _valid_days(days)
    window = Window.parse(str(start or ""), str(end or ""))
    start_wire, end_wire = window.wire()
    return start_wire, end_wire, clean


def _schedule_minutes(value: str, *, end: bool = False) -> int:
    return _minutes(_parse_clock(value), end=end)


def _merge_schedule_rows(rows: list[dict]) -> list[dict]:
    windows: dict[tuple[str, str], set[int]] = {}
    for row in rows:
        start, end, days = _schedule_target(row["days"], row["start"], row["end"])
        windows.setdefault((start, end), set()).update(days)
    merged = [
        {"days": sorted(days), "start": start, "end": end} for (start, end), days in windows.items()
    ]
    merged.sort(
        key=lambda row: (
            _schedule_minutes(row["start"]),
            _schedule_minutes(row["end"], end=True),
            tuple(row["days"]),
        )
    )
    return merged


def _schedule_rows(schedule: dict[int, list[Window]]) -> list[dict]:
    return _merge_schedule_rows(schedule_to_rows(schedule))


def _rows_schedule(rows: list[dict]) -> dict[int, list[Window]]:
    return schedule_from_rows(_merge_schedule_rows(rows))


def _find_schedule_row(rows: list[dict], target: tuple[str, str, list[int]]) -> int | None:
    start, end, days = target
    for index, row in enumerate(rows):
        if row["start"] == start and row["end"] == end and sorted(set(row["days"])) == days:
            return index
    return None


def _same_device(left: Device, right: Device) -> bool:
    if left.match != right.match:
        return False
    if left.match == "mac":
        return left.mac == right.mac
    return left.hostname == right.hostname


class ParentalControl:
    def __init__(self) -> None:
        self.children: dict[str, Child] = {}

    @_policy_locked
    def load(self) -> None:
        old = self.children
        new: dict[str, Child] = {}
        folder = paths.profiles_dir()
        paths_iter = sorted(folder.glob("*.yaml")) if folder.exists() else []
        for path in paths_iter:
            child = Child.load(path)
            if child is not None:
                new[child.id] = child
        for child_id in set(old) - set(new):
            old[child_id].delete_rules()
        self.children = new

    @_policy_locked
    def save_child(self, candidate: Child) -> None:
        from ezui.core import leases as lease_store

        try:
            candidate.save(lease_store.read_leases())
        except PolicyApplyError as exc:
            if exc.saved:
                self.children[candidate.id] = candidate
            raise
        self.children[candidate.id] = candidate

    @_policy_locked
    def _change_child(self, child_id: str, update) -> Child | None:
        child = self.children.get(child_id)
        if child is None:
            return None
        candidate = update(child)
        if candidate is child:
            return child
        if (
            candidate.name == child.name
            and candidate.schedule == child.schedule
            and candidate.devices == child.devices
            and child._policy_applied
        ):
            return child
        self.save_child(candidate)
        return candidate

    @_policy_locked
    def rename_child(self, child_id: str, name: str) -> Child | None:
        if not isinstance(name, str):
            raise ValueError("bad child name")
        return self._change_child(child_id, lambda child: dataclass_replace(child, name=name))

    @_policy_locked
    def add_schedule_window(
        self, child_id: str, days: list[int], start: str, end: str
    ) -> Child | None:
        target = _schedule_target(days, start, end)

        def update(child: Child) -> Child:
            rows = _schedule_rows(child.schedule)
            key = (target[0], target[1])
            merged = False
            for row in rows:
                if (row["start"], row["end"]) == key:
                    row["days"] = sorted(set(row["days"]) | set(target[2]))
                    merged = True
                    break
            if not merged:
                rows.append({"days": sorted(set(target[2])), "start": target[0], "end": target[1]})
            return dataclass_replace(child, schedule=_rows_schedule(rows))

        return self._change_child(child_id, update)

    @_policy_locked
    def update_schedule_window(
        self,
        child_id: str,
        old_days: list[int],
        old_start: str,
        old_end: str,
        days: list[int],
        start: str,
        end: str,
    ) -> Child | None:
        old = _schedule_target(old_days, old_start, old_end)
        new = _schedule_target(days, start, end)

        def update(child: Child) -> Child:
            rows = _schedule_rows(child.schedule)
            index = _find_schedule_row(rows, old)
            if index is None:
                if _find_schedule_row(rows, new) is not None:
                    return child
                raise ValueError("schedule window was not found")
            rows[index] = {
                "days": sorted(set(new[2])),
                "start": new[0],
                "end": new[1],
            }
            return dataclass_replace(child, schedule=_rows_schedule(rows))

        return self._change_child(child_id, update)

    @_policy_locked
    def delete_schedule_window(
        self, child_id: str, days: list[int], start: str, end: str
    ) -> Child | None:
        target = _schedule_target(days, start, end)

        def update(child: Child) -> Child:
            rows = _schedule_rows(child.schedule)
            index = _find_schedule_row(rows, target)
            if index is None:
                return child
            del rows[index]
            return dataclass_replace(child, schedule=_rows_schedule(rows))

        return self._change_child(child_id, update)

    @_policy_locked
    def add_device(
        self,
        child_id: str,
        *,
        label: str,
        match: str,
        mac: str = "",
        hostname: str = "",
    ) -> Child | None:
        device = Device(
            label=label,
            match=match,
            mac=mac or None,
            hostname=hostname or None,
        )

        def update(child: Child) -> Child:
            if any(_same_device(existing, device) for existing in child.devices):
                return child
            return dataclass_replace(child, devices=[*child.devices, device])

        return self._change_child(child_id, update)

    @_policy_locked
    def remove_device(
        self,
        child_id: str,
        *,
        label: str,
        match: str,
        mac: str = "",
        hostname: str = "",
    ) -> Child | None:
        device = Device(
            label=label,
            match=match,
            mac=mac or None,
            hostname=hostname or None,
        )

        def update(child: Child) -> Child:
            index = next(
                (number for number, existing in enumerate(child.devices) if existing == device),
                None,
            )
            if index is None:
                return child
            devices = list(child.devices)
            del devices[index]
            return dataclass_replace(child, devices=devices)

        return self._change_child(child_id, update)

    @_policy_locked
    def set_mode(self, child_ids: list[str], mode: str) -> None:
        from ezui.core import leases as lease_store

        if mode not in MODES:
            raise ValueError("bad mode")
        ids = list(dict.fromkeys(child_ids))
        for child_id in ids:
            if child_id not in self.children:
                raise KeyError(child_id)
        if not ids:
            return
        leases = lease_store.read_leases()
        changed = 0
        for child_id in ids:
            try:
                if self.children[child_id].set_mode(mode, leases):
                    changed += 1
            except Exception as exc:
                if not changed:
                    raise
                raise PolicyApplyError(
                    child_id,
                    message=(
                        f"{changed} of {len(ids)} children were updated; "
                        "the remaining update failed. Check the router before retrying."
                    ),
                    recovery_incomplete=bool(getattr(exc, "recovery_incomplete", False)),
                    saved=True,
                    recovery_uncertain=bool(getattr(exc, "recovery_uncertain", False)),
                ) from exc

    @_policy_locked
    def delete_child(self, child_id: str) -> None:
        child = self.children.get(child_id)
        if child is None:
            return
        child.delete_rules()
        # Rules are gone even if profile removal fails; an unchanged Save must
        # reapply the saved policy instead of trusting the stale applied flag.
        child._policy_applied = False
        child._persist_applied()
        try:
            child.path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning(
                "config save failed: parental child %s delete (%s)", child_id, type(exc).__name__
            )
            raise PolicyApplyError(
                child_id,
                message=(
                    "Restrictions removed, but this child could not be deleted. Try Delete again."
                ),
                saved=True,
            ) from exc
        del self.children[child_id]
        log.info("config saved: parental child %s deleted: name=%r", child_id, child.name)

    @_policy_locked
    def save_all(self) -> None:
        from ezui.core import leases as lease_store

        children = list(self.children.values())
        if not children:
            return
        leases = lease_store.read_leases()
        for child in children:
            child.save(leases)

    @_policy_locked
    def tick(self) -> None:
        from ezui.core import leases as lease_store

        children = list(self.children.values())
        if not any(child.devices for child in children):
            return
        leases = lease_store.read_leases()
        for child in children:
            try:
                child.tick(leases)
            except Exception:
                log.warning("child %s tick failed", child.id, exc_info=True)

    @property
    def all_mode(self) -> str:
        modes = {child.mode for child in self.children.values()}
        if not modes:
            return "schedule"
        if len(modes) == 1:
            return modes.pop()
        return ""


control = ParentalControl()


def flush(macs: set[str], leases: list[Lease]) -> None:
    from ezui.core import leases as lease_store
    from ezui.core.run import CommandError, run

    ips = {lease.ip for lease in leases if lease.mac in macs}
    ips.update(ip for ip, mac in lease_store.neighbors() if mac in macs)
    for ip in sorted(ips):
        try:
            run(["conntrack", "-D", "-s", ip])
        except CommandError as exc:
            # conntrack exits 1 when a successful delete query matches no flows.
            if exc.returncode == 1 and re.fullmatch(
                r"conntrack v\S+ \(conntrack-tools\): 0 flow entries have been deleted\.",
                exc.stderr.strip(),
            ):
                continue
            raise


def loop() -> None:
    import time

    from ezui.core import seen as seen_store

    while True:
        try:
            # Refresh the shared seen cache used by dashboard and device pickers.
            seen_store.sample()
        except Exception as exc:
            log.warning("seen sample failed: %s", exc)
        try:
            control.tick()
        except Exception as exc:
            log.warning("parental tick failed: %s", exc)
        time.sleep(15)
