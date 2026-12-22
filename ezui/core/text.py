"""Single-line human text validation."""

from __future__ import annotations

import re

_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")


def has_control(value: str) -> bool:
    return bool(_CONTROL.search(str(value or "")))
