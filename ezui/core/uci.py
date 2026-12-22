"""UCI read/write. Mutations take a process-wide lock and can roll back files."""

import ipaddress
import json
import logging
import re
import shlex
import shutil
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from ezui import paths
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError, recovery_commands, run

log = logging.getLogger(__name__)

_NAME = re.compile(r"^[A-Za-z0-9_]+$")
_TYPE = re.compile(r"^[A-Za-z0-9_-]+$")
_SENSITIVE_OPTION = re.compile(r"(passw|passwd|passphrase|secret|token|key|psk)", re.IGNORECASE)
_SAFE_AUTH_FLAGS = {"passwordauth", "rootpasswordauth"}
_LOCK = threading.Lock()
_OWNER = threading.local()
_UNPUBLISHED_RECOVERY: Path | None = None


def _path_exists(path: Path) -> bool:
    """Distinguish a missing path from an inspection failure."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


class RecoveryError(ApplicationError):
    def __init__(self, backup: Path, *, saved: bool = False, uncertain: bool = False):
        self.backup = backup
        self.recovery_errors: list[Exception] = []
        super().__init__(f"UCI recovery incomplete; backups retained at {backup}", saved=saved)
        self.recovery_incomplete = True
        self.recovery_uncertain = uncertain


class ConflictError(ValueError):
    """Pre-existing staged data belongs to another UCI operation."""


def _check_name(value: str) -> str:
    if not _NAME.fullmatch(value):
        raise ValueError(f"bad UCI name: {value}")
    return value


def _check_value(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError("UCI value contains a newline")
    return value


def parse_show(text: str) -> dict[str, dict]:
    """Parse `uci -X show` output. One value stays a str; several become a list."""
    sections: dict[str, dict] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or "=" not in line:
            continue
        left, right = line.split("=", 1)
        parts = left.split(".")
        if len(parts) == 2:
            _config, section = parts
            sections.setdefault(section, {})[".type"] = right
            continue
        if len(parts) != 3:
            continue
        _config, section, option = parts
        values = shlex.split(right)
        stored: str | list[str]
        if len(values) <= 1:
            stored = values[0] if values else ""
        else:
            stored = values
        sections.setdefault(section, {})[option] = stored
    return sections


def values_equal(left: str | list[str] | None, right: str | list[str] | None) -> bool:
    return as_list(left) == as_list(right)


def display_option_value(option: str, value, *, limit: int = 300) -> str:
    if _SENSITIVE_OPTION.search(option) and option.lower() not in _SAFE_AUTH_FLAGS:
        return "<redacted>"
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if len(text) > limit:
        text = text[: max(0, limit - 3)] + "..."
    return text


def _display_value(option: str, value) -> str:
    return display_option_value(option, value)


def _section_changes(config: str, section: str, old: dict, new: dict) -> list[str]:
    prefix = f"{config}.{section}"
    if not old:
        body = ", ".join(
            f"{key}={_display_value(key, value)}"
            for key, value in sorted(new.items())
            if key != ".type"
        )
        kind = new.get(".type", "")
        label = f"{prefix} ({kind})" if kind else prefix
        return [f"{label} added" + (f": {body}" if body else "")]
    if not new:
        body = ", ".join(
            f"{key}={_display_value(key, value)}"
            for key, value in sorted(old.items())
            if key != ".type"
        )
        kind = old.get(".type", "")
        label = f"{prefix} ({kind})" if kind else prefix
        return [f"{label} removed" + (f": {body}" if body else "")]
    changes = []
    if old.get(".type") != new.get(".type"):
        changes.append(
            f"{prefix} (type): {_display_value('type', old.get('.type', ''))} -> "
            f"{_display_value('type', new.get('.type', ''))}"
        )
    for key in sorted(set(old) | set(new)):
        if key == ".type":
            continue
        before = old.get(key)
        after = new.get(key)
        if values_equal(before, after):
            continue
        if before is None:
            changes.append(f"{prefix}.{key}: (none) -> {_display_value(key, after)}")
        elif after is None:
            changes.append(f"{prefix}.{key}: {_display_value(key, before)} -> (none)")
        else:
            changes.append(
                f"{prefix}.{key}: {_display_value(key, before)} -> {_display_value(key, after)}"
            )
    return changes


def _section_similarity(old: dict, new: dict) -> int:
    score = 0
    keys = (set(old) | set(new)) - {".type"}
    for key in keys:
        if key not in old or key not in new:
            continue
        if values_equal(old[key], new[key]):
            score += 4
    return score


def _align_sections(old: dict, new: dict) -> tuple[dict, dict]:
    """Pair anonymous sections across changes so deletion/reordering is not misreported."""
    old_out = {key: body for key, body in old.items() if not key.startswith("@")}
    new_out = {key: body for key, body in new.items() if not key.startswith("@")}
    old_anon = [(key, body) for key, body in old.items() if key.startswith("@")]
    new_anon = [(key, body) for key, body in new.items() if key.startswith("@")]
    matched: list[tuple[str, str, dict, dict]] = []
    used_new: set[int] = set()
    remaining_old: list[tuple[str, dict]] = []
    for old_key, old_body in old_anon:
        match = None
        for index, (_, new_body) in enumerate(new_anon):
            if index in used_new:
                continue
            if old_body.get(".type") == new_body.get(".type") and old_body == new_body:
                match = index
                break
        if match is None:
            remaining_old.append((old_key, old_body))
            continue
        used_new.add(match)
        new_key, new_body = new_anon[match]
        matched.append((old_key, new_key, old_body, new_body))
    remaining_new = [
        (key, body) for index, (key, body) in enumerate(new_anon) if index not in used_new
    ]
    pairs = []
    for old_index, (_old_key, old_body) in enumerate(remaining_old):
        for new_index, (_new_key, new_body) in enumerate(remaining_new):
            if old_body.get(".type") != new_body.get(".type"):
                continue
            score = _section_similarity(old_body, new_body)
            if score:
                pairs.append((-score, old_index, new_index))
    pairs.sort()
    used_old: set[int] = set()
    used_rem_new: set[int] = set()
    for _negative, old_index, new_index in pairs:
        if old_index in used_old or new_index in used_rem_new:
            continue
        used_old.add(old_index)
        used_rem_new.add(new_index)
        old_key, old_body = remaining_old[old_index]
        new_key, new_body = remaining_new[new_index]
        matched.append((old_key, new_key, old_body, new_body))
    old_leftovers = [
        (key, body) for index, (key, body) in enumerate(remaining_old) if index not in used_old
    ]
    new_leftovers = [
        (key, body) for index, (key, body) in enumerate(remaining_new) if index not in used_rem_new
    ]
    old_keys = set(old)
    new_keys = set(new)
    used_canonical: set[str] = set()

    def canonical(old_key: str, new_key: str) -> str:
        for candidate in (old_key, new_key, f"{old_key}~{new_key}"):
            if candidate in used_canonical:
                continue
            if candidate != old_key and candidate in old_keys:
                continue
            if candidate != new_key and candidate in new_keys:
                continue
            if candidate == old_key and any(key == old_key and key != new_key for key in new_keys):
                continue
            if candidate == new_key and any(key == new_key and key != old_key for key in old_keys):
                continue
            used_canonical.add(candidate)
            return candidate
        candidate = f"{old_key}~{new_key}~{len(used_canonical)}"
        used_canonical.add(candidate)
        return candidate

    for old_key, new_key, old_body, new_body in matched:
        key = canonical(old_key, new_key)
        old_out[key] = old_body
        new_out[key] = new_body
    for key, body in old_leftovers:
        candidate = key
        while candidate in new_out or candidate in old_out:
            candidate += "~removed"
        old_out[candidate] = body
    for key, body in new_leftovers:
        candidate = key
        while candidate in old_out or candidate in new_out:
            candidate += "~added"
        new_out[candidate] = body
    return old_out, new_out


def describe_changes(config: str, old: dict, new: dict) -> list[str]:
    """Describe changed UCI sections/options for the config change log."""
    old, new = _align_sections(old, new)
    changes: list[str] = []
    for section, body in new.items():
        previous = old.get(section, {})
        if section not in old:
            changes.extend(_section_changes(config, section, {}, body))
        else:
            changes.extend(_section_changes(config, section, previous, body))
    for section, body in old.items():
        if section not in new:
            changes.extend(_section_changes(config, section, body, {}))
    return changes


def _parse_config_text(text: str) -> dict[str, dict]:
    sections: dict[str, dict] = {}
    anonymous: dict[str, int] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            tokens = shlex.split(line, comments=False, posix=True)
        except ValueError:
            continue
        if len(tokens) < 2:
            continue
        kind = tokens[0]
        if kind == "config":
            type_ = tokens[1]
            name = tokens[2] if len(tokens) >= 3 and tokens[2] else ""
            if name:
                key = name
            else:
                index = anonymous.get(type_, 0)
                anonymous[type_] = index + 1
                key = f"@{type_}[{index}]"
                while key in sections:
                    index += 1
                    anonymous[type_] = index + 1
                    key = f"@{type_}[{index}]"
            sections[key] = {".type": type_}
        elif kind in {"option", "list"} and len(tokens) >= 3:
            section = next(reversed(sections), None)
            if section is None:
                continue
            body = sections[section]
            option = tokens[1]
            value = tokens[2]
            if kind == "list":
                current = body.get(option)
                if isinstance(current, list):
                    current.append(value)
                elif current is None:
                    body[option] = value
                else:
                    body[option] = [current, value]
            else:
                body[option] = value
    return sections


def _parse_config_file(path: Path | None) -> dict[str, dict]:
    if path is None:
        return {}
    try:
        return _parse_config_text(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return {}


def _parse_uci_file(config: str) -> dict[str, dict]:
    return _parse_config_file(paths.uci_config_dir() / config)


def as_list(value: str | list[str] | None) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return list(value)
    return [value]


def show(config: str) -> dict[str, dict]:
    _check_name(config)
    return parse_show(run(["uci", "-X", "show", config]))


def show_section(config: str, section: str) -> dict:
    """Read one section without loading the whole package."""
    _check_name(config)
    _check_name(section)
    try:
        output = run(["uci", "-X", "show", f"{config}.{section}"])
    except CommandError as exc:
        if exc.returncode == 1 and exc.stderr.strip() == "uci: Entry not found":
            return {}
        raise
    return parse_show(output).get(section, {})


def _locked_run(argv: list[str], *, check: bool = True) -> str:
    if not getattr(_OWNER, "active", False):
        raise RuntimeError("UCI writes must run inside transaction()")
    return run(argv, check=check)


def set_option(config: str, section: str, option: str, value: str | list[str]) -> None:
    _check_name(config)
    _check_name(section)
    _check_name(option)
    key = f"{config}.{section}.{option}"
    if isinstance(value, list):
        for item in value:
            _check_value(item)
        _locked_run(["uci", "delete", key], check=False)
        for item in value:
            _locked_run(["uci", "add_list", f"{key}={item}"])
        return
    _check_value(value)
    _locked_run(["uci", "set", f"{key}={value}"])


def rename(config: str, old: str, new: str) -> None:
    _check_name(config)
    _check_name(old)
    _check_name(new)
    _locked_run(["uci", "rename", f"{config}.{old}={new}"])


def write(config: str, section: str, type_: str) -> None:
    _check_name(config)
    _check_name(section)
    if not _TYPE.fullmatch(type_):
        raise ValueError(f"bad UCI type: {type_}")
    _locked_run(["uci", "set", f"{config}.{section}={type_}"])


def delete(config: str, section: str, option: str | None = None) -> None:
    _check_name(config)
    _check_name(section)
    target = f"{config}.{section}"
    if option is not None:
        _check_name(option)
        target = f"{target}.{option}"
    _locked_run(["uci", "delete", target], check=False)


def commit(config: str) -> None:
    _check_name(config)
    _locked_run(["uci", "commit", config])
    if getattr(_OWNER, "active", False):
        _OWNER.committed.add(config)
        _log_commit(config)


def _log_commit(config: str) -> None:
    old = getattr(_OWNER, "old", {}).get(config, {})
    new = _parse_uci_file(config)
    getattr(_OWNER, "old", {})[config] = new
    changes = describe_changes(config, old, new)
    if changes:
        log.info("config saved: %s", "; ".join(changes))


def reorder(config: str, section: str, index: int) -> None:
    _check_name(config)
    _check_name(section)
    if type(index) is not int or index < 0:
        raise ValueError("bad UCI section index")
    _locked_run(["uci", "reorder", f"{config}.{section}={index}"])


def first_ipv4(value: str | list[str] | None) -> str | None:
    for item in as_list(value):
        addr = item.split("/", 1)[0]
        try:
            ipaddress.IPv4Address(addr)
        except ipaddress.AddressValueError:
            continue
        return addr
    return None


def get_lan_ipv4(interface: str, network: dict | None = None) -> str | None:
    _check_name(interface)
    section = (show("network") if network is None else network).get(interface)
    if not section:
        return None
    return first_ipv4(section.get("ipaddr"))


def recovery_marker() -> Path:
    return paths.p("/tmp/ezui-uci-recovery.json")


def recovery_required() -> bool:
    marker = recovery_marker()
    return _path_exists(marker) or _UNPUBLISHED_RECOVERY == marker


def retain_recovery(
    backup: Path,
    configs: list[str],
    failures: list[Exception],
    *,
    saved: bool = False,
    uncertain: bool = False,
) -> RecoveryError:
    """Keep existing inspection barrier and retain evidence for failed recovery."""
    global _UNPUBLISHED_RECOVERY
    from ezui.core import files

    error = RecoveryError(backup, saved=saved, uncertain=uncertain)
    error.recovery_errors = list(failures)
    try:
        if not _path_exists(recovery_marker()):
            files.write_atomic(
                recovery_marker(),
                json.dumps({"configs": configs, "backup": str(backup)}),
                mode=0o600,
            )
    except OSError as publication:
        _UNPUBLISHED_RECOVERY = recovery_marker()
        error.recovery_errors.append(publication)
        error.add_note(
            "Recovery marker publication failed; in-process barrier remains, durability unavailable"
        )
    return error


def _check_clean(configs: list[str]) -> None:
    if recovery_required():
        error = ApplicationError("UCI recovery requires inspection", saved=False)
        error.recovery_incomplete = True
        raise error
    for config in configs:
        if _path_exists(paths.p("/var/run/uci") / config):
            raise ConflictError("UCI configuration has an active override; inspect before saving")
        try:
            changes = run(["uci", "changes", config])
        except CommandError as exc:
            target = paths.uci_config_dir() / config
            delta = paths.p("/tmp/.uci") / config
            if (
                exc.returncode != 1
                or exc.stderr.strip() != "uci: Entry not found"
                or _path_exists(target)
            ):
                raise ApplicationError("UCI staged-state inspection", saved=False) from exc
            if _path_exists(delta) and delta.stat().st_size:
                raise ConflictError(
                    "Absent UCI configuration has pending external changes"
                ) from exc
            changes = ""
        if changes.strip():
            raise ConflictError("UCI configuration has pending external changes")


@contextmanager
def application_guard(configs: list[str], *, applying: bool = False) -> Iterator[None]:
    """Bounded clean-state ownership; release before service execution/waits.

    This guards EZUI writers only; external UCI coordination is not provided.
    No rollback is armed and committed settings remain authoritative.
    """
    if getattr(_OWNER, "active", False) or getattr(_OWNER, "guard", False):
        raise RuntimeError("Nested UCI ownership is not supported")
    configs = list(dict.fromkeys(configs))
    for config in configs:
        _check_name(config)
    from ezui.core import lan_transition

    with lan_transition.operation(configs), _LOCK:
        _OWNER.guard = True
        try:
            try:
                _check_clean(configs)
            except ConflictError as exc:
                log.warning(
                    "config %s rejected: %s (%s)",
                    "apply" if applying else "save",
                    ", ".join(configs) or "none",
                    type(exc).__name__,
                )
                if not applying:
                    raise
                raise ApplicationError(
                    "UCI state requires inspection before application", saved=False
                ) from exc
            except OSError as exc:
                log.warning(
                    "config %s inspection failed: %s (%s)",
                    "apply" if applying else "save",
                    ", ".join(configs) or "none",
                    type(exc).__name__,
                )
                raise ApplicationError("UCI clean-state inspection", saved=False) from exc
            yield
        finally:
            _OWNER.guard = False


def _recovery_outcome(
    backups: dict[str, Path | None],
    committed: set[str],
    restore_failed: set[str],
) -> tuple[bool, bool]:
    """Classify incomplete recovery per config from known file and commit state."""
    saved = False
    uncertain = False
    for config, backup in backups.items():
        target = paths.uci_config_dir() / config
        if config in restore_failed:
            uncertain = True
            continue
        try:
            if backup is None:
                if _path_exists(target):
                    if config in committed:
                        saved = True
                    else:
                        uncertain = True
                continue
            if not _path_exists(target):
                uncertain = True
                continue
            if target.read_bytes() != backup.read_bytes():
                if config in committed:
                    saved = True
                else:
                    uncertain = True
        except OSError:
            uncertain = True
    return saved, uncertain


@contextmanager
def transaction(configs: list[str]) -> Iterator[None]:
    """Own UCI before snapshots; reject nesting and pre-existing staged changes.

    Callers acquire any domain lock before this lock, never the reverse.
    Rollback restores committed files and clears only this transaction's deltas;
    external UCI writers do not participate in this process-local lock.
    """
    if getattr(_OWNER, "active", False):
        raise RuntimeError("Nested UCI transactions are not supported")
    configs = list(dict.fromkeys(configs))
    for config in configs:
        _check_name(config)
    with application_guard(configs):
        try:
            tmp = Path(tempfile.mkdtemp(prefix="ezui-uci-"))
        except OSError as exc:
            raise ApplicationError("UCI backup allocation", saved=False) from exc
        saved: dict[str, Path | None] = {}
        retain = False
        try:
            for config in configs:
                src = paths.uci_config_dir() / config
                dest = tmp / config
                if _path_exists(src):
                    shutil.copy2(src, dest)
                    saved[config] = dest
                else:
                    saved[config] = None
            _OWNER.active = True
            _OWNER.committed = set()
            _OWNER.old = {config: _parse_config_file(saved.get(config)) for config in configs}
            yield
        except Exception as exc:
            # Evidence is disposable only after every recovery step succeeds.
            retain = True
            failures = []
            restore_failed: set[str] = set()
            for config, dest in saved.items():
                try:
                    target = paths.uci_config_dir() / config
                    if dest is not None:
                        shutil.copy2(dest, target)
                except OSError as recovery:
                    failures.append(recovery)
                    restore_failed.add(config)
            for config in configs:
                try:
                    with recovery_commands():
                        run(["uci", "revert", config])
                except (CommandError, OSError) as recovery:
                    try:
                        target = paths.uci_config_dir() / config
                        delta = paths.p("/tmp/.uci") / config
                        missing_clean_config = (
                            isinstance(recovery, CommandError)
                            and saved.get(config) is None
                            and not _path_exists(target)
                            and recovery.returncode == 1
                            and recovery.stderr.strip() == "uci: Entry not found"
                            and not (_path_exists(delta) and delta.stat().st_size)
                        )
                    except OSError as diagnostic:
                        failures.extend([recovery, diagnostic])
                    else:
                        if not missing_clean_config:
                            failures.append(recovery)
            # UCI must load a newly created file to clear its staged deltas.
            # Remove originally absent files only after all revert attempts.
            for config, dest in saved.items():
                if dest is None:
                    try:
                        (paths.uci_config_dir() / config).unlink(missing_ok=True)
                    except OSError as recovery:
                        failures.append(recovery)
                        restore_failed.add(config)
            if failures:
                retain = True
                log.error(
                    "config save failed: rollback incomplete for %s (%s)",
                    ", ".join(configs),
                    type(exc).__name__,
                )
                outcome_saved, uncertain = _recovery_outcome(
                    saved,
                    getattr(_OWNER, "committed", set()),
                    restore_failed,
                )
                raise retain_recovery(
                    tmp,
                    configs,
                    failures,
                    saved=outcome_saved,
                    uncertain=uncertain,
                ) from exc
            retain = False
            log.warning(
                "config save failed: rolled back %s (%s)",
                ", ".join(configs),
                type(exc).__name__,
            )
            if isinstance(exc, (CommandError, OSError)):
                raise ApplicationError("UCI configuration update", saved=False) from exc
            raise
        finally:
            _OWNER.active = False
            _OWNER.committed = set()
            _OWNER.old = {}
            if not retain:
                active = sys.exception()
                try:
                    shutil.rmtree(tmp)
                except OSError as cleanup:
                    # Successful work remains committed and must still apply.
                    # Leftover protected backups are not a data-recovery fault.
                    if active is None:
                        log.warning(
                            "UCI backup cleanup failed; leftovers retained at %s (%s)",
                            tmp,
                            type(cleanup).__name__,
                        )
                    else:
                        active.add_note(f"UCI backup cleanup failed: {tmp}")
