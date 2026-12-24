"""Disposable QEMU OpenWrt VMs for browser and integration tests."""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import openwrt_image as image  # noqa: E402
from tests.e2e import helper_client, helper_server  # noqa: E402
from tests.timeouts import (  # noqa: E402
    E2E_NETWORK_TIMEOUT_S,
    E2E_SERVICE_TIMEOUT_S,
    E2E_VM_TIMEOUT_S,
)

TMP_E2E_ROOT = Path("/tmp/ezui-e2e")
TEMPLATE_ROOT = TMP_E2E_ROOT / "templates"
RUN_ROOT = TMP_E2E_ROOT / "runs"
SLOT_ROOT = TMP_E2E_ROOT / "slots"
BUILD_ROOT = TMP_E2E_ROOT / "builds"
TEMPLATE_LOCK = TMP_E2E_ROOT / "locks" / "template-build.lock"
WAIT_HEARTBEAT = 10.0
MAX_VMS = 5
MAIN_SHARDS = 3
BUNDLE = REPO_ROOT / "build" / "ezui.tar.gz"
FEED_CATALOG = REPO_ROOT / "tests" / "e2e" / "fixtures" / "feed_catalog.json"
UPGRADE_VERSION = "25.12.5"
TEMPLATE_SCHEMA = 5
TEMPLATE_DISK_BYTES = 1024 * 1024 * 1024
TEMPLATE_PACKAGES = ("conntrack", "lm-sensors", "ip-full", "kmod-veth")
LAN_IP = "192.168.1.1"
HELPER_PORT = helper_server.PORT
HELPER_REMOTE = "/tmp/e2e-helper.py"
BOOT_TIMEOUT = E2E_VM_TIMEOUT_S
SSH_TIMEOUT = E2E_NETWORK_TIMEOUT_S
PROVISION_TIMEOUT = E2E_VM_TIMEOUT_S


@dataclass(frozen=True)
class VMProfile:
    """E2E router behavior: the main lab bypasses login, auth exercises it."""

    name: str
    devel_unauth: bool


PROFILES = {
    "main": VMProfile("main", devel_unauth=True),
    "auth": VMProfile("auth", devel_unauth=False),
}
DEFAULT_PROFILE = "main"


def _profile(name: str) -> VMProfile:
    try:
        return PROFILES[name]
    except KeyError:
        raise SystemExit(f"unknown E2E VM profile: {name}") from None


@dataclass(frozen=True)
class BrowserSuite:
    """One browser process and the pytest target it owns."""

    profile: str
    target: str
    ignore: tuple[str, ...] = ()
    shard: str = ""

    @property
    def label(self) -> str:
        if not self.shard:
            return self.profile
        return f"{self.profile}-{self.shard.split('/', 1)[0]}"


def _browser_suites(main_shards: int = MAIN_SHARDS) -> tuple[BrowserSuite, ...]:
    if not 1 <= main_shards <= MAX_VMS - 1:
        raise SystemExit(f"main browser shards must be between 1 and {MAX_VMS - 1}")
    suites = []
    for index in range(main_shards):
        shard = f"{index + 1}/{main_shards}" if main_shards > 1 else ""
        suites.append(BrowserSuite("main", "tests/browser", ("tests/browser/auth",), shard=shard))
    suites.append(BrowserSuite("auth", "tests/browser/auth"))
    return tuple(suites)


def _suite_argv(suite: BrowserSuite, host: str) -> list[str]:
    argv = [
        sys.executable,
        "-m",
        "tests.e2e.vm",
        "browser-suite",
        "--profile",
        suite.profile,
        "--host",
        host,
        "--target",
        suite.target,
    ]
    for path in suite.ignore:
        argv += ["--ignore", path]
    if suite.shard:
        argv += ["--shard", suite.shard]
    return argv


def _ensure_temp_root() -> Path:
    """Create/validate the private shared temp root (0700, owned by current uid)."""
    root = TMP_E2E_ROOT
    try:
        info = root.lstat()
    except FileNotFoundError:
        root.parent.mkdir(parents=True, exist_ok=True)
        try:
            root.mkdir(mode=0o700)
        except FileExistsError:
            pass
        info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise SystemExit(f"unsafe shared E2E temp root: {root}")
    if stat.S_IMODE(info.st_mode) & 0o077:
        os.chmod(root, 0o700)
    return root


