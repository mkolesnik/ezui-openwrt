"""Manage Dropbear authorized_keys lines, disabled keys, and EZUI timers.

Dropbear does not enforce OpenSSH expiry options, so EZUI keeps its own
deadline token at the end of a key comment and disables expired lines.
Unrelated comments, blank lines, and unparseable external lines are
preserved verbatim. Only lines explicitly changed by the user are rewritten.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import struct
import time
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path

from ezui import paths
from ezui.core import files, text

log = logging.getLogger(__name__)

TOKEN_PREFIX = "[ezui-exp="
MAX_COMMENT_LEN = 200
MAX_LINE_LENGTH = 8192

EXPIRY_DAYS = tuple(range(0, 8))
EXPIRY_HOURS = (0, 1, 2, 4, 8, 12)
EXPIRY_PRESETS: dict[str, int] = {
    f"{f'{days}d' if days else ''}{f'{hours}h' if hours else ''}": (days * 24 * 3600 + hours * 3600)
    for days in EXPIRY_DAYS
    for hours in EXPIRY_HOURS
    if days or hours
}
EXPIRY_OPTIONS = frozenset({"none", "keep", "cancel", *EXPIRY_PRESETS})

KIND_BLANK = "blank"
KIND_COMMENT = "comment"
KIND_KEY = "key"
KIND_DISABLED = "disabled_key"
KIND_INVALID = "invalid"

INVALID_KEY_ERROR = "Could not read that SSH public key. Paste a complete public key line."
PRIVATE_KEY_ERROR = "That looks like a private key. Paste only the public key line."
COMMENT_LONG_ERROR = "Key comments can be at most 200 characters."
COMMENT_TOKEN_ERROR = "Key comments cannot contain expiry tokens."
KEY_CHANGED_ERROR = "SSH keys changed. Reload and try again."
CONFIRM_LAST_ERROR = "Confirm disabling the last enabled SSH key."
DUPLICATE_KEY_ERROR = "That key is already listed"
EXISTING_EXPIRY_ERROR = "Cancel the existing timer before changing it."


@dataclass(frozen=True)
class ParsedKey:
    options: str
    key_type: str
    blob: str
    comment: str
    expires_at: int = 0

    @property
    def fingerprint(self) -> str:
        decoded = base64.b64decode(self.blob, validate=True)
        digest = hashlib.sha256(decoded).digest()
        return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")

    @property
    def special(self) -> bool:
        return any(
            field in {"@cert-authority", "@revoked"}
            for field in self.options.replace(",", " ").split()
        )

    @property
    def display_comment(self) -> str:
        if len(self.comment) <= MAX_COMMENT_LEN:
            return self.comment
        return self.comment[: MAX_COMMENT_LEN - 1] + "…"

    def render(self) -> str:
        parts: list[str] = []
        if self.options:
            parts.append(self.options)
        parts.extend((self.key_type, self.blob))
        if self.comment:
            parts.append(self.comment)
        line = " ".join(parts)
        if self.expires_at > 0:
            line += f" {TOKEN_PREFIX}{self.expires_at}]"
        return line


@dataclass(frozen=True)
class Line:
    index: int
    raw: str
    kind: str
    key: ParsedKey | None = None
    error: str = ""

    @property
    def enabled(self) -> bool:
        return self.kind == KIND_KEY

    @property
    def counts_as_login(self) -> bool:
        return self.enabled and self.key is not None and not self.key.special


@dataclass(frozen=True)
class Snapshot:
    version: str
    lines: tuple[Line, ...]


@dataclass(frozen=True)
class Plan:
    path: Path
    base_version: str
    content: bytes
    changed: bool


@dataclass(frozen=True)
class _Token:
    text: str
    start: int
    end: int


def _version(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _scan_tokens(line: str) -> list[_Token]:
    tokens: list[_Token] = []
    index = 0
    size = len(line)
    while index < size:
        while index < size and line[index] in " \t\n\r\v\f":
            index += 1
        if index >= size:
            break
        start = index
        in_quote = False
        while index < size:
            char = line[index]
            if char == "\\" and in_quote and index + 1 < size:
                index += 2
                continue
            if char == '"':
                in_quote = not in_quote
            elif char in " \t\n\r\v\f" and not in_quote:
                break
            index += 1
        tokens.append(_Token(line[start:index], start, index))
    return tokens


def clean_comment(value: str) -> str:
    out: list[str] = []
    pending_space = False
    for char in value:
        if char == "\t" or char.isspace():
            if out:
                pending_space = True
            continue
        if unicodedata.category(char) == "Cf":
            continue
        point = ord(char)
        if point < 0x20 or point == 0x7F or 0x80 <= point <= 0x9F:
            continue
        if pending_space:
            out.append(" ")
            pending_space = False
        out.append(char)
    return "".join(out).strip()


def _split_expiry(comment: str) -> tuple[str, int]:
    if " " in comment:
        head, token = comment.rsplit(" ", 1)
    else:
        head, token = "", comment
    if token.startswith(TOKEN_PREFIX) and token.endswith("]"):
        raw = token[len(TOKEN_PREFIX) : -1]
        if raw.isascii() and raw.isdigit() and int(raw) > 0:
            return head.strip(), int(raw)
    return comment, 0


def _parse_candidate(
    line: str,
    tokens: list[_Token],
    key_index: int,
    options: str,
    strict: bool,
) -> ParsedKey:
    if key_index + 1 >= len(tokens):
        raise ValueError("missing key data")
    key_type = tokens[key_index].text
    blob = tokens[key_index + 1].text
    try:
        decoded = base64.b64decode(blob, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("key data is not valid base64") from exc
    if len(decoded) < 5:
        raise ValueError("key data is too short")
    name_len = struct.unpack(">I", decoded[:4])[0]
    if name_len == 0 or name_len >= len(decoded) - 4:
        raise ValueError("key data is truncated")
    try:
        inner_type = decoded[4 : 4 + name_len].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("key type in data is invalid") from exc
    if inner_type != key_type:
        raise ValueError("key data type does not match")
    comment_raw = line[tokens[key_index + 1].end :]
    clean_raw = clean_comment(comment_raw)
    comment, expires_at = _split_expiry(clean_raw)
    if strict:
        if TOKEN_PREFIX in comment or expires_at:
            raise ValueError(COMMENT_TOKEN_ERROR)
        if len(comment) > MAX_COMMENT_LEN:
            raise ValueError(COMMENT_LONG_ERROR)
    return ParsedKey(
        options=options,
        key_type=key_type,
        blob=blob,
        comment=comment,
        expires_at=expires_at,
    )


def parse_key_text(value: str, *, strict: bool = True) -> ParsedKey:
    raw = str(value)
    if len(raw) > MAX_LINE_LENGTH:
        raise ValueError(INVALID_KEY_ERROR)
    if strict and text.has_control(raw):
        raise ValueError(INVALID_KEY_ERROR)
    line = raw.strip()
    if not line:
        raise ValueError(INVALID_KEY_ERROR)
    if line.startswith("#"):
        raise ValueError(INVALID_KEY_ERROR)
    upper = line.upper()
    if (
        upper.startswith("-----BEGIN")
        or upper.startswith("---- BEGIN SSH2")
        or upper.startswith("PUTTY-USER-KEY-FILE")
    ):
        raise ValueError(PRIVATE_KEY_ERROR)
    tokens = _scan_tokens(line)
    if len(tokens) < 2:
        raise ValueError(INVALID_KEY_ERROR)
    layouts = [(0, "")]
    if len(tokens) >= 3:
        layouts.append((1, tokens[0].text))
    specific_errors = {COMMENT_LONG_ERROR, COMMENT_TOKEN_ERROR}
    last_error: ValueError | None = None
    for key_index, options in layouts:
        try:
            return _parse_candidate(line, tokens, key_index, options, strict)
        except ValueError as exc:
            if str(exc) in specific_errors:
                raise
            if last_error is None:
                last_error = exc
    if last_error is not None and str(last_error) in specific_errors:
        raise last_error
    raise ValueError(INVALID_KEY_ERROR)


def parse_line(raw: str, index: int) -> Line:
    stripped = raw.strip()
    if not stripped:
        return Line(index=index, raw=raw, kind=KIND_BLANK)
    if len(raw) > MAX_LINE_LENGTH:
        return Line(index=index, raw=raw, kind=KIND_INVALID, error="line too long")
    if stripped.startswith("#"):
        try:
            key = parse_key_text(stripped[1:].strip(), strict=False)
        except ValueError:
            return Line(index=index, raw=raw, kind=KIND_COMMENT)
        return Line(index=index, raw=raw, kind=KIND_DISABLED, key=key)
    try:
        key = parse_key_text(raw, strict=False)
    except ValueError as exc:
        return Line(index=index, raw=raw, kind=KIND_INVALID, error=str(exc))
    return Line(index=index, raw=raw, kind=KIND_KEY, key=key)


def _decode_lines(raw: bytes) -> list[str]:
    value = raw.decode("utf-8")
    normalized = value.replace("\r\n", "\n")
    if normalized == "":
        return []
    lines = normalized.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _parse_lines(raw: bytes) -> list[Line]:
    return [parse_line(line, index) for index, line in enumerate(_decode_lines(raw))]


def _write_lines(path: Path, lines: list[str]) -> None:
    content = ("\n".join(lines) + "\n") if lines else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    files.write_atomic(path, content, mode=0o600)


def snapshot() -> Snapshot:
    path = paths.p("/etc/dropbear/authorized_keys")
    with files.file_lock(path):
        raw = path.read_bytes() if path.exists() else b""
    return Snapshot(version=_version(raw), lines=tuple(_parse_lines(raw)))


def _disable_line(raw: str) -> str:
    return "# " + raw.lstrip(" \t")


def _enable_line(raw: str) -> str:
    raw = raw.lstrip(" \t")
    hash_at = raw.find("#")
    if hash_at < 0:
        return raw
    out = raw[:hash_at] + raw[hash_at + 1 :]
    if len(out) > hash_at and out[hash_at] == " ":
        out = out[:hash_at] + out[hash_at + 1 :]
    return out


def _is_trim_char(char: str) -> bool:
    return char == "\x00" or char.isspace() or unicodedata.category(char) == "Cf"


def _rstrip_trim(value: str) -> str:
    end = len(value)
    while end > 0 and _is_trim_char(value[end - 1]):
        end -= 1
    return value[:end]


def _strip_one_expiry(raw: str) -> tuple[str, bool]:
    trimmed = _rstrip_trim(raw)
    split = len(trimmed) - 1
    while split >= 0 and not _is_trim_char(trimmed[split]):
        split -= 1
    token = trimmed[split + 1 :]
    head = trimmed[:split] if split >= 0 else ""
    if token.startswith(TOKEN_PREFIX) and token.endswith("]"):
        raw_num = token[len(TOKEN_PREFIX) : -1]
        if raw_num.isascii() and raw_num.isdigit() and int(raw_num) > 0:
            return _rstrip_trim(head), True
    return raw, False


def _strip_all_expiry(raw: str) -> str:
    current = raw
    while True:
        stripped, removed = _strip_one_expiry(current)
        if not removed:
            return current
        current = stripped


def _row_value(row: dict, name: str, default=None):
    if not isinstance(row, dict):
        raise ValueError("invalid key row")
    return row.get(name, default)


def _existing_raw(line: Line, enabled: bool, expiry: str, now: int) -> tuple[str, bool]:
    assert line.key is not None
    current_expiry = line.key.expires_at
    target_expiry = 0
    target_enabled = enabled
    if expiry in EXPIRY_PRESETS:
        if current_expiry > 0:
            raise ValueError(EXISTING_EXPIRY_ERROR)
        target_enabled = True
        target_expiry = now + EXPIRY_PRESETS[expiry]
    elif expiry == "keep":
        if current_expiry <= 0:
            raise ValueError(INVALID_KEY_ERROR)
        if enabled:
            target_expiry = current_expiry
        else:
            target_expiry = 0
    elif expiry == "cancel":
        target_expiry = 0
    elif expiry == "none":
        if enabled and current_expiry > 0:
            raise ValueError(EXISTING_EXPIRY_ERROR)
        target_expiry = 0
    else:
        raise ValueError(INVALID_KEY_ERROR)

    if not target_enabled:
        raw = _strip_all_expiry(line.raw)
        if line.enabled:
            raw = _disable_line(raw)
        return raw, False

    if target_expiry <= 0:
        raw = _strip_all_expiry(line.raw)
        if not line.enabled:
            raw = _enable_line(raw)
        return raw, True

    if line.enabled and current_expiry == target_expiry:
        return line.raw, True
    key = replace(line.key, expires_at=target_expiry)
    return key.render(), True


def prepare_save(
    rows: list[dict],
    expected_version: str,
    *,
    confirm_last: bool = False,
    now: int | None = None,
) -> Plan:
    if not isinstance(rows, list):
        raise ValueError("invalid key row")
    now_ts = int(time.time()) if now is None else int(now)
    path = paths.p("/etc/dropbear/authorized_keys")
    with files.file_lock(path):
        raw = path.read_bytes() if path.exists() else b""
        version = _version(raw)
        if str(expected_version or "") != version:
            raise ValueError(KEY_CHANGED_ERROR)
        lines = _parse_lines(raw)

    existing: dict[int, tuple[bool, str, str | None]] = {}
    new_rows: list[tuple[ParsedKey, bool, str]] = []
    for row in rows:
        kind = _row_value(row, "kind")
        enabled = _row_value(row, "enabled", False)
        expiry = _row_value(row, "expiry", "none")
        raw_comment = _row_value(row, "comment", None)
        if not isinstance(enabled, bool):
            raise ValueError(INVALID_KEY_ERROR)
        if not isinstance(expiry, str) or expiry not in EXPIRY_OPTIONS:
            raise ValueError(INVALID_KEY_ERROR)
        comment: str | None = None
        if raw_comment is not None:
            if not isinstance(raw_comment, str):
                raise ValueError(INVALID_KEY_ERROR)
            if TOKEN_PREFIX in raw_comment:
                raise ValueError(COMMENT_TOKEN_ERROR)
            comment = clean_comment(raw_comment)
            if len(comment) > MAX_COMMENT_LEN:
                raise ValueError(COMMENT_LONG_ERROR)
        if kind == "existing":
            index = _row_value(row, "index")
            fingerprint = _row_value(row, "fingerprint", "")
            if type(index) is not int or index < 0 or index >= len(lines):
                raise ValueError(KEY_CHANGED_ERROR)
            if index in existing:
                raise ValueError(KEY_CHANGED_ERROR)
            line = lines[index]
            if line.key is None or line.kind not in {KIND_KEY, KIND_DISABLED}:
                raise ValueError(KEY_CHANGED_ERROR)
            if str(fingerprint) != line.key.fingerprint:
                raise ValueError(KEY_CHANGED_ERROR)
            existing[index] = (enabled, expiry, comment)
        elif kind == "new":
            if expiry in {"keep", "cancel"}:
                raise ValueError(INVALID_KEY_ERROR)
            line_value = _row_value(row, "line", "")
            if not isinstance(line_value, str):
                raise ValueError(INVALID_KEY_ERROR)
            key = parse_key_text(line_value, strict=True)
            if comment is not None:
                key = replace(key, comment=comment)
            new_rows.append((key, enabled, expiry))
        else:
            raise ValueError(INVALID_KEY_ERROR)

    current_fingerprints = {line.key.fingerprint for line in lines if line.key is not None}
    seen_new: set[str] = set()
    for key, _enabled, _expiry in new_rows:
        fingerprint = key.fingerprint
        if fingerprint in current_fingerprints or fingerprint in seen_new:
            raise ValueError(DUPLICATE_KEY_ERROR)
        seen_new.add(fingerprint)

    before_login = sum(1 for line in lines if line.counts_as_login)
    after_login = 0
    result: list[str] = []
    changed = False
    for line in lines:
        if line.key is None:
            result.append(line.raw)
            continue
        if line.index not in existing:
            changed = True
            continue
        enabled, expiry, comment = existing[line.index]
        new_raw, login_enabled = _existing_raw(line, enabled, expiry, now_ts)
        if comment is not None:
            updated = parse_line(new_raw, line.index)
            if updated.key is not None:
                rebuilt = replace(updated.key, comment=comment).render()
                if not login_enabled:
                    rebuilt = _disable_line(rebuilt)
                new_raw = rebuilt
        if new_raw != line.raw:
            changed = True
        if login_enabled and not line.key.special:
            after_login += 1
        result.append(new_raw)

    for key, enabled, expiry in new_rows:
        target_enabled = enabled
        target_expiry = 0
        if expiry in EXPIRY_PRESETS:
            target_enabled = True
            target_expiry = now_ts + EXPIRY_PRESETS[expiry]
        rendered = replace(key, expires_at=target_expiry).render()
        if not target_enabled:
            rendered = _disable_line(rendered)
        elif not key.special:
            after_login += 1
        result.append(rendered)
        changed = True

    if before_login > 0 and after_login == 0 and not confirm_last:
        raise ValueError(CONFIRM_LAST_ERROR)

    if not changed:
        return Plan(path=path, base_version=version, content=b"", changed=False)
    content = ("\n".join(result) + "\n") if result else ""
    return Plan(path=path, base_version=version, content=content.encode("utf-8"), changed=True)


def _key_label(key: ParsedKey) -> str:
    return f"{key.key_type} {key.fingerprint}"


def _key_change_summary(before_raw: bytes, after_raw: bytes) -> list[str]:
    before_lines = _parse_lines(before_raw)
    after_lines = _parse_lines(after_raw)
    before = {line.key.fingerprint: line for line in before_lines if line.key is not None}
    after = {line.key.fingerprint: line for line in after_lines if line.key is not None}
    changes = []
    for fingerprint, line in after.items():
        key = line.key
        if key is None:
            continue
        label = _key_label(key)
        if fingerprint not in before:
            state = "enabled" if line.enabled else "disabled"
            extra = []
            if key.expires_at:
                extra.append(f"expires_at={key.expires_at}")
            changes.append(
                f"added {label} ({state}" + (", " + ", ".join(extra) if extra else "") + ")"
            )
            continue
        old = before[fingerprint]
        old_key = old.key
        assert old_key is not None
        parts = []
        if old.enabled != line.enabled:
            parts.append(f"enabled {old.enabled} -> {line.enabled}")
        if old_key.expires_at != key.expires_at:
            parts.append(f"expires_at {old_key.expires_at} -> {key.expires_at}")
        if old_key.comment != key.comment:
            parts.append("comment changed")
        if old_key.options != key.options:
            parts.append("options changed")
        if parts:
            changes.append(f"updated {label}: " + ", ".join(parts))
    for fingerprint, line in before.items():
        if fingerprint in after:
            continue
        key = line.key
        if key is not None:
            changes.append(f"removed {_key_label(key)}")
    if not changes and before_raw != after_raw:
        changes.append("line layout changed")
    return changes


def _log_key_save(before_raw: bytes, after_raw: bytes, *, label: str) -> None:
    changes = _key_change_summary(before_raw, after_raw)
    if changes:
        log.info("config saved: SSH keys (%s): %s", label, "; ".join(changes))
    else:
        log.info("config saved: SSH keys (%s)", label)


def prepare_action(
    action: str,
    index: int,
    fingerprint: str,
    expected_version: str,
    *,
    preset: str = "",
    confirm_last: bool = False,
    line: str = "",
    comment: str = "",
    now: int | None = None,
) -> Plan:
    """Build a save plan for one immediate existing-key action or key addition."""
    if action not in {
        "enable",
        "disable",
        "timer",
        "cancel_timer",
        "add",
        "delete",
        "comment",
    }:
        raise ValueError(INVALID_KEY_ERROR)
    snap = snapshot()
    if snap.version != str(expected_version or ""):
        raise ValueError(KEY_CHANGED_ERROR)
    if action != "add":
        if type(index) is not int or index < 0 or index >= len(snap.lines):
            raise ValueError(KEY_CHANGED_ERROR)
        target = snap.lines[index]
        if (
            target.key is None
            or target.kind not in {KIND_KEY, KIND_DISABLED}
            or target.key.fingerprint != str(fingerprint or "")
        ):
            raise ValueError(KEY_CHANGED_ERROR)
    rows = []
    for item in snap.lines:
        if item.key is None or item.kind not in {KIND_KEY, KIND_DISABLED}:
            continue
        if action == "delete" and item.index == index:
            continue
        row = {
            "kind": "existing",
            "index": item.index,
            "fingerprint": item.key.fingerprint,
            "enabled": item.enabled,
            "expiry": "keep" if item.key.expires_at else "none",
        }
        if item.index == index:
            if action == "enable":
                row["enabled"] = True
            elif action == "disable":
                row["enabled"] = False
                row["expiry"] = "cancel" if item.key.expires_at else "none"
            elif action == "timer":
                if preset not in EXPIRY_PRESETS:
                    raise ValueError(INVALID_KEY_ERROR)
                row["enabled"] = True
                row["expiry"] = preset
            elif action == "cancel_timer":
                row["expiry"] = "cancel"
            elif action == "comment":
                row["comment"] = comment
        rows.append(row)
    if action == "add":
        lines = [
            item.strip()
            for item in str(line or "").splitlines()
            if item.strip() and not item.strip().startswith("#")
        ]
        if not lines:
            raise ValueError("Paste a full public key line")
        rows.extend(
            {"kind": "new", "line": item, "enabled": True, "expiry": "none"} for item in lines
        )
    return prepare_save(rows, snap.version, confirm_last=confirm_last, now=now)


def commit_save(plan: Plan) -> bool:
    if not plan.changed:
        return False
    with files.file_lock(plan.path):
        raw = plan.path.read_bytes() if plan.path.exists() else b""
        if _version(raw) != plan.base_version:
            log.warning("config save failed: SSH keys changed externally")
            raise ValueError(KEY_CHANGED_ERROR)
        plan.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            files.write_atomic(plan.path, plan.content, mode=0o600)
        except OSError as exc:
            log.warning("config save failed: SSH keys (%s)", type(exc).__name__)
            raise
        _log_key_save(raw, plan.content, label="save")
    return True


def expire_due(now: int | None = None) -> list[Line]:
    now_ts = int(time.time()) if now is None else int(now)
    path = paths.p("/etc/dropbear/authorized_keys")
    with files.file_lock(path):
        if not path.exists():
            return []
        raw = path.read_bytes()
        lines = _parse_lines(raw)
        result: list[str] = []
        due: list[Line] = []
        changed = False
        for line in lines:
            if line.key is None or line.key.expires_at <= 0:
                result.append(line.raw)
                continue
            if line.enabled and line.key.expires_at <= now_ts:
                updated = _disable_line(_strip_all_expiry(line.raw))
                result.append(updated)
                due.append(parse_line(updated, line.index))
                changed = True
                continue
            if not line.enabled:
                stripped = _strip_all_expiry(line.raw)
                if stripped != line.raw:
                    changed = True
                    result.append(stripped)
                    continue
            result.append(line.raw)
        if changed:
            before = raw
            try:
                _write_lines(path, result)
            except OSError as exc:
                log.warning("config save failed: SSH key expiry (%s)", type(exc).__name__)
                raise
            after = ("\n".join(result) + "\n").encode("utf-8") if result else b""
            _log_key_save(before, after, label="expiry")
            if due:
                log.info(
                    "config applied: SSH key timed access expired: %s",
                    ", ".join(_key_label(line.key) for line in due if line.key is not None),
                )
        return due


def expiry_loop(interval: float = 5.0) -> None:
    while True:
        time.sleep(interval)
        try:
            expire_due()
        except Exception as exc:
            log.warning("SSH key expiry scan failed (%s)", type(exc).__name__)
