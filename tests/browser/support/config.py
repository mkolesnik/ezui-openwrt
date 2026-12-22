"""Browser test configuration from environment (no secrets or lab IPs in source)."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return int(raw)


@dataclass(frozen=True)
class BrowserConfig:
    base_url: str
    admin_user: str
    admin_password: str
    viewport_width: int
    viewport_height: int
    headless: bool
    timeout_ms: int
    cache_bust: bool


def load_config() -> BrowserConfig:
    # Lab host default lives only in the Makefile (ROUTER → EZUI_BASE_URL).
    base = os.environ.get("EZUI_BASE_URL", "").rstrip("/")
    if not base:
        raise RuntimeError(
            "EZUI_BASE_URL is unset; run via make test-browser "
            "(exports http://$(ROUTER host)) or export it yourself"
        )
    return BrowserConfig(
        base_url=base,
        admin_user=os.environ.get("EZUI_ADMIN_USER", "root"),
        admin_password=os.environ.get("EZUI_ADMIN_PASSWORD", ""),
        viewport_width=_env_int("EZUI_VIEWPORT_WIDTH", 1280),
        viewport_height=_env_int("EZUI_VIEWPORT_HEIGHT", 800),
        headless=_env_bool("EZUI_BROWSER_HEADLESS", True),
        timeout_ms=_env_int("EZUI_BROWSER_TIMEOUT_MS", 30_000),
        cache_bust=_env_bool("EZUI_CACHE_BUST", True),
    )