def _template_recipe() -> str:
    digest = hashlib.sha256()
    digest.update(
        json.dumps(
            {
                "schema": TEMPLATE_SCHEMA,
                "packages": list(TEMPLATE_PACKAGES),
                "lan_ip": LAN_IP,
                "disk_bytes": TEMPLATE_DISK_BYTES,
                "redirects": [_redirect_config(port) for port in (22, 80, 8080)],
            },
            sort_keys=True,
        ).encode()
    )
    digest.update(Path(image.__file__).read_bytes())
    return digest.hexdigest()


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
        and manifest.get("packages") == list(TEMPLATE_PACKAGES)
        and manifest.get("recipe") == _template_recipe()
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
    BUILD_ROOT.mkdir(parents=True, exist_ok=True)
    destination = _template_dir(version)
    work = Path(tempfile.mkdtemp(prefix=f"ezui-e2e-{version}-", dir=BUILD_ROOT))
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
            "recipe": _template_recipe(),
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


def _prune_build_scratch(now: float | None = None) -> None:
    now = time.time() if now is None else now
    for root, hidden_only in ((BUILD_ROOT, False), (TEMPLATE_ROOT, True)):
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            if not entry.is_dir() or (hidden_only and not entry.name.startswith(".")):
                continue
            if now - entry.stat().st_mtime > 3600:
                shutil.rmtree(entry, ignore_errors=True)


def ensure_template(version: str) -> Path:
    _ensure_temp_root()
    directory = _template_dir(version)
    if _template_valid(directory, version):
        return directory
    TEMPLATE_ROOT.mkdir(parents=True, exist_ok=True)
    TEMPLATE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with TEMPLATE_LOCK.open("a+", encoding="utf-8") as lock:
        _acquire_flock(lock, "template build lock")
        _prune_build_scratch()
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


def _acquire_flock(
    handle: IO[str],
    label: str,
    *,
    timeout: float | None = None,
    timeout_message: str | None = None,
) -> None:
    """Acquire a blocking flock, logging wait state once plus periodic heartbeat."""
    started = time.monotonic()
    deadline = None if timeout is None else started + timeout
    waiting = False
    next_heartbeat = started
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            now = time.monotonic()
            if not waiting:
                print(f"waiting for {label}...", file=sys.stderr, flush=True)
                waiting = True
                next_heartbeat = now + WAIT_HEARTBEAT
            elif now >= next_heartbeat:
                print(
                    f"still waiting for {label} after {now - started:.0f}s",
                    file=sys.stderr,
                    flush=True,
                )
                next_heartbeat = now + WAIT_HEARTBEAT
            if deadline is not None and now >= deadline:
                raise SystemExit(timeout_message or f"timed out waiting for {label}")
            time.sleep(0.2)
            continue
        if waiting:
            print(
                f"acquired {label} after {time.monotonic() - started:.1f}s",
                file=sys.stderr,
                flush=True,
            )
        return


