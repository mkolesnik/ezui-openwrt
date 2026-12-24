"""Controlled live LAN rollback acceptance.

This test changes the stock LAN address, deliberately loses management
connectivity, and waits for the router's automatic rollback. A detached
VM-side safety net restores the old address if the product recovery fails.

It only runs when explicitly authorized with EZUI_LAN_RECOVERY=1.
"""

import ipaddress
import json
import os
import shlex
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from ezui.core.lan_transition import CONFIRM_SECONDS, RECOVERY_SECONDS
from tests.browser.support import lab_router
from tests.lab_env import lan_ipv6_enabled

pytestmark = [
    pytest.mark.lan_recovery,
    pytest.mark.skipif(
        os.environ.get("EZUI_LAN_RECOVERY") != "1",
        reason="controlled LAN rollback requires EZUI_LAN_RECOVERY=1",
    ),
]

SAFETY_WAIT = CONFIRM_SECONDS + 2 * RECOVERY_SECONDS + 40
UP_WAIT = SAFETY_WAIT + 50
LOG_WAIT = SAFETY_WAIT + 60
DOWN_WAIT = RECOVERY_SECONDS + 25


def _host(base: str) -> str:
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme != "http" or not parsed.hostname:
        raise AssertionError(f"bad EZUI_BASE_URL: {base}")
    return parsed.hostname


def _lan_values() -> dict:
    network = lab_router.uci_sections("network")
    dhcp = lab_router.uci_sections("dhcp")
    lan = network.get("lan") or {}
    raw = str(lan.get("ipaddr") or "")
    if not raw:
        raise AssertionError("LAN has no IPv4 address")
    old_ip, _, prefix = raw.partition("/")
    netmask = str(lan.get("netmask") or "")
    if not netmask and prefix:
        netmask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask)
    pool = dhcp.get("lan") or {}
    ignore = str(pool.get("ignore") or "0") == "1" or str(pool.get("dhcpv4") or "") == "disabled"
    return {
        "old_ip": old_ip,
        "netmask": netmask,
        "start": str(pool.get("start") or "100"),
        "limit": str(pool.get("limit") or "150"),
        "leasetime": str(pool.get("leasetime") or "12h"),
        "ignore": ignore,
        "ipv6": lan_ipv6_enabled(lan, pool),
        "network": network,
        "dhcp": dhcp,
        "firewall": lab_router.uci_sections("firewall"),
    }


def _free_address(network: dict, dhcp: dict, old_ip: str, netmask: str) -> str:
    used = set()
    for body in network.values():
        values = body.get("ipaddr")
        for value in values if isinstance(values, list) else [values]:
            if value:
                used.add(str(value).split("/", 1)[0])
    for body in dhcp.values():
        value = body.get("ip")
        if value:
            used.add(str(value).split("/", 1)[0])
    leases = {
        parts[2]
        for line in _read("/tmp/dhcp.leases").splitlines()
        if len(parts := line.split()) >= 3
    }
    old_network = ipaddress.IPv4Network(f"{old_ip}/{netmask}", strict=False)
    for candidate in ("10.98.0.1", "10.97.0.1", "10.96.0.1", "192.168.99.1"):
        if candidate in used or candidate in leases:
            continue
        if ipaddress.IPv4Address(candidate) in old_network:
            continue
        return candidate
    raise AssertionError("no free LAN address for the controlled rollback")


def _script_pids(path: str) -> list[str]:
    result = lab_router.ssh_run(f"pgrep -f '^python3 {path}( |$)' || true", check=False)
    return result.stdout.split()


def _start_detached(script: str, path: str, log: str, env: str = "") -> None:
    command = (
        f"cat > {path} <<'PY'\n{script}\nPY\n"
        f"rm -f {log}\n"
        f"setsid env {env} python3 {path} >{log} 2>&1 < /dev/null &\n"
    )
    lab_router.ssh_run(command)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if _script_pids(path):
            return
        time.sleep(0.2)
    raise AssertionError(f"{path} did not start: {_read(log)}")


