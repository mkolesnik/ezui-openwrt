"""Filesystem paths. EZUI_ROOT overrides the root for tests."""

import os
from pathlib import Path


def root() -> Path:
    return Path(os.environ.get("EZUI_ROOT", "/"))


def p(path: str) -> Path:
    return root() / path.lstrip("/")


def config_dir() -> Path:
    return p("/etc/ezui")


def profiles_dir() -> Path:
    return p("/etc/ezui/profiles")


def backup_dir() -> Path:
    return p("/etc/ezui/backup")


def shadow() -> Path:
    return p("/etc/shadow")


def leases() -> Path:
    return p("/tmp/dhcp.leases")


def seen_cache() -> Path:
    return p("/tmp/ezui-seen.json")


def uci_config_dir() -> Path:
    return p("/etc/config")
