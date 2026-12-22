#!/usr/bin/env python3
"""Flash OpenWrt + EZUI onto a block device or image file, or build a live CD ISO.

Usage (via make):
  make install-on-disk DEVICE=/path/to/disk-or-file [UEFI=1]
  make live-cd

Host-side only. Not imported by the router app.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit

CACHE = Path("/tmp/ezui")
GITHUB_LATEST = "https://api.github.com/repos/openwrt/openwrt/releases/latest"
DOWNLOADS = "https://downloads.openwrt.org/releases/{ver}/targets/x86/64/{name}"
# Stock combined images are ~120 MiB; EZUI + python3 need a larger rootfs.
MIN_FILE_BYTES = 512 * 1024 * 1024
REPO_ROOT = Path(__file__).resolve().parents[1]
COMMAND_TIMEOUT = 300
DOWNLOAD_TIMEOUT = 300
MAX_BUNDLE_BYTES = 256 * 1024 * 1024
MAX_BUNDLE_MEMBERS = 20000
SUPPORTED_PYTHON = "3.13"
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_ALPINE_ISO_BYTES = 128 * 1024 * 1024
MAX_ALPINE_INDEX_BYTES = 2 * 1024 * 1024
MAX_ALPINE_INDEX_TEXT_BYTES = 8 * 1024 * 1024
MAX_ALPINE_APK_BYTES = 16 * 1024 * 1024
MAX_CATALOG_BYTES = 8 * 1024 * 1024
MAX_APK_COUNT = 128
MAX_APK_BYTES = 64 * 1024 * 1024
MAX_APK_INSTALLED_BYTES = 192 * 1024 * 1024
SYS_BLOCK = Path("/sys/block")
IMAGE_TOOLS = ("sfdisk", "e2fsck", "resize2fs", "debugfs", "mkfs.ext4", "chroot")
LIVE_SCRIPT = REPO_ROOT / "scripts" / "install_live.sh"
LIVE_CHECKSUMS = "sha256sums"
ALPINE_RELEASES = "https://dl-cdn.alpinelinux.org/alpine/latest-stable/releases/x86_64"
ALPINE_RELEASES_FILE = ALPINE_RELEASES + "/latest-releases.yaml"
ALPINE_REPO = "https://dl-cdn.alpinelinux.org/alpine/{branch}/main/x86_64"
LIVE_APKOVL = "ezui-live.apkovl.tar.gz"
LIVE_PAYLOAD = "ezui-live"
ALPINE_TOOL_PACKAGES = {
    "libmount": None,
    "lsblk": None,
}
# Older live e2fsprogs releases do not understand these ext4 features.
MKFS_FEATURES = "^orphan_file,^metadata_csum_seed"

# Direct `python scripts/install_on_disk.py` execution starts with scripts/ on
# sys.path. Use this checkout's core runner, as repository hard rules require.
if __name__ == "__main__":
    sys.path.insert(0, str(REPO_ROOT))

from ezui.core.run import CommandError, run_installer  # noqa: E402 - standalone CLI path above


def run(
    argv: list[str], *, check: bool = True, input: str | None = None, output: int | None = None
):
    try:
        done = run_installer(argv, input=input, timeout=COMMAND_TIMEOUT, output=output)
    except CommandError as exc:
        raise SystemExit(f"{argv[0]} could not complete: {exc.stderr}") from exc
    if check and done.returncode != 0:
        message = (done.stderr or done.stdout or "").strip() or f"exit {done.returncode}"
        raise SystemExit(f"{argv[0]} failed: {message[:500]}")
    return done


def download(
    url: str,
    dest: Path,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    limit: int = MAX_IMAGE_BYTES,
) -> str:
    """Publish only complete downloads; never share a partial filename."""
    print(f"download {url}")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
        partial = Path(out.name)
        try:
            deadline = time.monotonic() + DOWNLOAD_TIMEOUT
            digest = hashlib.sha256()
            with urllib.request.urlopen(url, timeout=30) as response:
                if response.geturl() != url:
                    raise SystemExit("download redirected away from pinned source")
                total = 0
                while chunk := response.read1(1024 * 1024):
                    if time.monotonic() >= deadline:
                        raise SystemExit(f"download timed out: {url}")
                    total += len(chunk)
                    if total > limit:
                        raise SystemExit("download exceeds size limit")
                    out.write(chunk)
                    digest.update(chunk)
            if expected_size is not None and total != expected_size:
                raise SystemExit("download size does not match signed catalog")
            if expected_sha256 is not None and digest.hexdigest() != expected_sha256:
                raise SystemExit("download checksum does not match official HTTPS manifest")
            out.close()
            partial.replace(dest)
            return digest.hexdigest()
        finally:
            partial.unlink(missing_ok=True)


def latest_version() -> str:
    req = urllib.request.Request(GITHUB_LATEST, headers={"Accept": "application/vnd.github+json"})
    data = json.loads(fetch_text(req, limit=1024 * 1024))
    tag = str(data.get("tag_name") or "")
    if not tag.startswith("v"):
        raise SystemExit(f"unexpected OpenWrt release tag: {tag!r}")
    return tag[1:]


def image_basename(version: str, uefi: bool) -> str:
    kind = "generic-ext4-combined-efi" if uefi else "generic-ext4-combined"
    return f"openwrt-{version}-x86-64-{kind}.img.gz"


def image_url(version: str, uefi: bool) -> str:
    return DOWNLOADS.format(ver=version, name=image_basename(version, uefi))


def baked_image_basename(version: str, uefi: bool) -> str:
    mode = "uefi" if uefi else "bios"
    return f"ezui-{version}-x86-64-{mode}.img.gz"


def check_cache_info(path: Path, *, directory: bool, sticky_ancestor: bool = False) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    sticky = sticky_ancestor and info.st_uid == 0 and info.st_mode & stat.S_ISVTX
    if (
        not expected
        or info.st_uid not in {0, os.geteuid()}
        or (info.st_mode & 0o022 and not sticky)
        or (not directory and info.st_nlink != 1)
    ):
        raise SystemExit(
            f"unsafe cache ownership, type or permissions: {path} "
            f"({stat.filemode(info.st_mode)}, owner {info.st_uid}:{info.st_gid})"
            + (
                "; remove it (for example: rm -rf /tmp/ezui) and retry"
                if directory
                else "; remove the untrusted file and retry"
            )
        )


def require_root_chroot() -> None:
    """Image baking chroots into the target rootfs, which needs root or CAP_SYS_CHROOT."""
    if os.geteuid() == 0:
        return
    probe = run(["chroot", "/", "/bin/true"], check=False)
    if probe.returncode != 0:
        raise SystemExit(
            "image construction needs root or CAP_SYS_CHROOT: re-run with sudo and retry"
        )


def ensure_cache_dir() -> None:
    for parent in reversed(CACHE.absolute().parents):
        check_cache_info(parent, directory=True, sticky_ancestor=True)
    CACHE.mkdir(mode=0o700, exist_ok=True)
    check_cache_info(CACHE, directory=True)


def image_checksum(manifest: str, name: str) -> str:
    entries = {}
    for line in manifest.splitlines():
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line)
        if (
            not match
            or not match[2].isprintable()
            or not PurePosixPath(match[2]).parts
            or match[2] in entries
            or PurePosixPath(match[2]).is_absolute()
            or ".." in PurePosixPath(match[2]).parts
            or str(PurePosixPath(match[2])) != match[2]
        ):
            raise SystemExit("invalid official image checksum manifest")
        entries[match[2]] = match[1]
    if name not in entries:
        raise SystemExit(f"official checksum missing for {name}")
    return entries[name]


def download_image(version: str, uefi: bool) -> Path:
    ensure_cache_dir()
    name = image_basename(version, uefi)
    dest = CACHE / name
    checksum_url = DOWNLOADS.format(ver=version, name="sha256sums")
    manifest = fetch_text(checksum_url, limit=512 * 1024)
    expected = image_checksum(manifest, name)
    try:
        dest.lstat()
    except FileNotFoundError:
        download(image_url(version, uefi), dest, expected_sha256=expected)
    check_cache_info(dest, directory=False)
    if not 0 < dest.stat().st_size <= MAX_IMAGE_BYTES:
        raise SystemExit("cached image exceeds compressed size limit or is empty")
    with dest.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != expected:
        raise SystemExit("image checksum does not match pinned official HTTPS manifest")
    return dest


def is_block_device(path: Path) -> bool:
    try:
        return stat.S_ISBLK(path.stat().st_mode)
    except FileNotFoundError:
        return False


def destination_identity(path: Path) -> tuple[Path, os.stat_result | None]:
    """Resolve aliases once, refusing dangling links and unsupported target types."""
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
    except FileNotFoundError:
        if path.is_symlink() or not path.parent.is_dir():
            raise SystemExit(f"invalid destination: {path}") from None
        return path.parent.resolve() / path.name, None
    if not (stat.S_ISBLK(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise SystemExit(f"DEVICE must be a whole block device or regular file: {path}")
    return resolved, info


def same_identity(before: os.stat_result | None, after: os.stat_result | None) -> bool:
    if before is None or after is None:
        return before is after
    return (
        before.st_dev,
        before.st_ino,
        before.st_mode,
        before.st_rdev,
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    ) == (
        after.st_dev,
        after.st_ino,
        after.st_mode,
        after.st_rdev,
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )


def device_size_bytes(path: Path) -> int:
    info = path.stat()
    if stat.S_ISBLK(info.st_mode):
        node = Path("/sys/dev/block") / device_number(info.st_rdev)
        try:
            size = int((node / "size").read_text()) * 512
            if size <= 0:
                raise ValueError("nonpositive size")
            if int((node / "queue/logical_block_size").read_text()) != 512:
                raise ValueError("only 512-byte logical device sectors are supported")
            return size
        except (OSError, ValueError) as exc:
            raise SystemExit(f"cannot inspect device capacity: {exc}") from exc
    return info.st_size


def gzip_uncompressed_size(gz_path: Path, *, limit: int | None = None) -> int:
    """Validate every member and CRC, counting bytes without trailer wraparound."""
    size = 0
    deadline = time.monotonic() + COMMAND_TIMEOUT
    try:
        with gzip.open(gz_path, "rb") as source:
            while chunk := source.read(1024 * 1024):
                if time.monotonic() >= deadline:
                    raise SystemExit("gzip validation timed out")
                size += len(chunk)
                if limit is not None and size > limit:
                    raise SystemExit("gzip exceeds uncompressed size limit")
    except (OSError, EOFError, zlib.error) as exc:
        raise SystemExit(f"invalid gzip image: {exc}") from exc
    if not size:
        raise SystemExit("empty gzip image")
    return size


def device_number(number: int) -> str:
    return f"{os.major(number)}:{os.minor(number)}"


def block_nodes(number: str, *, sys_dev: Path = Path("/sys/dev/block")) -> set[str]:
    """Affected major:minor identities, including partitions and recursive holders."""
    pending = [number]
    visited: set[str] = set()
    try:
        original = (sys_dev / number).resolve(strict=True)
        if (original / "partition").exists():
            raise SystemExit("DEVICE must be a whole disk, not a partition")
        while pending:
            identity = pending.pop()
            if identity in visited:
                continue
            node = (sys_dev / identity).resolve(strict=True)
            if (node / "dev").read_text().strip() != identity:
                raise ValueError("inconsistent sysfs identity")
            visited.add(identity)
            children = list((node / "holders").iterdir())
            children += [child for child in node.iterdir() if (child / "partition").is_file()]
            for child in children:
                child_id = (child / "dev").read_text().strip()
                if not re.fullmatch(r"[0-9]+:[0-9]+", child_id):
                    raise ValueError("invalid sysfs identity")
                if child.resolve(strict=True) != (sys_dev / child_id).resolve(strict=True):
                    raise ValueError("inconsistent sysfs relationship")
                pending.append(child_id)
    except (OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"cannot inspect block device graph: {exc}") from exc
    return visited


def mounted_devices(path: Path = Path("/proc/self/mountinfo")) -> set[str]:
    try:
        identities = set()
        for line in path.read_text().splitlines():
            fields = line.split()
            if (
                len(fields) < 10
                or "-" not in fields
                or not re.fullmatch(r"[0-9]+:[0-9]+", fields[2])
            ):
                raise ValueError("malformed mount inventory")
            separator = fields.index("-")
            if separator < 6 or len(fields) < separator + 4:
                raise ValueError("malformed mount inventory")
            if fields[separator + 1] == "btrfs":
                raise SystemExit("block flashing cannot establish mounted Btrfs member identities")
            identities.add(fields[2])
        if not identities:
            raise ValueError("empty mount inventory")
        return identities
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot inspect mounts: {exc}") from exc


def swap_devices(path: Path = Path("/proc/swaps")) -> tuple[set[str], set[tuple[int, int]]]:
    try:
        lines = path.read_text().splitlines()
        if not lines or lines[0].split() != ["Filename", "Type", "Size", "Used", "Priority"]:
            raise ValueError("malformed swap header")
        devices, files = set(), set()
        for line in lines[1:]:
            fields = line.split()
            if (
                len(fields) != 5
                or fields[1] not in {"file", "partition"}
                or not all(re.fullmatch(r"-?[0-9]+", value) for value in fields[2:])
            ):
                raise ValueError("malformed swap inventory")
            name = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[0])
            info = Path(name).stat()
            if stat.S_ISBLK(info.st_mode):
                devices.add(device_number(info.st_rdev))
            elif stat.S_ISREG(info.st_mode):
                devices.add(device_number(info.st_dev))
                files.add((info.st_dev, info.st_ino))
            else:
                raise ValueError("unsupported active swap source")
        return devices, files
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot inspect active swap: {exc}") from exc


def assert_device_safe(path: Path) -> None:
    info = path.stat() if path.exists() else None
    swaps, swap_files = swap_devices()
    if info is not None and (info.st_dev, info.st_ino) in swap_files:
        raise SystemExit(f"{path} is active swap")
    if info is None or not stat.S_ISBLK(info.st_mode):
        # Replacing an active loop backing file also invalidates a mounted filesystem.
        try:
            for node in SYS_BLOCK.iterdir():
                if not node.name.startswith("loop"):
                    continue
                backing = node / "loop/backing_file"
                if not backing.exists():
                    if int((node / "size").read_text()) != 0:
                        raise ValueError("active loop has no readable backing file")
                    continue
                name = backing.read_text().strip()
                if not name:
                    raise ValueError("empty loop backing file")
                source = Path("/" + name.lstrip("/"))
                if source.resolve() == path or (
                    info is not None and source.exists() and source.samefile(path)
                ):
                    raise SystemExit(f"{path} backs an active loop device")
        except (OSError, ValueError) as exc:
            raise SystemExit(f"cannot inspect loop backing files: {exc}") from exc
        return
    if any(number.startswith("0:") for number in swaps):
        raise SystemExit("block flashing cannot establish anonymous swapfile backing identities")
    nodes = block_nodes(device_number(info.st_rdev))
    if nodes & mounted_devices():
        raise SystemExit(f"{path} or a dependent device is mounted")
    if nodes & swaps:
        raise SystemExit(f"{path} or a dependent device is active swap")


def confirm_block_overwrite(path: Path) -> None:
    if not sys.stdin.isatty():
        raise SystemExit(
            f"refusing to overwrite block device {path} without an interactive terminal"
        )
    print(f"This will ERASE all data on {path} ({device_size_bytes(path) // (1024 * 1024)} MiB).")
    if input("Type y to continue [N]: ").strip().lower() != "y":
        raise SystemExit("aborted")


def assert_block_fits_image(device: Path, gz_path: Path) -> None:
    """Refuse before wipe if the disk cannot hold the image and a usable EZUI root."""
    image_bytes = gzip_uncompressed_size(gz_path)
    need = max(image_bytes, MIN_FILE_BYTES)
    have = device_size_bytes(device)
    if have < need:
        raise SystemExit(
            f"{device} is {have // (1024 * 1024)} MiB; "
            f"need at least {need // (1024 * 1024)} MiB "
            f"(image {image_bytes // (1024 * 1024)} MiB, EZUI root >= "
            f"{MIN_FILE_BYTES // (1024 * 1024)} MiB)"
        )


def copy_sparse_stream(inp, out, size: int | None = None) -> None:
    remaining = size
    deadline = time.monotonic() + COMMAND_TIMEOUT
    while remaining is None or remaining:
        if time.monotonic() >= deadline:
            raise SystemExit("image copy timed out")
        # Preserve ext4-sized holes rather than materializing mixed megabyte chunks.
        chunk = inp.read(4096 if remaining is None else min(4096, remaining))
        if not chunk:
            if remaining:
                raise SystemExit("short image read")
            break
        if chunk.count(0) == len(chunk):
            out.seek(len(chunk), os.SEEK_CUR)
        else:
            out.write(chunk)
        if remaining is not None:
            remaining -= len(chunk)


def copy_sparse(source: Path, dest: Path, *, offset: int = 0, size: int | None = None) -> None:
    """Copy into a newly created regular file; zero runs become fresh holes only."""
    with source.open("rb") as inp, dest.open("xb") as out:
        inp.seek(offset)
        copy_sparse_stream(inp, out, size)
        out.truncate(out.tell())
        out.flush()
        os.fsync(out.fileno())


def write_image(gz_path: Path, device: Path) -> None:
    # Caller supplies a new private regular image, never the destination.
    with gzip.open(gz_path, "rb") as source, device.open("xb") as out:
        copy_sparse_stream(source, out)
        out.truncate(out.tell())


def pad_file(device: Path, minimum: int = MIN_FILE_BYTES) -> None:
    size = device.stat().st_size
    if size >= minimum:
        return
    print(f"pad {device} to {minimum // (1024 * 1024)} MiB (was {size // (1024 * 1024)} MiB)")
    with open(device, "r+b") as fh:
        fh.truncate(minimum)


def sfdisk_json(device: Path) -> dict:
    raw = run(["sfdisk", "-J", str(device)]).stdout
    # sfdisk may print GPT warnings on stderr only; stdout is JSON.
    return json.loads(raw)


def root_partition_index(table: dict) -> int:
    """Select largest Linux filesystem, excluding EFI and BIOS boot partitions."""
    linux = {"83", "0fc63daf-8483-4772-8e79-3d69d8477de4"}
    try:
        candidates = []
        for part in table["partitiontable"]["partitions"]:
            if str(part.get("type", "")).lower() not in linux:
                continue
            match = re.search(r"(\d+)$", part["node"])
            if match and type(part["size"]) is int and part["size"] > 0:
                candidates.append((part["size"], int(match[1])))
        if not candidates:
            raise ValueError("no Linux root partition")
        return max(candidates)[1]
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"invalid partition table: {exc}") from exc


def partition_geometry(device: Path) -> tuple[int, int]:
    """Validate all partition extents before returning root geometry (512-byte sectors)."""
    table = sfdisk_json(device)
    try:
        header = table["partitiontable"]
        if header.get("label") not in {"dos", "gpt"} or header.get("sectorsize") != 512:
            raise ValueError("unsupported partition table or sector size")
        capacity = device.stat().st_size // 512
        first = header.get("firstlba", 1)
        last = header.get("lastlba", capacity - 1)
        if type(first) is not int or type(last) is not int or not 0 < first <= last < capacity:
            raise ValueError("invalid usable sector bounds")
        spans = []
        numbers = set()
        root = root_partition_index(table)
        geometry = None
        for part in header["partitions"]:
            start, size = part["start"], part["size"]
            match = re.search(r"(\d+)$", part["node"])
            if not match or int(match[1]) <= 0 or int(match[1]) in numbers:
                raise ValueError("invalid or duplicate partition number")
            number = int(match[1])
            numbers.add(number)
            if (
                type(start) is not int
                or type(size) is not int
                or size <= 0
                or start < first
                or start + size - 1 > last
            ):
                raise ValueError("partition outside image bounds")
            spans.append((start, start + size))
            if number == root:
                geometry = start, size
        spans.sort()
        if any(left[1] > right[0] for left, right in zip(spans, spans[1:])):
            raise ValueError("overlapping partitions")
        if geometry is None or geometry[0] + geometry[1] != spans[-1][1]:
            raise ValueError("root partition must be last")
        return geometry
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"invalid partition geometry: {exc}") from exc


def grow_root_partition(device: Path) -> None:
    partition_geometry(device)
    index = root_partition_index(sfdisk_json(device))
    run(["sfdisk", "-N", str(index), str(device)], input=",+\n")
    partition_geometry(device)


def extract_rootfs(device: Path, dest: Path) -> tuple[int, int]:
    start, size = partition_geometry(device)
    copy_sparse(device, dest, offset=start * 512, size=size * 512)
    return start, size


def write_rootfs(device: Path, rootfs: Path, start: int, size: int) -> None:
    """Assemble new private regular image, preserving exact prefix and suffix bytes."""
    if is_block_device(device) or rootfs.stat().st_size != size * 512:
        raise SystemExit("rootfs size/target does not match private partition")
    with tempfile.NamedTemporaryFile(dir=device.parent, delete=False) as out:
        assembled = Path(out.name)
        try:
            with device.open("rb") as original, rootfs.open("rb") as replacement:
                copy_sparse_stream(original, out, start * 512)
                copy_sparse_stream(replacement, out, size * 512)
                original.seek((start + size) * 512)
                copy_sparse_stream(original, out)
            out.truncate(out.tell())
            out.flush()
            os.fsync(out.fileno())
            out.close()
            assembled.replace(device)
        finally:
            assembled.unlink(missing_ok=True)


def fetch_text(url: str | urllib.request.Request, *, limit: int) -> str:
    return fetch_bytes(url, limit=limit).decode("utf-8")


def tree_path(tree: Path, name: str) -> Path:
    """Host writes must never traverse factory absolute or relative symlinks."""
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise SystemExit(f"unsafe image path: {name}")
    current = tree
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise SystemExit(f"image path is a symlink: {name}")
        if current.exists() and current != tree / relative and not current.is_dir():
            raise SystemExit(f"image ancestor is not a directory: {name}")
    return tree / relative


def validate_bundle(bundle: Path) -> str:
    seen: dict[str, bool] = {}
    total = 0
    python = None
    ezui_version = None
    try:
        with tarfile.open(bundle, "r:gz") as archive:
            for member in archive:
                name = member.name.removeprefix("./").rstrip("/")
                if not name and member.isdir():
                    continue
                path = PurePosixPath(name)
                if (
                    not name
                    or path.is_absolute()
                    or ".." in path.parts
                    or str(path) != name
                    or name in seen
                    or not (member.isdir() or member.isfile())
                ):
                    raise ValueError(f"unsafe/duplicate bundle member: {member.name}")
                seen[name] = member.isdir()
                total += member.size
                if len(seen) > MAX_BUNDLE_MEMBERS or total > MAX_BUNDLE_BYTES:
                    raise ValueError("bundle exceeds limits")
                if member.isfile():
                    stream = archive.extractfile(member)
                    assert stream is not None
                    if name == "build_info.json":
                        if member.size > 4096:
                            raise ValueError("oversized build_info.json")
                        metadata = json.load(stream)
                        if isinstance(metadata, dict):
                            python = metadata.get("python")
                            ezui_version = metadata.get("version")
                    else:
                        while stream.read(1024 * 1024):
                            pass
            # Force CRC/trailer validation, including bytes after tar end markers.
        gzip_uncompressed_size(bundle, limit=MAX_BUNDLE_BYTES + MAX_BUNDLE_MEMBERS * 1024)
        for name in seen:
            if any(
                str(parent) in seen and not seen[str(parent)]
                for parent in PurePosixPath(name).parents
            ):
                raise ValueError("bundle file used as directory")
        if python != SUPPORTED_PYTHON:
            raise ValueError(f"bundle Python {python!r}; installer supports {SUPPORTED_PYTHON}")
        if not isinstance(ezui_version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", ezui_version):
            raise ValueError(f"bundle has invalid EZUI version {ezui_version!r}")
        if not {"ezui/__init__.py", "site", "build_info.json"} <= seen.keys():
            raise ValueError("incomplete EZUI bundle")
        return python
    except (OSError, EOFError, tarfile.TarError, ValueError, KeyError) as exc:
        raise SystemExit(f"invalid EZUI bundle: {exc}") from exc


def validate_release(version: str) -> None:
    if not re.fullmatch(r"25\.12\.[0-9]+", version):
        raise SystemExit(
            f"unsupported OpenWrt {version}; image installer requires "
            f"25.12.x / Python {SUPPORTED_PYTHON}"
        )


def catalog_snapshot(paths: list[Path]) -> dict:
    snapshot = {}
    for path in paths:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise SystemExit("APK catalogs must be regular single-link files")
        with path.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        snapshot[str(path)] = (info.st_dev, info.st_ino, info.st_size, digest)
    if not snapshot:
        raise SystemExit("no APK catalogs supplied")
    return snapshot


def apk_catalog(result) -> list[dict]:
    try:
        if any(line.startswith("ERROR:") for line in result.stderr.splitlines()):
            raise ValueError("native APK query reported an error")
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or not 0 < len(rows) <= MAX_APK_COUNT:
            raise ValueError("empty or oversized APK closure")
        files, names = {}, set()
        installed = 0
        for row in rows:
            name, version = row["name"], row["version"]
            if not isinstance(name, str) or not isinstance(version, str) or not name or not version:
                raise ValueError("invalid APK identity")
            filename = f"{name}-{version}.apk"
            if (
                name in names
                or filename in files
                or not filename.isprintable()
                or PurePosixPath(filename).name != filename
            ):
                raise ValueError("duplicate or unsafe APK identity")
            size, expanded = row["file-size"], row["installed-size"]
            if type(size) is not int or type(expanded) is not int or size <= 0 or expanded <= 0:
                raise ValueError("invalid APK size")
            if (
                not isinstance(row["download-url"], str)
                or not isinstance(row["repositories"], list)
                or not row["repositories"]
                or any(not isinstance(url, str) for url in row["repositories"])
            ):
                raise ValueError("invalid APK source")
            names.add(name)
            files[filename] = size
            installed += expanded
        if not {"python3", "ca-bundle", "adblock", "tailscale", "kmod-tun"} <= names:
            raise ValueError("incomplete APK roots")
        if sum(files.values()) > MAX_APK_BYTES or installed > MAX_APK_INSTALLED_BYTES:
            raise ValueError("APK closure exceeds input limits")
        return sorted(rows, key=lambda row: row["name"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"invalid native APK closure: {exc}") from exc


def kmods_feed(tree: Path, version: str) -> str:
    """Resolve the release kernel-module feed for the image's exact kernel."""
    modules = tree_path(tree, "lib/modules")
    kernels = [path.name for path in modules.iterdir() if path.is_dir()]
    if len(kernels) != 1:
        raise SystemExit("image kernel modules are ambiguous")
    kernel = kernels[0]
    base = f"https://downloads.openwrt.org/releases/{version}"
    index = fetch_text(f"{base}/targets/x86/64/kmods/", limit=512 * 1024)
    entries = re.findall(r'href="([^"/]+)/"', index)
    matches = [entry for entry in entries if entry.startswith(f"{kernel}-")]
    if len(matches) != 1:
        raise SystemExit(f"kernel module feed for {kernel} is unavailable")
    return f"{base}/targets/x86/64/kmods/{matches[0]}/"