def _stop_scripts() -> None:
    for path in ("/tmp/ezui-lan-safety.py", "/tmp/ezui-lan-trigger.py"):
        lab_router.ssh_run(
            f"for pid in $(pgrep -f '^python3 {path}( |$)'); "
            'do kill -9 "$pid" 2>/dev/null || true; done',
            check=False,
        )


def _running_scripts() -> list[str]:
    pids: list[str] = []
    for path in ("/tmp/ezui-lan-safety.py", "/tmp/ezui-lan-trigger.py"):
        pids.extend(_script_pids(path))
    return pids


def _read(path: str) -> str:
    result = lab_router.ssh_run(f"cat {path} 2>/dev/null || true", check=False)
    return result.stdout


def _read_json(path: str) -> dict | None:
    text = _read(path).strip()
    return json.loads(text) if text else None


def _exists(path: str) -> bool:
    result = lab_router.ssh_run(f"test -e {path} && echo yes || echo no")
    return result.stdout.strip() == "yes"


def _http_ok(base: str) -> bool:
    try:
        with urllib.request.urlopen(base + "/", timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError, TimeoutError):
        return False


def _wait_http(base: str, want: bool, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _http_ok(base) is want:
            return True
        time.sleep(1)
    return _http_ok(base) is want


def _wait_log(path: str, needle: str, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        text = _read(path)
        if needle in text:
            return text
        time.sleep(1)
    return text


def _cleanup() -> None:
    lab_router.ssh_run(
        "rm -f /tmp/ezui-lan-safety.py /tmp/ezui-lan-safety.log "
        "/tmp/ezui-lan-trigger.py /tmp/ezui-lan-trigger.log "
        "/tmp/ezui-lan-trigger.json",
        check=False,
    )


SAFETY_SCRIPT = """
import json
import shutil
import subprocess
import time
from pathlib import Path

OLD_IP = "@OLD_IP@"
NEW_IP = "@NEW_IP@"
OLD_NETMASK = "@OLD_NETMASK@"
OLD_START = "@START@"
OLD_LIMIT = "@LIMIT@"
OLD_LEASE = "@LEASE@"
OLD_IGNORE = @IGNORE@
WAIT = @WAIT@
RECORD = Path("/etc/ezui/lan-transition.json")
JOURNAL = Path("/etc/ezui/lan-transition")
LOG = Path("/tmp/ezui-lan-safety.log")


def log(message):
    with LOG.open("a") as handle:
        handle.write("%.3f %s\\n" % (time.time(), message))


def run(argv):
    result = subprocess.run(argv, capture_output=True, text=True)
    log("run %s -> %s %s" % (" ".join(argv), result.returncode, result.stderr.strip()))
    return result


def current_ip():
    return subprocess.run(
        ["uci", "-q", "get", "network.lan.ipaddr"],
        capture_output=True,
        text=True,
    ).stdout.strip()


def interface_ready():
    try:
        result = subprocess.run(
            ["ifstatus", "lan"], capture_output=True, text=True
        )
        state = json.loads(result.stdout)
    except (OSError, ValueError, TypeError):
        return False
    if not state.get("up"):
        return False
    addresses = {item.get("address") for item in state.get("ipv4-address", [])}
    return OLD_IP in addresses and NEW_IP not in addresses


def restored():
    return current_ip() == OLD_IP and interface_ready()


time.sleep(WAIT)
for _ in range(20):
    if restored():
        log("already restored")
        raise SystemExit(0)
    time.sleep(1)
current = current_ip()
log("current %s old %s" % (current, OLD_IP))

record = None
if RECORD.exists():
    try:
        record = json.loads(RECORD.read_text())
    except Exception as exc:
        log("record parse failed: %s" % type(exc).__name__)
if record and record.get("state") == "confirmed":
    log("record state confirmed; no action")
    raise SystemExit(0)
if record and record.get("state") == "rolled_back" and restored():
    log("record state rolled_back; no action")
    raise SystemExit(0)

if record:
    change = record.get("id")
    for entry in record.get("journal", []):
        config = entry.get("config")
        target = Path("/etc/config") / config
        before = JOURNAL / change / "before" / config
        if entry.get("before_present"):
            if before.exists():
                shutil.copy2(before, target)
                log("restored %s" % config)
            else:
                log("missing before %s" % config)
        else:
            target.unlink(missing_ok=True)
            log("removed %s" % config)
    for config in ("network", "dhcp", "firewall"):
        run(["uci", "revert", config])
else:
    run(["uci", "set", "network.lan.ipaddr=%s" % OLD_IP])
    run(["uci", "set", "network.lan.netmask=%s" % OLD_NETMASK])
    run(["uci", "set", "dhcp.lan.start=%s" % OLD_START])
    run(["uci", "set", "dhcp.lan.limit=%s" % OLD_LIMIT])
    run(["uci", "set", "dhcp.lan.leasetime=%s" % OLD_LEASE])
    run(["uci", "set", "dhcp.lan.dhcpv4=%s" % ("disabled" if OLD_IGNORE else "server")])
    run(["uci", "commit", "network"])
    run(["uci", "commit", "dhcp"])

log("forcing restore")
run(["/etc/init.d/network", "reload"])
run(["/etc/init.d/dnsmasq", "restart"])
run(["/etc/init.d/firewall", "reload"])
time.sleep(5)
log("final %s ready %s" % (current_ip(), restored()))
"""


TRIGGER_SCRIPT = """
import json
import time
from pathlib import Path

from ezui.core import lan_transition
from ezui.core.network.logic import update_lan

OLD_IP = "@OLD_IP@"
NEW_IP = "@NEW_IP@"
OLD_NETMASK = "@OLD_NETMASK@"
START = "@START@"
LIMIT = "@LIMIT@"
LEASE = "@LEASE@"
IGNORE = @IGNORE@
IPV6_ENABLED = @IPV6_ENABLED@
OWNER = "@OWNER@"
ORIGIN = "@ORIGIN@"
OUT = Path("/tmp/ezui-lan-trigger.json")


def write(**values):
    OUT.write_text(json.dumps(values))


try:
    import ipaddress

    record = update_lan(
        ipaddr=NEW_IP,
        prefix=ipaddress.IPv4Network("0.0.0.0/" + OLD_NETMASK).prefixlen,
        start=int(START),
        limit=int(LIMIT),
        leasetime=LEASE,
        dhcp_enabled=not IGNORE,
        ipv6_enabled=IPV6_ENABLED,
        internet=None,
        hosts=None,
        origin=ORIGIN,
        owner=OWNER,
    )
    if record is None:
        raise AssertionError("LAN transition was not prepared")
    lan_transition.activate(record.id, OWNER)
    state = "activated"
    for _ in range(600):
        current = lan_transition.read()
        if current and current.id == record.id:
            state = current.state
            if state in {"awaiting", "recovery_failed", "rolled_back"}:
                break
        time.sleep(0.1)
    write(id=record.id, state=state, old_ip=record.old_ip, new_ip=record.new_ip)
except Exception as exc:
    write(error="%s: %s" % (type(exc).__name__, exc))
    raise
"""


def _normalize_stale_transition() -> None:
    script = """
import json
import shutil
from pathlib import Path

record = Path("/etc/ezui/lan-transition.json")
journal = Path("/etc/ezui/lan-transition")
ezui = Path("/etc/ezui")
if ezui.is_symlink() or not ezui.is_dir():
    raise SystemExit("/etc/ezui is not a real directory")
if record.is_symlink() or (record.exists() and not record.is_file()):
    raise SystemExit("LAN transition record is not a regular file")
if journal.is_symlink() or (journal.exists() and not journal.is_dir()):
    raise SystemExit("LAN transition journal is not a directory")
if record.exists():
    data = json.loads(record.read_text())
    state = data.get("state")
    if state not in {"rolled_back", "confirmed"} or data.get("error"):
        raise SystemExit(
            "LAN transition requires inspection: state=%s error=%r"
            % (state, data.get("error"))
        )
    record.unlink()
if journal.exists():
    shutil.rmtree(journal)
print("normalized")
"""
    lab_router.ssh_run("python3 -c " + shlex.quote(script))


def test_controlled_lan_address_rollback():
    lab_router.start_lab_run()
    _stop_scripts()
    base = ""
    completed = False
    try:
        _normalize_stale_transition()
        base = os.environ["EZUI_BASE_URL"]
        old_ip = _host(base)
        values = _lan_values()
        if values["old_ip"] != old_ip:
            raise AssertionError(f"base URL {old_ip} does not match LAN {values['old_ip']}")
        new_ip = _free_address(values["network"], values["dhcp"], old_ip, values["netmask"])
        safety = (
            SAFETY_SCRIPT.replace("@OLD_IP@", old_ip)
            .replace("@NEW_IP@", new_ip)
            .replace("@OLD_NETMASK@", values["netmask"])
            .replace("@START@", values["start"])
            .replace("@LIMIT@", values["limit"])
            .replace("@LEASE@", values["leasetime"])
            .replace("@IGNORE@", repr(values["ignore"]))
            .replace("@WAIT@", str(SAFETY_WAIT))
        )
        _start_detached(safety, "/tmp/ezui-lan-safety.py", "/tmp/ezui-lan-safety.log")
        trigger = (
            TRIGGER_SCRIPT.replace("@OLD_IP@", old_ip)
            .replace("@NEW_IP@", new_ip)
            .replace("@OLD_NETMASK@", values["netmask"])
            .replace("@START@", values["start"])
            .replace("@LIMIT@", values["limit"])
            .replace("@LEASE@", values["leasetime"])
            .replace("@IGNORE@", repr(values["ignore"]))
            .replace("@IPV6_ENABLED@", repr(values["ipv6"]))
            .replace("@OWNER@", "lan-recovery-test")
            .replace("@ORIGIN@", f"http://{old_ip}")
        )
        lab_router.ssh_run("rm -f /tmp/ezui-lan-trigger.json")
        _start_detached(
            trigger,
            "/tmp/ezui-lan-trigger.py",
            "/tmp/ezui-lan-trigger.log",
            env="PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site",
        )

        assert _wait_http(base, False, DOWN_WAIT), _read("/tmp/ezui-lan-trigger.log")
        assert _wait_http(base, True, UP_WAIT), _read("/tmp/ezui-lan-safety.log")

        result = _read_json("/tmp/ezui-lan-trigger.json")
        assert result is not None, _read("/tmp/ezui-lan-trigger.log")
        assert "error" not in result, result
        assert result.get("state") == "awaiting", result
        assert result.get("old_ip") == old_ip and result.get("new_ip") == new_ip

        safety_log = _wait_log("/tmp/ezui-lan-safety.log", "already restored", LOG_WAIT)
        assert "already restored" in safety_log, safety_log
        assert "forcing restore" not in safety_log, safety_log

        assert lab_router.uci_sections("network") == values["network"]
        assert lab_router.uci_sections("dhcp") == values["dhcp"]
        assert lab_router.uci_sections("firewall") == values["firewall"]
        record = _read_json("/etc/ezui/lan-transition.json")
        assert record is not None
        assert record.get("id") == result.get("id")
        assert record.get("state") == "rolled_back"
        assert record.get("journal") == [] and not record.get("error")
        assert not _exists(f"/etc/ezui/lan-transition/{result['id']}")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _running_scripts():
            time.sleep(0.1)
        assert not _running_scripts()
        completed = True
    finally:
        if base:
            _wait_http(base, True, UP_WAIT)
        print("trigger log:\n" + _read("/tmp/ezui-lan-trigger.log"))
        print("safety log:\n" + _read("/tmp/ezui-lan-safety.log"))
        _stop_scripts()
        if completed:
            _cleanup()
        lab_router.finish_lab_run()
