"""Durable, LAN-only address recovery and bounded cross-process ownership."""

import errno
import fcntl
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ezui import paths
from ezui.core import files
from ezui.core.application import ApplicationError

CONFIRM_SECONDS = 60
RECOVERY_SECONDS = 26
COMMAND_SECONDS = 16
PREPARE_SECONDS = 30
DISPATCH_SECONDS = 1
MAX_JOURNAL_FILE = 8 * 1024 * 1024
_CONFIGS = {"network", "dhcp", "firewall"}
_ACTIVE = {"prepared", "activated", "applying", "awaiting", "rolling_back", "recovery_failed"}
_CLEANUP_ERROR = "LAN journal cleanup requires inspection"
_LOCAL = threading.local()
_LOG = logging.getLogger(__name__)


class TransitionError(ApplicationError):
    def __init__(self, action: str):
        super().__init__(action, saved=False)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: Literal["network", "dhcp", "firewall"]
    section: str = Field(pattern=r"^[A-Za-z0-9_]+$")
    option: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]+$")
    before: str | list[str] | dict[str, str | list[str]] | None
    after: str | list[str] | dict[str, str | list[str]] | None
    index: int = Field(default=0, ge=0)


class JournalEntry(BaseModel):
    """One affected UCI package in the LAN transition byte journal."""

    model_config = ConfigDict(extra="forbid")
    config: Literal["network", "dhcp", "firewall"]
    before_present: bool
    before_sha256: str | None = None
    before_mode: int | None = None
    before_uid: int | None = None
    before_gid: int | None = None
    before_dev: int | None = None
    before_ino: int | None = None
    candidate_present: bool
    candidate_sha256: str | None = None
    candidate_mode: int | None = None
    candidate_uid: int | None = None
    candidate_gid: int | None = None


class Transition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    state: Literal[
        "prepared",
        "activated",
        "applying",
        "awaiting",
        "confirmed",
        "rolling_back",
        "rolled_back",
        "recovery_failed",
    ]
    boot: str
    prepared_at: float
    activated_at: float | None = None
    deadline: float | None = None
    worker: str = ""
    old_ip: str
    new_ip: str
    old_prefix: int = Field(ge=1, le=32)
    new_prefix: int = Field(ge=1, le=32)
    port: int = Field(ge=1, le=65535)
    origin: str
    owner: str
    proof: str
    capability: str
    edits: list[Edit]
    journal: list[JournalEntry] = Field(default_factory=list)
    error: str = ""

    @field_validator("old_ip", "new_ip")
    @classmethod
    def ipv4(cls, value: str) -> str:
        return str(ipaddress.IPv4Address(value))

    @field_validator("origin")
    @classmethod
    def valid_origin(cls, value: str) -> str:
        return canonical_origin(value)


def canonical_origin(value: str) -> str:
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid reconnect origin") from exc
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Invalid reconnect origin")
    if (
        parsed.scheme != "http"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or "\\" in value
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
    ):
        raise ValueError("Invalid reconnect origin")
    hostname = parsed.hostname.lower()
    if ":" in hostname or any(
        char not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for char in hostname
    ):
        raise ValueError("Invalid reconnect origin")
    return f"http://{hostname}" + (f":{port}" if port and port != 80 else "")


def now() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def boot_id() -> str:
    return paths.p("/proc/sys/kernel/random/boot_id").read_text().strip()


def record_path() -> Path:
    return paths.config_dir() / "lan-transition.json"


def journal_path(change: str) -> Path:
    if not isinstance(change, str) or not re.fullmatch(r"[a-f0-9]{32}", change):
        raise ValueError("invalid LAN transition id")
    return paths.config_dir() / "lan-transition" / change


def _journal_dir(change: str, name: str) -> Path:
    if name not in {"before", "candidate", "override", "delta"}:
        raise ValueError("invalid LAN journal area")
    return journal_path(change) / name


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _regular_metadata(path: Path) -> dict | None:
    try:
        value = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(value.st_mode) or not stat.S_ISREG(value.st_mode):
        raise TransitionError("LAN recovery package is not a regular file")
    if value.st_nlink != 1 or value.st_size > MAX_JOURNAL_FILE:
        raise TransitionError("LAN recovery package has unsafe metadata")
    return {
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "mode": stat.S_IMODE(value.st_mode),
        "uid": value.st_uid,
        "gid": value.st_gid,
        "dev": value.st_dev,
        "ino": value.st_ino,
    }