def _alternative_path(tree: Path, value: str, kind: str) -> Path:
    if kind not in {"source", "target"}:
        raise SystemExit(f"unknown APK alternative kind: {kind!r}")
    if not value.startswith("/") or not value[1:] or "\x00" in value:
        raise SystemExit(f"unsafe APK alternative {kind}: {value!r}")
    relative = PurePosixPath(value[1:])
    if relative.is_absolute() or ".." in relative.parts or str(relative) != value[1:]:
        raise SystemExit(f"unsafe APK alternative {kind}: {value!r}")
    if kind == "source":
        return tree_path(tree, value[1:])
    parent = tree_path(tree, str(relative.parent))
    return parent / relative.name


def apply_alternatives(tree: Path) -> None:
    """Apply installed package alternative metadata without running package scripts."""
    packages = tree_path(tree, "lib/apk/packages")
    selected: dict[str, tuple[int, str]] = {}
    if packages.is_dir():
        for metadata in sorted(packages.glob("*.alternatives")):
            metadata_path = tree_path(tree, f"lib/apk/packages/{metadata.name}")
            if not metadata_path.is_file():
                raise SystemExit(f"invalid APK alternative metadata: {metadata.name}")
            for token in metadata_path.read_text(encoding="utf-8").split():
                parts = token.split(":")
                if len(parts) != 3:
                    raise SystemExit(f"invalid APK alternative entry: {token!r}")
                priority_text, link, source = parts
                if not (priority_text.isascii() and priority_text.isdigit()):
                    raise SystemExit(f"invalid APK alternative priority: {priority_text!r}")
                priority = int(priority_text)
                if priority <= 0:
                    continue
                current = selected.get(link)
                # Equal priority keeps the first entry in sorted metadata order.
                if current is None or priority > current[0]:
                    selected[link] = (priority, source)
    for link, (_priority, source) in sorted(selected.items()):
        target = _alternative_path(tree, link, "target")
        source_path = _alternative_path(tree, source, "source")
        if not target.parent.is_dir():
            raise SystemExit(f"APK alternative target directory missing: {link}")
        if not source_path.is_file():
            raise SystemExit(f"APK alternative source missing: {source}")
        if target.is_dir() and not target.is_symlink():
            raise SystemExit(f"APK alternative target is a directory: {link}")
        try:
            if target.is_symlink() or target.exists():
                target.unlink()
            target.symlink_to(source)
        except OSError as exc:
            raise SystemExit(f"APK alternative link failed: {link}: {exc}") from exc


