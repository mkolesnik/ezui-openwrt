"""Serial lab ownership, scoped cleanup, and bounded SSH operations."""

from __future__ import annotations

import copy
import fnmatch
import ipaddress
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from ezui.core.files import write_atomic
from ezui.core.uci import as_list, parse_show
from tests.e2e import helper_client
from tests.lab_env import (
    DUMMY_CLIENT_HOSTNAME,
    E2E_RENAMED,
    E2E_VLAN,
    EDIT_RENAMED,
    EDIT_TEST,
    FIREWALL_TEST,
    INTERIOR_ROUTER,
    PORT_TEST,
    SMALL_POOL,
    SMALL_SUBNET,
    VLAN_TEST,
    WIDE_NETWORK,
)
from tests.timeouts import E2E_NETWORK_TIMEOUT_S, E2E_VM_TIMEOUT_S

_LOCK = "/tmp/ezui-test-run.lock"
_PROTECTED_CONFIGS = ("network", "dhcp", "firewall", "dropbear", "uhttpd", "adblock", "system")
_BOOT_ID = "/proc/sys/kernel/random/boot_id"
_active = False
_auth_mode = False
_inspection_required = False
_INSPECTION_NOTE = Path(".local/browser-failures/inspection-required.txt")
_baseline: dict | None = None
_lock_receipt: dict | None = None
_lock_evidence: Path | None = None
_ssh_master: subprocess.Popen | None = None
_ssh_socket: Path | None = None
_ssh_socket_dir: Path | None = None
_helper: helper_client.HelperClient | None = None
_LOCK_EVIDENCE_DIR = Path(".local/browser-locks")
_owned_children: set[str] = set()
_pending_configs: set[str] = set()
_child_creations: dict[str, tuple[set[str], dict]] = {}
_NETWORKS = (
    FIREWALL_TEST.name,
    VLAN_TEST.name,
    PORT_TEST.name,
    SMALL_POOL.name,
    SMALL_SUBNET.name,
    INTERIOR_ROUTER.name,
    WIDE_NETWORK.name,
    E2E_VLAN.name,
    E2E_RENAMED,
    EDIT_TEST.name,
    EDIT_RENAMED.name,
    "btestren",
)


def _router() -> str:
    explicit = os.environ.get("EZUI_ROUTER", "").strip()
    if explicit:
        return explicit
    raise RuntimeError("EZUI_ROUTER is unset; run via make or export explicit lab target")


def wait_health(cfg=None, timeout: float = E2E_NETWORK_TIMEOUT_S) -> None:
    """Wait for EZUI after a baseline service restart."""
    if cfg is None:
        from tests.browser.support.config import load_config

        cfg = load_config()
    deadline = time.monotonic() + timeout
    url = f"{cfg.base_url}/healthz"
    stable = 0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                stable = stable + 1 if response.status == 200 else 0
                if stable >= 2:
                    return
        except OSError:
            stable = 0
        time.sleep(0.3)
    raise RuntimeError("EZUI E2E VM did not become healthy after restart")


def _require_disposable_auth_vm() -> None:
    """Auth-mode password/session actions run only on the disposable E2E VM."""
    if os.environ.get("EZUI_E2E_MODE") != "auth":
        raise RuntimeError("auth lab actions require the disposable E2E auth VM")
    targets = (
        _router().rpartition("@")[2].strip("[]"),
        urlsplit(os.environ.get("EZUI_BASE_URL", "")).hostname or "",
    )
    for value in targets:
        try:
            address = ipaddress.IPv4Address(value)
        except ipaddress.AddressValueError:
            raise RuntimeError("auth lab target must be a loopback E2E VM") from None
        if not address.is_loopback:
            raise RuntimeError("auth lab target must be a loopback E2E VM")


def _clear_root_password_script() -> str:
    return (
        r"hash=$(sed -n 's/^root:\([^:]*\):.*/\1/p' /etc/shadow); "
        r'[ -z "$hash" ] || passwd -d root'
    )


def _ssh_command() -> list[str]:
    command = shlex.split(os.environ.get("EZUI_LAB_SSH_COMMAND", "ssh"))
    if not command:
        raise ValueError("empty lab SSH command")
    return command