def _copy_regular(source: Path, destination: Path, metadata: dict) -> None:
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(
        destination,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        metadata["mode"],
    )
    try:
        with source.open("rb") as input_file, os.fdopen(descriptor, "wb", closefd=False) as output:
            shutil.copyfileobj(input_file, output, 64 * 1024)
            output.flush()
            os.fsync(output.fileno())
        os.fchmod(descriptor, metadata["mode"])
        can_chown = hasattr(os, "fchown") and (
            os.geteuid() == 0 or (metadata["uid"], metadata["gid"]) == (os.getuid(), os.getgid())
        )
        if can_chown:
            os.fchown(descriptor, metadata["uid"], metadata["gid"])
    finally:
        os.close(descriptor)
    _fsync_directory(destination.parent)


def _journal_entry(config: str, before: dict | None, candidate: dict | None) -> JournalEntry:
    return JournalEntry(
        config=config,
        before_present=before is not None,
        before_sha256=before.get("sha256") if before else None,
        before_mode=before.get("mode") if before else None,
        before_uid=before.get("uid") if before else None,
        before_gid=before.get("gid") if before else None,
        before_dev=before.get("dev") if before else None,
        before_ino=before.get("ino") if before else None,
        candidate_present=candidate is not None,
        candidate_sha256=candidate.get("sha256") if candidate else None,
        candidate_mode=candidate.get("mode") if candidate else None,
        candidate_uid=candidate.get("uid") if candidate else None,
        candidate_gid=candidate.get("gid") if candidate else None,
    )


def _entry_metadata(entry: JournalEntry, kind: Literal["before", "candidate"]) -> dict:
    prefix = "before" if kind == "before" else "candidate"
    return {
        "sha256": getattr(entry, f"{prefix}_sha256"),
        "mode": getattr(entry, f"{prefix}_mode"),
        "uid": getattr(entry, f"{prefix}_uid"),
        "gid": getattr(entry, f"{prefix}_gid"),
    }


def _journal_source(change: str, entry: JournalEntry, kind: Literal["before", "candidate"]) -> Path:
    return _journal_dir(change, kind) / entry.config