def verify_alternatives(tree: Path) -> None:
    """Ensure the image keeps required non-BusyBox alternatives after installation."""
    required = {
        "usr/bin/sort": "/usr/libexec/sort-coreutils",
        "usr/bin/awk": "/usr/bin/gawk",
    }
    for relative, source in required.items():
        path_parts = PurePosixPath(relative)
        path = tree_path(tree, str(path_parts.parent)) / path_parts.name
        if not path.is_symlink() or str(path.readlink()) != source:
            raise SystemExit(f"image alternative missing or wrong: /{relative} -> {source}")


def install_apks_in_tree(tree: Path, version: str) -> None:
    """Use signed local repositories for native solving, archive authentication and install."""
    release = tree_path(tree, "etc/openwrt_release").read_text()
    if not re.search(rf"^DISTRIB_RELEASE=['\"]?{re.escape(version)}['\"]?$", release, re.M):
        raise SystemExit("image release does not match selected OpenWrt release")
    work = tree_path(tree, "tmp/ezui-apk-work")
    work.mkdir()
    try:
        stage = work / "authenticated"
        stage.mkdir()
        base = f"https://downloads.openwrt.org/releases/{version}"
        sources = {
            "target": f"{base}/targets/x86/64/packages/",
            "base": f"{base}/packages/x86_64/base/",
            "packages": f"{base}/packages/x86_64/packages/",
            "kmods": kmods_feed(tree, version),
        }
        indexes, repos, directories = [], [], {}
        for feed, remote in sources.items():
            directory = work / feed
            directory.mkdir()
            index = directory / "packages.adb"
            download(remote + "packages.adb", index, limit=MAX_CATALOG_BYTES)
            virtual = f"/tmp/ezui-apk-work/{feed}"
            uri = f"file://{virtual}/packages.adb"
            indexes.append(index)
            repos.append(uri)
            directories[virtual] = (directory, remote, uri)
        (work / "repositories").write_text("\n".join(repos) + "\n")
        catalog = catalog_snapshot(indexes)
        apk = [
            "chroot",
            str(tree),
            "/usr/bin/apk",
            "--no-network",
            "--no-cache",
            "--repositories-file",
            "/tmp/ezui-apk-work/repositories",
        ]
        # Explicit factory provider avoids ambiguous virtual ca-certs.
        roots = ["python3", "ca-bundle", "adblock", "mdns-repeater", "tailscale", "kmod-tun"]
        result = run(
            apk
            + [
                "query",
                "--from",
                "repositories",
                "--recursive",
                "--format",
                "json",
                "--fields",
                "name,version,file-size,installed-size,download-url,repositories",
            ]
            + roots
        )
        rows = apk_catalog(result)
        expected = {}
        for row in rows:
            source = urlsplit(row["download-url"])
            if source.scheme != "file" or source.netloc or source.query or source.fragment:
                raise SystemExit("native APK URL must name a local signed repository")
            path = PurePosixPath(unquote(source.path))
            if (
                str(path.parent) not in directories
                or path.name != f"{row['name']}-{row['version']}.apk"
            ):
                raise SystemExit("native APK URL is outside selected repository")
            directory, remote, uri = directories[str(path.parent)]
            if uri not in row["repositories"]:
                raise SystemExit("native APK URL does not match catalog membership")
            target = directory / path.name
            digest = download(
                remote + quote(path.name),
                target,
                expected_size=row["file-size"],
                limit=row["file-size"],
            )
            expected[path.name] = (target, row["file-size"], digest)
        if catalog_snapshot(indexes) != catalog:
            raise SystemExit("APK catalog changed during preparation")
        identities = [f"{row['name']}={row['version']}" for row in rows]
        run(
            apk
            + ["fetch", "--recursive", "--output", "/tmp/ezui-apk-work/authenticated"]
            + identities
        )
        if catalog_snapshot(indexes) != catalog:
            raise SystemExit("APK catalog changed during fetch")
        packages = sorted(stage.iterdir())
        if {path.name for path in packages} != expected.keys():
            raise SystemExit("APK fetch output differs from admitted closure")
        for path in packages:
            target, size, digest = expected[path.name]
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != size:
                raise SystemExit("APK fetch output identity or size mismatch")
            with path.open("rb") as source:
                if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                    raise SystemExit("authenticated APK differs from downloaded archive")
            # Install reads authenticated inodes beside their unchanged signed index.
            path.replace(target)
        install = apk + ["--no-scripts", "--no-commit-hooks", "add"]
        run(install + ["--simulate"] + identities)
        if catalog_snapshot(indexes) != catalog:
            raise SystemExit("APK catalog changed during simulation")
        run(install + identities)
        apply_alternatives(tree)
    finally:
        tree_path(tree, "tmp/ezui-apk-work")
        shutil.rmtree(work)


