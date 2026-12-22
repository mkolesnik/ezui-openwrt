"""Integration harness for the offline live installer script.

Runs the real shell script in an isolated chroot with fake block tools so no
host disk is ever opened or modified. Runs only with EZUI_DISK_TESTS=1.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("EZUI_DISK_TESTS") != "1",
    reason="disk image tests require EZUI_DISK_TESTS=1",
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "install_live.sh"
VERSION = "25.12.6"
BIOS_IMAGE = f"ezui-{VERSION}-x86-64-bios.img.gz"
UEFI_IMAGE = f"ezui-{VERSION}-x86-64-uefi.img.gz"


def _copy_binary(root: Path, source: str, name: str) -> None:
    resolved = Path(shutil.which(source) or source).resolve()
    target = root / "bin" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(resolved, target)
    ldd = subprocess.run(["ldd", str(resolved)], capture_output=True, text=True, check=False)
    for line in ldd.stdout.splitlines():
        match = re.search(r"(/[^\s]+)", line)
        if not match:
            continue
        library = Path(match[1])
        destination = root / library.relative_to("/")
        if destination.exists() or not library.exists():
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(library, destination)


def _write_tool(root: Path, name: str, body: str) -> None:
    path = root / "bin" / name
    path.write_text("#!/bin/sh\nset -eu\n" + body, encoding="utf-8")
    path.chmod(0o755)


def _lsblk_row(
    name: str,
    *,
    kind: str,
    size: int,
    path: str | None = None,
    transport: str = "",
    model: str = "",
    mounted: str = "",
    parent: str = "",
    ro: str = "0",
    log_sec: str = "512",
    label: str = "",
    uuid: str = "",
    majmin: str = "8:0",
) -> str:
    fields = {
        "NAME": name,
        "KNAME": name,
        "PATH": path or f"/dev/{name}",
        "TYPE": kind,
        "SIZE": str(size),
        "TRAN": transport,
        "MODEL": model,
        "MOUNTPOINTS": mounted,
        "RO": ro,
        "PKNAME": parent,
        "LABEL": label,
        "UUID": uuid,
        "LOG-SEC": log_sec,
        "MAJ:MIN": majmin,
    }
    return " ".join(f'{key}="{value}"' for key, value in fields.items())


@dataclass
class LiveEnv:
    root: Path

    @property
    def payload(self) -> Path:
        return self.root / "work/payload"

    def write_images(
        self,
        *,
        bios: bytes = b"bios image payload",
        uefi: bytes = b"uefi image payload",
        corrupt_bios_manifest: bool = False,
        corrupt_bios_gzip: bool = False,
    ) -> tuple[bytes, bytes]:
        self.payload.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SCRIPT, self.payload / "install_live.sh")
        bios_gz = gzip.compress(bios)
        uefi_gz = gzip.compress(uefi)
        if corrupt_bios_gzip:
            bios_gz = b"not a gzip stream"
        (self.payload / BIOS_IMAGE).write_bytes(bios_gz)
        (self.payload / UEFI_IMAGE).write_bytes(uefi_gz)
        bios_hash = hashlib.sha256(bios_gz).hexdigest()
        if corrupt_bios_manifest:
            bios_hash = "0" * 64
        (self.payload / "sha256sums").write_text(
            f"{bios_hash} *{BIOS_IMAGE}\n{hashlib.sha256(uefi_gz).hexdigest()} *{UEFI_IMAGE}\n",
            encoding="utf-8",
        )
        return bios, uefi

    def write_lsblk(self, rows: list[str]) -> None:
        (self.root / "work/lsblk.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")

    def write_lsblk_second(self, rows: list[str]) -> None:
        (self.root / "work/lsblk-second.txt").write_text("\n".join(rows) + "\n", encoding="utf-8")

    def write_cmdline(self, text: str) -> None:
        (self.root / "proc/cmdline").write_text(text, encoding="utf-8")

    def write_sfdisk(self, partitions: list[tuple[int, int, str, str]]) -> None:
        lines = [
            "label: gpt",
            "label-id: 11111111-2222-3333-4444-555555555555",
            "device: /dev/sdb",
            "unit: sectors",
            "sector-size: 512",
            "",
        ]
        for index, start, size, ptype in partitions:
            lines.append(
                f"/dev/sdb{index} : start={start}, size={size}, type={ptype}, name=part{index}"
            )
        (self.root / "work/sfdisk-dump.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def block_node(self, path: str, minor: int) -> None:
        full = self.root / path.lstrip("/")
        full.parent.mkdir(parents=True, exist_ok=True)
        if full.exists():
            return
        os.mknod(str(full), stat.S_IFBLK | 0o600, os.makedev(240, minor))

    def set_efi(self, present: bool) -> None:
        efi = self.root / "sys/firmware/efi"
        if present:
            efi.mkdir(parents=True, exist_ok=True)
        elif efi.exists():
            efi.rmdir()

    def reset_log(self) -> None:
        (self.root / "work/log").write_text("", encoding="utf-8")
        (self.root / "work/written.img").unlink(missing_ok=True)
        (self.root / "work/lsblk.count").unlink(missing_ok=True)

    def log(self) -> str:
        return (self.root / "work/log").read_text(encoding="utf-8")

    def run(
        self,
        *args: str,
        input_text: str = "",
        timeout: int = 30,
        script: str = "/work/payload/install_live.sh",
    ):
        chroot = shutil.which("chroot") or "/usr/sbin/chroot"
        return subprocess.run(
            [chroot, str(self.root), "/bin/sh", script, *args],
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={"PATH": "/bin", "LANG": "C.UTF-8"},
            check=False,
        )


@pytest.fixture
def live_env(tmp_path) -> LiveEnv:
    if os.geteuid() != 0:
        pytest.skip("live installer chroot harness requires root")
    if not shutil.which("chroot"):
        pytest.skip("chroot tool unavailable")
    probe = subprocess.run(["chroot", "/", "/bin/true"], capture_output=True, timeout=10)
    if probe.returncode:
        pytest.skip("working chroot unavailable")
    root = tmp_path / "root"
    for directory in ("bin", "dev", "work", "proc", "sys/firmware", "tmp"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    (root / "proc/cmdline").write_text("", encoding="utf-8")
    for name in ("sh", "awk", "cat", "sha256sum"):
        _copy_binary(root, name, name)
    _copy_binary(root, "gzip", "gzip.real")
    _write_tool(
        root,
        "gzip",
        """