@contextmanager
def _file_lock(name: str, *, blocking: bool = True) -> Iterator[None]:
    path = paths.p(f"/tmp/ezui-lan-{name}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        os.fchmod(handle.fileno(), 0o600)
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(handle, flags)
        except OSError as exc:
            if blocking or exc.errno not in {errno.EAGAIN, errno.EACCES}:
                raise
            raise TransitionError(
                "Network application is in progress; retry when complete"
            ) from exc
        yield


def _read() -> Transition | None:
    path = record_path()
    try:
        return Transition.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        failure = TransitionError("LAN recovery record requires inspection")
        failure.recovery_incomplete = True
        raise failure from exc


def _publish(record: Transition) -> None:
    path = record_path()
    files.write_atomic(path, record.model_dump_json())
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def read() -> Transition | None:
    with _file_lock("record"):
        return _read()


@contextmanager
def _maintenance_operation() -> Iterator[None]:
    """Keep the LAN API's conflict type while sharing H13's reservation."""
    from ezui.core import service_restart

    lock = service_restart.operation_lock()
    try:
        lock.__enter__()
    except ApplicationError as exc:
        raise TransitionError(exc.action) from exc
    try:
        yield
    except BaseException as exc:
        lock.__exit__(type(exc), exc, exc.__traceback__)
        raise
    else:
        lock.__exit__(None, None, None)


@contextmanager
def operation(configs: list[str], *, blocking: bool = True) -> Iterator[None]:
    """Own mutation and its service work; queued callers recheck durable barrier."""
    if not _CONFIGS.intersection(configs):
        yield
        return
    if getattr(_LOCAL, "operation", False):
        yield
        return
    with _maintenance_operation(), _file_lock("operation", blocking=blocking):
        record = read()
        if record and record.state in _ACTIVE:
            raise TransitionError("LAN address recovery is pending; inspect reconnect status")
        _LOCAL.operation = True
        try:
            yield
        finally:
            _LOCAL.operation = False


@contextmanager
def _worker_operation(change: str) -> Iterator[None]:
    with _maintenance_operation(), _file_lock("operation"):
        record = read()
        if not record or record.id != change:
            raise TransitionError("LAN recovery ownership changed")
        _LOCAL.operation = True
        try:
            yield
        finally:
            _LOCAL.operation = False


def edits_between(before: dict, after: dict) -> list[Edit]:
    edits = []
    for config in sorted(_CONFIGS):
        old, new = before[config], after[config]
        for section in dict.fromkeys([*old, *new]):
            if section not in old or section not in new:
                edits.append(
                    Edit(
                        config=config,
                        section=section,
                        before=old.get(section),
                        after=new.get(section),
                        index=list(old).index(section) if section in old else len(old),
                    )
                )
                continue
            for option in dict.fromkeys([*old[section], *new[section]]):
                if old[section].get(option) != new[section].get(option):
                    if option == ".type":
                        raise ValueError("LAN save cannot replace section types")
                    edits.append(
                        Edit(
                            config=config,
                            section=section,
                            option=option,
                            before=old[section].get(option),
                            after=new[section].get(option),
                        )
                    )
    return edits


def _value(snapshot: dict, edit: Edit):
    section = snapshot[edit.config].get(edit.section)
    return section.get(edit.option) if section is not None and edit.option else section


def _edit_value(option: str, value) -> str:
    from ezui.core import uci

    return uci.display_option_value(option, value, limit=200)


def _describe_edits(record: Transition) -> list[str]:
    changes = []
    for edit in record.edits:
        if edit.option:
            changes.append(
                f"{edit.config}.{edit.section}.{edit.option}: "
                f"{_edit_value(edit.option, edit.before)} -> "
                f"{_edit_value(edit.option, edit.after)}"
            )
        else:
            before = edit.before if isinstance(edit.before, dict) else None
            after = edit.after if isinstance(edit.after, dict) else None
            if after is not None:
                state = "added" if before is None else "replaced"
                body = ", ".join(
                    f"{key}={_edit_value(key, value)}"
                    for key, value in sorted(after.items())
                    if key != ".type"
                )
                changes.append(
                    f"{edit.config}.{edit.section} ({after.get('.type', '')}) {state}"
                    + (f": {body}" if body else "")
                )
            else:
                changes.append(f"{edit.config}.{edit.section} removed")
    return changes


def _private_prefix(change: str) -> list[str]:
    return [
        "uci",
        "-c",
        str(_journal_dir(change, "candidate")),
        "-C",
        str(_journal_dir(change, "override")),
        "-t",
        str(_journal_dir(change, "delta")),
    ]


def _private_command(change: str, args: list[str], *, check: bool = True) -> str:
    from ezui.core.run import run

    return run([*_private_prefix(change), *args], check=check)


def _private_snapshot(change: str, config: str) -> dict[str, dict]:
    from ezui.core import uci

    output = _private_command(change, ["-X", "show", config], check=False)
    return uci.parse_show(output) if output.strip() else {}


def _snapshot_equivalent(expected: dict, actual: dict) -> bool:
    if len(expected) != len(actual):
        return False
    for (expected_name, expected_body), (actual_name, actual_body) in zip(
        expected.items(), actual.items()
    ):
        expected_anonymous = expected_name.startswith("cfg")
        actual_anonymous = actual_name.startswith("cfg")
        if expected_anonymous != actual_anonymous or (
            not expected_anonymous and expected_name != actual_name
        ):
            return False
        if expected_body != actual_body:
            return False
    return True


def _private_edit(change: str, edit: Edit) -> None:
    key = f"{edit.config}.{edit.section}"
    value = edit.after
    if edit.option:
        key = f"{key}.{edit.option}"
        if value is None:
            _private_command(change, ["delete", key], check=False)
        elif isinstance(value, list):
            _private_command(change, ["delete", key], check=False)
            for item in value:
                _private_command(change, ["add_list", f"{key}={item}"])
        else:
            _private_command(change, ["set", f"{key}={value}"])
        return
    if value is None:
        _private_command(change, ["delete", key], check=False)
        return
    _private_command(change, ["set", f"{key}={value['.type']}"])
    for option, item in value.items():
        if option == ".type":
            continue
        if isinstance(item, list):
            _private_command(change, ["delete", f"{key}.{option}"], check=False)
            for value_item in item:
                _private_command(change, ["add_list", f"{key}.{option}={value_item}"])
        else:
            _private_command(change, ["set", f"{key}.{option}={item}"])
    _private_command(change, ["reorder", f"{key}={edit.index}"])


def _cleanup_unpublished_journal(change: str, configs: list[str]) -> bool:
    """Remove an owned journal root that no durable transition record references."""
    root = journal_path(change)
    try:
        root_stat = root.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        return False
    areas = {"before", "candidate", "override", "delta"}
    names = set(configs)
    root_files = {"manifest.json"} | {
        f"publish-{kind}-{config}" for kind in ("before", "candidate") for config in names
    }
    try:
        for child in root.iterdir():
            if child.name in areas:
                if child.is_symlink() or not child.is_dir():
                    return False
                for item in child.iterdir():
                    if item.is_symlink() or not item.is_file() or item.name not in names:
                        return False
                    _regular_metadata(item)
            elif child.name in root_files:
                if child.is_symlink() or not child.is_file():
                    return False
                _regular_metadata(child)
            else:
                return False
        for area in areas:
            directory = root / area
            if not directory.exists():
                continue
            for item in directory.iterdir():
                item.unlink()
            directory.rmdir()
        for name in root_files:
            (root / name).unlink(missing_ok=True)
        if any(root.iterdir()):
            return False
        root.rmdir()
        try:
            _fsync_directory(root.parent)
        except OSError:
            pass
        return True
    except (OSError, TransitionError):
        return False


def _discard_unpublished_journal(change: str, configs: list[str]) -> None:
    if not _cleanup_unpublished_journal(change, configs):
        _LOG.error("Unpublished LAN journal cleanup requires inspection (%s)", change)


def _prepare_journal(change: str, after: dict, edits: list[Edit]) -> list[JournalEntry]:
    """Build complete private before/candidate packages before public mutation."""
    from ezui.core import uci

    configs = sorted({edit.config for edit in edits})
    root = journal_path(change)
    namespace = root.parent
    namespace.mkdir(mode=0o700, parents=True, exist_ok=True)
    namespace_stat = namespace.lstat()
    if (
        stat.S_ISLNK(namespace_stat.st_mode)
        or not stat.S_ISDIR(namespace_stat.st_mode)
        or stat.S_IMODE(namespace_stat.st_mode) & 0o077
    ):
        raise TransitionError("LAN journal namespace is not private")
    root.mkdir(mode=0o700, exist_ok=False)
    before_meta: dict[str, dict | None] = {}
    try:
        if root.stat().st_dev != paths.uci_config_dir().stat().st_dev:
            raise TransitionError("LAN journal and UCI configuration use different filesystems")
        for name in ("before", "candidate", "override", "delta"):
            _journal_dir(change, name).mkdir(mode=0o700)
        uci._check_clean(configs)
        for config in configs:
            source = paths.uci_config_dir() / config
            metadata = _regular_metadata(source)
            before_meta[config] = metadata
            if metadata is not None:
                _copy_regular(source, _journal_dir(change, "before") / config, metadata)
                _copy_regular(source, _journal_dir(change, "candidate") / config, metadata)
        for edit in edits:
            _private_edit(change, edit)
        for config in configs:
            _private_command(change, ["commit", config])
        candidate_meta = {
            config: _regular_metadata(_journal_dir(change, "candidate") / config)
            for config in configs
        }
        entries = [
            _journal_entry(config, before_meta[config], candidate_meta[config])
            for config in configs
        ]
        for config in configs:
            if not _snapshot_equivalent(after[config], _private_snapshot(change, config)):
                raise TransitionError("LAN candidate package does not match planned state")
        files.write_atomic(
            root / "manifest.json",
            json.dumps(
                {
                    "version": 1,
                    "change": change,
                    "entries": [entry.model_dump() for entry in entries],
                }
            ),
            mode=0o600,
        )
        _fsync_directory(root)
        return entries
    except BaseException:
        # The public configuration has not been touched. Remove only this
        # unpublished root; an unexplained refusal stays visible in the log.
        _discard_unpublished_journal(change, configs)
        raise


def _matches_public(path: Path, entry: JournalEntry, kind: Literal["before", "candidate"]) -> bool:
    expected_present = entry.before_present if kind == "before" else entry.candidate_present
    if not expected_present:
        return not path.exists() and not path.is_symlink()
    metadata = _regular_metadata(path)
    if metadata is None:
        return False
    expected = _entry_metadata(entry, kind)
    return all(metadata[key] == expected[key] for key in ("sha256", "mode", "uid", "gid"))


def _publish_package(
    change: str, entry: JournalEntry, kind: Literal["before", "candidate"]
) -> None:
    target = paths.uci_config_dir() / entry.config
    source = _journal_source(change, entry, kind)
    expected_present = entry.before_present if kind == "before" else entry.candidate_present
    if not expected_present:
        if target.exists() or target.is_symlink():
            target.unlink()
            _fsync_directory(target.parent)
        return
    metadata = _entry_metadata(entry, kind)
    if _matches_public(target, entry, kind):
        return
    source_metadata = _regular_metadata(source)
    if source_metadata is None:
        raise TransitionError("LAN journal source is incomplete")
    if any(source_metadata[key] != metadata[key] for key in ("sha256", "mode", "uid", "gid")):
        raise TransitionError("LAN journal source changed")
    target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    if target.parent.is_symlink():
        raise TransitionError("LAN configuration directory is a symlink")
    temporary = journal_path(change) / f"publish-{kind}-{entry.config}"
    temporary.unlink(missing_ok=True)
    _copy_regular(source, temporary, metadata)
    os.replace(temporary, target)
    _fsync_directory(temporary.parent)
    _fsync_directory(target.parent)


def _public_version(entry: JournalEntry) -> str | None:
    target = paths.uci_config_dir() / entry.config
    if _matches_public(target, entry, "before"):
        return "before"
    if _matches_public(target, entry, "candidate"):
        return "candidate"
    return None


def _publish_journal(record: Transition, *, restoring: bool) -> list[str]:
    from ezui.core import uci

    desired: Literal["before", "candidate"] = "before" if restoring else "candidate"
    uci._check_clean([entry.config for entry in record.journal])
    versions = [_public_version(entry) for entry in record.journal]
    if any(version is None for version in versions):
        raise TransitionError("LAN recovery conflicts with external configuration")
    configs = []
    published = []
    for entry, version in zip(record.journal, versions):
        if version != desired:
            _publish_package(record.id, entry, desired)
            published.append(entry.config)
        configs.append(entry.config)
    if any(_public_version(entry) != desired for entry in record.journal):
        raise TransitionError("LAN package publication did not converge")
    if published:
        detail = "; ".join(_describe_edits(record))
        if restoring:
            _LOG.warning(
                "config change rolled back: LAN transition %s restored %s: %s",
                record.id,
                ", ".join(published),
                detail,
            )
        else:
            _LOG.info(
                "config saved: LAN transition %s (%s): %s",
                record.id,
                ", ".join(published),
                detail,
            )
    return configs


def _cleanup_journal(record: Transition) -> bool:
    """Remove only the exact owned journal files, then empty directories.

    Validation covers the whole tree before the first unlink, so an unknown
    child or link preserves every byte for inspection. A missing root is
    already clean, which makes repeated terminal cleanup idempotent.
    """
    if not record.journal:
        return True
    root = journal_path(record.id)
    try:
        root_stat = root.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        return False
    areas = {"before", "candidate", "override", "delta"}
    expected = {
        "before": {entry.config for entry in record.journal if entry.before_present},
        "candidate": {entry.config for entry in record.journal if entry.candidate_present},
        "delta": {entry.config for entry in record.journal},
        "override": set(),
    }
    root_files = {"manifest.json"} | {
        f"publish-{kind}-{entry.config}"
        for kind in ("before", "candidate")
        for entry in record.journal
    }
    try:
        for child in root.iterdir():
            if child.name in areas:
                if child.is_symlink() or not child.is_dir():
                    return False
            elif child.name in root_files:
                if child.is_symlink() or not child.is_file():
                    return False
                _regular_metadata(child)
            else:
                return False
        manifest = root / "manifest.json"
        if manifest.is_symlink() or (manifest.exists() and not manifest.is_file()):
            return False
        if manifest.exists():
            _regular_metadata(manifest)
        for area, names in expected.items():
            directory = root / area
            if not directory.exists():
                if names:
                    return False
                continue
            if directory.is_symlink() or not directory.is_dir():
                return False
            actual = set()
            for child in directory.iterdir():
                if child.is_symlink() or not child.is_file() or child.name not in names:
                    return False
                _regular_metadata(child)
                actual.add(child.name)
            if actual != names:
                return False
        manifest.unlink(missing_ok=True)
        for name in root_files - {"manifest.json"}:
            (root / name).unlink(missing_ok=True)
        for area, names in expected.items():
            directory = root / area
            if not directory.exists():
                continue
            for name in names:
                (directory / name).unlink(missing_ok=True)
            if any(directory.iterdir()):
                return False
            directory.rmdir()
        if any(root.iterdir()):
            return False
        root.rmdir()
        try:
            _fsync_directory(root.parent)
        except OSError:
            # The journal is already gone; a failed durability barrier must not
            # leave a dead reference or block the terminal transition.
            pass
        return True
    except (OSError, TransitionError):
        return False


def _cleanup_terminal(record: Transition) -> None:
    """Retire a terminal journal once; retain it with a visible error on refusal."""
    if not record.journal or record.error:
        return
    cleaned = _cleanup_journal(record)
    try:
        with _file_lock("record"):
            current = _read()
            if not current or current.id != record.id:
                return
            if cleaned:
                current.journal = []
            else:
                if current.error:
                    return
                current.error = _CLEANUP_ERROR
                _LOG.error("LAN journal cleanup requires inspection (%s)", record.id)
            _publish(current)
    except (OSError, TransitionError) as exc:
        _LOG.error("LAN journal cleanup state could not be recorded (%s)", type(exc).__name__)


def write_edits(record: Transition, *, restoring: bool) -> list[str]:
    """Validate whole scoped plan before writing; retain unrelated configuration."""
    from ezui.core import uci

    configs = sorted({edit.config for edit in record.edits})
    with uci.transaction(configs):
        snapshot = {config: uci.show(config) for config in configs}
        for edit in record.edits:
            expected = (edit.before, edit.after) if restoring else (edit.before,)
            if _value(snapshot, edit) not in expected:
                raise TransitionError("LAN recovery conflicts with external configuration")
        for edit in record.edits:
            value = edit.before if restoring else edit.after
            if _value(snapshot, edit) == value:
                continue
            if edit.option:
                if value is None:
                    uci.delete(edit.config, edit.section, edit.option)
                else:
                    uci.set_option(edit.config, edit.section, edit.option, value)
            elif value is None:
                uci.delete(edit.config, edit.section)
            else:
                uci.write(edit.config, edit.section, value[".type"])
                for option, item in value.items():
                    if option != ".type":
                        uci.set_option(edit.config, edit.section, option, item)
                if restoring:
                    uci.reorder(edit.config, edit.section, edit.index)
        for config in configs:
            uci.commit(config)
    if restoring:
        _LOG.warning(
            "config change rolled back: LAN transition %s restored %s",
            record.id,
            ", ".join(configs),
        )
    return configs


def authorize(record: Transition, capability: str, origin: str) -> None:
    if not hmac.compare_digest(record.capability, capability) or record.origin != origin:
        raise PermissionError("Invalid LAN transition authorization")


def status(change: str, capability: str, origin: str) -> dict:
    with _file_lock("record"):
        record = _read()
        if not record or record.id != change:
            raise ValueError("Unknown LAN transition")
        authorize(record, capability, origin)
        return {
            "id": record.id,
            "state": record.state,
            "error": record.error,
            "proof": record.proof,
        }


def probe(change: str, origin: str, local_ip: str) -> dict:
    with _file_lock("record"):
        record = _read()
        if not record or record.id != change or record.origin != origin:
            raise PermissionError("Invalid LAN probe")
        if (
            record.state != "awaiting"
            or local_ip != record.new_ip
            or record.boot != boot_id()
            or record.deadline is None
            or now() >= record.deadline
        ):
            raise ValueError("New LAN address is not ready for confirmation")
        return {
            "id": record.id,
            "address": record.new_ip,
            "proof": record.proof,
            "state": record.state,
        }


def confirm(change: str, capability: str, origin: str, local_ip: str) -> dict:
    with _file_lock("record"):
        record = _read()
        if not record or record.id != change:
            raise ValueError("Unknown LAN transition")
        authorize(record, capability, origin)
        if local_ip != record.new_ip:
            raise PermissionError("Confirmation requires new LAN address")
        if record.state != "confirmed":
            if (
                record.state != "awaiting"
                or record.boot != boot_id()
                or record.deadline is None
                or now() >= record.deadline
            ):
                raise ValueError("LAN confirmation window has ended")
            record.state = "confirmed"
            _publish(record)
        result = {"id": record.id, "state": record.state, "proof": record.proof}
    _cleanup_terminal(record)
    return result


def _receipt_path(name: str) -> Path:
    return paths.p(f"/tmp/ezui-lan-{name}.json")


def _process_start(pid: int) -> str:
    text = paths.p(f"/proc/{pid}/stat").read_text()
    return text.rsplit(")", 1)[1].split()[19]


def publish_receipt(name: str, generation: str, **values) -> None:
    files.write_atomic(
        _receipt_path(name),
        json.dumps(
            {
                "boot": boot_id(),
                "pid": os.getpid(),
                "start": _process_start(os.getpid()),
                "generation": generation,
                "at": now(),
                **values,
            }
        ),
    )


def _receipt(name: str) -> dict | None:
    try:
        value = json.loads(_receipt_path(name).read_text())
        if (
            value["boot"] != boot_id()
            or not 0 <= now() - value["at"] <= 2
            or _process_start(value["pid"]) != value["start"]
        ):
            return None
        return value
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return None


def prepare(
    before: dict,
    after: dict,
    *,
    old_ip: str,
    old_prefix: int,
    new_ip: str,
    new_prefix: int,
    origin: str,
    owner: str,
    wan_networks: set[str],
) -> Transition | None:
    """Publish an already-validated LAN change before disrupting HTTP."""
    from ezui import config as config_module
    from ezui.core import uci
    from ezui.core.run import command_budget

    cfg = config_module.load()
    if "lan" not in cfg.listen_interfaces:
        return None
    with operation(sorted(_CONFIGS), blocking=False), command_budget(now() + COMMAND_SECONDS):
        if "lan" in wan_networks:
            raise ValueError("Refusing WAN-zone LAN listener")
        if (old_ip, old_prefix) == (new_ip, new_prefix):
            return None
        worker = _receipt("worker")
        if worker is None:
            raise TransitionError("LAN recovery worker is not ready")
        transition_id = secrets.token_hex(16)
        edits = edits_between(before, after)
        journal = _prepare_journal(transition_id, after, edits)
        configs = sorted({edit.config for edit in edits})
        try:
            uci._check_clean(configs)
            record = Transition(
                id=transition_id,
                state="prepared",
                boot=boot_id(),
                prepared_at=now(),
                old_ip=old_ip,
                new_ip=new_ip,
                old_prefix=old_prefix,
                new_prefix=new_prefix,
                port=cfg.port,
                origin=canonical_origin(origin),
                owner=owner,
                proof=secrets.token_urlsafe(32),
                capability=secrets.token_urlsafe(32),
                worker=worker["generation"],
                edits=edits,
                journal=journal,
            )
            with _file_lock("record"):
                _publish(record)
            return record
        except BaseException:
            uncertain = False
            published = None
            try:
                with _file_lock("record"):
                    published = _read()
            except (OSError, TransitionError):
                uncertain = True
            if published is not None and published.id == transition_id:
                return published
            if not uncertain:
                _discard_unpublished_journal(transition_id, configs)
            raise


def prepared(change: str, owner: str) -> Transition:
    with _file_lock("record"):
        record = _read()
        if (
            not record
            or record.id != change
            or not hmac.compare_digest(record.owner, owner)
            or record.state != "prepared"
            or record.boot != boot_id()
            or now() - record.prepared_at >= PREPARE_SECONDS
        ):
            raise ValueError("LAN preparation has expired; inspect current settings")
        return record


def activate(change: str, owner: str) -> dict:
    from ezui.core import uci

    # Confirmation/status use record lock only; activation performs no UCI command.
    with _file_lock("record"):
        record = _read()
        if not record or record.id != change or not hmac.compare_digest(record.owner, owner):
            raise PermissionError("Invalid LAN activation")
        if record.state in {"activated", "applying", "awaiting"}:
            return {"id": record.id, "state": record.state}
        if record.journal:
            try:
                uci._check_clean([entry.config for entry in record.journal])
            except Exception as exc:
                raise TransitionError(
                    "LAN recovery is not ready; inspect current settings"
                ) from exc
        worker = _receipt("worker")
        if (
            record.state != "prepared"
            or record.boot != boot_id()
            or now() - record.prepared_at >= PREPARE_SECONDS
            or worker is None
            or worker["generation"] != record.worker
            or uci.recovery_required()
        ):
            raise TransitionError("LAN recovery is not ready; inspect current settings")
        record.activated_at = now()
        record.state = "activated"
        _publish(record)
        return {"id": record.id, "state": record.state}


def _set_state(change: str, state: str, *, error: str = "") -> Transition:
    with _file_lock("record"):
        record = _read()
        if not record or record.id != change:
            raise TransitionError("LAN recovery ownership changed")
        record.state = state
        record.error = error
        _publish(record)
        return record


def _runtime_ready(record: Transition, *, restoring: bool) -> bool:
    from ezui.core.run import run

    address = record.old_ip if restoring else record.new_ip
    prefix = record.old_prefix if restoring else record.new_prefix
    other = record.new_ip if restoring else record.old_ip
    state = json.loads(run(["ifstatus", "lan"], timeout=1))
    actual = {(item["address"], item["mask"]) for item in state.get("ipv4-address", [])}
    if not state.get("up") or (address, prefix) not in actual:
        return False
    if address != other and any(item[0] == other for item in actual):
        return False
    device = state.get("l3_device") or state.get("device")
    if not isinstance(device, str) or not device or device.startswith("-"):
        return False
    device_addresses = run(["ip", "addr", "show", "dev", device], timeout=1)
    if not any(f"inet {address}/{prefix} " in line for line in device_addresses.splitlines()):
        return False
    if address != other and any(f"inet {other}/" in line for line in device_addresses.splitlines()):
        return False
    receipt = _receipt("server")
    return bool(
        receipt
        and receipt.get("change") == record.id
        and [address, record.port] in receipt.get("listeners", [])
        and _dhcp_ready(address, prefix)
    )


def _dhcp_ready(address: str, prefix: int) -> bool:
    from ezui.core.dhcp import pools

    pool = pools.get("lan")
    configs = []
    for path in paths.p("/var/etc").glob("dnsmasq.conf.*"):
        if path.is_file() and path.stat().st_size <= 1024 * 1024:
            configs.append(path.read_text())
    if not configs:
        return False
    if not any(
        path.read_text().strip().isdigit() and paths.p(f"/proc/{path.read_text().strip()}").is_dir()
        for path in paths.p("/var/run/dnsmasq").glob("dnsmasq.*.pid")
    ):
        return False
    lines = [
        line
        for text in configs
        for line in text.splitlines()
        if line.startswith("dhcp-range=") and "set:lan," in line
    ]
    if not pool or not pool["enabled"]:
        return not lines
    network = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
    first = network.network_address + pool["start"]
    last = first + pool["limit"] - 1
    if not pool["dynamic"]:
        last = "static"
    expected = f"{first},{last},{network.netmask},{pool.get('leasetime', '12h')}"
    return len(lines) == 1 and expected in lines[0]


def _apply_runtime(
    record: Transition, configs: list[str], *, restoring: bool, deadline: float
) -> None:
    from ezui.core.run import CommandError, command_budget, run

    commands = {
        "network": ["/etc/init.d/network", "reload"],
        "dhcp": ["/etc/init.d/dnsmasq", "restart"],
        "firewall": ["/etc/init.d/firewall", "reload"],
    }
    with command_budget(min(deadline - 10, now() + COMMAND_SECONDS)):
        if "firewall" in configs:
            run(["fw4", "check"])
        for config in ("network", "dhcp", "firewall"):
            if config in configs or (config == "dhcp" and "network" in configs):
                run(commands[config])
    stable_at = None
    while now() < deadline:
        try:
            with command_budget(min(deadline, now() + 1)):
                ready = _runtime_ready(record, restoring=restoring)
        except (CommandError, OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            # netifd/dnsmasq replace runtime state asynchronously after reload.
            ready = False
        if ready:
            if stable_at is None:
                stable_at = now()
            elif now() - stable_at >= 1:
                _LOG.info(
                    "config applied: LAN transition %s (%s)",
                    record.id,
                    "rollback" if restoring else "new address",
                )
                return
        else:
            stable_at = None
        time.sleep(min(0.1, max(0, deadline - now())))
    _LOG.warning("config apply failed: LAN transition %s runtime did not become ready", record.id)
    raise TransitionError("LAN runtime did not become ready within recovery budget")


def _restore(record: Transition) -> None:
    from ezui.core.run import command_budget

    record = _set_state(record.id, "rolling_back")
    deadline = now() + RECOVERY_SECONDS
    try:
        with _worker_operation(record.id), command_budget(deadline):
            configs = (
                _publish_journal(record, restoring=True)
                if record.journal
                else write_edits(record, restoring=True)
            )
            _apply_runtime(record, configs, restoring=True, deadline=deadline)
    except Exception:
        # Keep both LAN and existing H7/H8 evidence; neither barrier is waived.
        _LOG.error("config change rollback failed: LAN transition %s", record.id)
        _set_state(record.id, "recovery_failed", error="LAN recovery requires inspection")
        raise
    record = _set_state(record.id, "rolled_back")
    _LOG.warning(
        "config change rolled back: LAN transition %s restored previous LAN address", record.id
    )
    try:
        from ezui.core import tailscale

        tailscale.sync_if_enabled()
    except Exception as exc:
        _LOG.warning(
            "config apply failed: LAN transition %s Tailscale routes (%s)",
            record.id,
            type(exc).__name__,
        )
    _cleanup_terminal(record)


def step(generation: str) -> None:
    """One watchdog state transition; caller retains singleton ownership."""
    from ezui.core.run import command_budget

    record = read()
    if record is None:
        return
    if record.state in {"confirmed", "rolled_back", "recovery_failed"}:
        if record.state != "recovery_failed":
            _cleanup_terminal(record)
        return
    if record.state == "prepared":
        if record.boot != boot_id() or now() - record.prepared_at >= PREPARE_SECONDS:
            expired = _set_state(record.id, "rolled_back")
            _cleanup_terminal(expired)
        return
    if record.state == "activated":
        if (
            record.boot != boot_id()
            or record.worker != generation
            or record.activated_at is None
            or now() - record.activated_at > DISPATCH_SECONDS
        ):
            rolled = _set_state(record.id, "rolled_back")
            _cleanup_terminal(rolled)
            return
        with _file_lock("record"):
            record = _read()
            record.state = "applying"
            record.deadline = now() + CONFIRM_SECONDS
            _publish(record)
        deadline = now() + RECOVERY_SECONDS
        try:
            with _worker_operation(record.id), command_budget(deadline):
                configs = (
                    _publish_journal(record, restoring=False)
                    if record.journal
                    else write_edits(record, restoring=False)
                )
                _apply_runtime(record, configs, restoring=False, deadline=deadline)
            _set_state(record.id, "awaiting")
            try:
                from ezui.core import tailscale

                tailscale.sync_if_enabled()
            except Exception as exc:
                _LOG.warning(
                    "config apply failed: LAN transition %s Tailscale routes (%s)",
                    record.id,
                    type(exc).__name__,
                )
        except Exception as exc:
            _LOG.warning(
                "config apply failed: LAN transition %s (%s)", record.id, type(exc).__name__
            )
            _restore(record)
        return
    if (
        record.state in {"applying", "rolling_back"}
        or record.boot != boot_id()
        or record.deadline is None
        or now() >= record.deadline
    ):
        # Claim expiry atomically against confirmation before taking operation gate.
        with _file_lock("record"):
            current = _read()
            if current is None or current.id != record.id or current.state == "confirmed":
                return
            current.state = "rolling_back"
            _publish(current)
        _restore(current)


def main() -> None:
    import logging

    log = logging.getLogger(__name__)
    generation = secrets.token_hex(16)
    with _file_lock("worker", blocking=False):
        while True:
            try:
                publish_receipt("worker", generation)
                step(generation)
            except Exception as exc:
                # Never stringify record, command stderr, or transition secrets.
                log.error("LAN recovery worker failed (%s)", type(exc).__name__)
            time.sleep(0.1)


if __name__ == "__main__":
    main()