def check_filesystem(rootfs: Path, *, repair: bool) -> None:
    done = run(["e2fsck", "-fy" if repair else "-fn", str(rootfs)], check=False)
    if done.returncode not in ({0, 1} if repair else {0}):
        raise SystemExit(f"filesystem check failed: {done.stdout[-500:]} {done.stderr[-500:]}")


def verify_runtime(tree: Path, bundle: Path) -> None:
    validate_bundle(bundle)
    check = tree_path(tree, "tmp/ezui-check")
    check.mkdir()
    try:
        with tarfile.open(bundle, "r:gz") as archive:
            archive.extractall(check, filter="data")
        run(
            [
                "chroot",
                str(tree),
                "/usr/bin/python3",
                "-I",
                "-B",
                "-c",
                "import sys; assert sys.version_info[:2] == (3, 13); "
                "sys.path[:0] = ['/tmp/ezui-check', '/tmp/ezui-check/site']; "
                "import fastapi, jinja2, yaml._yaml, pydantic_core._pydantic_core, "
                "markupsafe._speedups, uvicorn, multipart, ssl, sqlite3, ctypes, lzma",
            ]
        )
    finally:
        shutil.rmtree(check)


def customize_root(device: Path, version: str, ezui_tar: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="ezui-root-") as directory:
        work = Path(directory)
        rootfs, tree = work / "rootfs.ext4", work / "tree"
        start, size = extract_rootfs(device, rootfs)
        check_filesystem(rootfs, repair=True)
        run(["resize2fs", str(rootfs)])
        tree.mkdir()
        run(["debugfs", "-R", f"rdump / {tree}", str(rootfs)])
        rootfs.unlink()
        # Chroot is trusted vendor code, not a sandbox. Expose no live OS resources.
        for name in ("dev", "proc", "sys"):
            directory_path = tree_path(tree, name)
            if not directory_path.is_dir() or any(directory_path.iterdir()):
                raise SystemExit(f"image {name} must be an empty private directory")
        for path in tree.rglob("*"):
            if not (path.is_symlink() or path.is_file() or path.is_dir()):
                raise SystemExit("image contains special files; refusing private chroot")
        for target, source in (
            ("etc/board.d/99-default_network", "board.d-99-default_network"),
            ("etc/uci-defaults/zz-ezui-install", "uci-defaults-zz-ezui-install"),
        ):
            output = tree_path(tree, target)
            output.write_bytes((REPO_ROOT / "packaging" / source).read_bytes())
            output.chmod(0o755)
        bundle = tree_path(tree, "usr/lib/ezui.bundle")
        bundle.mkdir(mode=0o755)
        shutil.copy2(ezui_tar, bundle / "ezui.tar.gz")
        (bundle / "ezui.tar.gz").chmod(0o644)
        validate_bundle(bundle / "ezui.tar.gz")
        install_apks_in_tree(tree, version)
        verify_runtime(tree, bundle / "ezui.tar.gz")
        verify_alternatives(tree)
        with rootfs.open("xb") as output:
            output.truncate(size * 512)
        run(
            [
                "mkfs.ext4",
                "-F",
                "-q",
                "-O",
                MKFS_FEATURES,
                "-d",
                str(tree),
                "-L",
                "rootfs",
                str(rootfs),
            ]
        )
        check_filesystem(rootfs, repair=False)
        shutil.rmtree(tree)
        write_rootfs(device, rootfs, start, size)