if [ -f /work/gzip-dc-fail ]; then
    case " $* " in
        *" -dc "*)
            cat /work/partial
            exit 1
            ;;
    esac
fi
exec /bin/gzip.real "$@"
""",
    )
    _write_tool(root, "id", "echo 0\n")
    _write_tool(
        root,
        "lsblk",
        """
count=0
if [ -f /work/lsblk.count ]; then
    IFS= read -r count < /work/lsblk.count
fi
count=$((count + 1))
printf '%s\n' "$count" > /work/lsblk.count
if [ "$count" -ge 2 ] && [ -f /work/lsblk-second.txt ]; then
    cat /work/lsblk-second.txt
else
    cat /work/lsblk.txt
fi
""",
    )
    _write_tool(
        root,
        "dd",
        """
case "$1" in
    --help) echo "  - progress : print periodic performance stats"; exit 0 ;;
esac
out=
for arg in "$@"; do
    case "$arg" in
        of=*) out=${arg#of=} ;;
    esac
done
[ -n "$out" ] || { echo "dd missing of=" >&2; exit 2; }
printf 'dd %s\\n' "$*" >> /work/log
cat > /work/written.img
""",
    )
    _write_tool(
        root,
        "sfdisk",
        """
case " $* " in
    *" -d "*)
        cat /work/sfdisk-dump.txt
        ;;
    *" -N "*)
        printf 'sfdisk %s\\n' "$*" >> /work/log
        line=
        IFS= read -r line || true
        printf 'stdin %s\\n' "$line" >> /work/log
        ;;
    *)
        echo "unexpected sfdisk args: $*" >&2
        exit 2
        ;;
esac
""",
    )
    _write_tool(
        root,
        "e2fsck",
        """
printf 'e2fsck %s\\n' "$*" >> /work/log
if [ -f /work/e2fsck.rc ]; then
    IFS= read -r rc < /work/e2fsck.rc
    exit "$rc"