def _set_pdeathsig() -> None:
    """Linux: SIGKILL this child if the parent Python process dies."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(1, int(signal.SIGKILL))
    except (AttributeError, OSError):
        pass


def _acquire_vm_slot(timeout: float | None = None) -> IO[str]:
    """Acquire one shared VM slot using a filesystem flock (no server)."""
    _ensure_temp_root()
    SLOT_ROOT.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    deadline = None if timeout is None else started + timeout
    waiting = False
    next_heartbeat = started
    while True:
        for index in range(MAX_VMS):
            path = SLOT_ROOT / f"slot-{index}.lock"
            handle = path.open("a+", encoding="utf-8")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                continue
            handle.seek(0)
            handle.truncate()
            handle.write(f"{os.getpid()}\n")
            handle.flush()
            if waiting:
                print(
                    f"acquired E2E VM slot {index} after {time.monotonic() - started:.1f}s",
                    file=sys.stderr,
                    flush=True,
                )
            return handle
        now = time.monotonic()
        if not waiting:
            print(
                f"waiting for E2E VM slot (all {MAX_VMS} slots busy)...",
                file=sys.stderr,
                flush=True,
            )
            waiting = True
            next_heartbeat = now + WAIT_HEARTBEAT
        elif now >= next_heartbeat:
            print(
                f"still waiting for E2E VM slot after {now - started:.0f}s "
                f"(all {MAX_VMS} slots busy)",
                file=sys.stderr,
                flush=True,
            )
            next_heartbeat = now + WAIT_HEARTBEAT
        if deadline is not None and now >= deadline:
            raise SystemExit(f"timed out waiting for a free E2E VM slot (max {MAX_VMS})")
        time.sleep(0.2)


def _release_vm_slot(handle: IO[str] | None) -> None:
    if handle is None:
        return
    try:
        handle.seek(0)
        handle.truncate()
        handle.flush()
    except OSError:
        pass
    try:
        handle.close()
    except OSError:
        pass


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


BROWSER_MARKER_PREFIX = "--ezui-e2e-browser="
PR_SET_CHILD_SUBREAPER = 36


def _become_child_subreaper() -> None:
    """Reap orphaned Chromium helpers instead of leaving them to non-reaping PID 1."""
    try:
        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    except (AttributeError, OSError):
        pass


def _reap_exited_children() -> None:
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except (ChildProcessError, OSError):
            return
        if pid == 0:
            return


def new_browser_marker(tag: str) -> str:
    """Return a unique marker carried in Chromium's command line."""
    return f"{tag}:{uuid.uuid4().hex}"


def browser_marker_arg(marker: str) -> str:
    return f"{BROWSER_MARKER_PREFIX}{marker}"


def browser_process_groups(
    marker_prefixes: tuple[str, ...], *, proc_root: Path = Path("/proc")
) -> list[int]:
    """Process groups whose Chromium command line carries a matching marker."""
    needles = [f"{BROWSER_MARKER_PREFIX}{prefix}".encode() for prefix in marker_prefixes]
    if not needles:
        return []
    own_group = os.getpgrp()
    groups: set[int] = set()
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not raw or not any(needle in raw for needle in needles):
            continue
        try:
            stat = (entry / "stat").read_text(encoding="utf-8")
            rest = stat.rsplit(")", 1)[1].split()
            state, group = rest[0], int(rest[2])
        except (OSError, ValueError, IndexError):
            continue
        if state != "Z" and group > 1 and group != own_group:
            groups.add(group)
    return sorted(groups)


def _live_group_pids(pgid: int, *, proc_root: Path = Path("/proc")) -> list[int]:
    pids: list[int] = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return pids
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="utf-8")
            rest = stat.rsplit(")", 1)[1].split()
            state, group = rest[0], int(rest[2])
        except (OSError, ValueError, IndexError):
            continue
        if state != "Z" and group == pgid:
            pids.append(int(entry.name))
    return pids


def _signal_process_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except (OSError, ProcessLookupError):
        pass


