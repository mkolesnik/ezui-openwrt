"""Bounded validation and safe extraction of EZUI release bundles."""

from __future__ import annotations

import gzip
import json
import re
import tarfile
import time
import zlib
from pathlib import Path, PurePosixPath

MAX_MEMBERS = 20000
MAX_BYTES = 256 * 1024 * 1024
MAX_METADATA = 4096
MAX_UNPACKED_PER_MEMBER = 1024
VERSION = re.compile(r"^\d+\.\d+\.\d+$")


class BundleError(ValueError):
    """Invalid or unsafe EZUI bundle."""


def gzip_size(path: Path, *, limit: int | None, timeout: float = 300) -> int:
    """Validate every gzip member and CRC without allowing trailer wraparound."""
    size = 0
    deadline = time.monotonic() + timeout
    try:
        with gzip.open(path, "rb") as source:
            while chunk := source.read(1024 * 1024):
                if time.monotonic() >= deadline:
                    raise BundleError("gzip validation timed out")
                size += len(chunk)
                if limit is not None and size > limit:
                    raise BundleError("bundle exceeds limits")
    except (OSError, EOFError, zlib.error) as exc:
        raise BundleError(f"invalid gzip bundle: {exc}") from exc
    if not size:
        raise BundleError("empty gzip bundle")
    return size


def _member_name(member: tarfile.TarInfo) -> str:
    name = member.name.removeprefix("./").rstrip("/")
    if not name and member.isdir():
        return ""
    about = PurePosixPath(name)
    if (
        not name
        or about.is_absolute()
        or ".." in about.parts
        or str(about) != name
        or not (member.isdir() or member.isfile())
    ):
        raise BundleError(f"unsafe or duplicate bundle member: {member.name}")
    return name


def validate(
    path: Path,
    *,
    max_members: int = MAX_MEMBERS,
    max_bytes: int = MAX_BYTES,
    max_unpacked: int | None = None,
    python: str | None = None,
) -> dict:
    if max_unpacked is None:
        max_unpacked = max_bytes + max_members * MAX_UNPACKED_PER_MEMBER
    seen: dict[str, bool] = {}
    total = 0
    metadata = None
    try:
        with tarfile.open(path, "r:gz") as archive:
            for member in archive:
                name = _member_name(member)
                if not name:
                    continue
                if name in seen:
                    raise BundleError(f"unsafe or duplicate bundle member: {member.name}")
                seen[name] = member.isdir()
                total += member.size
                if len(seen) > max_members or total > max_bytes:
                    raise BundleError("bundle exceeds limits")
                if member.isfile():
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise BundleError("bundle member is unreadable")
                    if name == "build_info.json":
                        if member.size > MAX_METADATA:
                            raise BundleError("oversized build_info.json")
                        metadata = json.load(stream)
                    else:
                        while stream.read(1024 * 1024):
                            pass
        # Force CRC/trailer validation, including bytes after tar end markers.
        gzip_size(path, limit=max_unpacked)
        for name in seen:
            if any(
                str(parent) in seen and not seen[str(parent)]
                for parent in PurePosixPath(name).parents
            ):
                raise BundleError("bundle file used as directory")
    except BundleError:
        raise
    except (OSError, EOFError, tarfile.TarError, ValueError, KeyError) as exc:
        raise BundleError(str(exc)) from exc
    info = metadata if isinstance(metadata, dict) else {}
    python_version = info.get("python")
    ezui_version = info.get("version")
    if python is not None and python_version != python:
        raise BundleError(f"bundle Python {python_version!r}; installer supports {python}")
    if not isinstance(ezui_version, str) or not VERSION.fullmatch(ezui_version):
        raise BundleError(f"bundle has invalid EZUI version {ezui_version!r}")
    if not {"ezui/__init__.py", "site", "build_info.json"} <= seen.keys():
        raise BundleError("incomplete EZUI bundle")
    return {
        "python": python_version,
        "version": ezui_version,
        "commit": info.get("commit"),
        "dirty": info.get("dirty"),
        "build_info": info,
    }


def extract(
    path: Path,
    destination: Path,
    *,
    max_members: int = MAX_MEMBERS,
    max_bytes: int = MAX_BYTES,
    max_unpacked: int | None = None,
    python: str | None = None,
) -> dict:
    info = validate(
        path,
        max_members=max_members,
        max_bytes=max_bytes,
        max_unpacked=max_unpacked,
        python=python,
    )
    if destination.exists() and any(destination.iterdir()):
        raise BundleError("bundle destination is not empty")
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        with tarfile.open(path, "r:gz") as archive:
            for member in archive:
                name = _member_name(member)
                if not name:
                    continue
                target = destination.joinpath(*PurePosixPath(name).parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    target.chmod(0o755)
                    continue
                state = target.lstat() if target.exists() or target.is_symlink() else None
                if state is not None:
                    raise BundleError("duplicate bundle member")
                target.parent.mkdir(parents=True, exist_ok=True)
                stream = archive.extractfile(member)
                if stream is None:
                    raise BundleError("bundle member is unreadable")
                with target.open("xb") as output:
                    while chunk := stream.read(1024 * 1024):
                        output.write(chunk)
                target.chmod(0o644)
    except BundleError:
        raise
    except (OSError, EOFError, tarfile.TarError, ValueError, KeyError) as exc:
        raise BundleError(str(exc)) from exc
    return info