def publish_bytes(dest: Path, data: bytes, mode: int) -> None:
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
        partial = Path(out.name)
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            partial.chmod(mode)
            partial.replace(dest)
        finally:
            partial.unlink(missing_ok=True)


def write_gzip_image(source: Path, dest: Path) -> str:
    """Publish a deterministic gzip copy atomically and return its SHA-256 digest."""
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
        partial = Path(out.name)
        try:
            with (
                source.open("rb") as inp,
                gzip.GzipFile(filename="", mode="wb", fileobj=out, compresslevel=6, mtime=0) as gz,
            ):
                while chunk := inp.read(1024 * 1024):
                    gz.write(chunk)
            out.flush()
            os.fsync(out.fileno())
            partial.chmod(0o644)
            with partial.open("rb") as check:
                digest = hashlib.file_digest(check, "sha256").hexdigest()
            partial.replace(dest)
            return digest
        finally:
            partial.unlink(missing_ok=True)


def bake_image(version: str, uefi: bool, ezui_tar: Path, output: Path) -> str:
    stock = download_image(version, uefi)
    with tempfile.TemporaryDirectory(prefix="ezui-bake-") as directory:
        prepared = Path(directory) / "prepared.img"
        write_image(stock, prepared)
        pad_file(prepared, MIN_FILE_BYTES)
        grow_root_partition(prepared)
        customize_root(prepared, version, ezui_tar)
        return write_gzip_image(prepared, output)