fi
""",
    )
    _write_tool(
        root,
        "resize2fs",
        "printf 'resize2fs %s\\n' \"$*\" >> /work/log\n",
    )
    _write_tool(
        root,
        "partprobe",
        "printf 'partprobe %s\\n' \"$*\" >> /work/log\n",
    )
    _write_tool(
        root,
        "udevadm",
        "printf 'udevadm %s\\n' \"$*\" >> /work/log\n",
    )
    _write_tool(
        root,
        "reboot",
        "printf 'reboot %s\\n' \"$*\" >> /work/log\n",
    )
    (root / "work/log").write_text("", encoding="utf-8")
    env = LiveEnv(root)
    env.block_node("/dev/sdb", 0)
    env.block_node("/dev/sdb2", 1)
    return env


def _default_rows() -> list[str]:
    return [
        _lsblk_row("sda", kind="disk", size=16 * 1024**3, transport="usb", model="Live USB"),
        _lsblk_row(
            "sda1",
            kind="part",
            size=15 * 1024**3,
            parent="sda",
            mounted="/run/initramfs/live",
        ),
        _lsblk_row(
            "sdb",
            kind="disk",
            size=4 * 1024**3,
            transport="usb",
            model=r"Target\x20Disk",
            majmin="240:0",
        ),
        _lsblk_row("sdb1", kind="part", size=128 * 1024**2, parent="sdb"),
        _lsblk_row("sdb2", kind="part", size=3 * 1024**3, parent="sdb"),
        _lsblk_row("sdc", kind="disk", size=8 * 1024**3, transport="sata", model="Mounted Disk"),
        _lsblk_row(
            "sdc1",
            kind="part",
            size=7 * 1024**3,
            parent="sdc",
            mounted=r"/mnt/data\x0a/mnt/other",
        ),
        _lsblk_row("sdd", kind="disk", size=8 * 1024**3, transport="sata", model="Swap Disk"),
        _lsblk_row("sdd1", kind="part", size=2 * 1024**3, parent="sdd", mounted="[SWAP]"),
        _lsblk_row("sde", kind="disk", size=8 * 1024**3, transport="sata", model="Held Disk"),
        _lsblk_row("sde1", kind="part", size=8 * 1024**3, parent="sde"),
        _lsblk_row(
            "dm-0",
            kind="lvm",
            size=8 * 1024**3,
            path="/dev/mapper/vg-root",
            parent="sde1",
        ),
        _lsblk_row("sdf", kind="disk", size=8 * 1024**3, transport="sata", model="Held Disk 2"),
        _lsblk_row("sdf1", kind="part", size=8 * 1024**3, parent="sdf"),
        _lsblk_row("sdg", kind="disk", size=8 * 1024**3, transport="usb", model="Copytoram Live"),
        _lsblk_row("sdg1", kind="part", size=8 * 1024**3, parent="sdg", label="SYSRESCUE"),
        _lsblk_row("sdh", kind="disk", size=8 * 1024**3, transport="usb", model="Casper Live"),
        _lsblk_row("sdh1", kind="part", size=8 * 1024**3, parent="sdh", mounted="/cdrom"),
        _lsblk_row(
            "sdi",
            kind="disk",
            size=8 * 1024**3,
            transport="usb",
            model=r"Evil\x09-\x0a-",
            mounted="/mnt/evil",
        ),
        _lsblk_row(
            "sdj", kind="disk", size=8 * 1024**3, transport="usb", model="Read Only", ro="1"
        ),
        _lsblk_row(
            "sdk", kind="disk", size=8 * 1024**3, transport="usb", model="4K Disk", log_sec="4096"
        ),
        _lsblk_row(
            "sdl", kind="disk", size=8 * 1024**3, transport="usb", model="No Identity", majmin=""
        ),
        _lsblk_row("loop0", kind="disk", size=1024**3),
        _lsblk_row("ram0", kind="disk", size=16 * 1024**2),
        _lsblk_row("sr0", kind="disk", size=700 * 1024**2, transport="sata"),
        _lsblk_row("zram0", kind="disk", size=1024**3),
    ]


@pytest.fixture
def ready_env(live_env: LiveEnv) -> LiveEnv:
    live_env.write_images()
    live_env.write_lsblk(_default_rows())
    (live_env.root / "sys/class/block/sdf1/holders/md0").mkdir(parents=True)
    live_env.write_sfdisk(
        [
            (1, 2048, 262144, "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"),
            (2, 264192, 8000000, "0FC63DAF-8483-4772-8E79-3D69D8477DE4"),
        ]
    )
    live_env.set_efi(False)
    live_env.write_cmdline("archisobasedir=sysresccd archisolabel=SYSRESCUE copytoram=y\n")
    return live_env


def test_live_installer_lists_available_disks_and_installs_bios(ready_env: LiveEnv):
    expected_bios, _ = ready_env.write_images()
    result = ready_env.run(input_text="1\nERASE\nn\n")
    assert result.returncode == 0, result.stdout + result.stderr
    output = result.stdout
    assert "BIOS firmware, auto-detected" in output
    assert "Available target disks:" in output
    assert "/dev/sdb" in output
    assert "Target Disk" in output
    assert "4.0 GiB" in output
    assert "usb" in output
    assert "/dev/sda" not in output
    assert "/dev/sdg" not in output and "/dev/sdh" not in output
    assert "Copytoram Live" not in output and "Casper Live" not in output
    assert "loop0" not in output and "ram0" not in output and "sr0" not in output
    assert "Not available:" in output
    assert "/dev/sdc" in output and "mounted at /mnt/data" in output
    assert "/dev/sdd" in output and "active swap" in output
    assert "/dev/sde" in output and "held by lvm" in output
    assert "/dev/sdf" in output and "held by md0" in output
    assert "/dev/sdi" in output and "mounted at /mnt/evil" in output
    assert "Evil?-?- (" in output or "Evil?-?-)" in output
    assert "/dev/sdj" in output and "read-only" in output
    assert "/dev/sdk" in output and "unsupported logical sector size 4096" in output
    assert "/dev/sdl" in output and "missing device identity" in output
    assert "Select target disk [1-1]" in output
    assert "Type ERASE to continue: " in output
    assert "Reboot now? [y/N]: " in output
    assert "Remove the installation media" in output

    assert (ready_env.root / "work/written.img").read_bytes() == expected_bios
    log = ready_env.log()
    assert "dd of=/dev/sdb bs=4M conv=fsync status=progress" in log
    assert "sfdisk -d" not in log  # fake sfdisk does not log dump reads
    assert "sfdisk -N 2 /dev/sdb" in log
    assert "stdin ,+" in log
    assert "partprobe /dev/sdb" in log
    assert "udevadm settle --timeout=30" in log
    assert "e2fsck -fy /dev/sdb2" in log
    assert "resize2fs /dev/sdb2" in log
    assert "reboot" not in log


def test_live_installer_reads_gzip_size_without_gzip_l(ready_env: LiveEnv):
    for name in ("tail", "od"):
        _copy_binary(ready_env.root, name, name)
    _write_tool(
        ready_env.root,
        "gzip",
        """
