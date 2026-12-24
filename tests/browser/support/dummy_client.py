"""Owned dummy-client lifecycle for browser tests."""

from __future__ import annotations

import shlex
import time

from tests.browser.support.lab_router import ssh_run
from tests.lab_env import create_client_commands, delete_client_commands, dhcp_client_commands
from tests.timeouts import E2E_NETWORK_TIMEOUT_S


def wait_for_bridge(bridge: str, timeout: float = E2E_NETWORK_TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if ssh_run(f"ip link show {shlex.quote(bridge)}", check=False).returncode == 0:
            return
        time.sleep(0.5)
    raise AssertionError(f"custom-network bridge did not become ready: {bridge}")


def _lease_present(mac: str) -> bool:
    return ssh_run(f"grep -qi {shlex.quote(mac)} /tmp/dhcp.leases", check=False).returncode == 0


def _client_pids(name: str) -> list[str]:
    pattern = f"udhcpc.*-i {name}"
    return ssh_run(f"pgrep -f {shlex.quote(pattern)}", check=False).stdout.split()


def _remove_lease(mac: str) -> None:
    script = (
        "from pathlib import Path; "
        "p=Path('/tmp/dhcp.leases'); "
        "lines=[line for line in p.read_text().splitlines() if "
        f"{mac.lower()!r} not in line.lower()] if p.exists() else []; "
        "p.write_text('\\n'.join(lines) + ('\\n' if lines else '')); "
        f"Path('/tmp/run/dnsmasq/ezui-dhcp-vendor.{mac.replace(':', '').lower()}')"
        ".unlink(missing_ok=True)"
    )
    ssh_run("python3 -c " + shlex.quote(script), check=False)


def _remove_seen(mac: str) -> None:
    script = (
        "import json\n"
        "from pathlib import Path\n"
        "p=Path('/tmp/ezui-seen.json')\n"
        "if p.exists():\n"
        "    d=json.loads(p.read_text())\n"
        f"    d.pop({mac!r}, None)\n"
        "    p.write_text(json.dumps(d))\n"
    )
    ssh_run("python3 -c " + shlex.quote(script), check=False)


def create_dummy_client(name: str, mac: str, hostname: str, bridge: str) -> None:
    for argv in create_client_commands(name, mac, bridge):
        ssh_run(shlex.join(argv))
    for argv in dhcp_client_commands(name, hostname):
        ssh_run(shlex.join(argv))


def wait_for_lease(mac: str, timeout: float = E2E_NETWORK_TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _lease_present(mac):
            return
        time.sleep(0.25)
    raise AssertionError(f"dummy client lease did not appear for {mac}")


def refresh_seen() -> None:
    ssh_run(
        "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c "
        + shlex.quote("from ezui.core import seen; seen.sample()")
    )


def delete_dummy_client(name: str, mac: str) -> None:
    pids = _client_pids(name)
    for pid in pids:
        ssh_run(f"kill -USR2 {shlex.quote(pid)}", check=False)
    deadline = time.monotonic() + E2E_NETWORK_TIMEOUT_S
    while _lease_present(mac) and time.monotonic() < deadline:
        time.sleep(0.25)
    for pid in pids:
        ssh_run(f"kill -TERM {shlex.quote(pid)}", check=False)
    for argv in delete_client_commands(name):
        ssh_run(shlex.join(argv), check=False)
    _remove_lease(mac)
    _remove_seen(mac)