def _publish_live_payload(stage: Path, output_dir: Path, names: list[str]) -> None:
    backup = stage / "old"
    backup.mkdir()
    published: list[tuple[str, bool]] = []
    for name in names:
        dest = output_dir / name
        saved = backup / name
        moved_old = False
        try:
            if dest.exists() or dest.is_symlink():
                dest.replace(saved)
                moved_old = True
            (stage / name).replace(dest)
        except BaseException as original:
            failures = []
            if moved_old and (saved.exists() or saved.is_symlink()):
                try:
                    saved.replace(dest)
                except OSError as exc:
                    failures.append(f"restore {name}: {exc}")
            for previous, had_old in reversed(published):
                previous_dest = output_dir / previous
                try:
                    if previous_dest.exists() or previous_dest.is_symlink():
                        previous_dest.unlink()
                except OSError as exc:
                    failures.append(f"remove {previous}: {exc}")
                    continue
                if had_old:
                    try:
                        (backup / previous).replace(previous_dest)
                    except OSError as exc:
                        failures.append(f"restore {previous}: {exc}")
            if failures:
                message = f"rollback incomplete; backup directory {backup}: {'; '.join(failures)}"
                if hasattr(original, "add_note"):
                    original.add_note(message)
                try:
                    original.rollback_incomplete = True
                except (AttributeError, TypeError):
                    pass
                print(f"error: {message}", file=sys.stderr)
            raise
        published.append((name, moved_old))


LIVE_INITTAB = """# /etc/inittab
::sysinit:/sbin/openrc sysinit
::sysinit:/sbin/openrc boot
::wait:/sbin/openrc default

tty1::respawn:/usr/local/sbin/ezui-live-install
tty2::respawn:/sbin/getty 38400 tty2
tty3::respawn:/sbin/getty 38400 tty3
tty4::respawn:/sbin/getty 38400 tty4
tty5::respawn:/sbin/getty 38400 tty5
tty6::respawn:/sbin/getty 38400 tty6

#ttyS0::respawn:/sbin/getty -L 115200 ttyS0 vt100

::ctrlaltdel:/sbin/reboot

::shutdown:/sbin/openrc shutdown
"""
LIVE_WRAPPER = r"""#!/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
[ -c /dev/tty1 ] && exec </dev/tty1 >/dev/tty1 2>&1
printf '\nEZUI Live CD\n'
PAYLOAD=
attempt=0
while [ -z "$PAYLOAD" ] && [ "$attempt" -lt 15 ]; do
    for mnt in /media/*; do
        [ -d "$mnt" ] || continue
        if [ -f "$mnt/ezui-live/install_live.sh" ]; then
            PAYLOAD="$mnt/ezui-live"
            break
        fi
    done
    [ -n "$PAYLOAD" ] && break
    attempt=$((attempt + 1))
    sleep 1
done
if [ -z "$PAYLOAD" ]; then
    printf 'EZUI live payload not found under /media.\n'
    exec /bin/sh
fi
printf 'Payload: %s\n' "$PAYLOAD"
sh "$PAYLOAD/install_live.sh" "$@"
rc=$?
printf '\nInstaller exited (status %s). Entering a shell.\n' "$rc"
printf 'Run %s/install_live.sh --bios or --uefi to override firmware mode.\n' "$PAYLOAD"
exec /bin/sh
"""


def fetch_bytes(url: str | urllib.request.Request, *, limit: int) -> bytes:
    deadline = time.monotonic() + DOWNLOAD_TIMEOUT
    chunks = []
    total = 0
    with urllib.request.urlopen(url, timeout=30) as response:
        expected = url.full_url if isinstance(url, urllib.request.Request) else url
        if response.geturl() != expected:
            raise SystemExit("metadata redirected away from pinned source")
        while chunk := response.read1(1024 * 1024):
            total += len(chunk)
            if total > limit or time.monotonic() >= deadline:
                raise SystemExit("release/feed response exceeds size or time limit")
            chunks.append(chunk)
    return b"".join(chunks)


def parse_alpine_virt_release(text: str) -> dict[str, object]:
    release: dict[str, str] = {}
    for block in re.split(r"(?m)^-\s*$", text):
        if not re.search(r"(?m)^\s{2}flavor:\s*[\"']?alpine-virt[\"']?\s*$", block):
            continue
        for line in block.splitlines():
            match = re.match(
                r"^\s{2}(branch|version|file|size|sha256):\s*[\"']?([^\"'\s]+)[\"']?\s*$",
                line,
            )
            if match:
                release[match.group(1)] = match.group(2)
        if release:
            break
    if set(release) != {"branch", "version", "file", "size", "sha256"}:
        raise SystemExit("Alpine virt release metadata is incomplete")
    branch = release["branch"]
    version = release["version"]
    filename = release["file"]
    if (
        not re.fullmatch(r"v[0-9]+\.[0-9]+", branch)
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        or filename != f"alpine-virt-{version}-x86_64.iso"
        or not release["size"].isdigit()
        or not 0 < int(release["size"]) <= MAX_ALPINE_ISO_BYTES
        or not re.fullmatch(r"[0-9a-f]{64}", release["sha256"])
    ):
        raise SystemExit("invalid Alpine virt release metadata")
    return {
        "branch": branch,
        "version": version,
        "file": filename,
        "size": int(release["size"]),
        "sha256": release["sha256"],
    }


def fetch_alpine_release() -> dict[str, object]:
    return parse_alpine_virt_release(fetch_text(ALPINE_RELEASES_FILE, limit=512 * 1024))


def fetch_alpine_iso(release: dict[str, object]) -> Path:
    ensure_cache_dir()
    filename = str(release["file"])
    expected_size = int(release["size"])
    expected_sha256 = str(release["sha256"])
    dest = CACHE / filename
    url = f"{ALPINE_RELEASES}/{filename}"
    try:
        dest.lstat()
    except FileNotFoundError:
        download(
            url,
            dest,
            expected_sha256=expected_sha256,
            expected_size=expected_size,
            limit=MAX_ALPINE_ISO_BYTES,
        )
    check_cache_info(dest, directory=False)
    if dest.stat().st_size != expected_size:
        raise SystemExit("cached Alpine ISO size does not match official manifest")
    with dest.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != expected_sha256:
        raise SystemExit("cached Alpine ISO checksum does not match official manifest")
    return dest


def parse_alpine_package_index(data: bytes) -> dict[str, str]:
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            member = archive.getmember("APKINDEX")
            if not member.isfile() or member.size > MAX_ALPINE_INDEX_TEXT_BYTES:
                raise SystemExit("invalid Alpine package index")
            stream = archive.extractfile(member)
            if stream is None:
                raise SystemExit("invalid Alpine package index")
            raw = stream.read(MAX_ALPINE_INDEX_TEXT_BYTES + 1)
    except (tarfile.TarError, KeyError, OSError) as exc:
        raise SystemExit("invalid Alpine package index") from exc
    if len(raw) > MAX_ALPINE_INDEX_TEXT_BYTES:
        raise SystemExit("invalid Alpine package index")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise SystemExit("invalid Alpine package index") from exc
    packages: dict[str, str] = {}
    for stanza in text.split("\n\n"):
        name = ""
        version = ""
        for line in stanza.splitlines():
            if line.startswith("P:"):
                name = line[2:]
            elif line.startswith("V:"):
                version = line[2:]
        if not name or not version:
            continue
        if not re.fullmatch(r"[A-Za-z0-9._+-]+", name) or not re.fullmatch(
            r"[0-9A-Za-z._+~-]+", version
        ):
            raise SystemExit("invalid Alpine package index entry")
        if name in packages:
            raise SystemExit(f"duplicate Alpine package in index: {name}")
        packages[name] = version
    if not packages:
        raise SystemExit("empty Alpine package index")
    return packages