def terminate_browser_groups(pgids: list[int], *, timeout: float = 2.0) -> None:
    """Terminate Chromium process groups, escalating to SIGKILL if needed."""
    own_group = os.getpgrp()
    targets = {pgid for pgid in pgids if pgid > 1 and pgid != own_group}
    if not targets:
        return
    for pgid in sorted(targets):
        _signal_process_group(pgid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while targets and time.monotonic() < deadline:
        targets = {pgid for pgid in targets if _live_group_pids(pgid)}
        if not targets:
            return
        time.sleep(0.05)
    for pgid in sorted(targets):
        if _live_group_pids(pgid):
            _signal_process_group(pgid, signal.SIGKILL)
    kill_deadline = time.monotonic() + 1.0
    while targets and time.monotonic() < kill_deadline:
        targets = {pgid for pgid in targets if _live_group_pids(pgid)}
        if not targets:
            return
        time.sleep(0.05)


def terminate_browser_processes(marker_prefixes: tuple[str, ...], *, timeout: float = 2.0) -> None:
    """Terminate Chromium trees carrying a marker from a timed-out/leaked suite."""
    terminate_browser_groups(browser_process_groups(marker_prefixes), timeout=timeout)


def _terminate_process(pid: int, needle: bytes | None = None) -> None:
    if needle is not None:
        try:
            if needle not in Path(f"/proc/{pid}/cmdline").read_bytes():
                return
        except OSError:
            return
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


def _remove_stale_run(entry: Path) -> None:
    needle = str(entry).encode()
    for pid in _matching_qemu(entry):
        _terminate_process(pid, needle)
    shutil.rmtree(entry, ignore_errors=True)


def sweep_stale_runs() -> None:
    """Reap dead-owner runs from the shared temp registry without a daemon."""
    if not RUN_ROOT.is_dir():
        return
    now = time.time()
    for entry in list(RUN_ROOT.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name.startswith("."):
            if now - entry.stat().st_mtime > 3600:
                _remove_stale_run(entry)
            continue
        lock_path = entry / ".lock"
        if lock_path.exists():
            try:
                handle = lock_path.open("a+", encoding="utf-8")
            except OSError:
                continue
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.close()
                continue
            # Close before rmtree: fuse-backed worktrees cannot remove directories
            # while a deleted file still has an open handle.
            handle.close()
            _remove_stale_run(entry)
            continue
        meta_path = entry / "meta.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if now - entry.stat().st_mtime > 3600:
                _remove_stale_run(entry)
            continue
        if _owner_alive(meta):
            continue
        _remove_stale_run(entry)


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


def _check_loopback_host(host: str) -> str:
    try:
        address = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        raise SystemExit(f"E2E VM host must be an IPv4 loopback address: {host!r}") from None
    if not address.is_loopback:
        raise SystemExit(f"E2E VM host must be a loopback address: {host}")
    return host


def _loopback_address(*, exclude: set[str] | frozenset[str] = frozenset()) -> str:
    for _ in range(1000):
        a, b, c = (secrets.randbelow(254) + 1 for _ in range(3))
        host = f"127.{a}.{b}.{c}"
        if host in exclude:
            continue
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
    timeout: float = E2E_NETWORK_TIMEOUT_S,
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
        helper_port: int,
        helper: bool = False,
        qemu: subprocess.Popen[bytes],
    ) -> None:
        self.run_dir = run_dir
        self.host = host
        self.key = key
        self.ssh_port = ssh_port
        self.http_port = http_port
        self.helper_port = helper_port
        self.helper = helper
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

    def ssh(self, script: str, *, timeout: float = SSH_TIMEOUT) -> bytes:
        return _run(self.ssh_argv(script), timeout=timeout).stdout or b""

    def scp_stdin(self, data: bytes, remote: str, *, timeout: float = E2E_VM_TIMEOUT_S) -> None:
        _run(
            self.ssh_argv(f"cat > {shlex.quote(remote)}"),
            input=data,
            timeout=timeout,
        )

    def pytest_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env.pop("EZUI_LAB_SSH_IDENTITY", None)
        env.pop("EZUI_ADMIN_PASSWORD", None)
        # The auth marker is set only by the runner that owns the auth profile VM.
        env.pop("EZUI_E2E_MODE", None)
        env.pop("EZUI_E2E_SHARD", None)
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
        if self.helper:
            env[helper_client.ENV_ENABLE] = "1"
            env[helper_client.ENV_URL] = f"http://{self.host}:{self.helper_port}"
        else:
            env.pop(helper_client.ENV_ENABLE, None)
            env.pop(helper_client.ENV_URL, None)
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


def _wait_http(host: str, port: int, timeout: float = E2E_NETWORK_TIMEOUT_S) -> None:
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


def _start_helper(vm: E2EVM) -> None:
    """Start the read-only helper inside a disposable browser VM."""
    vm.scp_stdin(Path(__file__).with_name("helper_server.py").read_bytes(), HELPER_REMOTE)
    vm.ssh(
        "uci -q delete firewall.ezui_lab_8099 2>/dev/null || true; "
        "uci set firewall.ezui_lab_8099=redirect; "
        "uci set firewall.ezui_lab_8099.name='EZUI lab 8099'; "
        "uci set firewall.ezui_lab_8099.src='wan'; "
        "uci set firewall.ezui_lab_8099.dest='lan'; "
        f"uci set firewall.ezui_lab_8099.dest_ip='{LAN_IP}'; "
        "uci set firewall.ezui_lab_8099.proto='tcp'; "
        f"uci set firewall.ezui_lab_8099.src_dport='{HELPER_PORT}'; "
        f"uci set firewall.ezui_lab_8099.dest_port='{HELPER_PORT}'; "
        "uci set firewall.ezui_lab_8099.target='DNAT'; "
        "uci set firewall.ezui_lab_8099.reflection='0'; "
        "uci commit firewall; /etc/init.d/firewall reload; "
        f"python3 {shlex.quote(HELPER_REMOTE)} --address {LAN_IP} "
        ">/tmp/e2e-helper.log 2>&1 </dev/null &"
    )


def _wait_helper(host: str, port: int, timeout: float = E2E_NETWORK_TIMEOUT_S) -> None:
    """Wait for the read-only browser helper health endpoint."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=3) as response:
                if response.status == 200 and json.load(response).get("ok"):
                    return
        except (OSError, ValueError, urllib.error.URLError):
            pass
        time.sleep(0.5)
    raise SystemExit("timed out waiting for the E2E read helper")


def _wait_adblock_started(vm: E2EVM, timeout: float = E2E_SERVICE_TIMEOUT_S) -> None:
    """Wait for adblock enabled runtime and its worker process to finish."""
    attempts = max(1, int(timeout))
    vm.ssh(
        f'i=0; while [ "$i" -lt {attempts} ]; do '
        'if grep -Eq \'"adblock_status"[[:space:]]*:[[:space:]]*"enabled"\' '
        "/var/run/adblock/adblock.runtime.json 2>/dev/null; then "
        'pid="$(cat /var/run/adblock/adblock.pid 2>/dev/null || true)"; '
        'if [ -z "$pid" ] || [ ! -r "/proc/$pid/cmdline" ]; then exit 0; fi; '
        'if ! tr "\\000" " " < "/proc/$pid/cmdline" | grep -q adblock; then exit 0; fi; '
        "fi; sleep 1; i=$((i+1)); done; "
        "/etc/init.d/adblock status 2>&1 | head -12; exit 1",
        timeout=timeout,
    )


def _wait_feed_catalog(vm: E2EVM, timeout: float = E2E_SERVICE_TIMEOUT_S) -> None:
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


def _password_baseline(profile: VMProfile) -> str:
    """Shell fragment: the auth profile starts at first-run setup, main keeps its state."""
    if profile.devel_unauth:
        return ""
    return (
        " && hash=$(sed -n 's/^root:\\([^:]*\\):.*/\\1/p' /etc/shadow)"
        ' && { [ -z "$hash" ] || passwd -d root; }'
    )


def _provision(vm: E2EVM, profile: VMProfile) -> None:
    if not BUNDLE.is_file():
        raise SystemExit(f"missing EZUI bundle: {BUNDLE} (run make dist)")
    vm.scp_stdin(BUNDLE.read_bytes(), "/tmp/ezui.tar.gz", timeout=E2E_VM_TIMEOUT_S)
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
            f"cfg.devel_unauth={profile.devel_unauth!r}; "
            "cfg.ai_descriptions=False; config.save(cfg)"
        )
        + " && cp /tmp/feed_catalog.json /etc/ezui/feed_catalog.json"
        + " && chmod 600 /etc/ezui/feed_catalog.json"
        + " && uci -q set network.lan.ipaddr='192.168.1.1'"
        + " && uci -q set network.lan.netmask='255.255.255.0'"
        + " && uci -q commit network"
        + " && /etc/init.d/network reload && sleep 2"
        + _password_baseline(profile)
        + " && /etc/init.d/ezui start && sleep 2",
        timeout=E2E_VM_TIMEOUT_S,
    )
    vm.ssh(
        "uci -q set adblock.global.adb_dns='dnsmasq' && "
        "uci -q set adblock.global.adb_fetchcmd='uclient-fetch' && "
        "uci -q delete adblock.global.adb_feed && "
        "uci add_list adblock.global.adb_feed='adguard' && "
        "uci add_list adblock.global.adb_feed='certpl' && "
        "uci commit adblock && "
        "/etc/init.d/adblock enable && "
        "/etc/init.d/adblock start && "
        "/etc/init.d/lm-sensors enable && "
        "/etc/init.d/sysfsutils enable && "
        "rm -f /etc/TZ && "
        "if [ -s /tmp/TZ ]; then cp /tmp/TZ /etc/TZ; else printf 'GMT0\\n' > /etc/TZ; fi && "
        "chmod 644 /etc/TZ",
        timeout=E2E_VM_TIMEOUT_S,
    )
    clients = REPO_ROOT / "tests" / "lab" / "lab-clients.sh"
    vm.scp_stdin(clients.read_bytes(), "/tmp/ezui-clients.sh")
    vm.ssh(
        f"E2E_NETWORK_TIMEOUT={E2E_NETWORK_TIMEOUT_S} sh /tmp/ezui-clients.sh",
        timeout=E2E_VM_TIMEOUT_S,
    )
    _wait_http(vm.host, vm.http_port)
    if profile.devel_unauth:
        _wait_adblock_started(vm)
        # Feed progress needs an admin session; the auth profile has none before setup.
        _wait_feed_catalog(vm)


@contextmanager
def run_vm(
    version: str | None = None,
    *,
    profile: str = DEFAULT_PROFILE,
    host: str | None = None,
    helper: bool = False,
) -> Iterator[E2EVM]:
    if version is None:
        version = image.latest_version()
        image.validate_release(version)
    vm_profile = _profile(profile)
    _ensure_temp_root()
    slot = _acquire_vm_slot()
    staging: Path | None = None
    run_dir: Path | None = None
    lock_handle: IO[str] | None = None
    qemu_proc: subprocess.Popen[bytes] | None = None
    qemu_log = None
    try:
        template = ensure_template(version)
        sweep_stale_runs()
        RUN_ROOT.mkdir(parents=True, exist_ok=True)
        staging = RUN_ROOT / f".tmp-{uuid.uuid4().hex}"
        staging.mkdir(mode=0o700)
        final = RUN_ROOT / f"run-{uuid.uuid4().hex}"
        host = _check_loopback_host(host) if host is not None else _loopback_address()
        ssh_port = _free_port(host, exclude={8080})
        http_port = _free_port(host, exclude={8080, ssh_port})
        helper_port = _free_port(host, exclude={8080, ssh_port, http_port}) if helper else 0
        lock_handle = (staging / ".lock").open("a+", encoding="utf-8")
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_handle.write(f"{os.getpid()}\n")
        lock_handle.flush()
        meta = {
            "boot_id": _boot_id(),
            "owner_pid": os.getpid(),
            "owner_start": _proc_start(os.getpid()),
            "repo": str(REPO_ROOT),
            "version": version,
            "profile": vm_profile.name,
            "ports": {
                "ssh": ssh_port,
                "http": http_port,
                "luci": 8080,
                **({"helper": helper_port} if helper else {}),
            },
            "qemu_pid": None,
        }
        meta_path = staging / "meta.json"
        meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        staging.rename(final)
        run_dir = final
        staging = None
        meta_path = run_dir / "meta.json"
        overlay = run_dir / "disk.qcow2"
        base_disk = run_dir / "base.qcow2"
        try:
            os.link(template / "disk.qcow2", base_disk)
        except OSError:
            shutil.copyfile(template / "disk.qcow2", base_disk)
        run_key = run_dir / "id_ed25519"
        shutil.copyfile(template / "id_ed25519", run_key)
        run_key.chmod(0o600)
        subprocess.run(
            [
                "qemu-img",
                "create",
                "-f",
                "qcow2",
                "-F",
                "qcow2",
                "-b",
                str(base_disk),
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
                + (f",hostfwd=tcp:{host}:{helper_port}-:{HELPER_PORT}" if helper else "")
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
            preexec_fn=_set_pdeathsig,
        )
        meta["qemu_pid"] = qemu_proc.pid
        meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        vm = E2EVM(
            run_dir=run_dir,
            host=host,
            key=run_key,
            ssh_port=ssh_port,
            http_port=http_port,
            helper_port=helper_port,
            helper=helper,
            qemu=qemu_proc,
        )
        try:
            _wait_ssh(vm)
            _provision(vm, vm_profile)
            if helper:
                _start_helper(vm)
                _wait_helper(vm.host, vm.helper_port)
        except BaseException:
            logs = vm.logs()
            if logs:
                print(logs, file=sys.stderr)
            raise
        yield vm
    finally:
        try:
            if qemu_proc is not None:
                if qemu_proc.poll() is None:
                    qemu_proc.terminate()
                    try:
                        qemu_proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        qemu_proc.kill()
                        try:
                            qemu_proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
            if qemu_log is not None:
                qemu_log.close()
            if lock_handle is not None:
                try:
                    lock_handle.close()
                except OSError:
                    pass
            target_dir = run_dir if run_dir is not None else staging
            if target_dir is not None and target_dir.exists():
                shutil.rmtree(target_dir)
        finally:
            _release_vm_slot(slot)


def _run_pytest(targets: list[str], env: dict[str, str]) -> int:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets],
        cwd=REPO_ROOT,
        env=env,
        check=False,
        preexec_fn=_set_pdeathsig,
    ).returncode


@contextmanager
def _cleanup_on_signals():
    """Turn termination signals into KeyboardInterrupt so cleanup finally blocks run."""
    previous = {}

    def terminate(signum, _frame):
        raise KeyboardInterrupt(f"E2E runner interrupted by signal {signum}")

    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        try:
            previous[signum] = signal.getsignal(signum)
            signal.signal(signum, terminate)
        except (OSError, ValueError):
            pass
    try:
        yield
    finally:
        for signum, handler in previous.items():
            try:
                signal.signal(signum, handler)
            except (OSError, ValueError):
                pass


def run_browser_suite(
    profile: str,
    host: str | None,
    target: str,
    ignore: list[str],
    shard: str = "",
) -> int:
    """Own one browser VM and run one selected suite against it."""
    _become_child_subreaper()
    try:
        with _cleanup_on_signals(), run_vm(profile=profile, host=host, helper=True) as vm:
            env = vm.pytest_env()
            tag = env.setdefault(
                "EZUI_E2E_BROWSER_TAG",
                f"{profile}@{getattr(vm, 'host', host or 'local')}:{getattr(vm, 'http_port', 0)}",
            )
            if profile == "auth":
                # Only this runner, after booting the disposable auth VM, sets the marker.
                env["EZUI_E2E_MODE"] = "auth"
            if shard:
                env["EZUI_E2E_SHARD"] = shard
            try:
                return _run_pytest([target, *(f"--ignore={path}" for path in ignore)], env)
            finally:
                terminate_browser_processes((f"{tag}:",))
    finally:
        _reap_exited_children()


_LIVE_STATUS_MARKERS = (
    "waiting for E2E VM slot",
    "still waiting for E2E VM slot",
    "waiting for template build lock",
    "still waiting for template build lock",
    "acquired E2E VM slot",
    "acquired template build lock",
    "building OpenWrt ",
    "template ready:",
)


def _tail_status_lines(
    label: str,
    log_path: Path,
    state: dict[str, Any],
) -> None:
    try:
        with log_path.open("rb") as source:
            source.seek(state["offset"])
            data = source.read()
    except OSError:
        return
    if not data:
        return
    state["offset"] += len(data)
    text = state["partial"] + data.decode("utf-8", errors="replace")
    lines = text.split("\n")
    state["partial"] = lines.pop()
    for line in lines:
        if line.lstrip().startswith(_LIVE_STATUS_MARKERS):
            print(f"[{label}] {line}", flush=True)


def run_browser(shards: int = MAIN_SHARDS) -> int:
    """Run sharded main suites and auth on independent disposable VMs."""
    with _cleanup_on_signals():
        return _run_browser(shards)


def _run_browser(shards: int = MAIN_SHARDS) -> int:
    _become_child_subreaper()
    suites = _browser_suites(shards)
    # Validate the shared template once so children never build it concurrently.
    ensure_template(image.latest_version())
    hosts: list[str] = []
    for _ in suites:
        hosts.append(_loopback_address(exclude=set(hosts)))
    logs_dir = Path(tempfile.mkdtemp(prefix="ezui-browser-"))
    runs: list[tuple[str, subprocess.Popen[bytes], IO[bytes], Path]] = []
    browser_tags: dict[str, str] = {}
    try:
        try:
            for suite, host in zip(suites, hosts):
                log_path = logs_dir / f"{suite.label}.log"
                log_file = log_path.open("wb")
                tag = f"{suite.label}@{host}"
                suite_env = os.environ.copy()
                suite_env["EZUI_E2E_BROWSER_TAG"] = tag
                try:
                    process = subprocess.Popen(
                        _suite_argv(suite, host),
                        cwd=REPO_ROOT,
                        env=suite_env,
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                        preexec_fn=_set_pdeathsig,
                    )
                except BaseException:
                    log_file.close()
                    raise
                browser_tags[suite.label] = tag
                runs.append((suite.label, process, log_file, log_path))
            status_state = {label: {"offset": 0, "partial": ""} for label, _, _, _ in runs}
            while any(process.poll() is None for _, process, _, _ in runs):
                for label, _, _, log_path in runs:
                    _tail_status_lines(label, log_path, status_state[label])
                time.sleep(0.1)
            for label, _, _, log_path in runs:
                _tail_status_lines(label, log_path, status_state[label])
            codes = [(label, process.wait()) for label, process, _, _ in runs]
        finally:
            browser_prefixes = tuple(f"{tag}:" for tag in browser_tags.values())
            browser_groups = browser_process_groups(browser_prefixes)
            for _, process, _, _ in runs:
                if process.poll() is None:
                    # Signal the child's process group so pytest stops; SIGTERM is
                    # explicitly handled even when inherited SIGINT is ignored.
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
            for _, _, log_file, _ in runs:
                log_file.close()
            # Chromium launches in its own session, so signaling the pytest group
            # alone leaves browser trees behind on failure or cancellation.
            terminate_browser_groups(browser_groups)
            terminate_browser_processes(browser_prefixes)
        for label, code in codes:
            log_path = next(path for name, _, _, path in runs if name == label)
            outcome = "passed" if code == 0 else f"FAILED (exit {code})"
            print(f"\n===== browser suite {label}: {outcome} =====", flush=True)
            print(log_path.read_text(encoding="utf-8", errors="replace"), flush=True)
        return 0 if all(code == 0 for _, code in codes) else 1
    finally:
        shutil.rmtree(logs_dir, ignore_errors=True)
        _reap_exited_children()


def run_integration() -> int:
    with run_vm() as vm:
        vm.scp_stdin((REPO_ROOT / "tests" / "lab_env.py").read_bytes(), "/tmp/ezui_lab_env.py")
        vm.scp_stdin(
            (REPO_ROOT / "tests" / "integration" / "router.py").read_bytes(),
            "/tmp/ezui_integration.py",
        )
        _run(
            vm.ssh_argv(
                f"E2E_NETWORK_TIMEOUT={E2E_NETWORK_TIMEOUT_S} "
                f"E2E_SERVICE_TIMEOUT={E2E_SERVICE_TIMEOUT_S} "
                "PYTHONPATH=/usr/lib/ezui:/usr/lib/ezui/site:/tmp "
                "python3 /tmp/ezui_integration.py"
            ),
            timeout=E2E_SERVICE_TIMEOUT_S * 3,
            check=True,
            capture=False,
        )
        code = _run_pytest(["tests/integration"], vm.pytest_env())
    if code:
        return code
    with run_vm(UPGRADE_VERSION) as vm:
        return _run_pytest(["tests/integration/test_upgrade.py"], vm.pytest_env())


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
    browser_parser = sub.add_parser(
        "browser", help="run the main and auth browser suites on QEMU VMs"
    )
    browser_parser.add_argument(
        "--shards", type=int, default=MAIN_SHARDS, help="parallel main-suite VM shards"
    )
    sub.add_parser("integration", help="run tests/integration against a fresh QEMU VM")
    suite = sub.add_parser("browser-suite", help="run one selected browser suite on its own VM")
    suite.add_argument("--profile", choices=tuple(PROFILES), required=True)
    suite.add_argument("--host")
    suite.add_argument("--target", required=True)
    suite.add_argument("--ignore", action="append", default=[])
    suite.add_argument("--shard", default="")
    args = parser.parse_args(argv)
    if args.command == "vm":
        ensure_templates()
        sweep_stale_runs()
        return 0
    if args.command == "browser":
        return run_browser(args.shards)
    if args.command == "browser-suite":
        return run_browser_suite(args.profile, args.host, args.target, args.ignore, args.shard)
    if args.command == "integration":
        return run_integration()
    raise AssertionError(args.command)


if __name__ == "__main__":
    raise SystemExit(main())
