"""Bound release bundle validation and safe extraction."""

from __future__ import annotations

import io
import json
import tarfile

import pytest
from ezui.core import bundle


def _bundle(path, *, metadata=None, extra=()):
    info = metadata or {"python": "3.13", "version": "0.2.0", "commit": "a" * 64, "dirty": False}
    members = [
        ("build_info.json", json.dumps(info).encode()),
        ("ezui/__init__.py", b""),
        ("site/", None),
    ] + list(extra)
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members:
            member = tarfile.TarInfo(name)
            if data is None:
                member.type = tarfile.DIRTYPE
            else:
                member.size = len(data)
            archive.addfile(member, io.BytesIO(data) if data is not None else None)
    return path


def test_extract_writes_bounded_regular_files_and_metadata(tmp_path):
    source = _bundle(
        tmp_path / "bundle.tar.gz",
        extra=[("ezui/data.txt", b"hello"), ("site/pkg/a.txt", b"a")],
    )
    destination = tmp_path / "extracted"
    info = bundle.extract(source, destination, python="3.13")
    assert info["version"] == "0.2.0"
    assert info["commit"] == "a" * 64
    assert (destination / "ezui/data.txt").read_text() == "hello"
    assert (destination / "site/pkg/a.txt").read_text() == "a"
    assert (destination / "ezui/data.txt").stat().st_mode & 0o777 == 0o644
    assert (destination / "site").stat().st_mode & 0o777 == 0o755


def test_extract_refuses_nonempty_destination(tmp_path):
    source = _bundle(tmp_path / "bundle.tar.gz")
    destination = tmp_path / "extracted"
    destination.mkdir()
    (destination / "existing").write_text("keep")
    with pytest.raises(bundle.BundleError, match="not empty"):
        bundle.extract(source, destination)
    assert (destination / "existing").read_text() == "keep"
