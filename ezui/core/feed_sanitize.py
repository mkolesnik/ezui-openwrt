"""Strip unsafe content from feed catalog text shown in the UI."""

from __future__ import annotations

import html
import re

from ezui.core.feed_bundles import FEED_BUNDLE_TOGGLE_KEYS

_MAX_HELP = 420
_MAX_LABEL = 96

# Stored on each feed in feed_catalog.json (same shape the LLM returns).
FEED_META_TAGS = frozenset({"common", "recommended", *FEED_BUNDLE_TOGGLE_KEYS})


def sanitize_text(text: str, max_len: int = _MAX_HELP) -> str:
    raw = html.unescape(str(text or ""))
    raw = re.sub(r"<[^>]+>", "", raw)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in raw.split("\n"):
        clean = re.sub(r"[^\S\n]+", " ", line).strip()
        if clean:
            lines.append(clean)
    out = "\n".join(lines) if len(lines) > 1 else (lines[0] if lines else "")
    out = out.strip()
    if len(out) > max_len:
        out = out[: max_len - 1].rstrip() + "…"
    return out


def sanitize_label(text: str) -> str:
    return sanitize_text(text, _MAX_LABEL)


def sanitize_tags(value: object) -> list[str]:
    if isinstance(value, str):
        parts = re.split(r"[,;\s]+", value.strip())
    elif isinstance(value, (list, tuple)):
        parts = [str(v) for v in value]
    else:
        return []
    out: list[str] = []
    for part in parts:
        tag = str(part or "").strip().lower()
        if tag in FEED_META_TAGS and tag not in out:
            out.append(tag)
    return normalize_feed_tags(out)


def normalize_feed_tags(tags: list[str]) -> list[str]:
    """recommended implies common; drop unknown keys."""
    clean = [t for t in tags if t in FEED_META_TAGS]
    seen: list[str] = []
    for tag in clean:
        if tag not in seen:
            seen.append(tag)
    if "recommended" in seen and "common" not in seen:
        seen.append("common")
    return seen
