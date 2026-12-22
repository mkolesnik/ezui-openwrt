"""System integ: flash OpenWrt+EZUI into a file DEVICE and inspect the image.

Disk and image construction runs only with EZUI_DISK_TESTS=1.
"""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("EZUI_DISK_TESTS") != "1",
    reason="disk image tests require EZUI_DISK_TESTS=1",
)

ROOT = Path(__file__).resolve().parents[2]


def _load_install_on_disk():
    path = ROOT / "scripts" / "install_on_disk.py"
    spec = importlib.util.spec_from_file_location("install_on_disk", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


iod = _load_install_on_disk()


def test_image_preflight_failure_preserves_temporary_destination(tmp_path, monkeypatch):
    """A disposable image that is too small is refused before publication."""
    image = tmp_path / "stock.img.gz"
    image.write_bytes(gzip.compress(b"stock image"))
    device = tmp_path / "disk.img"
    device.write_bytes(b"keep this destination")
    monkeypatch.setattr(iod, "is_block_device", lambda _path: True)
    monkeypatch.setattr(iod, "device_size_bytes", lambda _path: 64 * 1024 * 1024)

    with pytest.raises(SystemExit, match="need at least"):
        iod.assert_block_fits_image(device, image)

    assert device.read_bytes() == b"keep this destination"


def test_file_device_install_smoke(monkeypatch):
    """Build and independently inspect one owned BIOS image; retain shared cache."""
    bundle = ROOT / "build/ezui.tar.gz"
    assert bundle.is_file(), "build/ezui.tar.gz missing; run make dist"
    missing = [
        cmd
        for cmd in ("sfdisk", "dd", "resize2fs", "debugfs", "mkfs.ext4", "e2fsck", "chroot")
        if not shutil.which(cmd)
    ]
    if missing:
        pytest.skip(f"image construction prerequisite tools missing: {', '.join(missing)}")
    probe = subprocess.run(["chroot", "/", "/bin/true"], capture_output=True, text=True, timeout=10)
    if probe.returncode:
        pytest.skip(f"image construction requires working chroot: {probe.stderr.strip()}")
    iod.CACHE.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(iod, "latest_version", lambda: "25.12.6")
    with tempfile.TemporaryDirectory(prefix="ezui-image-test-", dir=iod.CACHE) as directory:
        device = Path(directory) / "disk.img"
        iod.install_on_disk(device, uefi=False, ezui_tar=bundle)
        assert device.is_file()
        assert device.stat().st_size >= 512 * 1024 * 1024
        with tempfile.TemporaryDirectory(prefix="ezui-inspect-") as inspection:
            rootfs = Path(inspection) / "rootfs.ext4"
            start, size = iod.extract_rootfs(device, rootfs)
            assert start > 0
            assert start + size <= device.stat().st_size // 512
            checked = iod.run(["e2fsck", "-fn", str(rootfs)], check=False)
            assert checked.returncode == 0, checked.stdout + checked.stderr
            tree = Path(inspection) / "tree"
            tree.mkdir()
            iod.run(["debugfs", "-R", f"rdump / {tree}", str(rootfs)])
            rootfs.unlink()
            board = tree / "etc/board.d/99-default_network"
            assert (
                board.read_bytes() == (ROOT / "packaging/board.d-99-default_network").read_bytes()
            )
            assert "ucidef_set_interface_wan" not in board.read_text()
            assert stat.S_IMODE(board.stat().st_mode) == 0o755
            assert (board.stat().st_uid, board.stat().st_gid) == (0, 0)
            first_boot = tree / "etc/uci-defaults/zz-ezui-install"
            assert (
                first_boot.read_bytes()
                == (ROOT / "packaging/uci-defaults-zz-ezui-install").read_bytes()
            )
            assert stat.S_IMODE(first_boot.stat().st_mode) == 0o755
            assert (first_boot.stat().st_uid, first_boot.stat().st_gid) == (0, 0)
            staged = tree / "usr/lib/ezui.bundle/ezui.tar.gz"
            assert (
                hashlib.sha256(staged.read_bytes()).digest()
                == hashlib.sha256(bundle.read_bytes()).digest()
            )
            assert iod.validate_bundle(staged) == "3.13"
            assert stat.S_IMODE(staged.stat().st_mode) == 0o644
            assert not (tree / "tmp/ezui-apk-work").exists()
            assert not (tree / "tmp/ezui-check").exists()
            # This interpreter and all native modules come from the final filesystem.
            iod.verify_runtime(tree, staged)
            iod.verify_alternatives(tree)


def test_build_live_cd_iso_smoke(tmp_path, monkeypatch):
    """Build a real Alpine-based live CD ISO with a synthetic image payload."""
    bundle = ROOT / "build/ezui.tar.gz"
    assert bundle.is_file(), "build/ezui.tar.gz missing; run make dist"
    missing = [cmd for cmd in (*iod.IMAGE_TOOLS, "xorriso") if not shutil.which(cmd)]
    if missing:
        pytest.skip(f"live CD construction prerequisite tools missing: {', '.join(missing)}")
    probe = subprocess.run(["chroot", "/", "/bin/true"], capture_output=True, text=True, timeout=10)
    if probe.returncode:
        pytest.skip(f"live CD construction requires working chroot: {probe.stderr.strip()}")

    def fake_bake(version, uefi, ezui_tar, path):
        data = b"uefi" if uefi else b"bios"
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    monkeypatch.setattr(iod, "latest_version", lambda: "25.12.6")
    monkeypatch.setattr(iod, "bake_image", fake_bake)
    output = tmp_path / "live-cd"
    iod.build_live_cd(output, bundle)
    iso = output / "ezui-25.12.6-x86-64-live.iso"
    assert iso.is_file() and iso.stat().st_size > 0
    assert (output / "sha256sums").read_text() == (
        f"{hashlib.sha256(iso.read_bytes()).hexdigest()} *{iso.name}\n"
    )
    found = iod.run(
        [
            "xorriso",
            "-indev",
            str(iso),
            "-ls",
            "/ezui-live",
            "/ezui-live.apkovl.tar.gz",
        ]
    )
    assert "install_live.sh" in found.stdout
    assert "/ezui-live.apkovl.tar.gz" in found.stdout
