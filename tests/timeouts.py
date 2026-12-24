"""Shared E2E timeout knobs, overridable from the environment.

All environment values are in seconds. Local runs keep tighter failure bounds;
the CI workflow sets higher values for the slower VM-backed runner. Keep new
waits on these few categories instead of adding per-call values.
"""

from __future__ import annotations

import os


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be an integer: {raw!r}") from exc
    if value <= 0:
        raise RuntimeError(f"{name} must be positive: {raw!r}")
    return value


# Browser actions and Playwright expectations.
BROWSER_TIMEOUT_S = _env_int("BROWSER_TIMEOUT", 30)
BROWSER_TIMEOUT_MS = BROWSER_TIMEOUT_S * 1000
# Router/network effects: DHCP/ARP, bridges, DNS, health, cleanup.
E2E_NETWORK_TIMEOUT_S = _env_int("E2E_NETWORK_TIMEOUT", 60)
E2E_NETWORK_TIMEOUT_MS = E2E_NETWORK_TIMEOUT_S * 1000
# Service lifecycle: adblock restart/feeds, service restart, restore.
E2E_SERVICE_TIMEOUT_S = _env_int("E2E_SERVICE_TIMEOUT", 180)
E2E_SERVICE_TIMEOUT_MS = E2E_SERVICE_TIMEOUT_S * 1000
# VM boot, provisioning, and SSH script bounds.
E2E_VM_TIMEOUT_S = _env_int("E2E_VM_TIMEOUT", 240)
