"""Real OpenWrt upgrade through the unified updater on the older E2E template.

The test is selected only when the disposable VM boots the pinned older
OpenWrt release. It verifies the updater check/install path, reboot recovery,
EZUI and configuration preservation, package retention, and rootfs sizing.
The Attend Sysupgrade service is an external prerequisite; 529 overload and
timeout classify as explicit skips rather than passing update evidence.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from ezui import __version__
from tests.e2e import vm as e2e_vm
from tests.timeouts import E2E_NETWORK_TIMEOUT_S, E2E_SERVICE_TIMEOUT_S


def _ssh(
    script: str, *, timeout: float = E2E_NETWORK_TIMEOUT_S
) -> subprocess.CompletedProcess[str]:
    argv = [
        *shlex.split(os.environ["EZUI_LAB_SSH_COMMAND"]),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=5",
        os.environ["EZUI_ROUTER"],
        script,
    ]
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def _ssh_ok(script: str, *, timeout: float = E2E_NETWORK_TIMEOUT_S) -> str:
    done = _ssh(script, timeout=timeout)
    assert done.returncode == 0, f"SSH command failed: {done.stderr or done.stdout}"
    return done.stdout


def _release_version() -> str:
    done = _ssh("cat /etc/openwrt_release", timeout=E2E_NETWORK_TIMEOUT_S)
    if done.returncode != 0:
        return ""
    match = re.search(r"^DISTRIB_RELEASE=['\"]([^'\"]+)['\"]$", done.stdout, re.MULTILINE)
    return match.group(1) if match else ""


def _request(
    path: str,
    data: dict[str, str] | None = None,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = E2E_NETWORK_TIMEOUT_S,
) -> tuple[int, dict]:
    request = urllib.request.Request(
        os.environ["EZUI_BASE_URL"] + path,
        data=urllib.parse.urlencode(data).encode() if data is not None else None,
        headers={"Accept": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, json.loads(response.read())


def _status(operation: str = "", capability: str = "") -> dict:
    headers = {}
    if operation and capability:
        headers = {
            "X-EZUI-Update-Operation": operation,
            "X-EZUI-Update-Token": capability,
        }
    _code, value = _request(
        "/dashboard/update.json", headers=headers, timeout=E2E_NETWORK_TIMEOUT_S
    )
    return value


def _wait_check_done(timeout: float = E2E_SERVICE_TIMEOUT_S) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = _status()
        if not value["checking"]:
            return value
        time.sleep(2)
    pytest.fail("update check did not finish")


def test_unified_updater_upgrades_openwrt_and_preserves_ezui():
    if _release_version() != e2e_vm.UPGRADE_VERSION:
        pytest.skip("upgrade acceptance runs only on the pinned older OpenWrt template")
    if e2e_vm.UPGRADE_VERSION == e2e_vm.image.latest_version():
        pytest.skip("pinned upgrade template is already the latest OpenWrt release")

    config_before = _ssh_ok("cat /etc/ezui/config.yaml")
    _code, health_before = _request("/healthz", timeout=E2E_NETWORK_TIMEOUT_S)
    assert health_before["ok"] is True and health_before["ready"] is True
    assert health_before["service"] == "ezui"
    boot_before = health_before["boot"]

    _code, accepted = _request(
        "/dashboard/update/check",
        {"csrf": "dev"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert accepted["ok"] is True
    checked = _wait_check_done()
    assert checked["check_error"] == ""
    last = checked["last_check"]
    assert last["router"]["available"] is True
    assert last["router"]["release_update"] is True
    target = last["router"]["target_version"]
    assert target != e2e_vm.UPGRADE_VERSION

    _code, started = _request(
        "/dashboard/update",
        {"csrf": "dev"},
        headers={"X-EZUI-Submit": "1"},
    )
    assert started["ok"] is True
    update = started["status"]["update"]
    assert update["state"] == "updating"
    operation = update["operation"]
    capability = update["capability"]

    deadline = time.monotonic() + E2E_SERVICE_TIMEOUT_S
    saw_response = False
    while time.monotonic() < deadline:
        try:
            status = _status(operation, capability)
            saw_response = True
        except (OSError, ValueError, urllib.error.URLError):
            if saw_response:
                break
            time.sleep(2)
            continue
        current = status["update"]
        if current["state"] == "failed":
            if current["error"] in {"overloaded", "timeout"}:
                pytest.skip(f"Attend Sysupgrade prerequisite unavailable: {current['error']}")
            pytest.fail(
                f"updater failed: {current['error']}\n" + _ssh_ok("logread -e ezui | tail -80")
            )
        if current.get("stage") == "router_restart":
            break
        if current.get("operation") != operation or current.get("state") in {"idle", "complete"}:
            # The reboot cleared the state file before this poll; verify the new boot below.
            break
        time.sleep(2)
    else:
        current = _status(operation, capability)["update"]
        if current.get("stage") != "router_restart":
            pytest.skip(f"Attend Sysupgrade did not finish within the test wait: {current}")

    deadline = time.monotonic() + E2E_SERVICE_TIMEOUT_S
    boot_after = ""
    while time.monotonic() < deadline:
        try:
            _code, health_after = _request("/healthz", timeout=E2E_NETWORK_TIMEOUT_S)
        except (OSError, ValueError, urllib.error.URLError):
            time.sleep(3)
            continue
        version = _release_version()
        if (
            health_after.get("ok") is True
            and health_after.get("ready") is True
            and health_after.get("service") == "ezui"
            and health_after.get("boot") != boot_before
            and version == target
        ):
            boot_after = health_after["boot"]
            break
        time.sleep(3)
    assert boot_after, f"router did not return healthy at {target}"

    assert _release_version() == target
    assert _ssh_ok("cat /etc/ezui/config.yaml") == config_before
    build = json.loads(_ssh_ok("cat /usr/lib/ezui/build_info.json"))
    assert build["version"] == __version__
    assert _ssh("test -x /etc/init.d/ezui && /etc/init.d/ezui enabled").returncode == 0
    assert _ssh("test -f /etc/rc.d/S99ezui").returncode == 0
    assert _ssh("grep -qx /usr/lib/ezui/ /etc/sysupgrade.conf").returncode == 0
    assert _ssh("test ! -e /tmp/ezui-update-state.json").returncode == 0
    assert _ssh("apk info -e openssl-util >/dev/null && test -x /usr/bin/openssl").returncode == 0
    total_kb = int(_ssh_ok("df -k / | awk 'NR==2 {print $2}'"))
    assert total_kb >= 500_000, f"upgraded root filesystem is too small: {total_kb} KB"
    status_after = _status()
    assert status_after["current_version"] == target
    assert status_after["ezui_version"] == __version__
