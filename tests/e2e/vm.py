"""Disposable QEMU OpenWrt VMs for browser and integration tests."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import openwrt_image as image  # noqa: E402

E2E_ROOT = REPO_ROOT / ".local" / "e2e"
TEMPLATE_ROOT = E2E_ROOT / "templates"
RUN_ROOT = E2E_ROOT / "runs"
BUNDLE = REPO_ROOT / "build" / "ezui.tar.gz"
FEED_CATALOG = REPO_ROOT / "tests" / "e2e" / "fixtures" / "feed_catalog.json"
UPGRADE_VERSION = "25.12.5"
TEMPLATE_SCHEMA = 5
TEMPLATE_DISK_BYTES = 1024 * 1024 * 1024
TEMPLATE_PACKAGES = ("conntrack", "lm-sensors", "ip-full", "kmod-veth")
LAN_IP = "192.168.1.1"
BOOT_TIMEOUT = 240
SSH_TIMEOUT = 60
PROVISION_TIMEOUT = 240


def _template_dir(version: str) -> Path:
    return TEMPLATE_ROOT / f"openwrt-{version}-x86-64"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _template_valid(directory: Path, version: str) -> bool:
    manifest_path = directory / "manifest.json"
    disk = directory / "disk.qcow2"
    key = directory / "id_ed25519"
    if not (manifest_path.is_file() and disk.is_file() and key.is_file()):
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        manifest.get("schema") == TEMPLATE_SCHEMA
        and manifest.get("version") == version
        and manifest.get("disk_sha256") == _sha256(disk)
    )


def _redirect_config(port: int) -> str:
    name = f"EZUI lab {port}"
    return (
        f"\nconfig redirect 'ezui_lab_{port}'\n"
        f"\toption name '{name}'\n"
        "\toption src 'wan'\n"
        "\toption dest 'lan'\n"
        f"\toption dest_ip '{LAN_IP}'\n"
        "\toption proto 'tcp'\n"
        f"\toption src_dport '{port}'\n"
        f"\toption dest_port '{port}'\n"
        "\toption target 'DNAT'\n"
        "\toption reflection '0'\n"
    )


def _build_template(version: str) -> Path:
    image.validate_release(version)
    TEMPLATE_ROOT.mkdir(parents=True, exist_ok=True)
    destination = _template_dir(version)
    work = Path(tempfile.mkdtemp(prefix=f"ezui-e2e-{version}-"))
    publish: Path | None = None
    old_umask = os.umask(0o022)
    try:
        key = work / "id_ed25519"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "ezui-e2e", "-f", str(key)],
            check=True,
        )
        public_key = (work / "id_ed25519.pub").read_text(encoding="utf-8").strip()

        raw = work / "disk.raw"
        image.write_image(image.download_image(version, False), raw)
        image.pad_file(raw, TEMPLATE_DISK_BYTES)
        image.grow_root_partition(raw)

        rootfs = work / "rootfs.ext4"
        tree = work / "tree"
        start, size = image.extract_rootfs(raw, rootfs)
        image.check_filesystem(rootfs, repair=True)
        image.run(["resize2fs", str(rootfs)])
        tree.mkdir()
        image.run(["debugfs", "-R", f"rdump / {tree}", str(rootfs)])
        rootfs.unlink()
        for name in ("dev", "proc", "sys"):
            path = image.tree_path(tree, name)
            if not path.is_dir() or any(path.iterdir()):
                raise SystemExit(f"template image {name} must be an empty directory")
        for path in tree.rglob("*"):
            if not (path.is_symlink() or path.is_file() or path.is_dir()):
                raise SystemExit("template image contains special files")

        dropbear_dir = image.tree_path(tree, "etc/dropbear")
        dropbear_dir.mkdir(exist_ok=True)
        authorized = image.tree_path(tree, "etc/dropbear/authorized_keys")
        authorized.write_text(public_key + "\n", encoding="utf-8")
        authorized.chmod(0o600)

        firewall = image.tree_path(tree, "etc/config/firewall")
        firewall.write_text(
            firewall.read_text(encoding="utf-8")
            + _redirect_config(22)
            + _redirect_config(80)
            + _redirect_config(8080),
            encoding="utf-8",
        )
        firewall.chmod(0o644)

        image.install_apks_in_tree(tree, version, extra_roots=TEMPLATE_PACKAGES)
        image.verify_alternatives(tree)
        with rootfs.open("xb") as output:
            output.truncate(size * 512)
        image.run(
            [
                "mkfs.ext4",
                "-F",
                "-q",
                "-O",
                image.MKFS_FEATURES,
                "-d",
                str(tree),
                "-L",
                "rootfs",
                str(rootfs),
            ]
        )
        image.check_filesystem(rootfs, repair=False)
        shutil.rmtree(tree)
        image.write_rootfs(raw, rootfs, start, size)
        rootfs.unlink()

        qcow = work / "disk.qcow2"
        subprocess.run(
            ["qemu-img", "convert", "-f", "raw", "-O", "qcow2", "-c", str(raw), str(qcow)],
            check=True,
        )
        raw.unlink()

        publish = Path(tempfile.mkdtemp(prefix=f".openwrt-{version}-", dir=TEMPLATE_ROOT))
        final_disk = publish / "disk.qcow2"
        shutil.copyfile(qcow, final_disk)
        final_disk.chmod(0o444)
        final_key = publish / "id_ed25519"
        shutil.copyfile(key, final_key)
        final_key.chmod(0o600)
        final_pub = publish / "id_ed25519.pub"
        shutil.copyfile(work / "id_ed25519.pub", final_pub)
        final_pub.chmod(0o644)
        manifest = {
            "schema": TEMPLATE_SCHEMA,
            "version": version,
            "disk_sha256": _sha256(final_disk),
            "packages": list(TEMPLATE_PACKAGES),
        }
        manifest_path = publish / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        manifest_path.chmod(0o644)
        if destination.exists():
            shutil.rmtree(destination)
        publish.rename(destination)
        publish = None
        return destination
    finally:
        os.umask(old_umask)
        shutil.rmtree(work, ignore_errors=True)
        if publish is not None:
            shutil.rmtree(publish, ignore_errors=True)


def ensure_template(version: str) -> Path:
    directory = _template_dir(version)
    if not _template_valid(directory, version):
        print(f"building OpenWrt {version} E2E template...", flush=True)
        directory = _build_template(version)
        print(f"template ready: {directory}", flush=True)
    return directory


def _prune_templates(keep: set[str]) -> None:
    if not TEMPLATE_ROOT.is_dir():
        return
    now = time.time()
    for entry in TEMPLATE_ROOT.iterdir():
        if not entry.is_dir():
            continue
        if entry.name.startswith("."):
            if now - entry.stat().st_mtime > 3600:
                shutil.rmtree(entry, ignore_errors=True)
            continue
        version = entry.name.removeprefix("openwrt-").removesuffix("-x86-64")
        if version not in keep:
            shutil.rmtree(entry, ignore_errors=True)


def ensure_templates() -> dict[str, Path]:
    latest = image.latest_version()
    image.validate_release(latest)
    versions = [latest]
    if UPGRADE_VERSION != latest:
        versions.append(UPGRADE_VERSION)
    templates = {version: ensure_template(version) for version in versions}
    _prune_templates(set(versions))
    return templates


def _boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


def _proc_start(pid: int) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return None
    _, _, rest = stat.rpartition(")")
    fields = rest.split()
    if len(fields) <= 19:
        return None
    return int(fields[19])


def _owner_alive(meta: dict[str, Any]) -> bool:
    if meta.get("boot_id") != _boot_id():
        return False
    pid = meta.get("owner_pid")
    started = meta.get("owner_start")
    if type(pid) is not int or type(started) is not int:
        return False
    return _proc_start(pid) == started


def _matching_qemu(run_dir: Path) -> list[int]:
    needle = str(run_dir).encode()
    pids = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            cmdline = (proc / "cmdline").read_bytes()
        except OSError:
            continue
        if needle in cmdline:
            pids.append(int(proc.name))
    return pids


def _terminate_process(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not Path(f"/proc/{pid}").exists():
            return
        time.sleep(0.1)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def sweep_stale_runs() -> None:
    if not RUN_ROOT.is_dir():
        return
    now = time.time()
    for entry in RUN_ROOT.iterdir():
        if not entry.is_dir():
            continue
        if entry.name.startswith("."):
            if now - entry.stat().st_mtime > 3600:
                shutil.rmtree(entry, ignore_errors=True)
            continue
        meta_path = entry / "meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if now - entry.stat().st_mtime > 3600:
                for pid in _matching_qemu(entry):
                    _terminate_process(pid)
                shutil.rmtree(entry, ignore_errors=True)
            continue
        if _owner_alive(meta):
            continue
        for pid in _matching_qemu(entry):
            _terminate_process(pid)
        shutil.rmtree(entry, ignore_errors=True)


def _free_port(host: str, *, exclude: set[int] | frozenset[int] = frozenset()) -> int:
    blocked = set(exclude)
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            port = int(sock.getsockname()[1])
        if port not in blocked:
            return port
    raise SystemExit("could not allocate a distinct TCP port for the E2E VM")


def _free_udp_port(host: str, *, exclude: set[int] | frozenset[int] = frozenset()) -> int:
    blocked = set(exclude)
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((host, 0))
            port = int(sock.getsockname()[1])
        if port not in blocked:
            return port
    raise SystemExit("could not allocate a distinct UDP port for the E2E VM")


def _loopback_address() -> str:
    for _ in range(1000):
        a, b, c = (secrets.randbelow(254) + 1 for _ in range(3))
        host = f"127.{a}.{b}.{c}"
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind((host, 8080))
        except OSError:
            continue
        return host
    raise SystemExit("could not allocate a loopback address for the E2E VM")


def _run(
    argv: list[str],
    *,
    input: bytes | None = None,
    timeout: int = 120,
    check: bool = True,
    capture: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    try:
        done = subprocess.run(
            argv,
            input=input,
            timeout=timeout,
            check=False,
            capture_output=capture,
        )
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(f"{argv[0]} timed out after {timeout}s") from exc
    if check and done.returncode != 0:
        stderr = done.stderr.decode(errors="replace") if done.stderr else ""
        stdout = done.stdout.decode(errors="replace") if done.stdout else ""
        raise SystemExit(
            f"{argv[0]} failed ({done.returncode}): {(stderr or stdout).strip()[-1000:]}"
        )
    return done


def _accel_args() -> list[str]:
    if os.access("/dev/kvm", os.R_OK | os.W_OK):
        return ["-accel", "kvm", "-cpu", "host"]
    return ["-accel", "tcg,thread=multi", "-cpu", "max"]


class E2EVM:
    def __init__(
        self,
        *,
        run_dir: Path,
        host: str,
        key: Path,
        ssh_port: int,
        http_port: int,
        qemu: subprocess.Popen[bytes],
    ) -> None:
        self.run_dir = run_dir
        self.host = host
        self.key = key
        self.ssh_port = ssh_port
        self.http_port = http_port
        self._qemu = qemu

    def ssh_argv(self, script: str) -> list[str]:
        return [
            "ssh",
            "-i",
            str(self.key),
            "-p",
            str(self.ssh_port),
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "LogLevel=ERROR",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "PreferredAuthentications=publickey",
            f"root@{self.host}",
            script,
        ]

    def ssh(self, script: str, *, timeout: int = SSH_TIMEOUT) -> bytes:
        return _run(self.ssh_argv(script), timeout=timeout).stdout or b""

    def scp_stdin(self, data: bytes, remote: str, *, timeout: int = 120) -> None:
        _run(
            self.ssh_argv(f"cat > {shlex.quote(remote)}"),
            input=data,
            timeout=timeout,
        )

    def pytest_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("EZUI_LAB_SSH_IDENTITY", None)
        env.pop("EZUI_ADMIN_PASSWORD", None)
        ssh_command = shlex.join(
            [
                "ssh",
                "-i",
                str(self.key),
                "-p",
                str(self.ssh_port),
                "-o",
                "StrictHostKeyChecking=no",
                "-o",
                "UserKnownHostsFile=/dev/null",
                "-o",
                "LogLevel=ERROR",
                "-o",
                "IdentitiesOnly=yes",
            ]
        )
        env.update(
            {
                "EZUI_ROUTER": f"root@{self.host}",
                "EZUI_BASE_URL": f"http://{self.host}:{self.http_port}",
                "EZUI_LAB_SSH_COMMAND": ssh_command,
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        return env

    def logs(self) -> str:
        parts = []
        for name in ("serial.log", "qemu.log"):
            path = self.run_dir / name
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                if text:
                    parts.append(f"--- {name} ---\n{text[-4000:]}")
        return "\n".join(parts)


def _wait_ssh(vm: E2EVM, timeout: float = BOOT_TIMEOUT) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        if vm._qemu.poll() is not None:
            raise SystemExit(f"QEMU exited before SSH was ready ({vm._qemu.returncode})")
        done = _run(
            vm.ssh_argv("true"),
            timeout=10,
            check=False,
            capture=True,
        )
        if done.returncode == 0:
            return
        last = (done.stderr or b"").decode(errors="replace").strip()
        time.sleep(0.5)
    raise SystemExit(f"timed out waiting for E2E SSH: {last}\n{vm.logs()}")


def _wait_http(host: str, port: int, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/healthz", timeout=3) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.5)
    raise SystemExit("timed out waiting for EZUI health after provisioning")


def _wait_feed_catalog(vm: E2EVM, timeout: float = 180) -> None:
    deadline = time.monotonic() + timeout
    last: object = None
    url = f"http://{vm.host}:{vm.http_port}/adblock/feeds/progress.json"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                last = json.load(response)
            if isinstance(last, dict) and (last.get("done") or last.get("error")):
                return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(1)
    raise SystemExit(f"timed out waiting for feed catalog initialization: {last!r}\n{vm.logs()}")


def _provision(vm: E2EVM) -> None:
    if not BUNDLE.is_file():
        raise SystemExit(f"missing EZUI bundle: {BUNDLE} (run make dist)")
    vm.scp_stdin(BUNDLE.read_bytes(), "/tmp/ezui.tar.gz", timeout=180)
    vm.ssh(
        "rm -rf /tmp/ezui.new && mkdir /tmp/ezui.new && "
        "tar -xzf /tmp/ezui.tar.gz -C /tmp/ezui.new && "
        "PYTHONPATH=/tmp/ezui.new:/tmp/ezui.new/site "
        "python3 -m ezui.setup install /tmp/ezui.new && "
        "/etc/init.d/ezui restart && sleep 3",
        timeout=PROVISION_TIMEOUT,
    )
    vm.scp_stdin(FEED_CATALOG.read_bytes(), "/tmp/feed_catalog.json")
    vm.ssh(
        "/etc/init.d/ezui stop >/dev/null 2>&1 || true; "
        "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site python3 -c "
        + shlex.quote(
            "from ezui import config; cfg=config.load(); "
            "cfg.devel_unauth=True; cfg.ai_descriptions=False; config.save(cfg)"
        )
        + " && cp /tmp/feed_catalog.json /etc/ezui/feed_catalog.json"
        + " && chmod 600 /etc/ezui/feed_catalog.json"
        + " && uci -q set network.lan.ipaddr='192.168.1.1'"
        + " && uci -q set network.lan.netmask='255.255.255.0'"
        + " && uci -q commit network"
        + " && /etc/init.d/network reload && sleep 2"
        + " && /etc/init.d/ezui start && sleep 2",
        timeout=60,
    )
    vm.ssh(
        "uci -q set adblock.global.adb_dns='dnsmasq' && "
        "uci -q set adblock.global.adb_fetchcmd='uclient-fetch' && "
        "uci -q delete adblock.global.adb_feed && "
        "uci add_list adblock.global.adb_feed='adguard' && "
        "uci add_list adblock.global.adb_feed='certpl' && "
        "uci commit adblock && "
        "/etc/init.d/adblock enable && "
        "/etc/init.d/lm-sensors enable && "
        "/etc/init.d/sysfsutils enable && "
        "rm -f /etc/TZ && "
        "if [ -s /tmp/TZ ]; then cp /tmp/TZ /etc/TZ; else printf 'GMT0\\n' > /etc/TZ; fi && "
        "chmod 644 /etc/TZ",
        timeout=30,
    )
    clients = REPO_ROOT / "tests" / "lab" / "lab-clients.sh"
    vm.scp_stdin(clients.read_bytes(), "/tmp/ezui-clients.sh")
    vm.ssh("sh /tmp/ezui-clients.sh", timeout=120)
    _wait_http(vm.host, vm.http_port)
    _wait_feed_catalog(vm)


@contextmanager
def run_vm(version: str | None = None) -> Iterator[E2EVM]:
    if version is None:
        version = image.latest_version()
        image.validate_release(version)
    template = ensure_template(version)
    sweep_stale_runs()
    RUN_ROOT.mkdir(parents=True, exist_ok=True)
    staging = RUN_ROOT / f".tmp-{uuid.uuid4().hex}"
    staging.mkdir(mode=0o700)
    final = RUN_ROOT / f"run-{uuid.uuid4().hex}"
    host = _loopback_address()
    ssh_port = _free_port(host, exclude={8080})
    http_port = _free_port(host, exclude={8080, ssh_port})
    meta = {
        "boot_id": _boot_id(),
        "owner_pid": os.getpid(),
        "owner_start": _proc_start(os.getpid()),
        "version": version,
        "ports": {"ssh": ssh_port, "http": http_port, "luci": 8080},
        "qemu_pid": None,
    }
    meta_path = staging / "meta.json"
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    staging.rename(final)
    run_dir = final
    meta_path = run_dir / "meta.json"
    overlay = run_dir / "disk.qcow2"
    qemu_proc: subprocess.Popen[bytes] | None = None
    qemu_log = None
    try:
        subprocess.run(
            [
                "qemu-img",
                "create",
                "-f",
                "qcow2",
                "-F",
                "qcow2",
                "-b",
                str(template / "disk.qcow2"),
                str(overlay),
            ],
            check=True,
            capture_output=True,
        )
        accel = _accel_args()
        lan_local_port = _free_udp_port("127.0.0.1")
        lan_sink_port = _free_udp_port("127.0.0.1", exclude={lan_local_port})
        argv = [
            "qemu-system-x86_64",
            "-name",
            "ezui-e2e",
            "-machine",
            "pc",
            *accel,
            "-smp",
            "2",
            "-m",
            "512",
            "-display",
            "none",
            "-monitor",
            "none",
            "-serial",
            f"file:{run_dir / 'serial.log'}",
            "-drive",
            f"file={overlay},if=virtio,format=qcow2",
            "-netdev",
            (f"socket,id=lan,udp=127.0.0.1:{lan_sink_port},localaddr=127.0.0.1:{lan_local_port}"),
            "-device",
            "virtio-net-pci,netdev=lan,mac=52:54:00:12:34:01",
            "-netdev",
            (
                f"user,id=wan,hostfwd=tcp:{host}:{ssh_port}-:22,"
                f"hostfwd=tcp:{host}:{http_port}-:80,"
                f"hostfwd=tcp:{host}:8080-:8080"
            ),
            "-device",
            "virtio-net-pci,netdev=wan,mac=52:54:00:12:34:02",
        ]
        qemu_log = (run_dir / "qemu.log").open("wb")
        qemu_proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=qemu_log,
            stderr=qemu_log,
            start_new_session=True,
        )
        meta["qemu_pid"] = qemu_proc.pid
        meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        vm = E2EVM(
            run_dir=run_dir,
            host=host,
            key=template / "id_ed25519",
            ssh_port=ssh_port,
            http_port=http_port,
            qemu=qemu_proc,
        )
        try:
            _wait_ssh(vm)
            _provision(vm)
        except BaseException:
            logs = vm.logs()
            if logs:
                print(logs, file=sys.stderr)
            raise
        yield vm
    finally:
        if qemu_proc is not None:
            if qemu_proc.poll() is None:
                qemu_proc.terminate()
                try:
                    qemu_proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    qemu_proc.kill()
                    qemu_proc.wait(timeout=5)
        if qemu_log is not None:
            qemu_log.close()
        shutil.rmtree(run_dir, ignore_errors=True)


def _run_pytest(target: str, env: dict[str, str]) -> int:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", target],
        cwd=REPO_ROOT,
        env=env,
        check=False,
    ).returncode


def run_browser() -> int:
    with run_vm() as vm:
        return _run_pytest("tests/browser", vm.pytest_env())


def run_integration() -> int:
    with run_vm() as vm:
        vm.scp_stdin((REPO_ROOT / "tests" / "lab_env.py").read_bytes(), "/tmp/ezui_lab_env.py")
        vm.scp_stdin(
            (REPO_ROOT / "tests" / "integration" / "router.py").read_bytes(),
            "/tmp/ezui_integration.py",
        )
        _run(
            vm.ssh_argv(
                "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site:/tmp python3 /tmp/ezui_integration.py"
            ),
            timeout=300,
            check=True,
            capture=False,
        )
        code = _run_pytest("tests/integration", vm.pytest_env())
    if code:
        return code
    with run_vm(UPGRADE_VERSION) as vm:
        return _run_pytest("tests/integration/test_upgrade.py", vm.pytest_env())


def boot_image_health(image_path: Path, work_dir: Path) -> dict[str, Any]:
    """Boot a raw baked image, wait for first-boot EZUI install, and read /healthz."""
    serial_path = work_dir / "serial.sock"
    qemu = subprocess.Popen(
        [
            "qemu-system-x86_64",
            "-name",
            "ezui-image-smoke",
            "-machine",
            "pc",
            *_accel_args(),
            "-smp",
            "2",
            "-m",
            "512",
            "-display",
            "none",
            "-monitor",
            "none",
            "-serial",
            f"unix:{serial_path},server=on,wait=on",
            "-drive",
            f"file={image_path},if=virtio,format=raw",
            "-netdev",
            "user,id=lan,restrict=on",
            "-device",
            "virtio-net-pci,netdev=lan,mac=52:54:00:12:34:03",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    sock: socket.socket | None = None
    try:
        deadline = time.monotonic() + 30
        while not serial_path.exists() and time.monotonic() < deadline:
            if qemu.poll() is not None:
                break
            time.sleep(0.05)
        if qemu.poll() is not None:
            error = qemu.stderr.read().decode(errors="replace") if qemu.stderr else ""
            raise SystemExit(f"QEMU exited before serial socket: {error[-1000:]}")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(str(serial_path))
        sock.settimeout(0.5)
        boot = b""
        prompt = re.compile(rb"root@[^\r\n]{1,64}:[^#\r\n]{0,64}#")
        deadline = time.monotonic() + BOOT_TIMEOUT
        while not prompt.search(boot) and time.monotonic() < deadline:
            if qemu.poll() is not None:
                break
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                sock.sendall(b"\n")
                continue
            if not chunk:
                break
            boot += chunk
        if not prompt.search(boot):
            raise SystemExit(
                f"serial shell prompt missing: {boot[-2000:].decode(errors='replace')}"
            )
        sock.sendall(
            b"dmesg -n 1\n"
            b"i=0; while [ ! -x /etc/init.d/ezui ] && [ $i -lt 120 ]; do "
            b"sleep 1; i=$((i+1)); done; echo EZUI_WAIT=$i; "
            b"i=0; h=; while [ $i -lt 60 ]; do "
            b"h=$(wget -qO- http://192.168.1.1/healthz 2>/dev/null); "
            b'[ -n "$h" ] && break; sleep 1; i=$((i+1)); done; '
            b"echo HEALTH_WAIT=$i; echo HEALTH=$h; echo HEALTH_DONE\n"
        )
        output = b""
        deadline = time.monotonic() + PROVISION_TIMEOUT
        match = None
        while time.monotonic() < deadline:
            if qemu.poll() is not None:
                break
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                break
            output += chunk
            match = re.search(rb"HEALTH=(\{[^\r\n]*\})", output)
            if match and b"HEALTH_DONE" in output:
                break
        if not match:
            raise SystemExit(
                f"image health output missing: {output[-2000:].decode(errors='replace')}"
            )
        return json.loads(match.group(1))
    finally:
        if sock is not None:
            sock.close()
        if qemu.poll() is None:
            qemu.terminate()
            try:
                qemu.wait(timeout=10)
            except subprocess.TimeoutExpired:
                qemu.kill()
                qemu.wait(timeout=5)
        if qemu.stderr is not None:
            qemu.stderr.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EZUI disposable QEMU E2E VMs")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("vm", help="build or refresh E2E OpenWrt templates")
    sub.add_parser("browser", help="run tests/browser against a fresh QEMU VM")
    sub.add_parser("integration", help="run tests/integration against a fresh QEMU VM")
    args = parser.parse_args(argv)
    if args.command == "vm":
        ensure_templates()
        sweep_stale_runs()
        return 0
    if args.command == "browser":
        return run_browser()
    if args.command == "integration":
        return run_integration()
    raise AssertionError(args.command)


if __name__ == "__main__":
    raise SystemExit(main())