if [ "$1" = "-l" ]; then
    echo "gzip: unrecognized option: l" >&2
    exit 1
fi
exec /bin/gzip.real "$@"
""",
    )
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\nn\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "dd of=/dev/sdb" in ready_env.log()


def test_live_installer_uses_mdev_when_udevadm_absent(ready_env: LiveEnv):
    (ready_env.root / "bin/udevadm").unlink()
    _write_tool(
        ready_env.root,
        "mdev",
        "printf 'mdev %s\\n' \"$*\" >> /work/log\n",
    )
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\nn\n")
    assert result.returncode == 0, result.stdout + result.stderr
    log = ready_env.log()
    assert "mdev -s" in log
    assert "udevadm" not in log


def test_live_installer_auto_selects_uefi_with_bios_override(ready_env: LiveEnv):
    bios, uefi = ready_env.write_images()
    ready_env.set_efi(True)

    auto = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\nn\n")
    assert auto.returncode == 0, auto.stdout + auto.stderr
    assert "UEFI firmware, auto-detected" in auto.stdout
    assert (ready_env.root / "work/written.img").read_bytes() == uefi
    assert "Select target disk" not in auto.stdout

    ready_env.reset_log()
    override = ready_env.run("--bios", "--disk", "/dev/sdb", input_text="ERASE\ny\n")
    assert override.returncode == 0, override.stdout + override.stderr
    assert "BIOS firmware, selected" in override.stdout
    assert (ready_env.root / "work/written.img").read_bytes() == bios
    log = ready_env.log()
    assert "dd of=/dev/sdb" in log
    assert "reboot" in log


def test_live_installer_refuses_used_disk_and_requires_explicit_confirmation(ready_env: LiveEnv):
    refused = ready_env.run("--disk", "/dev/sdc", input_text="")
    assert refused.returncode != 0
    assert "refusing /dev/sdc: mounted at /mnt/data" in refused.stderr
    assert "dd " not in ready_env.log()

    ready_env.reset_log()
    aborted = ready_env.run("--disk", "/dev/sdb", input_text="y\n")
    assert aborted.returncode != 0
    assert "aborted; nothing was written" in aborted.stderr
    assert "dd " not in ready_env.log()

    live = ready_env.run("--disk", "/dev/sda", input_text="ERASE\n")
    assert live.returncode != 0
    assert "not an available whole physical disk" in live.stderr

    empty = ready_env.run("--disk", "", input_text="")
    assert empty.returncode != 0
    assert "--disk requires a device path" in empty.stderr
    assert "Select target disk" not in empty.stdout

    crafted = ready_env.run("--disk", "/dev/sdi", input_text="ERASE\n")
    assert crafted.returncode != 0
    assert "refusing /dev/sdi: mounted at /mnt/evil" in crafted.stderr

    no_id = ready_env.run("--disk", "/dev/sdl", input_text="ERASE\n")
    assert no_id.returncode != 0
    assert "refusing /dev/sdl: missing device identity" in no_id.stderr


@pytest.mark.parametrize("corruption", ["checksum", "gzip", "too-small"])
def test_live_installer_fails_before_touching_target(ready_env: LiveEnv, corruption):
    rows = _default_rows()
    if corruption == "too-small":
        rows[2] = _lsblk_row("sdb", kind="disk", size=4, transport="usb", model="Tiny Disk")
    ready_env.write_lsblk(rows)
    if corruption == "checksum":
        ready_env.write_images(corrupt_bios_manifest=True)
        expected = "checksum mismatch"
    elif corruption == "gzip":
        ready_env.write_images(corrupt_bios_gzip=True)
        expected = "gzip integrity check failed"
    else:
        ready_env.write_images()
        expected = "too small for image"
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\n")
    assert result.returncode != 0
    assert expected in result.stderr
    assert "dd " not in ready_env.log()
    assert "sfdisk" not in ready_env.log()


def test_live_installer_reports_filesystem_check_failure(ready_env: LiveEnv):
    (ready_env.root / "work/e2fsck.rc").write_text("4\n", encoding="utf-8")
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\n")
    assert result.returncode != 0
    assert "filesystem check failed on /dev/sdb2 (e2fsck exit 4)" in result.stderr
    log = ready_env.log()
    assert "resize2fs" not in log
    assert "reboot" not in log


@pytest.mark.parametrize("change", ["identity", "size"])
def test_live_installer_refuses_target_changed_after_confirmation(ready_env: LiveEnv, change):
    rows = _default_rows()
    if change == "identity":
        replacement = _lsblk_row(
            "sdb",
            kind="disk",
            size=4 * 1024**3,
            transport="usb",
            model="Swapped Disk",
            majmin="240:9",
        )
    else:
        replacement = _lsblk_row(
            "sdb",
            kind="disk",
            size=1234,
            transport="usb",
            model=r"Target\x20Disk",
            majmin="240:0",
        )
    rows = [replacement if row.startswith('NAME="sdb" ') else row for row in rows]
    ready_env.write_lsblk_second(rows)
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\n")
    assert result.returncode != 0
    expected = (
        "target identity changed before writing"
        if change == "identity"
        else "target size changed before writing"
    )
    assert expected in result.stderr
    assert "dd " not in ready_env.log()
    assert "sfdisk" not in ready_env.log()


def test_live_installer_invocation_from_root_directory(ready_env: LiveEnv):
    root = ready_env.root
    for name in (SCRIPT.name, BIOS_IMAGE, UEFI_IMAGE, "sha256sums"):
        shutil.copy2(ready_env.payload / name, root / name)
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\nn\n", script="/install_live.sh")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "dd of=/dev/sdb" in ready_env.log()


def test_live_installer_propagates_gzip_stream_failure(ready_env: LiveEnv):
    (ready_env.root / "work/gzip-dc-fail").write_text("", encoding="utf-8")
    (ready_env.root / "work/partial").write_bytes(b"partial stream")
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\n")
    assert result.returncode != 0
    assert "failed to write image to /dev/sdb" in result.stderr
    log = ready_env.log()
    assert "dd of=/dev/sdb" in log
    assert "sfdisk" not in log
    assert "e2fsck" not in log
    assert "resize2fs" not in log
    assert "partprobe" not in log
    assert "udevadm" not in log


def test_live_installer_refuses_invalid_partition_table(ready_env: LiveEnv):
    (ready_env.root / "work/sfdisk-dump.txt").write_text(
        "label: gpt\n"
        "device: /dev/sdb\n"
        "unit: sectors\n"
        "sector-size: 512\n"
        "\n"
        "/dev/sdb1 : start=2048, size=8000000, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4\n"
        "/dev/sdb2 : start=8002048, size=262144, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B\n",
        encoding="utf-8",
    )
    result = ready_env.run("--disk", "/dev/sdb", input_text="ERASE\nn\n")
    assert result.returncode != 0
    assert "invalid or unsupported partition table" in result.stderr
    log = ready_env.log()
    assert "dd of=/dev/sdb" in log
    assert "sfdisk -N" not in log
    assert "partprobe" not in log
    assert "e2fsck" not in log
    assert "resize2fs" not in log
