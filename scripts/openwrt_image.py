"""Host-side OpenWrt image download, preparation, and APK installation helpers."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, urlsplit

from ezui.core.run import CommandError, run_installer

CACHE = Path("/tmp/ezui")


GITHUB_LATEST = "https://api.github.com/repos/openwrt/openwrt/releases/latest"


DOWNLOADS = "https://downloads.openwrt.org/releases/{ver}/targets/x86/64/{name}"


MIN_FILE_BYTES = 512 * 1024 * 1024


COMMAND_TIMEOUT = 300


DOWNLOAD_TIMEOUT = 300


SUPPORTED_PYTHON = "3.13"


MAX_IMAGE_BYTES = 32 * 1024 * 1024


MAX_CATALOG_BYTES = 8 * 1024 * 1024


MAX_APK_COUNT = 128


MAX_APK_BYTES = 64 * 1024 * 1024


MAX_APK_INSTALLED_BYTES = 192 * 1024 * 1024


MKFS_FEATURES = "^orphan_file,^metadata_csum_seed"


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


def is_block_device(path: Path) -> bool:
    try:
        return stat.S_ISBLK(path.stat().st_mode)
    except FileNotFoundError:
        return False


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
        if (
            not {"python3", "ca-bundle", "adblock", "openssl-util", "tailscale", "kmod-tun"}
            <= names
        ):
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


def install_apks_in_tree(tree: Path, version: str, extra_roots: tuple[str, ...] = ()) -> None:
    """Use signed local repositories for native solving, archive authentication and install."""
    extras = []
    for name in extra_roots:
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9+_.-]*", name):
            raise SystemExit(f"invalid APK root: {name!r}")
        if name not in extras:
            extras.append(name)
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
        roots = [
            "python3",
            "ca-bundle",
            "adblock",
            "mdns-repeater",
            "openssl-util",
            "tailscale",
            "kmod-tun",
        ]
        roots.extend(name for name in extras if name not in roots)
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