def validate_apk_identity(path: Path, name: str, version: str) -> None:
    try:
        with tarfile.open(path, "r:gz") as archive:
            member = archive.getmember(".PKGINFO")
            if not member.isfile() or member.size > 64 * 1024:
                raise SystemExit("invalid Alpine package archive")
            stream = archive.extractfile(member)
            if stream is None:
                raise SystemExit("invalid Alpine package archive")
            raw = stream.read(64 * 1024 + 1)
    except (tarfile.TarError, KeyError, OSError) as exc:
        raise SystemExit("invalid Alpine package archive") from exc
    if len(raw) > 64 * 1024:
        raise SystemExit("invalid Alpine package archive")
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise SystemExit("invalid Alpine package archive") from exc
    fields = {}
    for line in text.splitlines():
        if " = " in line:
            key, value = line.split(" = ", 1)
            fields[key] = value
    if fields.get("pkgname") != name or fields.get("pkgver") != version:
        raise SystemExit(f"Alpine package identity mismatch: {path.name}")


def fetch_alpine_packages(branch: str, destination: Path) -> dict[str, Path]:
    repo = ALPINE_REPO.format(branch=branch)
    index = fetch_bytes(f"{repo}/APKINDEX.tar.gz", limit=MAX_ALPINE_INDEX_BYTES)
    versions = parse_alpine_package_index(index)
    destination.mkdir(parents=True, exist_ok=True)
    packages: dict[str, Path] = {}
    for name in sorted(ALPINE_TOOL_PACKAGES):
        version = versions.get(name)
        if not version:
            raise SystemExit(f"Alpine package missing from repository: {name}")
        apk = destination / f"{name}-{version}.apk"
        download(f"{repo}/{name}-{version}.apk", apk, limit=MAX_ALPINE_APK_BYTES)
        validate_apk_identity(apk, name, version)
        packages[name] = apk
    return packages


def _overlay_target(root: Path, name: str) -> Path:
    relative = PurePosixPath(name)
    if (
        relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
        or str(relative) != name
    ):
        raise SystemExit(f"unsafe Alpine package path: {name}")
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink() or (current.exists() and not current.is_dir()):
            raise SystemExit(f"unsafe Alpine package path: {name}")
        current.mkdir(exist_ok=True)
    target = current / relative.parts[-1]
    if target.is_symlink() or target.exists():
        raise SystemExit(f"duplicate Alpine package file: {name}")
    return target


def _extract_apk_files(package: Path, destination: Path, selected: frozenset[str] | None) -> None:
    found: set[str] = set()
    destination.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(package, "r:gz") as archive:
            for member in archive:
                name = member.name.removeprefix("./")
                relative = PurePosixPath(name)
                if (
                    relative.is_absolute()
                    or not relative.parts
                    or ".." in relative.parts
                    or str(relative) != name
                ):
                    raise SystemExit(f"unsafe Alpine package path: {member.name}")
                if name.startswith(".") or member.isdir():
                    continue
                if selected is not None and name not in selected:
                    continue
                if selected is not None:
                    found.add(name)
                target = _overlay_target(destination, name)
                if member.issym():
                    link = PurePosixPath(member.linkname)
                    if not member.linkname or link.is_absolute():
                        raise SystemExit(f"unsafe Alpine package symlink: {name}")
                    parent = PurePosixPath(name).parent
                    resolved = os.path.normpath(
                        str(parent / member.linkname) if str(parent) != "." else member.linkname
                    )
                    if resolved == ".." or resolved.startswith("../"):
                        raise SystemExit(f"unsafe Alpine package symlink: {name}")
                    target.symlink_to(member.linkname)
                elif member.isfile():
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise SystemExit(f"invalid Alpine package member: {name}")
                    data = stream.read(MAX_ALPINE_APK_BYTES + 1)
                    if len(data) > MAX_ALPINE_APK_BYTES or len(data) != member.size:
                        raise SystemExit(f"invalid Alpine package member: {name}")
                    target.write_bytes(data)
                    target.chmod(0o755 if member.mode & 0o111 else 0o644)
                else:
                    raise SystemExit(f"unsupported Alpine package member: {name}")
    except (tarfile.TarError, OSError) as exc:
        raise SystemExit(f"cannot extract Alpine package: {package.name}") from exc
    if selected is not None and not selected <= found:
        missing = ", ".join(sorted(selected - found))
        raise SystemExit(f"Alpine package {package.name} is missing required files: {missing}")


def _populate_live_overlay(overlay: Path, packages: dict[str, Path]) -> None:
    for relative, content, mode in (
        ("etc/inittab", LIVE_INITTAB.encode(), 0o644),
        ("etc/apk/world", b"e2fsprogs\ne2fsprogs-extra\nsfdisk\n", 0o644),
        ("etc/.default_boot_services", b"", 0o644),
        ("usr/local/sbin/ezui-live-install", LIVE_WRAPPER.encode(), 0o755),
    ):
        target = overlay / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(mode)
    for name in sorted(ALPINE_TOOL_PACKAGES):
        package = packages.get(name)
        if package is None:
            raise SystemExit(f"missing Alpine tool package: {name}")
        _extract_apk_files(package, overlay, ALPINE_TOOL_PACKAGES[name])


def _write_overlay_tar(overlay: Path, destination: Path) -> None:
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as out:
        partial = Path(out.name)
        try:
            with gzip.GzipFile(filename="", mode="wb", fileobj=out, compresslevel=9, mtime=0) as gz:
                with tarfile.open(fileobj=gz, mode="w") as archive:
                    paths = sorted(
                        overlay.rglob("*"),
                        key=lambda item: (len(item.relative_to(overlay).parts), str(item)),
                    )
                    for path in paths:
                        relative = path.relative_to(overlay).as_posix()
                        info = tarfile.TarInfo(relative)
                        info.uid = 0
                        info.gid = 0
                        info.uname = ""
                        info.gname = ""
                        info.mtime = 0
                        if path.is_symlink():
                            info.type = tarfile.SYMTYPE
                            info.linkname = os.readlink(path)
                            info.mode = 0o777
                            archive.addfile(info)
                        elif path.is_dir():
                            info.type = tarfile.DIRTYPE
                            info.mode = 0o755
                            archive.addfile(info)
                        else:
                            data = path.read_bytes()
                            info.mode = stat.S_IMODE(path.stat().st_mode)
                            info.size = len(data)
                            archive.addfile(info, io.BytesIO(data))
            out.flush()
            os.fsync(out.fileno())
            partial.chmod(0o644)
            partial.replace(destination)
        finally:
            partial.unlink(missing_ok=True)