def _ssh_options() -> list[str]:
    identity = os.environ.get("EZUI_LAB_SSH_IDENTITY", "").strip()
    return [
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "PreferredAuthentications=publickey",
        "-o",
        "PasswordAuthentication=no",
        "-o",
        "KbdInteractiveAuthentication=no",
        *(["-i", identity] if identity else []),
    ]


def _ssh_argv(script: str) -> list[str]:
    if _inspection_required:
        raise RuntimeError("lab inspection required; SSH test actions refused")
    argv = [*_ssh_command(), *_ssh_options()]
    if _ssh_socket is not None and _ssh_master is not None and _ssh_master.poll() is None:
        argv.extend(["-S", str(_ssh_socket)])
    argv.extend([_router(), script])
    return argv


def _helper_client() -> helper_client.HelperClient:
    global _helper
    if _helper is None:
        _helper = helper_client.from_environment()
    return _helper


def _close_helper() -> None:
    global _helper
    if _helper is None:
        return
    summary = _helper.stats()
    _helper.close()
    _helper = None
    print(summary, file=sys.stderr, flush=True)


def _start_ssh_master() -> None:
    """Reuse one SSH connection for the test run; fall back to per-call SSH."""
    global _ssh_master, _ssh_socket, _ssh_socket_dir
    if _ssh_master is not None:
        return
    directory = Path(tempfile.mkdtemp(prefix="ezui-ssh-"))
    socket = directory / "control"
    process: subprocess.Popen | None = None
    try:
        argv = [
            *_ssh_command(),
            *_ssh_options(),
            "-M",
            "-S",
            str(socket),
            "-N",
            _router(),
        ]
        process = subprocess.Popen(
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True
        )
        deadline = time.monotonic() + E2E_NETWORK_TIMEOUT_S
        while time.monotonic() < deadline:
            if process.poll() is not None:
                break
            try:
                check = subprocess.run(
                    [
                        *_ssh_command(),
                        *_ssh_options(),
                        "-S",
                        str(socket),
                        "-O",
                        "check",
                        _router(),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            except subprocess.TimeoutExpired:
                time.sleep(0.1)
                continue
            except OSError:
                break
            if check.returncode == 0:
                _ssh_master = process
                _ssh_socket = socket
                _ssh_socket_dir = directory
                return
            time.sleep(0.1)
    finally:
        if _ssh_master is None:
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            shutil.rmtree(directory, ignore_errors=True)


def _close_ssh_master() -> None:
    global _ssh_master, _ssh_socket, _ssh_socket_dir
    process, socket, directory = _ssh_master, _ssh_socket, _ssh_socket_dir
    _ssh_master = None
    _ssh_socket = None
    _ssh_socket_dir = None
    if process is None:
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        return
    if socket is not None:
        try:
            subprocess.run(
                [
                    *_ssh_command(),
                    *_ssh_options(),
                    "-S",
                    str(socket),
                    "-O",
                    "exit",
                    _router(),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    if directory is not None:
        shutil.rmtree(directory, ignore_errors=True)


def ssh_run(script: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _ssh_argv(script), check=check, capture_output=True, text=True, timeout=E2E_VM_TIMEOUT_S
    )


def _lock_script(owner: str, expected: dict | None = None, *, release: bool = False) -> str:
    script = (
        "import json,os,stat; from pathlib import Path; "
        f"p=Path({_LOCK!r}); s=p.lstat(); "
        "assert stat.S_ISDIR(s.st_mode) and not p.is_symlink(), 'lock type changed'; "
        "assert not list(p.iterdir()), 'lock is not empty'; "
        f"boot=Path({_BOOT_ID!r}).read_text().strip(); "
        f"value={{'owner':{owner!r},'boot':boot,'dev':s.st_dev,'ino':s.st_ino,"
        "'ctime_ns':s.st_ctime_ns,'uid':s.st_uid,'gid':s.st_gid,"
        "'type':stat.S_IFMT(s.st_mode),'mode':stat.S_IMODE(s.st_mode)}; "
    )
    if expected is not None:
        script += f"assert value == json.loads({json.dumps(expected)!r}), 'lock identity changed'; "
    if release:
        script += "p.rmdir(); "
    script += "print(json.dumps(value))"
    return "python3 -c " + shlex.quote(script)


def _capture_lock() -> None:
    global _lock_receipt, _lock_evidence
    owner = secrets.token_hex(16)
    value = json.loads(ssh_run(_lock_script(owner)).stdout)
    if value.get("owner") != owner or not all(
        key in value for key in ("boot", "dev", "ino", "ctime_ns", "uid", "gid", "type", "mode")
    ):
        raise RuntimeError("incomplete lab lock identity")
    _lock_receipt = value
    _lock_evidence = _LOCK_EVIDENCE_DIR / f"{owner}.json"
    _persist_lock("acquired")


def _persist_lock(state: str) -> None:
    write_atomic(_lock_evidence.resolve(), json.dumps({"state": state, **_lock_receipt}))
    descriptor = os.open(_lock_evidence.resolve().parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _check_lock(*, release: bool = False) -> None:
    global _lock_receipt, _lock_evidence
    try:
        if _lock_receipt is None or _lock_evidence is None:
            raise RuntimeError("missing lab ownership receipt")
        if json.loads(_lock_evidence.read_text()) != {"state": "acquired", **_lock_receipt}:
            raise RuntimeError("lab ownership evidence changed")
        ssh_run(_lock_script(_lock_receipt["owner"], _lock_receipt, release=release))
        if release:
            _persist_lock("released")
            _lock_receipt = None
            _lock_evidence = None
    except BaseException:
        require_inspection()
        raise


def require_inspection() -> None:
    """Retain existing ownership lock and evidence; never run further cleanup."""
    global _inspection_required
    _inspection_required = True
    _INSPECTION_NOTE.parent.mkdir(parents=True, exist_ok=True)
    _INSPECTION_NOTE.write_text(
        "Lab ownership or recovery outcome uncertain. Lab ownership retained. "
        "Inspect over independent SSH before any further test mutation.\n"
    )


def inspection_required() -> bool:
    return _inspection_required


def _is_vlan_device(body: dict) -> bool:
    return body.get(".type") == "device" and body.get("type") == "8021q"


def owned_sections(config: str, sections: dict[str, dict]) -> list[str]:
    """Reserved fixed identities are owned only after empty-baseline check and lock."""
    owned_bridges = {
        str(body.get("name") or "")
        for body in sections.values()
        if body.get(".type") == "device"
        and body.get("type") == "bridge"
        and str(body.get("name") or "").removeprefix("br_") in _NETWORKS
    }
    owned_bridge_ports = {
        port
        for body in sections.values()
        if body.get(".type") == "device"
        and body.get("type") == "bridge"
        and str(body.get("name") or "") in owned_bridges
        for port in as_list(body.get("ports"))
    }
    names = []
    for section, body in sections.items():
        if config == "firewall" and section.startswith("ezui_lab_"):
            continue
        if (
            config == "firewall"
            and body.get(".type") == "redirect"
            and str(body.get("src_dport", "")) in {"22", "80", "8080"}
        ):
            continue
        if config == "dhcp":
            match = section in _NETWORKS or (
                body.get(".type") == "host"
                and any(
                    fnmatch.fnmatchcase(str(body.get("name", "")), pattern)
                    for pattern in ("btest*", "ezui-e2e", "e2e-*", DUMMY_CLIENT_HOSTNAME)
                )
            )
            match |= body.get(".type") == "dhcp" and any(
                str(interface) in _NETWORKS for interface in as_list(body.get("interface"))
            )
        elif config == "network":
            match = section in _NETWORKS or (
                body.get(".type") == "device"
                and body.get("type") == "bridge"
                and str(body.get("name") or "") in owned_bridges
            )
            match |= _is_vlan_device(body) and str(body.get("name") or "") in owned_bridge_ports
        else:
            match = section in _NETWORKS
            match |= body.get(".type") == "zone" and str(body.get("name") or "") in _NETWORKS
            match |= body.get(".type") == "rule" and (
                str(body.get("src") or "") in _NETWORKS or str(body.get("dest") or "") in _NETWORKS
            )
            match |= body.get(".type") == "forwarding" and (
                str(body.get("src") or "") in _NETWORKS or str(body.get("dest") or "") in _NETWORKS
            )
            match |= section.startswith("ezui_btest") or any(
                fnmatch.fnmatchcase(str(body.get("name", "")), pattern)
                for pattern in ("ezui_btest*", "ezuibtest*", "e2e*")
            )
        if match:
            names.append(section)
    return sorted(names)


def owned_cleanup_names(
    config: str, sections: dict[str, dict], captured_vlan_devices: set[str] = frozenset()
) -> list[str]:
    names = set(owned_sections(config, sections))
    if config == "network":
        names.update(set(captured_vlan_devices) & set(sections))
    return sorted(
        names,
        key=lambda name: (not _is_vlan_device(sections.get(name, {})), name),
    )


def uci_sections(config: str) -> dict[str, dict]:
    if helper_client.enabled():
        return parse_show(_helper_client().uci_show(config))
    return parse_show(ssh_run(f"uci -X show {config}").stdout)


def uci_section_by_name(config: str, name: str) -> tuple[str | None, dict]:
    for section, body in uci_sections(config).items():
        if str(body.get("name") or "") == name:
            return section, body
    return None, {}


def uci_section_by_option(config: str, option: str, value: str) -> tuple[str | None, dict]:
    for section, body in uci_sections(config).items():
        if value in as_list(body.get(option)):
            return section, body
    return None, {}


def uci_section(config: str, section: str) -> dict | None:
    return uci_sections(config).get(section)


def resolve_ipv4(hostname: str, *, timeout: float = E2E_NETWORK_TIMEOUT_S) -> str:
    """Wait for the lab resolver to return an IPv4 address for hostname."""
    script = (
        "import socket, time\n"
        f"deadline = time.monotonic() + {timeout!r}\n"
        "while True:\n"
        "    try:\n"
        f"        print(socket.gethostbyname({hostname!r}))\n"
        "        break\n"
        "    except OSError:\n"
        "        if time.monotonic() >= deadline:\n"
        "            raise\n"
        "        time.sleep(0.5)\n"
    )
    return ssh_run("python3 -c " + shlex.quote(script)).stdout.strip()


def file_has_line(path: str, line: str) -> bool:
    return (
        ssh_run(f"grep -Fxq -- {shlex.quote(line)} {shlex.quote(path)}", check=False).returncode
        == 0
    )


def root_password_set() -> bool:
    if helper_client.enabled():
        return _helper_client().root_password_set()
    return ssh_run("grep -q '^root:\\$' /etc/shadow", check=False).returncode == 0


def interface_status(name: str) -> dict:
    return json.loads(ssh_run(f"ifstatus {shlex.quote(name)}").stdout)


def wait_interface(name: str, proto: str, timeout: float = E2E_NETWORK_TIMEOUT_S) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        last = interface_status(name)
        if last.get("up") and last.get("proto") == proto and last.get("ipv4-address"):
            return last
        time.sleep(0.5)
    raise AssertionError(f"interface {name} did not become {proto}: {last}")


def protected_state() -> dict:
    if helper_client.enabled():
        return _helper_protected_state()
    configs = _PROTECTED_CONFIGS
    script = (
        "import hashlib,json,stat\n"
        "from pathlib import Path\n"
        "from ezui.config import load\n"
        "from ezui.core.uci import show\n"
        f"configs = {configs!r}\n"
        "management = {\n"
        "    name: show(name)\n"
        "    for name in configs\n"
        "    if Path(f'/etc/config/{name}').exists()\n"
        "}\n"
        "system = management.get('system', {})\n"
        "timezone = next(\n"
        "    (\n"
        "        (body.get('timezone'), body.get('zonename'))\n"
        "        for body in system.values()\n"
        "        if body.get('.type') == 'system'\n"
        "    ),\n"
        "    None,\n"
        ")\n"
        "adb = management.get('adblock', {}).get('global', {})\n"
        "cfg = load()\n"
        "lease_path = Path('/tmp/dhcp.leases')\n"
        "rows = [line.split() for line in lease_path.read_text().splitlines()] if lease_path.exists() else []\n"
        "leases = [row[1:] for row in rows if len(row) >= 5]\n"
        "seen_path = Path('/tmp/ezui-seen.json')\n"
        "seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}\n"
        "lab_path = Path('/etc/ezui-lab.json')\n"
        "lab_clients = json.loads(lab_path.read_text()).get('clients', []) if lab_path.exists() else []\n"
        "clients = {}\n"
        "for client in lab_clients:\n"
        "    mac = client['mac']\n"
        "    matches = [row for row in leases if row[0].lower() == mac]\n"
        "    clients[mac] = {\n"
        "        'hostname': client['hostname'],\n"
        "        'lease_ips': sorted(row[1] for row in matches),\n"
        "        'lease_hostnames': sorted(row[2] for row in matches),\n"
        "        'seen': {\n"
        "            key: value\n"
        "            for key, value in seen.get(mac, {}).items()\n"
        "            if key in {'ip', 'hostname', 'name'}\n"
        "        },\n"
        "    }\n"
        "profiles = Path('/etc/ezui/profiles')\n"
        "files = [\n"
        "    Path('/etc/ezui/config.yaml'),\n"
        "    Path('/etc/ezui-lab.json'),\n"
        "    Path('/etc/TZ'),\n"
        "    Path('/etc/dropbear/authorized_keys'),\n"
        "    *profiles.glob('*.yaml'),\n"
        "]\n"
        "lock = Path('/tmp/ezui-test-run.lock')\n"
        "lock_state = None\n"
        "if lock.exists() or lock.is_symlink():\n"
        "    info = lock.lstat()\n"
        "    lock_state = [\n"
        "        info.st_dev,\n"
        "        info.st_ino,\n"
        "        info.st_ctime_ns,\n"
        "        info.st_uid,\n"
        "        info.st_gid,\n"
        "        stat.S_IFMT(info.st_mode),\n"
        "        stat.S_IMODE(info.st_mode),\n"
        "    ]\n"
        "print(json.dumps({\n"
        "    'files': {\n"
        "        str(path): hashlib.sha256(path.read_bytes()).hexdigest()\n"
        "        for path in files\n"
        "        if path.exists()\n"
        "    },\n"
        "    'settings': {\n"
        "        'week_start': cfg.week_start,\n"
        "        'nftforce': adb.get('adb_nftforce'),\n"
        "        'safesearch': adb.get('adb_safesearch'),\n"
        "        'timezone': timezone,\n"
        "    },\n"
        "    'management': management,\n"
        "    'clients': clients,\n"
        "    'runtime': {'lock': lock_state},\n"
        "}))\n"
    )
    return json.loads(
        ssh_run(
            "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c " + shlex.quote(script)
        ).stdout
    )


def _helper_protected_state() -> dict:
    """Rebuild protected_state from raw helper data without product imports."""
    data = _helper_client().state()
    management = {
        name: parse_show(data["configs"][name])
        for name in _PROTECTED_CONFIGS
        if name in data["configs"]
    }
    system = management.get("system", {})
    timezone = next(
        (
            (body.get("timezone"), body.get("zonename"))
            for body in system.values()
            if body.get(".type") == "system"
        ),
        None,
    )
    adb = management.get("adblock", {}).get("global", {})
    leases = data["leases"]
    clients = {}
    for client in data["lab_clients"]:
        mac = client["mac"]
        matches = [row for row in leases if row[0].lower() == mac]
        clients[mac] = {
            "hostname": client["hostname"],
            "lease_ips": sorted(row[1] for row in matches),
            "lease_hostnames": sorted(row[2] for row in matches),
            "seen": data["seen"].get(mac, {}),
        }
    return {
        "files": data["files"],
        "settings": {
            "week_start": data["week_start"],
            "nftforce": adb.get("adb_nftforce"),
            "safesearch": adb.get("adb_safesearch"),
            "timezone": timezone,
        },
        "management": management,
        "clients": clients,
        "runtime": {"lock": data["lock"]},
    }


def verify_protected_state() -> None:
    if _baseline is None:
        raise RuntimeError("missing protected lab baseline")
    current = protected_state()
    for area in ("management", "clients", "settings", "runtime"):
        if current[area] != _baseline[area]:
            raise AssertionError(
                f"protected lab {area} changed: baseline={_baseline[area]!r} "
                f"current={current[area]!r}"
            )
    for path in sorted(set(current["files"]) | set(_baseline["files"])):
        if current["files"].get(path) != _baseline["files"].get(path):
            raise AssertionError(f"protected lab file changed: {path}")


def diagnostic_state() -> str:
    safe = {
        ".type",
        "name",
        "device",
        "proto",
        "ipaddr",
        "netmask",
        "src",
        "dest",
        "src_dport",
        "dest_port",
        "target",
        "network",
        "interface",
        "start",
        "limit",
    }
    return json.dumps(
        {
            config: {
                section: {key: value for key, value in body.items() if key in safe}
                for section, body in uci_sections(config).items()
            }
            for config in ("network", "firewall", "dhcp")
        },
        indent=2,
    )


def _begin_lab_run(*, auth: bool) -> None:
    global _active, _auth_mode, _baseline
    if _inspection_required:
        raise RuntimeError("lab inspection required; ownership retained")
    if _active:
        raise RuntimeError("lab run already active")
    if auth:
        _require_disposable_auth_vm()
    _start_ssh_master()
    try:
        ssh_run(f"mkdir {shlex.quote(_LOCK)}")
        try:
            _capture_lock()
        except BaseException:
            require_inspection()
            raise
        try:
            admission = (
                "assert not load().devel_unauth, 'auth E2E VM must enable real login'"
                if auth
                else "assert load().devel_unauth, 'LAB devel_unauth required'"
            )
            ssh_run(
                "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c "
                + shlex.quote(f"from ezui.config import load; {admission}")
            )
            for config in ("firewall", "dhcp", "network"):
                existing = owned_sections(config, uci_sections(config))
                if existing:
                    raise RuntimeError(
                        f"refusing pre-existing reserved {config} objects: {existing}"
                    )
            # The running server caches children; external harness cleanup
            # changes child files behind its back.
            ssh_run("/etc/init.d/ezui restart")
            wait_health()
            ssh_run(
                "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c "
                + shlex.quote("from ezui.core import seen; seen.sample()")
            )
            _baseline = protected_state()
        except BaseException:
            _check_lock(release=True)
            raise
    except BaseException:
        _close_ssh_master()
        raise
    _owned_children.clear()
    _auth_mode = auth
    _active = True


def start_lab_run() -> None:
    """Main browser/integration lab: login bypass stays enabled."""
    _begin_lab_run(auth=False)


def start_auth_run() -> None:
    """Real-login browser lab: only the disposable auth E2E VM may own it."""
    _begin_lab_run(auth=True)


def sweep_test_resources() -> None:
    """Remove reserved objects only within acquired, initially empty lab ownership."""
    if not _active:
        raise RuntimeError("cleanup requires active lab ownership")
    recover_child_creations()
    if _owned_children:
        import urllib.error
        import urllib.parse
        import urllib.request

        from tests.browser.support.config import load_config

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(NoRedirect)
        base = load_config().base_url
        for child_id in sorted(_owned_children):
            request = urllib.request.Request(
                f"{base}/parental/{child_id}/delete",
                data=urllib.parse.urlencode({"csrf": "dev"}).encode(),
            )
            try:
                with opener.open(request, timeout=E2E_NETWORK_TIMEOUT_S) as response:
                    response.read()
            except urllib.error.HTTPError as exc:
                exc.read()
                if exc.code != 303:
                    raise RuntimeError(f"child cleanup failed: HTTP {exc.code}") from exc
        _owned_children.clear()
    network_sections = uci_sections("network")
    captured_vlan_devices = {
        name
        for name in owned_sections("network", network_sections)
        if _is_vlan_device(network_sections.get(name, {}))
    }
    current_sections = {"network": network_sections}
    for config in ("firewall", "dhcp", "network"):
        while True:
            sections = current_sections.get(config)
            if sections is None:
                sections = uci_sections(config)
                current_sections[config] = sections
            names = owned_cleanup_names(config, sections, captured_vlan_devices)
            if not names:
                break
            name = names[0]
            key = f"{config}.{name}"
            expected_name = str(sections[name].get("name", ""))
            script = (
                "set -eu\n"
                f'test "$(uci -q get {shlex.quote(key + ".name")} || true)" = '
                f"{shlex.quote(expected_name)}\n"
            )
            if config == "firewall":
                script += (
                    f'case "$(uci -q get {shlex.quote(key + ".src_dport")} || true)" '
                    "in 22|80|8080) exit 1;; esac\n"
                )
            script += f"uci delete {shlex.quote(key)}\nuci commit {config}"
            _pending_configs.add(config)
            ssh_run(script)
            current_sections[config] = None
    for config, service in (("firewall", "firewall"), ("dhcp", "dnsmasq"), ("network", "network")):
        if config in _pending_configs:
            ssh_run(f"uci commit {config}")
            ssh_run(f"/etc/init.d/{service} reload")
            _pending_configs.remove(config)


def _children() -> list[dict]:
    source = (
        "from ezui.core import parental; import json; "
        "parental.control.load(); "
        "print(json.dumps([{"
        "'id': kid.id, 'name': kid.name, 'mode': kid.mode, "
        "'devices': [d.model_dump() for d in kid.devices], "
        "'schedule': {day: [w.wire() for w in windows] for day, windows in kid.schedule.items()}"
        "} for kid in parental.control.children.values()]))"
    )
    return json.loads(
        ssh_run(
            "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c " + shlex.quote(source)
        ).stdout
    )


def child(child_id: str) -> dict:
    source = (
        "from ezui.core import parental; import json; "
        f"kid=parental.Child.load(parental.child_path({child_id!r})); "
        "print(json.dumps({"
        "'id': kid.id, 'name': kid.name, 'mode': kid.mode, "
        "'devices': [d.model_dump() for d in kid.devices], "
        "'schedule': {day: [w.wire() for w in windows] for day, windows in kid.schedule.items()}"
        "}))"
    )
    return json.loads(
        ssh_run(
            "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c " + shlex.quote(source)
        ).stdout
    )


def arm_child_creation(name: str, expected: dict) -> None:
    """Recover an exact unique creation even when its response is unavailable."""
    if not _active:
        raise RuntimeError("child acquisition requires active lab ownership")
    children = _children()
    if any(kid["name"] == name for kid in children):
        raise RuntimeError("refusing pre-existing child creation identity")
    if name in _child_creations:
        raise RuntimeError("child creation already armed")
    _child_creations[name] = ({kid["id"] for kid in children}, copy.deepcopy(expected))


def recover_child_creations() -> None:
    if not _child_creations:
        return
    children = _children()
    for name, (baseline, expected) in _child_creations.items():
        for kid in children:
            if kid["id"] in baseline or kid["name"] != name or kid["id"] in _owned_children:
                continue
            if any(kid.get(key) != value for key, value in expected.items()):
                raise RuntimeError("unresolved created child: expected body changed")
            own_child(kid["id"])


def own_child(child_id: str) -> None:
    if not _active or not child_id or any(c not in "0123456789abcdef" for c in child_id):
        raise ValueError("invalid owned child")
    if _baseline is None or f"/etc/ezui/profiles/{child_id}.yaml" in _baseline["files"]:
        raise ValueError("refusing baseline child ownership")
    _owned_children.add(child_id)


def finish_lab_run() -> None:
    global _active, _auth_mode
    try:
        if _inspection_required:
            raise RuntimeError("lab inspection required; cleanup/password/lock unchanged")
        if not _active:
            return
        _check_lock()
        try:
            sweep_test_resources()
            verify_protected_state()
            _child_creations.clear()
        finally:
            _check_lock()
            try:
                if _auth_mode:
                    reset_auth_root_password()
                else:
                    clear_lab_root_password()
            finally:
                _check_lock(release=True)
                _active = False
                _auth_mode = False
    finally:
        _close_ssh_master()
        _close_helper()


def clear_lab_root_password() -> None:
    """Explicit designated-lab teardown; failures must fail test command."""
    if not _active:
        raise RuntimeError("password cleanup requires active lab ownership")
    script = (
        "from ezui.config import load; from ezui.core.run import run; "
        "assert load().devel_unauth, 'refusing password clear without LAB config'; "
        "run(['passwd', '-d', 'root'])"
    )
    ssh_run("PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c " + shlex.quote(script))


def reset_auth_root_password() -> None:
    """Clear the password on the disposable auth VM; never valid elsewhere."""
    if not _active:
        raise RuntimeError("password reset requires active lab ownership")
    _require_disposable_auth_vm()
    ssh_run(_clear_root_password_script())


def reset_auth_baseline() -> None:
    """Restore empty-password, empty-session state between auth browser tests."""
    if not _active:
        raise RuntimeError("auth baseline requires active lab ownership")
    _require_disposable_auth_vm()
    ssh_run(_clear_root_password_script() + " && /etc/init.d/ezui restart")


def root_password_hash() -> str:
    """Root shadow hash for black-box checks; callers never print it."""
    return ssh_run("sed -n 's/^root:\\([^:]*\\):.*/\\1/p' /etc/shadow").stdout.strip()
