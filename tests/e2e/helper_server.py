"""Read-only HTTP helper deployed in disposable E2E VM templates.

Standalone stdlib-only server for the EZUI test harness; it never imports or
runs product code. It exposes an explicit allowlist of raw UCI snapshots and
lab state so browser tests can replace hot-path SSH reads during A/B
measurement. There are no writes, no shell, and no arbitrary paths.

Endpoints (GET only):

- ``/health``: service identity.
- ``/uci?config=<name>``: raw ``uci -X show <name>`` output for an allowed config.
- ``/state``: raw protected-state material for
  ``tests/browser/support/lab_router.py::protected_state`` (UCI snapshots,
  allowlisted file SHA-256 values, lab leases/seen/clients, lock metadata, and
  the ``week_start`` setting field).
- ``/root-password``: whether the root shadow hash is set.

Browser VMs start it at runtime; integration VMs keep the SSH path. The host
reaches it only through QEMU's loopback-restricted hostfwd for the fixed helper
port.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PORT = 8099
SERVICE = "e2e-helper"
VERSION = 1
UCI_TIMEOUT = 10

ALLOWED_CONFIGS = frozenset(
    {
        "adblock",
        "dhcp",
        "dropbear",
        "firewall",
        "mdns_repeater",
        "network",
        "system",
        "uhttpd",
    }
)
ALLOWED_FILES = (
    "/etc/ezui/config.yaml",
    "/etc/ezui-lab.json",
    "/etc/TZ",
    "/etc/dropbear/authorized_keys",
)
PROFILE_DIR = "/etc/ezui/profiles"
PROFILE_GLOB = "*.yaml"
LEASES = "/tmp/dhcp.leases"
SEEN = "/tmp/ezui-seen.json"
LAB = "/etc/ezui-lab.json"
LOCK = "/tmp/ezui-test-run.lock"
SHADOW = "/etc/shadow"
CONFIG = "/etc/ezui/config.yaml"
SEEN_KEYS = frozenset({"ip", "hostname", "name"})


class RequestError(Exception):
    """Client-visible request failure with an HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _path(root: Path, absolute: str) -> Path:
    """Resolve an allowlisted absolute path below the given filesystem root."""
    return root / absolute.lstrip("/")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def uci_show(config: str) -> str:
    """Return raw UCI output; the host reuses ezui.core.uci.parse_show on it."""
    done = subprocess.run(
        ["uci", "-X", "show", config],
        check=False,
        capture_output=True,
        text=True,
        timeout=UCI_TIMEOUT,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[:200]
        raise RequestError(502, f"uci show {config} failed: {detail}")
    return done.stdout


def _check_config(config: str) -> str:
    if not config or not config.replace("_", "").isalnum() or not config.isascii():
        raise RequestError(400, "invalid config name")
    if config not in ALLOWED_CONFIGS:
        raise RequestError(400, "config is not in the helper allowlist")
    return config


def _allowed_files(root: Path) -> list[tuple[str, Path]]:
    found = []
    for absolute in ALLOWED_FILES:
        path = _path(root, absolute)
        if path.is_file():
            found.append((absolute, path))
    profiles = _path(root, PROFILE_DIR)
    if profiles.is_dir():
        for child in sorted(profiles.glob(PROFILE_GLOB)):
            if child.is_file():
                found.append((f"{PROFILE_DIR}/{child.name}", child))
    return found


def _week_start(path: Path) -> str | None:
    """Extract only the plain scalar field; file content never leaves the VM."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        key, separator, value = line.partition(":")
        if separator and key.strip() == "week_start":
            return value.split("#", 1)[0].strip().strip("'\"") or None
    return None


def _lab_clients(root: Path) -> list[dict]:
    path = _path(root, LAB)
    if not path.is_file():
        return []
    clients = _read_json(path).get("clients", [])
    return [
        {"mac": str(client["mac"]), "hostname": str(client["hostname"])}
        for client in clients
        if isinstance(client, dict) and "mac" in client and "hostname" in client
    ]


def _leases(root: Path, macs: set[str]) -> list[list[str]]:
    path = _path(root, LEASES)
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        row = line.split()
        if len(row) >= 5 and row[1].lower() in macs:
            rows.append(row[1:])
    return rows


def _seen(root: Path, macs: set[str]) -> dict:
    path = _path(root, SEEN)
    if not path.is_file():
        return {}
    stored = _read_json(path)
    return {
        mac: {key: value for key, value in stored.get(mac, {}).items() if key in SEEN_KEYS}
        for mac in sorted(macs)
    }


def _lock_state(path: Path) -> list[int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return [
        info.st_dev,
        info.st_ino,
        info.st_ctime_ns,
        info.st_uid,
        info.st_gid,
        stat.S_IFMT(info.st_mode),
        stat.S_IMODE(info.st_mode),
    ]


def root_password_set(root: Path = Path("/")) -> bool:
    try:
        lines = _path(root, SHADOW).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    for line in lines:
        if line.startswith("root:"):
            fields = line.split(":")
            return len(fields) > 1 and fields[1].startswith("$")
    return False


def state(*, root: Path = Path("/"), uci=None) -> dict:
    run_uci = uci_show if uci is None else uci
    configs = {
        name: run_uci(name)
        for name in sorted(ALLOWED_CONFIGS)
        if _path(root, f"/etc/config/{name}").exists()
    }
    clients = _lab_clients(root)
    macs = {client["mac"].lower() for client in clients}
    return {
        "configs": configs,
        "files": {absolute: _sha256(path) for absolute, path in _allowed_files(root)},
        "leases": _leases(root, macs),
        "seen": _seen(root, macs),
        "lab_clients": clients,
        "lock": _lock_state(_path(root, LOCK)),
        "week_start": _week_start(_path(root, CONFIG)),
    }


def handle(path: str, query: dict[str, list[str]], *, root: Path = Path("/"), uci=None):
    if path == "/health":
        return 200, {"ok": True, "service": SERVICE, "version": VERSION}
    if path == "/uci":
        values = query.get("config", [])
        if len(values) != 1:
            raise RequestError(400, "exactly one config parameter is required")
        config = _check_config(values[0])
        return 200, {"config": config, "show": (uci_show if uci is None else uci)(config)}
    if path == "/state":
        return 200, state(root=root, uci=uci)
    if path == "/root-password":
        return 200, {"set": root_password_set(root)}
    raise RequestError(404, "unknown endpoint")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "e2e-helper/1"

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        try:
            status, payload = handle(parsed.path, parse_qs(parsed.query))
        except RequestError as exc:
            status, payload = exc.status, {"error": exc.message}
        except Exception as exc:  # noqa: BLE001 - report unexpected failures to the client
            status, payload = 500, {"error": f"{type(exc).__name__}: {exc}"}
        body = json.dumps(payload, sort_keys=True).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only E2E VM helper")
    parser.add_argument(
        "--address",
        default=os.environ.get("E2E_HELPER_ADDRESS", "127.0.0.1"),
        help="address to bind (the VM LAN address in the template service)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("E2E_HELPER_PORT", PORT)),
    )
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