def build_live_cd(output_dir: Path, ezui_tar: Path) -> None:
    validate_bundle(ezui_tar)
    missing = [name for name in (*IMAGE_TOOLS, "xorriso") if not shutil.which(name)]
    if missing:
        raise SystemExit(f"missing required tools: {', '.join(missing)}")
    require_root_chroot()
    if not LIVE_SCRIPT.is_file():
        raise SystemExit(f"missing live installer script: {LIVE_SCRIPT}")
    if output_dir.is_symlink() and not output_dir.exists():
        raise SystemExit(f"invalid output path: {output_dir}")
    if output_dir.exists() and not output_dir.is_dir():
        raise SystemExit(f"output path is not a directory: {output_dir}")
    version = latest_version()
    validate_release(version)
    created_dirs: list[Path] = []
    probe = output_dir
    while not probe.exists() and not probe.is_symlink():
        created_dirs.append(probe)
        if probe.parent == probe:
            break
        probe = probe.parent
    iso_name = f"ezui-{version}-x86-64-live.iso"
    publish_names = [iso_name, LIVE_CHECKSUMS]
    try:
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SystemExit(f"cannot create output directory {output_dir}: {exc}") from exc
        for name in publish_names:
            dest = output_dir / name
            if dest.exists() and dest.is_dir():
                raise SystemExit(f"output path is a directory: {dest}")
        print(f"OpenWrt {version} live CD ISO")
        stage = Path(tempfile.mkdtemp(prefix=".ezui-live-cd-", dir=output_dir))
        keep_stage = False
        try:
            payload = stage / "payload"
            payload.mkdir()
            images = []
            for uefi, label in ((False, "BIOS"), (True, "UEFI")):
                name = baked_image_basename(version, uefi)
                digest = bake_image(version, uefi, ezui_tar, payload / name)
                print(f"{label}: embedded sha256 {digest}")
                images.append((name, digest))
            checksums = "".join(f"{digest} *{name}\n" for name, digest in images)
            publish_bytes(payload / LIVE_CHECKSUMS, checksums.encode(), 0o644)
            publish_bytes(payload / LIVE_SCRIPT.name, LIVE_SCRIPT.read_bytes(), 0o755)
            release = fetch_alpine_release()
            base_iso = fetch_alpine_iso(release)
            packages = fetch_alpine_packages(str(release["branch"]), stage / "apks")
            overlay = stage / "overlay"
            _populate_live_overlay(overlay, packages)
            apkovl = stage / LIVE_APKOVL
            _write_overlay_tar(overlay, apkovl)
            iso_stage = stage / iso_name
            run(
                [
                    "xorriso",
                    "-indev",
                    str(base_iso),
                    "-outdev",
                    str(iso_stage),
                    "-map",
                    str(apkovl),
                    f"/{LIVE_APKOVL}",
                    "-map",
                    str(payload),
                    f"/{LIVE_PAYLOAD}",
                    # Ventoy's Alpine boot hook looks for the lts modloop name;
                    # Alpine's modloop service finds it by content, not name.
                    "-mv",
                    "/boot/modloop-virt",
                    "/boot/modloop-lts",
                    "--",
                    "-boot_image",
                    "any",
                    "replay",
                    "-commit",
                ]
            )
            if not iso_stage.is_file() or iso_stage.stat().st_size <= 0:
                raise SystemExit("xorriso did not produce a live CD ISO")
            with iso_stage.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            publish_bytes(stage / LIVE_CHECKSUMS, f"{digest} *{iso_name}\n".encode(), 0o644)
            _publish_live_payload(stage, output_dir, publish_names)
            print(f"Live CD: {output_dir / iso_name} sha256 {digest}")
        except BaseException as exc:
            if getattr(exc, "rollback_incomplete", False):
                keep_stage = True
                print(f"error: keeping incomplete rollback stage at {stage}", file=sys.stderr)
            raise
        finally:
            if not keep_stage:
                shutil.rmtree(stage, ignore_errors=True)
    except BaseException:
        for directory in created_dirs:
            try:
                directory.rmdir()
            except OSError:
                pass
        raise
    print(f"done: {output_dir}")


def assert_inputs_distinct(device: Path, inputs: list[Path]) -> None:
    cached = list(CACHE.glob("*.img.gz")) + list(CACHE.glob("apks-*/*.apk"))
    for source in inputs + cached:
        if device == source.resolve() or (
            device.exists() and source.exists() and device.samefile(source)
        ):
            raise SystemExit(f"destination aliases input: {source}")
    if device.is_relative_to(CACHE.resolve()):
        if device.relative_to(CACHE.resolve()).parts[0].startswith("apks-"):
            raise SystemExit("destination must not overwrite an APK cache entry")


def install_on_disk(device: Path, *, uefi: bool, ezui_tar: Path) -> None:
    if device.resolve() == CACHE.resolve():
        raise SystemExit("destination aliases image cache directory")
    ensure_cache_dir()
    device_arg = device
    device, identity = destination_identity(device_arg)
    assert_device_safe(device)
    assert_inputs_distinct(device, [ezui_tar])
    validate_bundle(ezui_tar)
    missing = [name for name in ("dd", *IMAGE_TOOLS) if not shutil.which(name)]
    if missing:
        raise SystemExit(f"missing required tools: {', '.join(missing)}")
    require_root_chroot()
    version = latest_version()
    validate_release(version)
    assert_inputs_distinct(device, [CACHE / image_basename(version, uefi), ezui_tar])
    gz = download_image(version, uefi)
    assert_inputs_distinct(device, [gz, ezui_tar])
    image_size = gzip_uncompressed_size(gz)
    block = identity is not None and stat.S_ISBLK(identity.st_mode)
    if block:
        assert_block_fits_image(device, gz)
    print(f"OpenWrt {version} ({'UEFI' if uefi else 'BIOS'})")
    # Regular publication must use same-filesystem rename and preserve existing metadata.
    with tempfile.TemporaryDirectory(
        prefix="ezui-image-", dir=None if block else device.parent
    ) as directory:
        prepared = Path(directory) / "prepared.img"
        write_image(gz, prepared)
        if prepared.stat().st_size != image_size:
            raise SystemExit("image changed while preparing")
        pad_file(prepared, device_size_bytes(device) if block else MIN_FILE_BYTES)
        grow_root_partition(prepared)
        customize_root(prepared, version, ezui_tar)
        if block:
            confirm_block_overwrite(device)
        current_path, current_identity = destination_identity(device_arg)
        if current_path != device or not same_identity(identity, current_identity):
            raise SystemExit("destination changed during preparation")
        assert_device_safe(device)
        if block:
            # Once writing starts, hardware/runtime failure can leave a partial disk.
            descriptor = os.open(device, os.O_WRONLY | os.O_NOFOLLOW)
            try:
                opened = os.fstat(descriptor)
                if not same_identity(identity, opened):
                    raise SystemExit("opened destination differs from confirmed device")
                # stdout binds dd to this exact descriptor, without a path reopen.
                run(
                    ["dd", f"if={prepared}", "bs=4M", "conv=fsync", "status=none"],
                    output=descriptor,
                )
            finally:
                os.close(descriptor)
        else:
            if identity is not None:
                os.chown(prepared, identity.st_uid, identity.st_gid)
                prepared.chmod(stat.S_IMODE(identity.st_mode))
            prepared.replace(device)
    print(f"done: {device}")


def nonempty_path(value: str) -> Path:
    if not value:
        raise argparse.ArgumentTypeError("path must not be empty")
    return Path(value)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Flash OpenWrt + EZUI or build a live CD ISO")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--device", type=Path, help="whole block device or image file to flash")
    target.add_argument(
        "--build-live-cd",
        type=nonempty_path,
        metavar="DIR",
        help="build minimal bootable live CD ISO with both images in DIR",
    )
    parser.add_argument("--uefi", action="store_true")
    parser.add_argument(
        "--ezui-tar",
        type=Path,
        default=REPO_ROOT / "build/ezui.tar.gz",
    )
    args = parser.parse_args(argv)
    if args.build_live_cd is not None and args.uefi:
        parser.error("--uefi is only valid with --device")
    try:
        if args.build_live_cd is not None:
            build_live_cd(args.build_live_cd, ezui_tar=args.ezui_tar)
        else:
            install_on_disk(args.device, uefi=args.uefi, ezui_tar=args.ezui_tar)
    except urllib.error.URLError as exc:
        raise SystemExit(f"download failed: {exc}") from exc


if __name__ == "__main__":
    main()
