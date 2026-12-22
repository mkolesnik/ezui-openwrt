"""Unit tests for install-on-disk helpers (file flash smoke lives under tests/integration/)."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_install_on_disk():
    path = ROOT / "scripts" / "install_on_disk.py"
    spec = importlib.util.spec_from_file_location("install_on_disk", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


iod = _load_install_on_disk()


oi = iod.image
_require_root_chroot = oi.require_root_chroot


@pytest.fixture(autouse=True)
def _kmods_index(monkeypatch):
    original = oi.fetch_text

    def fetch(url, *, limit):
        target = getattr(url, "full_url", url)
        if "/kmods/" in target:
            return '<a href="6.12.112-1-test/">'
        return original(url, limit=limit)

    monkeypatch.setattr(oi, "fetch_text", fetch)
    # Image commands are faked in unit tests; run the real preflight only in its test.
    monkeypatch.setattr(oi, "require_root_chroot", lambda: None)


def test_root_chroot_preflight(monkeypatch):
    monkeypatch.setattr(oi.os, "geteuid", lambda: 0)
    _require_root_chroot()

    monkeypatch.setattr(oi.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(oi, "run", lambda argv, **kwargs: SimpleNamespace(returncode=0, argv=argv))
    _require_root_chroot()

    monkeypatch.setattr(
        oi, "run", lambda argv, **kwargs: SimpleNamespace(returncode=125, argv=argv)
    )
    with pytest.raises(SystemExit, match="needs root or CAP_SYS_CHROOT"):
        _require_root_chroot()


def test_image_basename_bios_and_uefi():
    assert oi.image_basename("25.12.6", False).endswith("generic-ext4-combined.img.gz")
    assert oi.image_basename("25.12.6", True).endswith("generic-ext4-combined-efi.img.gz")
    assert "25.12.6" in oi.image_url("25.12.6", False)


def test_root_partition_index_prefers_largest_linux():
    table = {
        "partitiontable": {
            "partitions": [
                {"node": "/tmp/x.img1", "start": 512, "size": 32768, "type": "83"},
                {"node": "/tmp/x.img2", "start": 33792, "size": 212992, "type": "83"},
                {
                    "node": "/tmp/x.img128",
                    "start": 34,
                    "size": 478,
                    "type": "21686148-6449-6E6F-744E-656564454649",
                },
            ]
        }
    }
    assert oi.root_partition_index(table) == 2


def test_confirm_block_refuses_noninteractive(tmp_path):
    fake = tmp_path / "fakeblk"
    fake.write_bytes(b"x" * 1024)
    with (
        mock.patch.object(oi, "is_block_device", return_value=True),
        mock.patch.object(iod, "device_size_bytes", return_value=1024 * 1024),
        mock.patch.object(iod.sys.stdin, "isatty", return_value=False),
    ):
        with pytest.raises(SystemExit, match="interactive"):
            iod.confirm_block_overwrite(fake)


def test_confirm_block_default_n(tmp_path):
    fake = tmp_path / "fakeblk"
    fake.write_bytes(b"x")
    stdin = io.StringIO("\n")
    stdin.isatty = lambda: True  # type: ignore[method-assign]
    with (
        mock.patch.object(oi, "is_block_device", return_value=True),
        mock.patch.object(iod, "device_size_bytes", return_value=1024),
        mock.patch.object(iod.sys, "stdin", stdin),
    ):
        with pytest.raises(SystemExit, match="aborted"):
            iod.confirm_block_overwrite(fake)


def test_board_d_all_physical_ports_script_has_no_wan():
    text = (ROOT / "packaging/board.d-99-default_network").read_text(encoding="utf-8")
    assert "ucidef_set_interface_lan" in text
    assert "ucidef_set_interface_wan" not in text
    assert "unbound WAN cards retained" in text
    assert "/sys/class/net/*" in text
    assert "readlink -f" in text
    assert "device/subsystem" in text
    assert "/sys/devices/virtual/*" in text
    assert "DEVTYPE=" in text
    assert "vlan" in text
    assert "phy80211" in text
    assert "ieee80211" in text
    assert "/sys/class/net/eth*" not in text


def test_first_boot_install_retains_unbound_wan_interfaces():
    text = (ROOT / "packaging/ezui-firstboot.init").read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh /etc/rc.common\n")
    assert "START=99" in text
    assert "uci -q show network.wan" in text
    assert "uci -q set network.wan=interface" in text
    assert "uci -q set network.wan.proto='dhcp'" in text
    assert "uci -q show network.wan6" in text
    assert "uci -q set network.wan6=interface" in text
    assert "uci -q set network.wan6.proto='dhcpv6'" in text
    assert "uci commit network" in text
    assert "python3 -m ezui.setup install /tmp/ezui.new --offline" in text
    assert "apk" not in text
    assert "rm -f /etc/rc.d/S99ezui-firstboot /etc/init.d/ezui-firstboot" in text


def test_gzip_uncompressed_size(tmp_path):
    raw = tmp_path / "raw.bin"
    raw.write_bytes(b"abcdefghij" * 1000)
    gz = tmp_path / "raw.bin.gz"

    with gzip.open(gz, "wb") as fh:
        fh.write(raw.read_bytes())
    assert iod.gzip_uncompressed_size(gz) == raw.stat().st_size


def test_assert_block_fits_image_refuses_small_disk(tmp_path):
    raw = tmp_path / "img.bin"
    raw.write_bytes(b"x" * 1024)
    gz = tmp_path / "img.bin.gz"

    with gzip.open(gz, "wb") as fh:
        fh.write(raw.read_bytes())
    disk = tmp_path / "disk"
    disk.write_bytes(b"")
    with (
        mock.patch.object(oi, "is_block_device", return_value=True),
        mock.patch.object(iod, "device_size_bytes", return_value=64 * 1024 * 1024),
    ):
        with pytest.raises(SystemExit, match="need at least"):
            iod.assert_block_fits_image(disk, gz)


def test_setup_offline_flag_skips_apk(monkeypatch):
    calls: list[str] = []

    import ezui.setup as setup

    def fake_install(new_dir: str, *, offline: bool = False) -> None:
        calls.append(str(offline))

    monkeypatch.setattr(setup, "install", fake_install)
    monkeypatch.setattr(setup.sys, "argv", ["ezui.setup", "install", "/tmp/x", "--offline"])
    setup.main()
    assert calls == ["True"]


def make_bundle(path, *, python="3.13", version="0.1.0", extra=()):
    metadata = {"python": python}
    if version is not None:
        metadata["version"] = version
    members = [
        ("build_info.json", json.dumps(metadata).encode()),
        ("ezui/__init__.py", b""),
        ("site/", None),
    ] + list(extra)
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members:
            member = tarfile.TarInfo(name)
            if data is None:
                member.type = tarfile.DIRTYPE
            elif isinstance(data, tarfile.TarInfo):
                member = data
                data = b""
            else:
                member.size = len(data)
            archive.addfile(member, io.BytesIO(data) if data is not None else None)
    return path


@pytest.fixture
def synthetic_links(monkeypatch):
    # CIFS workspace has no symlinks. Model inspection only; native image proof
    # must separately establish kernel symlink/mode/ownership behavior.
    links = {}
    actual_resolve, actual_stat = Path.resolve, Path.stat
    actual_link, actual_read = Path.is_symlink, Path.read_text

    def translated(path):
        for link, target in sorted(
            links.items(), key=lambda item: len(item[0].parts), reverse=True
        ):
            if path == link or path.is_relative_to(link):
                return target / path.relative_to(link)
        return path

    monkeypatch.setattr(
        Path, "resolve", lambda path, *a, **kw: actual_resolve(translated(path), *a, **kw)
    )
    monkeypatch.setattr(
        Path, "stat", lambda path, *a, **kw: actual_stat(translated(path), *a, **kw)
    )
    monkeypatch.setattr(Path, "is_symlink", lambda path: path in links or actual_link(path))
    monkeypatch.setattr(
        Path, "read_text", lambda path, *a, **kw: actual_read(translated(path), *a, **kw)
    )

    def link(path, target):
        if path not in links:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        links[path] = target if target.is_absolute() else path.parent / target

    return link


@pytest.fixture
def prepared_inputs(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    image = tmp_path / "stock.img.gz"
    image.write_bytes(gzip.compress(b"original image"))
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(oi, "CACHE", cache)
    # Cache policy has dedicated synthetic metadata tests; CIFS reports0777.
    monkeypatch.setattr(oi, "ensure_cache_dir", lambda: None)
    (tmp_path / "sys-block").mkdir()
    monkeypatch.setattr(iod, "SYS_BLOCK", tmp_path / "sys-block")
    monkeypatch.setattr(iod, "swap_devices", lambda: (set(), set()))
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/test/" + name)
    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")
    monkeypatch.setattr(oi, "download_image", lambda *args: image)
    monkeypatch.setattr(oi, "grow_root_partition", lambda path: None)
    monkeypatch.setattr(iod, "customize_root", lambda *args: None)
    return bundle, image


@pytest.mark.parametrize(
    "reason",
    ["alias", "mounted-child", "holder", "swap", "inspect", "btrfs", "anon-swap"],
    ids=["alias", "mounted-child", "holder", "swap", "inspect", "btrfs", "anon-swap"],
)
def test_s10_safety_rejections_preserve_destination(
    tmp_path, monkeypatch, prepared_inputs, reason, synthetic_links
):
    bundle, _ = prepared_inputs
    disk = tmp_path / "disk"
    disk.write_bytes(b"sentinel disk bytes")
    alias = tmp_path / "by-id"
    synthetic_links(alias, disk)
    original_stat = Path.stat
    info = original_stat(disk)
    fake = SimpleNamespace(
        **{
            name: getattr(info, name)
            for name in (
                "st_dev",
                "st_ino",
                "st_size",
                "st_uid",
                "st_gid",
                "st_mtime_ns",
                "st_ctime_ns",
            )
        },
        st_mode=stat.S_IFBLK | 0o600,
        st_rdev=os.makedev(8, 0),
    )

    def disk_stat(path, *args, **kwargs):
        return fake if path == disk else original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", disk_stat)
    monkeypatch.setattr(iod, "block_nodes", lambda number: {"8:0", "8:1", "253:0"})
    monkeypatch.setattr(
        iod,
        "mounted_devices",
        lambda: (
            {"8:1"}
            if reason in {"alias", "mounted-child"}
            else {"253:0"}
            if reason == "holder"
            else set()
        ),
    )
    if reason == "swap":
        monkeypatch.setattr(iod, "swap_devices", lambda: ({"8:1"}, set()))
    if reason == "btrfs":
        inventory = tmp_path / "mountinfo"
        inventory.write_text(f"1 2 0:40 / /mnt rw - btrfs {disk} rw\n")
        original_mounts = _load_install_on_disk().mounted_devices
        monkeypatch.setattr(iod, "mounted_devices", lambda: original_mounts(inventory))
    if reason == "anon-swap":
        monkeypatch.setattr(iod, "swap_devices", lambda: ({"0:40"}, set()))
    if reason == "inspect":

        def failed():
            raise SystemExit("cannot inspect mounts")

        monkeypatch.setattr(iod, "mounted_devices", failed)
    with pytest.raises(SystemExit, match="mounted|swap|inspect"):
        iod.install_on_disk(alias if reason == "alias" else disk, uefi=False, ezui_tar=bundle)
    assert disk.read_bytes() == b"sentinel disk bytes"
    assert not list(tmp_path.glob("ezui-image-*"))


@pytest.mark.parametrize(
    "failure",
    ["bundle", "release", "gzip", "tool", "dependency", "geometry", "system-exit"],
    ids=["bundle", "release", "gzip", "tool", "dependency", "geometry", "system-exit"],
)
def test_preparation_failure_preserves_sentinel(tmp_path, monkeypatch, prepared_inputs, failure):
    bundle, image = prepared_inputs
    disk = tmp_path / "disk"
    disk.write_bytes(b"keep destination")
    if failure == "bundle":
        make_bundle(bundle, python="3.12")
    elif failure == "release":
        monkeypatch.setattr(oi, "latest_version", lambda: "26.01.0")
    elif failure == "gzip":
        image.write_bytes(b"invalid gzip")
    elif failure == "tool":
        monkeypatch.setattr(iod.shutil, "which", lambda name: None)
    else:

        def fail(*args):
            raise SystemExit(failure)

        if failure == "geometry":
            monkeypatch.setattr(oi, "grow_root_partition", fail)
        else:
            monkeypatch.setattr(iod, "customize_root", fail)
    with pytest.raises(SystemExit):
        iod.install_on_disk(disk, uefi=False, ezui_tar=bundle)
    assert disk.read_bytes() == b"keep destination"
    assert not list(tmp_path.glob("ezui-image-*"))


def test_file_publication_preserves_mode_owner_and_alias(
    tmp_path, monkeypatch, prepared_inputs, synthetic_links
):
    bundle, _ = prepared_inputs
    disk = tmp_path / "disk"
    disk.write_bytes(b"old")
    disk.chmod(0o640)
    before = disk.stat()
    alias = tmp_path / "alias"
    synthetic_links(alias, disk)
    # CIFS can update cached timestamps after chmod returns. Keep synthetic
    # inspection stable during preparation; native proof checks real metadata.
    actual_stat = Path.stat
    with monkeypatch.context() as inspection:
        inspection.setattr(
            Path,
            "stat",
            lambda path, *a, **kw: before if path == disk else actual_stat(path, *a, **kw),
        )
        iod.install_on_disk(alias, uefi=True, ezui_tar=bundle)
    assert alias.is_symlink()
    assert disk.stat().st_size == 512 * 1024 * 1024
    assert stat.S_IMODE(disk.stat().st_mode) == stat.S_IMODE(before.st_mode)
    assert (disk.stat().st_uid, disk.stat().st_gid) == (before.st_uid, before.st_gid)
    with disk.open("rb") as source:
        assert source.read(14) == b"original image"
    assert not list(tmp_path.glob("ezui-image-*"))


def test_replaced_alias_rejected_before_publication(
    tmp_path, monkeypatch, prepared_inputs, synthetic_links
):
    bundle, _ = prepared_inputs
    first, second, alias = [tmp_path / name for name in ("first", "second", "alias")]
    first.write_bytes(b"first sentinel")
    second.write_bytes(b"second sentinel")
    synthetic_links(alias, first)

    def switch(*args):
        synthetic_links(alias, second)

    monkeypatch.setattr(iod, "customize_root", switch)
    with pytest.raises(SystemExit, match="changed"):
        iod.install_on_disk(alias, uefi=False, ezui_tar=bundle)
    assert first.read_bytes() == b"first sentinel"
    assert second.read_bytes() == b"second sentinel"


@pytest.mark.parametrize(
    "kind", ["directory", "fifo", "dangling"], ids=["directory", "fifo", "dangling"]
)
def test_invalid_destination_type(tmp_path, monkeypatch, kind, synthetic_links):
    target = tmp_path / "target"
    if kind == "directory":
        target.mkdir()
    elif kind == "fifo":
        target.write_bytes(b"fifo placeholder")
        actual = Path.stat

        def fifo_stat(path, *args, **kwargs):
            info = actual(path, *args, **kwargs)
            if path != target:
                return info
            return SimpleNamespace(st_mode=stat.S_IFIFO)

        monkeypatch.setattr(Path, "stat", fifo_stat)
    else:
        synthetic_links(target, tmp_path / "missing")
    with pytest.raises(SystemExit, match="destination|DEVICE"):
        iod.destination_identity(target)


@pytest.fixture
def sys_graph(tmp_path, synthetic_links):
    root = tmp_path / "sys"
    root.mkdir()
    nodes = {}
    for name, number in [
        ("nvme0n1", "259:0"),
        ("nvme0n1p1", "259:1"),
        ("nvme0n10", "259:10"),
        ("dm-0", "253:0"),
        ("dm-1", "253:1"),
    ]:
        node = root / "devices" / name
        node.mkdir(parents=True)
        (node / "dev").write_text(number)
        (node / "holders").mkdir()
        synthetic_links(root / number, node)
        nodes[name] = node
    child = nodes["nvme0n1p1"]
    (child / "partition").write_text("1")
    synthetic_links(nodes["nvme0n1"] / child.name, child)
    synthetic_links(child / "holders/dm-0", nodes["dm-0"])
    synthetic_links(nodes["dm-0"] / "holders/dm-1", nodes["dm-1"])
    return root, nodes


def test_graph_partitions_recursive_holders_and_cycle(sys_graph, synthetic_links):
    root, nodes = sys_graph
    synthetic_links(nodes["dm-1"] / "holders/dm-0", nodes["dm-0"])
    assert iod.block_nodes("259:0", sys_dev=root) == {"259:0", "259:1", "253:0", "253:1"}


@pytest.mark.parametrize(
    "failure",
    ["partition", "missing", "inconsistent", "broken-holder"],
    ids=["partition", "missing", "inconsistent", "broken-holder"],
)
def test_unknown_graph_refuses(sys_graph, failure, synthetic_links):
    root, nodes = sys_graph
    if failure == "inconsistent":
        (nodes["dm-0"] / "dev").write_text("bad")
    elif failure == "broken-holder":
        synthetic_links(nodes["dm-0"] / "holders/missing", root / "absent")
    number = "259:1" if failure == "partition" else "8:99" if failure == "missing" else "259:0"
    with pytest.raises(SystemExit, match="partition|inspect"):
        iod.block_nodes(number, sys_dev=root)


@pytest.mark.parametrize(
    "content",
    ["", "bad", "1 2 bad / / rw - ext4 /dev/x rw\n"],
    ids=["empty", "short", "invalid-identity"],
)
def test_bad_mount_inventory_refuses(tmp_path, content):
    inventory = tmp_path / "mountinfo"
    inventory.write_text(content)
    with pytest.raises(SystemExit, match="inspect mounts"):
        iod.mounted_devices(inventory)


def test_mount_inventory_identities_and_missing_inspector(tmp_path):
    inventory = tmp_path / "mountinfo"
    inventory.write_text("1 2 253:1 / /mnt rw - ext4 /dev/mapper/alias rw\n")
    assert iod.mounted_devices(inventory) == {"253:1"}
    with pytest.raises(SystemExit, match="inspect mounts"):
        iod.mounted_devices(tmp_path / "absent")


def test_empty_and_file_swap_inventory(tmp_path):
    inventory = tmp_path / "swaps"
    header = "Filename\tType\tSize\tUsed\tPriority\n"
    inventory.write_text(header)
    assert iod.swap_devices(inventory) == (set(), set())
    swap = tmp_path / "swap file"
    swap.write_bytes(b"swap")
    name = str(swap).replace(" ", "\\040")
    inventory.write_text(header + f"{name} file 1024 0 -2\n")
    info = swap.stat()
    devices, files = iod.swap_devices(inventory)
    assert devices == {f"{os.major(info.st_dev)}:{os.minor(info.st_dev)}"}
    assert files == {(info.st_dev, info.st_ino)}
    inventory.write_text(header + "invalid\n")
    with pytest.raises(SystemExit, match="active swap"):
        iod.swap_devices(inventory)


@pytest.mark.parametrize("damage", ["crc", "truncated", "empty"], ids=["crc", "truncated", "empty"])
def test_gzip_stream_integrity(tmp_path, damage):
    raw = gzip.compress(b"image" * 100)
    if damage == "crc":
        raw = raw[:-8] + bytes([raw[-8] ^ 255]) + raw[-7:]
    elif damage == "truncated":
        raw = raw[:-3]
    else:
        raw = gzip.compress(b"")
    image = tmp_path / "image.gz"
    image.write_bytes(raw)
    with pytest.raises(SystemExit, match="gzip"):
        iod.gzip_uncompressed_size(image)


def test_gzip_multiple_members_counted(tmp_path):
    image = tmp_path / "image.gz"
    image.write_bytes(gzip.compress(b"first") + gzip.compress(b"second"))
    assert iod.gzip_uncompressed_size(image) == 11


@pytest.mark.parametrize(
    "member",
    ["../escape", "/absolute", "site/../escape", "build_info.json", "site"],
    ids=["parent", "absolute", "embedded-parent", "duplicate", "directory-duplicate"],
)
def test_bundle_unsafe_or_duplicate_members(tmp_path, member):
    bundle = make_bundle(tmp_path / "bad.tar.gz", extra=[(member, b"bad")])
    with pytest.raises(SystemExit, match="bundle"):
        iod.validate_bundle(bundle)


@pytest.mark.parametrize(
    "kind",
    [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE],
    ids=["symlink", "hardlink", "fifo"],
)
def test_bundle_disallows_links_and_special_files(tmp_path, kind):
    member = tarfile.TarInfo("site/link")
    member.type = kind
    member.linkname = "/outside"
    bundle = make_bundle(tmp_path / "bad.tar.gz", extra=[("ignored", member)])
    with pytest.raises(SystemExit, match="bundle"):
        iod.validate_bundle(bundle)


def test_bundle_requires_valid_version(tmp_path):
    bundle = make_bundle(tmp_path / "missing-version.tar.gz", version=None)
    with pytest.raises(SystemExit, match="version"):
        iod.validate_bundle(bundle)
    make_bundle(bundle, version="bad-version")
    with pytest.raises(SystemExit, match="version"):
        iod.validate_bundle(bundle)


def test_bundle_limits_and_regular_parent(tmp_path, monkeypatch):
    bundle = make_bundle(
        tmp_path / "bundle.tar.gz", extra=[("file", b"data"), ("file/child", b"x")]
    )
    with pytest.raises(SystemExit, match="file used as directory"):
        iod.validate_bundle(bundle)
    make_bundle(bundle)
    monkeypatch.setattr(iod, "MAX_BUNDLE_MEMBERS", 1)
    with pytest.raises(SystemExit, match="limits"):
        iod.validate_bundle(bundle)


@pytest.mark.parametrize(
    "absolute", [False, True], ids=["relative-factory-symlink", "absolute-factory-symlink"]
)
def test_image_symlink_cannot_redirect_host_write(tmp_path, absolute, synthetic_links):
    tree, outside = tmp_path / "tree", tmp_path / "outside"
    tree.mkdir()
    outside.mkdir()
    (outside / "sentinel").write_bytes(b"keep")
    synthetic_links(tree / "etc", outside if absolute else Path("../outside"))
    with pytest.raises(SystemExit, match="symlink"):
        oi.tree_path(tree, "etc/sentinel")
    assert (outside / "sentinel").read_bytes() == b"keep"


def test_sparse_copy_is_byte_exact_and_never_overwrites_existing(tmp_path):
    source, output = tmp_path / "source", tmp_path / "output"
    data = b"a" + b"\0" * (2 * 1024 * 1024) + b"z" + b"\0" * 4096
    source.write_bytes(data)
    oi.copy_sparse(source, output)
    assert output.read_bytes() == data
    with pytest.raises(FileExistsError):
        oi.copy_sparse(source, output)
    assert output.read_bytes() == data


def test_sparse_stream_preserves_zero_blocks_between_data_and_at_end():
    class Output(io.BytesIO):
        written = 0

        def write(self, data):
            self.written += len(data)
            return super().write(data)

    data = b"a" * 4096 + b"\0" * 4096 + b"z" * 4096 + b"\0" * 4096
    output = Output()
    oi.copy_sparse_stream(io.BytesIO(data), output)
    assert output.tell() == len(data)
    assert output.getvalue() == data[:-4096]
    assert output.written == 8192


def test_rootfs_assembly_preserves_prefix_suffix_and_zero_overwrites(tmp_path):
    disk, rootfs = tmp_path / "disk", tmp_path / "rootfs"
    disk.write_bytes(b"a" * 512 + b"x" * 1024 + b"z" * 512)
    rootfs.write_bytes(b"\0" * 1024)
    oi.write_rootfs(disk, rootfs, 1, 2)
    assert disk.read_bytes() == b"a" * 512 + b"\0" * 1024 + b"z" * 512
    assert sorted(path.name for path in tmp_path.iterdir()) == ["disk", "rootfs"]


def test_subprocess_timeout_becomes_bounded_failure(monkeypatch):
    def timeout(argv, **kwargs):
        assert kwargs["timeout"] == 300
        raise oi.CommandError(argv[0], 124, "timeout")

    monkeypatch.setattr(oi, "run_installer", timeout)
    with pytest.raises(SystemExit, match="could not complete"):
        oi.run(["test-tool"])


def test_download_systemexit_cleans_owned_partial(tmp_path, monkeypatch):
    existing = tmp_path / "download"
    existing.write_bytes(b"old")

    def failed(*args, **kwargs):
        raise SystemExit("download failed")

    monkeypatch.setattr(oi.urllib.request, "urlopen", failed)
    with pytest.raises(SystemExit, match="download failed"):
        oi.download("https://example.invalid/input", existing)
    assert existing.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [existing]


@pytest.mark.parametrize(
    "label,root_type,boot_type",
    [
        ("dos", "83", "83"),
        ("gpt", "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"),
    ],
    ids=["bios", "efi"],
)
def test_supported_partition_geometry(tmp_path, monkeypatch, label, root_type, boot_type):
    disk = tmp_path / "image"
    disk.write_bytes(b"\0" * 512 * 64)
    table = {
        "partitiontable": {
            "label": label,
            "sectorsize": 512,
            "firstlba": 1,
            "lastlba": 63,
            "partitions": [
                {"node": "disk1", "start": 1, "size": 10, "type": boot_type},
                {"node": "disk2", "start": 11, "size": 40, "type": root_type},
            ],
        }
    }
    monkeypatch.setattr(oi, "sfdisk_json", lambda path: table)
    assert oi.partition_geometry(disk) == (11, 40)


@pytest.mark.parametrize(
    "damage",
    ["overlap", "outside", "negative", "bool", "sector", "efi-only", "not-last", "duplicate"],
    ids=["overlap", "outside", "negative", "bool", "sector", "efi-only", "not-last", "duplicate"],
)
def test_invalid_partition_geometry(tmp_path, monkeypatch, damage):
    disk = tmp_path / "image"
    disk.write_bytes(b"\0" * 512 * 64)
    header = {
        "label": "dos",
        "sectorsize": 512,
        "partitions": [
            {"node": "disk1", "start": 1, "size": 10, "type": "83"},
            {"node": "disk2", "start": 11, "size": 40, "type": "83"},
        ],
    }
    first, root = header["partitions"]
    if damage == "overlap":
        root["start"] = 10
    elif damage == "outside":
        root["size"] = 100
    elif damage == "negative":
        root["start"] = -1
    elif damage == "bool":
        root["size"] = True
    elif damage == "sector":
        header["sectorsize"] = 4096
    elif damage == "efi-only":
        first["type"] = root["type"] = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
    elif damage == "not-last":
        first["type"], root["type"] = "83", "ef"
    else:
        root["node"] = "disk1"
    monkeypatch.setattr(oi, "sfdisk_json", lambda path: {"partitiontable": header})
    with pytest.raises(SystemExit, match="partition"):
        oi.partition_geometry(disk)


def make_image_tree(tmp_path):
    tree = tmp_path / "tree"
    (tree / "tmp").mkdir(parents=True)
    (tree / "etc").mkdir()
    (tree / "lib/modules/6.12.112").mkdir(parents=True)
    (tree / "etc/openwrt_release").write_text("DISTRIB_RELEASE='25.12.6'\n")
    (tree / "etc/resolv.conf").write_bytes(b"original resolver")
    return tree


def native_catalog_rows():
    rows = [
        {"name": "python3", "version": "3.13", "file-size": 6, "installed-size": 20},
        {"name": "ca-bundle", "version": "1", "file-size": 3, "installed-size": 10},
        {"name": "adblock", "version": "1", "file-size": 8, "installed-size": 25},
        {"name": "mdns-repeater", "version": "1", "file-size": 6, "installed-size": 21},
        {"name": "openssl-util", "version": "1", "file-size": 4, "installed-size": 15},
        {"name": "tailscale", "version": "1", "file-size": 10, "installed-size": 30},
        {"name": "kmod-tun", "version": "1", "file-size": 5, "installed-size": 12},
        {"name": "libdep", "version": "1", "file-size": 10, "installed-size": 30},
    ]
    for row in rows:
        row["download-url"] = f"file:///tmp/ezui-apk-work/base/{row['name']}-{row['version']}.apk"
        row["repositories"] = ["file:///tmp/ezui-apk-work/base/packages.adb"]
    return rows


def fake_apk_download(url, target, **kwargs):
    if target.name == "packages.adb":
        data = b"signed catalog"
    elif target.name.startswith("python3-"):
        data = b"python"
    elif target.name.startswith("ca-bundle-"):
        data = b"CA!"
    elif target.name.startswith("adblock-"):
        data = b"adblock!"
    elif target.name.startswith("mdns-repeater-"):
        data = b"mdns!!"
    elif target.name.startswith("openssl-util-"):
        data = b"ssl!"
    elif target.name.startswith("tailscale-"):
        data = b"tailscale!"
    elif target.name.startswith("kmod-tun-"):
        data = b"tun!!"
    else:
        data = b"dependency"
    if "expected_size" in kwargs:
        assert kwargs["expected_size"] == len(data)
    target.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def fake_native_phase(tree, argv):
    work = tree / "tmp/ezui-apk-work"
    if "query" in argv:
        assert "--no-network" in argv and "--no-cache" in argv
        assert argv[argv.index("--from") + 1] == "repositories"
        assert {
            "python3",
            "ca-bundle",
            "adblock",
            "mdns-repeater",
            "openssl-util",
            "tailscale",
            "kmod-tun",
        } <= set(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps(native_catalog_rows()), "")
    if "fetch" in argv:
        assert {
            "python3=3.13",
            "ca-bundle=1",
            "adblock=1",
            "mdns-repeater=1",
            "openssl-util=1",
            "tailscale=1",
            "kmod-tun=1",
            "libdep=1",
        } <= set(argv)
        for row in native_catalog_rows():
            filename = f"{row['name']}-{row['version']}.apk"
            (work / "authenticated" / filename).write_bytes((work / "base" / filename).read_bytes())
    return subprocess.CompletedProcess(argv, 0, "", "")


def test_native_apk_fetch_closure_then_offline_install(tmp_path, monkeypatch):
    tree = make_image_tree(tmp_path)
    installed = tree / "installed"
    simulated = False
    monkeypatch.setattr(oi, "download", fake_apk_download)

    def apk(argv, **kwargs):
        nonlocal simulated
        assert argv[:3] == ["chroot", str(tree), "/usr/bin/apk"]
        assert "--repositories-file" in argv and "--no-cache" in argv
        if "query" in argv:
            assert "ip-full" in argv
        if "add" in argv:
            assert {"--no-network", "--no-scripts", "--no-commit-hooks"} <= set(argv)
            assert "--allow-untrusted" not in argv
            assert (
                "adblock=1" in argv
                and "mdns-repeater=1" in argv
                and "openssl-util=1" in argv
                and "tailscale=1" in argv
                and "kmod-tun=1" in argv
                and "libdep=1" in argv
            )
            assert not any(arg.endswith(".apk") for arg in argv)
            if "--simulate" in argv:
                simulated = True
            else:
                assert simulated
                installed.write_bytes((tree / "tmp/ezui-apk-work/base/libdep-1.apk").read_bytes())
                (tree / "usr/bin").mkdir(parents=True, exist_ok=True)
                (tree / "bin").mkdir(exist_ok=True)
                (tree / "bin/busybox").write_bytes(b"busybox")
                (tree / "usr/libexec").mkdir(exist_ok=True)
                (tree / "lib/apk/packages").mkdir(parents=True, exist_ok=True)
                (tree / "usr/bin/gawk").write_bytes(b"awk")
                (tree / "usr/libexec/sort-coreutils").write_bytes(b"sort")
                (tree / "usr/bin/sort").symlink_to("../../bin/busybox")
                (tree / "usr/bin/awk").symlink_to("../../bin/busybox")
                (tree / "lib/apk/packages/coreutils-sort.alternatives").write_text(
                    "300:/usr/bin/sort:/usr/libexec/sort-coreutils\n"
                )
                (tree / "lib/apk/packages/gawk.alternatives").write_text(
                    "200:/usr/bin/awk:/usr/bin/gawk\n"
                )
        return fake_native_phase(tree, argv)

    monkeypatch.setattr(oi, "run", apk)
    oi.install_apks_in_tree(tree, "25.12.6", extra_roots=("ip-full", "ip-full"))
    assert installed.read_bytes() == b"dependency"
    assert (tree / "usr/bin/sort").readlink() == Path("/usr/libexec/sort-coreutils")
    assert (tree / "usr/bin/awk").readlink() == Path("/usr/bin/gawk")
    assert list((tree / "tmp").iterdir()) == []
    assert (tree / "etc/resolv.conf").read_bytes() == b"original resolver"


def test_install_apks_in_tree_rejects_invalid_extra_root(tmp_path):
    tree = make_image_tree(tmp_path)
    with pytest.raises(SystemExit, match="invalid APK root"):
        oi.install_apks_in_tree(tree, "25.12.6", extra_roots=("bad root",))


def test_apply_alternatives_selects_highest_priority_and_replaces_files(tmp_path):
    tree = tmp_path / "tree"
    for relative in ("usr/bin", "usr/libexec", "lib/apk/packages", "bin"):
        (tree / relative).mkdir(parents=True)
    (tree / "bin/busybox").write_bytes(b"busybox")
    (tree / "usr/bin/sort").symlink_to("../../bin/busybox")
    (tree / "usr/bin/awk").write_bytes(b"old awk")
    for source in ("usr/libexec/sort-coreutils", "usr/bin/gawk", "usr/bin/old-sort"):
        (tree / source).write_bytes(b"#!")
    (tree / "lib/apk/packages/old.alternatives").write_text("150:/usr/bin/sort:/usr/bin/old-sort\n")
    (tree / "lib/apk/packages/sort.alternatives").write_text(
        "300:/usr/bin/sort:/usr/libexec/sort-coreutils\n"
    )
    (tree / "lib/apk/packages/tools.alternatives").write_text(
        "200:/usr/bin/awk:/usr/bin/gawk 100:/usr/bin/awk:/usr/bin/old-sort\n"
    )

    oi.apply_alternatives(tree)

    assert (tree / "usr/bin/sort").readlink() == Path("/usr/libexec/sort-coreutils")
    assert (tree / "usr/bin/awk").readlink() == Path("/usr/bin/gawk")
    oi.verify_alternatives(tree)


@pytest.mark.parametrize(
    ("metadata", "message"),
    [
        ("300:/usr/bin/sort", "invalid APK alternative entry"),
        ("nope:/usr/bin/sort:/usr/bin/gawk", "invalid APK alternative priority"),
        ("300:/usr/bin/../escape:/usr/bin/gawk", "unsafe APK alternative target"),
        ("300:/usr/bin/sort:/usr/bin/../escape", "unsafe APK alternative source"),
        ("300:/usr/bin/sort:/usr/bin/missing", "APK alternative source missing"),
        ("300:/usr/bin/missing/sort:/usr/bin/gawk", "APK alternative target directory missing"),
        ("300:/usr/bin/sort:/usr/bin/gawk", "APK alternative target is a directory"),
    ],
    ids=[
        "entry",
        "priority",
        "unsafe-target",
        "unsafe-source",
        "missing-source",
        "missing-target-directory",
        "target-directory",
    ],
)
def test_apply_alternatives_rejects_bad_metadata(tmp_path, metadata, message):
    tree = tmp_path / "tree"
    for relative in ("usr/bin", "lib/apk/packages"):
        (tree / relative).mkdir(parents=True)
    source = tree / "usr/bin/gawk"
    source.write_bytes(b"#!")
    if "target is a directory" in message:
        (tree / "usr/bin/sort").mkdir()
    (tree / "lib/apk/packages/pkg.alternatives").write_text(metadata + "\n")

    with pytest.raises(SystemExit, match=message):
        oi.apply_alternatives(tree)


def test_apply_alternatives_refuses_symlink_ancestors(tmp_path):
    tree = tmp_path / "tree"
    (tree / "usr").mkdir(parents=True)
    (tree / "lib/apk/packages").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (tree / "usr/bin").symlink_to(outside)
    (tree / "lib/apk/packages/pkg.alternatives").write_text("300:/usr/bin/sort:/usr/bin/gawk\n")

    with pytest.raises(SystemExit, match="symlink"):
        oi.apply_alternatives(tree)
    with pytest.raises(SystemExit, match="symlink"):
        oi.verify_alternatives(tree)


@pytest.mark.parametrize("fault", ["missing", "file", "wrong"])
def test_verify_alternatives_requires_required_links(tmp_path, fault):
    tree = tmp_path / "tree"
    (tree / "usr/bin").mkdir(parents=True)
    (tree / "usr/bin/sort").symlink_to("/usr/libexec/sort-coreutils")
    if fault == "file":
        (tree / "usr/bin/awk").write_bytes(b"busybox")
    elif fault == "wrong":
        (tree / "usr/bin/awk").symlink_to("/usr/libexec/sort-coreutils")

    with pytest.raises(SystemExit, match="image alternative missing or wrong"):
        oi.verify_alternatives(tree)


@pytest.mark.parametrize(
    "failure",
    [
        "download",
        "query",
        "fetch",
        "simulate",
        "install",
        "empty",
        "catalog-change",
        "size",
        "extra",
        "missing",
        "digest",
    ],
    ids=[
        "index-unavailable",
        "query-error",
        "fetch-error",
        "offline-unsatisfied",
        "install-failure",
        "empty-closure",
        "catalog-changed",
        "size-mismatch",
        "extra-package",
        "missing-package",
        "content-mismatch",
    ],
)
def test_native_apk_failure_cleans_stage(tmp_path, monkeypatch, failure):
    tree = make_image_tree(tmp_path)

    def download(*args, **kwargs):
        if failure == "download":
            raise SystemExit("APK index unavailable")
        return fake_apk_download(*args, **kwargs)

    monkeypatch.setattr(oi, "download", download)

    def apk(argv, **kwargs):
        operation = (
            "query"
            if "query" in argv
            else "fetch"
            if "fetch" in argv
            else "simulate"
            if "--simulate" in argv
            else "install"
        )
        if operation == failure:
            raise SystemExit("native APK failed")
        result = fake_native_phase(tree, argv)
        if operation == "query" and failure == "empty":
            return subprocess.CompletedProcess(argv, 0, "[]", "ERROR: missing dependency")
        if operation == "fetch":
            work = tree / "tmp/ezui-apk-work"
            stage = work / "authenticated"
            if failure == "catalog-change":
                (work / "base/packages.adb").write_bytes(b"changed catalog")
            elif failure == "size":
                (stage / "libdep-1.apk").write_bytes(b"short")
            elif failure == "extra":
                (stage / "extra.apk").write_bytes(b"extra")
            elif failure == "missing":
                (stage / "libdep-1.apk").unlink()
            elif failure == "digest":
                (stage / "libdep-1.apk").write_bytes(b"XXXXXXXXXX")
        return result

    monkeypatch.setattr(oi, "run", apk)
    with pytest.raises(SystemExit, match="APK"):
        oi.install_apks_in_tree(tree, "25.12.6")
    assert list((tree / "tmp").iterdir()) == []
    assert (tree / "etc/resolv.conf").read_bytes() == b"original resolver"


def test_native_apk_refuses_wrong_image_release(tmp_path, monkeypatch):
    tree = make_image_tree(tmp_path)

    def forbidden(*args, **kwargs):
        raise AssertionError("wrong release reached package execution")

    monkeypatch.setattr(oi, "run", forbidden)
    with pytest.raises(SystemExit, match="release"):
        oi.install_apks_in_tree(tree, "25.12.5")
    assert list((tree / "tmp").iterdir()) == []
    assert (tree / "etc/resolv.conf").read_bytes() == b"original resolver"


@pytest.mark.parametrize(
    "code",
    [2, 4, 8, 16, 32, 128],
    ids=["reboot", "uncorrected", "operational", "usage", "cancel", "library"],
)
def test_fsck_unacceptable_status_refuses(monkeypatch, code):
    monkeypatch.setattr(
        oi, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, code, "bad", "fs")
    )
    with pytest.raises(SystemExit, match="filesystem check"):
        oi.check_filesystem(Path("/owned/rootfs"), repair=True)


def test_regular_destination_used_as_loop_or_swap_is_refused(tmp_path, monkeypatch):
    disk = tmp_path / "disk"
    disk.write_bytes(b"keep")
    sys_block = tmp_path / "sys"
    backing = sys_block / "loop0/loop/backing_file"
    backing.parent.mkdir(parents=True)
    backing.write_text(str(disk))
    monkeypatch.setattr(iod, "SYS_BLOCK", sys_block)
    monkeypatch.setattr(iod, "swap_devices", lambda: (set(), set()))
    with pytest.raises(SystemExit, match="loop"):
        iod.assert_device_safe(disk)
    info = disk.stat()
    monkeypatch.setattr(iod, "swap_devices", lambda: (set(), {(info.st_dev, info.st_ino)}))
    with pytest.raises(SystemExit, match="swap"):
        iod.assert_device_safe(disk)
    assert disk.read_bytes() == b"keep"


def test_input_cache_alias_is_rejected_without_mutation(
    tmp_path, monkeypatch, prepared_inputs, synthetic_links
):
    bundle, _ = prepared_inputs
    cache = oi.CACHE
    cached = cache / "apks-25.12.6/libdep-1.apk"
    cached.parent.mkdir()
    cached.write_bytes(b"cached input")
    output = tmp_path / "output"
    synthetic_links(output, cached)
    with pytest.raises(SystemExit, match="aliases input"):
        iod.install_on_disk(output, uefi=False, ezui_tar=bundle)
    assert cached.read_bytes() == b"cached input"


def test_sparse_copy_failure_leaves_existing_destination_and_cleans_prepared(
    tmp_path, monkeypatch, prepared_inputs
):
    bundle, _ = prepared_inputs
    disk = tmp_path / "disk"
    disk.write_bytes(b"sentinel")

    def failed_copy(*args, **kwargs):
        raise SystemExit("copy timed out")

    monkeypatch.setattr(oi, "copy_sparse_stream", failed_copy)
    with pytest.raises(SystemExit, match="copy timed out"):
        iod.install_on_disk(disk, uefi=False, ezui_tar=bundle)
    assert disk.read_bytes() == b"sentinel"
    assert not list(tmp_path.glob("ezui-image-*"))


@pytest.mark.parametrize(
    "failure",
    ["confirm", "safety", "descriptor"],
    ids=["refused-confirmation", "final-safety-recheck", "opened-identity-mismatch"],
)
def test_block_rejection_after_preparation_preserves_sentinel(
    tmp_path, monkeypatch, prepared_inputs, failure
):
    bundle, _ = prepared_inputs
    disk = tmp_path / "disk"
    disk.write_bytes(b"sentinel")
    actual_stat = Path.stat
    info = actual_stat(disk)
    fake = SimpleNamespace(
        **{
            name: getattr(info, name)
            for name in (
                "st_dev",
                "st_ino",
                "st_size",
                "st_uid",
                "st_gid",
                "st_mtime_ns",
                "st_ctime_ns",
            )
        },
        st_mode=stat.S_IFBLK | 0o600,
        st_rdev=os.makedev(8, 0),
    )
    monkeypatch.setattr(
        Path, "stat", lambda path, *a, **kw: fake if path == disk else actual_stat(path, *a, **kw)
    )
    monkeypatch.setattr(iod, "device_size_bytes", lambda path: 512 * 1024 * 1024)
    confirmed = False

    def confirm(path):
        nonlocal confirmed
        if failure == "confirm":
            raise SystemExit("aborted")
        confirmed = True

    def safety(path):
        if confirmed and failure == "safety":
            raise SystemExit("new mounted dependent")

    monkeypatch.setattr(iod, "confirm_block_overwrite", confirm)
    monkeypatch.setattr(iod, "assert_device_safe", safety)
    # Descriptor points to regular sentinel, never a real device. fstat therefore
    # rejects substituted regular file even though path inspection saw fake block.
    with pytest.raises(SystemExit, match="aborted|mounted|opened destination"):
        iod.install_on_disk(disk, uefi=False, ezui_tar=bundle)
    assert disk.read_bytes() == b"sentinel"
    assert not list(tmp_path.glob("ezui-image-*"))


def test_complete_download_is_published_and_partial_removed(tmp_path, monkeypatch):
    target = tmp_path / "input"
    target.write_bytes(b"old")
    monkeypatch.setattr(
        oi.urllib.request, "urlopen", lambda url, **kw: http_response(b"complete", url)
    )
    oi.download("https://example.invalid/input", target)
    assert target.read_bytes() == b"complete"
    assert list(tmp_path.iterdir()) == [target]


def test_download_deadline_preserves_prior_input(tmp_path, monkeypatch):
    target = tmp_path / "input"
    target.write_bytes(b"old")
    monkeypatch.setattr(oi.urllib.request, "urlopen", lambda url, **kw: http_response(b"new", url))
    times = iter([0, 301])
    monkeypatch.setattr(oi.time, "monotonic", lambda: next(times))
    with pytest.raises(SystemExit, match="timed out"):
        oi.download("https://example.invalid/input", target)
    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


def test_hardlinked_cache_input_refuses_before_download(tmp_path, monkeypatch, prepared_inputs):
    bundle, _ = prepared_inputs
    disk = tmp_path / "disk"
    disk.write_bytes(b"sentinel")
    cached = oi.CACHE / "other.img.gz"
    cached.write_bytes(b"cached")
    actual_samefile = Path.samefile
    monkeypatch.setattr(
        Path,
        "samefile",
        lambda path, other: (path == disk and other == cached) or actual_samefile(path, other),
    )

    def forbidden_download(*args):
        raise AssertionError("aliased target reached download")

    monkeypatch.setattr(oi, "download_image", forbidden_download)
    with pytest.raises(SystemExit, match="aliases input"):
        iod.install_on_disk(disk, uefi=False, ezui_tar=bundle)
    assert disk.read_bytes() == b"sentinel"
    assert cached.read_bytes() == b"cached"


def http_response(data, url):
    stream = io.BytesIO(data)
    stream.geturl = lambda: url
    return stream


@pytest.fixture
def cache_layout(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setattr(oi, "CACHE", cache)
    metadata = {
        path: SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0, st_gid=0, st_nlink=2)
        for path in cache.absolute().parents
    }
    metadata[cache] = SimpleNamespace(
        st_mode=stat.S_IFDIR | 0o700, st_uid=os.geteuid(), st_gid=os.getegid(), st_nlink=2
    )
    original = Path.lstat
    monkeypatch.setattr(
        Path, "lstat", lambda path: metadata[path] if path in metadata else original(path)
    )
    return cache, metadata


@pytest.mark.parametrize(
    "fault",
    ["owner", "writable", "symlink", "foreign-parent", "writable-parent", "foreign-sticky-parent"],
    ids=[
        "foreign-cache-owner",
        "writable-cache",
        "cache-link",
        "foreign-ancestor",
        "writable-ancestor",
        "foreign-sticky-ancestor",
    ],
)
def test_unsafe_cache_layout_rejected(cache_layout, fault):
    cache, metadata = cache_layout
    info = metadata[cache]
    if fault == "owner":
        info.st_uid = os.geteuid() + 1
    elif fault == "writable":
        info.st_mode |= 0o022
    elif fault == "symlink":
        info.st_mode = stat.S_IFLNK | 0o777
    else:
        parent = metadata[cache.parent]
        if fault in {"foreign-parent", "foreign-sticky-parent"}:
            parent.st_uid = os.geteuid() + 1
        if fault in {"writable-parent", "foreign-sticky-parent"}:
            parent.st_mode |= 0o022
        if fault == "foreign-sticky-parent":
            parent.st_mode |= stat.S_ISVTX
    with pytest.raises(SystemExit) as caught:
        oi.ensure_cache_dir()
    message = str(caught.value)
    assert "unsafe cache" in message
    assert "remove it" in message


def test_root_owned_sticky_ancestor_and_protected_cache_allowed(cache_layout):
    cache, metadata = cache_layout
    metadata[cache.parent] = SimpleNamespace(
        st_mode=stat.S_IFDIR | 0o1777, st_uid=0, st_gid=0, st_nlink=2
    )
    oi.ensure_cache_dir()
    assert cache.is_dir()


@pytest.mark.parametrize(
    "fault",
    ["owner", "writable", "symlink", "hardlink", "directory"],
    ids=["foreign-owner", "writable", "symlink", "hardlink", "directory"],
)
def test_untrusted_cached_entry_never_read(cache_layout, monkeypatch, fault):
    cache, metadata = cache_layout
    image = cache / oi.image_basename("25.12.6", False)
    image.write_bytes(b"untrusted")
    info = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o600, st_uid=os.geteuid(), st_gid=os.getegid(), st_nlink=1
    )
    metadata[image] = info
    if fault == "owner":
        info.st_uid += 1
    elif fault == "writable":
        info.st_mode |= 0o020
    elif fault == "symlink":
        info.st_mode = stat.S_IFLNK | 0o777
    elif fault == "hardlink":
        info.st_nlink = 2
    else:
        info.st_mode = stat.S_IFDIR | 0o700
    monkeypatch.setattr(oi, "fetch_text", lambda *args, **kw: "0" * 64 + " *" + image.name + "\n")
    with pytest.raises(SystemExit, match="unsafe cache"):
        oi.download_image("25.12.6", False)
    assert image.read_bytes() == b"untrusted"


@pytest.mark.parametrize(
    "fault",
    ["none", "wrong-hash", "missing", "duplicate", "malformed"],
    ids=[
        "valid-pinned-checksum",
        "mismatch",
        "missing-filename",
        "duplicate-filename",
        "malformed-manifest",
    ],
)
def test_official_checksum_binds_cached_image(cache_layout, monkeypatch, fault):
    cache, metadata = cache_layout
    image = cache / oi.image_basename("25.12.6", False)
    payload = gzip.compress(b"official stock")
    image.write_bytes(payload)
    metadata[image] = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o600, st_uid=os.geteuid(), st_gid=os.getegid(), st_nlink=1
    )
    digest = hashlib.sha256(payload).hexdigest()
    manifest = (
        f"{digest} *{image.name}\n"
        + "0" * 64
        + " *kmods/6.12.112-1-b4125196ecec75391093e1e2edeba490/"
        "kmod-ath10k-ct-6.12.112.2025.12.01~bb84e159-r1.apk\n"
    )
    if fault == "wrong-hash":
        manifest = "0" * 64 + " *" + image.name + "\n"
    elif fault == "missing":
        manifest = digest + " *different.img.gz\n"
    elif fault == "duplicate":
        manifest += manifest
    elif fault == "malformed":
        manifest = "<html>error</html>"

    def fetch(url, **kwargs):
        assert url == "https://downloads.openwrt.org/releases/25.12.6/targets/x86/64/sha256sums"
        assert kwargs["limit"] == 512 * 1024
        return manifest

    monkeypatch.setattr(oi, "fetch_text", fetch)
    if fault == "none":
        assert oi.download_image("25.12.6", False) == image
    else:
        with pytest.raises(SystemExit, match="checksum"):
            oi.download_image("25.12.6", False)
    assert image.read_bytes() == payload


def test_download_redirect_and_byte_limit_preserve_prior_file(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.write_bytes(b"keep")
    monkeypatch.setattr(
        oi.urllib.request,
        "urlopen",
        lambda *a, **kw: http_response(b"new", "http://untrusted.invalid/"),
    )
    with pytest.raises(SystemExit, match="redirected"):
        oi.download("https://example.invalid/pinned", target)
    monkeypatch.setattr(
        oi.urllib.request, "urlopen", lambda url, **kw: http_response(b"too large", url)
    )
    with pytest.raises(SystemExit, match="size limit"):
        oi.download("https://example.invalid/pinned", target, limit=1)
    assert target.read_bytes() == b"keep"
    assert list(tmp_path.iterdir()) == [target]


def test_download_checksum_mismatch_never_publishes(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.write_bytes(b"prior")
    monkeypatch.setattr(
        oi.urllib.request, "urlopen", lambda url, **kw: http_response(b"corrupt", url)
    )
    with pytest.raises(SystemExit, match="checksum"):
        oi.download("https://example.invalid/pinned", target, expected_sha256="0" * 64)
    assert target.read_bytes() == b"prior"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    "name",
    ["/absolute", "../parent", "dir/../alias", "./alias", "dir//alias", "control\tname"],
    ids=["absolute", "parent", "embedded-parent", "dot-alias", "duplicate-separator", "control"],
)
def test_checksum_manifest_rejects_unsafe_path_spellings(cache_layout, monkeypatch, name):
    cache, _ = cache_layout
    monkeypatch.setattr(oi, "fetch_text", lambda *a, **kw: "0" * 64 + " *" + name + "\n")
    with pytest.raises(SystemExit, match="checksum manifest"):
        oi.download_image("25.12.6", False)
    assert list(cache.iterdir()) == []


def test_checksum_manifest_unrelated_printable_names_are_data():
    name = "openwrt-25.12.6-x86-64-generic-ext4-combined.img.gz"
    digest = "a" * 64
    manifest = digest + " *" + name + "\n" + "b" * 64 + " *nested/package~1@tag=2 (release).apk\n"
    assert oi.image_checksum(manifest, name) == digest


@pytest.mark.parametrize(
    "fault",
    ["error", "bad-json", "empty", "duplicate", "unsafe", "size-bool", "missing-size", "oversized"],
    ids=[
        "native-zero-exit-error",
        "malformed-json",
        "empty",
        "duplicate-package",
        "unsafe-version",
        "boolean-size",
        "missing-size",
        "input-limit",
    ],
)
def test_native_catalog_rejects_invalid_or_partial_result(fault):
    rows = native_catalog_rows()
    stderr = ""
    if fault == "error":
        stderr = "ERROR: unable to select packages\n"
    elif fault == "empty":
        rows = []
    elif fault == "duplicate":
        rows.append(dict(rows[0]))
    elif fault == "unsafe":
        rows[0]["version"] = "../escape"
    elif fault == "size-bool":
        rows[0]["file-size"] = True
    elif fault == "missing-size":
        del rows[0]["installed-size"]
    elif fault == "oversized":
        rows[0]["file-size"] = 65 * 1024 * 1024
    output = "not json" if fault == "bad-json" else json.dumps(rows)
    with pytest.raises(SystemExit, match="invalid native APK closure"):
        oi.apk_catalog(subprocess.CompletedProcess(["query"], 0, output, stderr))


def test_actual_missing_native_dependency_preserves_destination(
    tmp_path, monkeypatch, prepared_inputs
):
    bundle, _ = prepared_inputs
    destination = tmp_path / "disk"
    destination.write_bytes(b"sentinel")
    tree = make_image_tree(tmp_path)

    def apk(argv, **kwargs):
        if "query" in argv:
            return subprocess.CompletedProcess(
                argv, 0, "[]", "ERROR: unavailable required Python dependency"
            )
        return fake_native_phase(tree, argv)

    monkeypatch.setattr(oi, "run", apk)
    monkeypatch.setattr(oi, "download", fake_apk_download)
    monkeypatch.setattr(
        iod, "customize_root", lambda *args: oi.install_apks_in_tree(tree, "25.12.6")
    )
    with pytest.raises(SystemExit, match="native APK closure"):
        iod.install_on_disk(destination, uefi=False, ezui_tar=bundle)
    assert destination.read_bytes() == b"sentinel"
    assert list((tree / "tmp").iterdir()) == []
    assert not list(tmp_path.glob("ezui-image-*"))


@pytest.mark.parametrize(
    "fault",
    ["remote", "outside", "filename", "membership"],
    ids=[
        "remote-url",
        "outside-local-repo",
        "identity-filename-mismatch",
        "wrong-catalog-membership",
    ],
)
def test_native_catalog_url_cannot_redirect_download(tmp_path, monkeypatch, fault):
    tree = make_image_tree(tmp_path)
    rows = native_catalog_rows()
    if fault == "remote":
        rows[0]["download-url"] = "https://evil.invalid/python3-3.13.apk"
    elif fault == "outside":
        rows[0]["download-url"] = "file:///tmp/outside/python3-3.13.apk"
    elif fault == "filename":
        rows[0]["download-url"] = "file:///tmp/ezui-apk-work/base/other.apk"
    else:
        rows[0]["repositories"] = ["file:///tmp/other/packages.adb"]

    def apk(argv, **kwargs):
        assert "query" in argv
        return subprocess.CompletedProcess(argv, 0, json.dumps(rows), "")

    monkeypatch.setattr(oi, "run", apk)
    monkeypatch.setattr(oi, "download", fake_apk_download)
    with pytest.raises(SystemExit, match="APK URL"):
        oi.install_apks_in_tree(tree, "25.12.6")
    assert list((tree / "tmp").iterdir()) == []
    assert (tree / "etc/resolv.conf").read_bytes() == b"original resolver"


def test_download_size_mismatch_cleans_partial(tmp_path, monkeypatch):
    target = tmp_path / "input"
    target.write_bytes(b"prior")
    monkeypatch.setattr(
        oi.urllib.request, "urlopen", lambda url, **kw: http_response(b"short", url)
    )
    with pytest.raises(SystemExit, match="size does not match"):
        oi.download("https://example.invalid/pinned", target, expected_size=10, limit=10)
    assert target.read_bytes() == b"prior"
    assert list(tmp_path.iterdir()) == [target]


def test_missing_destination_cannot_be_created_as_cache(tmp_path, monkeypatch):
    target = tmp_path / "cache"
    monkeypatch.setattr(oi, "CACHE", target)
    with pytest.raises(SystemExit, match="aliases image cache"):
        iod.install_on_disk(target, uefi=False, ezui_tar=tmp_path / "bundle")
    assert not target.exists()


def test_baked_image_basename_bios_and_uefi():
    assert iod.baked_image_basename("25.12.6", False) == "ezui-25.12.6-x86-64-bios.img.gz"
    assert iod.baked_image_basename("25.12.6", True) == "ezui-25.12.6-x86-64-uefi.img.gz"


def test_customize_root_disables_newer_ext4_features(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    device = tmp_path / "disk.img"
    device.write_bytes(b"")
    commands = []

    def fake_run(argv, **kwargs):
        commands.append(argv)
        if argv[0] == "debugfs":
            tree = Path(argv[2][len("rdump / ") :])
            for part in (
                "dev",
                "proc",
                "sys",
                "etc/board.d",
                "etc/init.d",
                "etc/rc.d",
                "usr/lib",
            ):
                (tree / part).mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def fake_extract(disk, dest):
        dest.write_bytes(b"rootfs")
        return 1, 2

    monkeypatch.setattr(oi, "extract_rootfs", fake_extract)
    monkeypatch.setattr(oi, "check_filesystem", lambda *args, **kwargs: None)
    monkeypatch.setattr(oi, "install_apks_in_tree", lambda *args, **kwargs: None)
    monkeypatch.setattr(iod, "verify_runtime", lambda *args, **kwargs: None)
    monkeypatch.setattr(oi, "verify_alternatives", lambda *args, **kwargs: None)
    monkeypatch.setattr(oi, "write_rootfs", lambda *args, **kwargs: None)
    monkeypatch.setattr(oi, "run", fake_run)

    iod.customize_root(device, "25.12.6", bundle)

    mkfs = next(command for command in commands if command[0] == "mkfs.ext4")
    features = mkfs[mkfs.index("-O") + 1]
    assert features == oi.MKFS_FEATURES
    assert "^orphan_file" in features
    assert "^metadata_csum_seed" in features


def test_build_live_cd_refuses_directory_destination(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    output = tmp_path / "live-cd"
    output.mkdir()
    (output / "sha256sums").mkdir()
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/ok/" + name)
    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")

    def forbidden(*args):
        raise AssertionError("directory conflict reached image baking")

    monkeypatch.setattr(iod, "bake_image", forbidden)
    with pytest.raises(SystemExit, match="output path is a directory"):
        iod.build_live_cd(output, bundle)
    assert (output / "sha256sums").is_dir()


def test_publish_live_payload_rolls_back_on_failure(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    output = tmp_path / "output"
    output.mkdir()
    names = ["bios.img.gz", "uefi.img.gz", "install_live.sh", "sha256sums"]
    for name in names:
        (stage / name).write_text("new " + name)
        (output / name).write_text("old " + name)
    real_replace = Path.replace

    def fail_manifest(self, target):
        if self == stage / "sha256sums":
            raise OSError("publish failed")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_manifest)
    with pytest.raises(OSError, match="publish failed"):
        iod._publish_live_payload(stage, output, names)
    for name in names:
        assert (output / name).read_text() == "old " + name


def test_build_live_cd_reports_uncreatable_output(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    blocker = tmp_path / "blocker"
    blocker.write_text("file")
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/ok/" + name)
    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")

    def forbidden(*args):
        raise AssertionError("uncreatable output reached image baking")

    monkeypatch.setattr(iod, "bake_image", forbidden)
    with pytest.raises(SystemExit, match="cannot create output directory"):
        iod.build_live_cd(blocker / "live-cd", bundle)
    assert blocker.read_text() == "file"


def test_build_live_cd_keeps_stage_after_incomplete_rollback(tmp_path, monkeypatch, capsys):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    output = tmp_path / "live-cd"
    output.mkdir()
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/ok/" + name)
    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")

    def fake_bake(version, uefi, ezui_tar, path):
        path.write_bytes(b"image")
        return "a" * 64

    def fail_publish(stage, output_dir, names):
        (stage / "old").mkdir()
        (stage / "old" / "sha256sums").write_text("old")
        exc = OSError("publish failed")
        exc.rollback_incomplete = True
        raise exc

    def fake_run(argv, **kwargs):
        Path(argv[argv.index("-outdev") + 1]).write_bytes(b"iso")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(iod, "bake_image", fake_bake)
    monkeypatch.setattr(
        iod,
        "fetch_alpine_release",
        lambda: {"branch": "v3.25", "version": "3.25.1", "file": "alpine-virt.iso"},
    )
    monkeypatch.setattr(iod, "fetch_alpine_iso", lambda _release: tmp_path / "base.iso")
    monkeypatch.setattr(
        iod,
        "fetch_alpine_packages",
        lambda _branch, _dest: _fake_alpine_packages(tmp_path / "apks"),
    )
    monkeypatch.setattr(oi, "run", fake_run)
    monkeypatch.setattr(iod, "_publish_live_payload", fail_publish)
    with pytest.raises(OSError, match="publish failed"):
        iod.build_live_cd(output, bundle)
    stages = list(output.glob(".ezui-live-cd-*"))
    assert len(stages) == 1
    assert (stages[0] / "old" / "sha256sums").read_text() == "old"
    assert "keeping incomplete rollback stage" in capsys.readouterr().err


def test_publish_live_payload_preserves_backup_on_restore_failure(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    stage.mkdir()
    output = tmp_path / "output"
    output.mkdir()
    names = ["bios.img.gz", "uefi.img.gz", "install_live.sh", "sha256sums"]
    for name in names:
        (stage / name).write_text("new " + name)
        (output / name).write_text("old " + name)
    real_replace = Path.replace

    def fail_publish_and_restore(self, target):
        if self == stage / "sha256sums":
            raise OSError("publish failed")
        if self == stage / "old" / "sha256sums":
            raise OSError("restore failed")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_publish_and_restore)
    with pytest.raises(OSError, match="publish failed") as caught:
        iod._publish_live_payload(stage, output, names)
    assert (stage / "old" / "sha256sums").read_text() == "old sha256sums"
    assert any("rollback incomplete" in note for note in caught.value.__notes__)
    for name in names[:-1]:
        assert (output / name).read_text() == "old " + name


def test_build_live_cd_rejects_dangling_symlink_outputs(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/ok/" + name)
    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing")
    with pytest.raises(SystemExit, match="invalid output path"):
        iod.build_live_cd(dangling, bundle)
    assert dangling.is_symlink()
    with pytest.raises(SystemExit, match="cannot create output directory"):
        iod.build_live_cd(dangling / "live-cd", bundle)
    assert dangling.is_symlink()


def _write_apk(path: Path, name: str, version: str, files: dict) -> None:
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(".PKGINFO")
        pkg = f"pkgname = {name}\npkgver = {version}\n".encode()
        info.size = len(pkg)
        archive.addfile(info, io.BytesIO(pkg))
        for relative, content in sorted(files.items()):
            info = tarfile.TarInfo(relative)
            if isinstance(content, tuple):
                info.type = tarfile.SYMTYPE
                info.linkname = content[1]
                info.mode = 0o777
                archive.addfile(info)
            else:
                info.mode = 0o755 if relative.startswith(("bin/", "sbin/")) else 0o644
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))


def _fake_alpine_packages(directory: Path) -> dict[str, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    contents = {
        "libmount": {
            "usr/lib/libmount.so.1": ("symlink", "libmount.so.1.1.0"),
            "usr/lib/libmount.so.1.1.0": b"mount",
        },
        "lsblk": {"bin/lsblk": b"lsblk"},
    }
    packages = {}
    for name, files in contents.items():
        path = directory / f"{name}-1.0-r0.apk"
        _write_apk(path, name, "1.0-r0", files)
        packages[name] = path
    return packages


def test_parse_alpine_virt_release_selects_virt_entry_and_validates_fields():
    sha = "a" * 64
    text = f"""---
-
  title: "Mini root filesystem"
  branch: v3.24
  version: 3.24.9
  flavor: alpine-minirootfs
  file: alpine-minirootfs-3.24.9-x86_64.tar.gz
  size: 100
  sha256: {"b" * 64}
-
  title: "Virtual"
  branch: v3.25
  version: 3.25.1
  flavor: alpine-virt
  file: alpine-virt-3.25.1-x86_64.iso
  size: 71303168
  sha256: {sha}
"""
    assert iod.parse_alpine_virt_release(text) == {
        "branch": "v3.25",
        "version": "3.25.1",
        "file": "alpine-virt-3.25.1-x86_64.iso",
        "size": 71303168,
        "sha256": sha,
    }
    for broken in (
        text.replace("flavor: alpine-virt", "flavor: other"),
        text.replace(f"sha256: {sha}", "sha256: short"),
        text.replace("size: 71303168", "size: 0"),
    ):
        with pytest.raises(SystemExit, match="Alpine virt release|invalid Alpine"):
            iod.parse_alpine_virt_release(broken)


def test_parse_alpine_package_index_and_fetch_packages(monkeypatch, tmp_path):
    index = "P:lsblk\nV:1.0-r0\n\nP:libmount\nV:4.0-r0\n".encode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("APKINDEX")
        info.size = len(index)
        archive.addfile(info, io.BytesIO(index))
    assert iod.parse_alpine_package_index(buffer.getvalue())["lsblk"] == "1.0-r0"

    requests = []

    def fake_bytes(url, *, limit):
        assert url == iod.ALPINE_REPO.format(branch="v3.25") + "/APKINDEX.tar.gz"
        return buffer.getvalue()

    def fake_download(url, dest, **kwargs):
        requests.append((url, Path(dest).name))
        name = next(name for name in versions if f"/{name}-" in url)
        version = versions[name]
        _write_apk(dest, name, version, {f"file-{name}": b"data"})
        return "digest"

    versions = {
        "lsblk": "1.0-r0",
        "libmount": "4.0-r0",
    }
    monkeypatch.setattr(oi, "fetch_bytes", fake_bytes)
    monkeypatch.setattr(oi, "download", fake_download)
    packages = iod.fetch_alpine_packages("v3.25", tmp_path / "apks")
    assert sorted(packages) == sorted(iod.ALPINE_TOOL_PACKAGES)
    assert {name for _url, name in requests} == {
        f"{name}-{version}.apk" for name, version in versions.items()
    }
    bad = tmp_path / "bad.apk"
    _write_apk(bad, "other", "1.0-r0", {"bin/x": b"x"})
    with pytest.raises(SystemExit, match="identity mismatch"):
        iod.validate_apk_identity(bad, "lsblk", "1.0-r0")


def test_extract_apk_rejects_unsafe_paths_and_links(tmp_path):
    traversal = tmp_path / "traversal.apk"
    _write_apk(traversal, "x", "1.0-r0", {"../evil": b"bad"})
    with pytest.raises(SystemExit, match="unsafe Alpine package path"):
        iod._extract_apk_files(traversal, tmp_path / "out", None)
    absolute = tmp_path / "absolute.apk"
    _write_apk(absolute, "x", "1.0-r0", {"bin/link": ("symlink", "/etc/passwd")})
    with pytest.raises(SystemExit, match="unsafe Alpine package symlink"):
        iod._extract_apk_files(absolute, tmp_path / "out", None)
    missing = tmp_path / "missing.apk"
    _write_apk(missing, "eudev", "1.0-r0", {"bin/udevadm": b"only"})
    with pytest.raises(SystemExit, match="missing required files"):
        iod._extract_apk_files(
            missing, tmp_path / "out", frozenset({"bin/udevadm", "sbin/udevadm"})
        )


def test_populate_live_overlay_and_deterministic_apkovl(tmp_path):
    packages = _fake_alpine_packages(tmp_path / "packages")
    overlay = tmp_path / "overlay"
    iod._populate_live_overlay(overlay, packages)
    assert (overlay / "etc/apk/world").read_text() == "e2fsprogs\ne2fsprogs-extra\nsfdisk\n"
    assert (
        "tty1::respawn:/usr/local/sbin/ezui-live-install" in (overlay / "etc/inittab").read_text()
    )
    assert (overlay / "etc/.default_boot_services").is_file()
    wrapper = overlay / "usr/local/sbin/ezui-live-install"
    assert 'sh "$PAYLOAD/install_live.sh" "$@"' in wrapper.read_text()
    assert stat.S_IMODE(wrapper.stat().st_mode) == 0o755
    assert (overlay / "bin/lsblk").read_bytes() == b"lsblk"
    assert stat.S_IMODE((overlay / "bin/lsblk").stat().st_mode) == 0o755
    assert (overlay / "usr/lib/libmount.so.1").readlink() == Path("libmount.so.1.1.0")
    assert (overlay / "usr/lib/libmount.so.1.1.0").read_bytes() == b"mount"
    first = tmp_path / "one.apkovl.tar.gz"
    second = tmp_path / "two.apkovl.tar.gz"
    iod._write_overlay_tar(overlay, first)
    iod._write_overlay_tar(overlay, second)
    assert first.read_bytes() == second.read_bytes()
    with tarfile.open(first, "r:gz") as archive:
        entries = {member.name: member for member in archive}
        assert {"etc/inittab", "etc/apk/world", "bin/lsblk"} <= set(entries)
        assert entries["bin/lsblk"].uid == 0 and entries["bin/lsblk"].gid == 0
        assert entries["usr/local/sbin/ezui-live-install"].mode == 0o755
        assert entries["usr/lib/libmount.so.1"].issym()
        assert entries["usr/lib/libmount.so.1"].linkname == "libmount.so.1.1.0"


def test_build_live_cd_bakes_payload_builds_iso_and_publishes(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    output = tmp_path / "live-cd"
    packages = _fake_alpine_packages(tmp_path / "packages")
    base_iso = tmp_path / "alpine-virt.iso"
    base_iso.write_bytes(b"base")
    calls = []
    captured = {}

    def fake_bake(version, uefi, ezui_tar, path):
        payload = b"uefi" if uefi else b"bios"
        path.write_bytes(payload)
        return hashlib.sha256(payload).hexdigest()

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        payload_dir = apkovl = iso_out = None
        for index, item in enumerate(argv):
            if item == "-map":
                source, target = Path(argv[index + 1]), argv[index + 2]
                if target == "/ezui-live":
                    payload_dir = source
                elif target == "/ezui-live.apkovl.tar.gz":
                    apkovl = source
            elif item == "-outdev":
                iso_out = Path(argv[index + 1])
        assert Path(argv[2]).name == "alpine-virt.iso"
        assert payload_dir is not None and apkovl is not None and iso_out is not None
        assert sorted(path.name for path in payload_dir.iterdir()) == [
            "ezui-25.12.6-x86-64-bios.img.gz",
            "ezui-25.12.6-x86-64-uefi.img.gz",
            "install_live.sh",
            "sha256sums",
        ]
        with tarfile.open(apkovl, "r:gz") as archive:
            assert "usr/local/sbin/ezui-live-install" in archive.getnames()
        captured["argv"] = list(argv)
        iso_out.write_bytes(b"fake iso")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/ok/" + name)
    monkeypatch.setattr(iod, "bake_image", fake_bake)
    monkeypatch.setattr(
        iod,
        "fetch_alpine_release",
        lambda: {"branch": "v3.25", "version": "3.25.1", "file": "alpine-virt.iso"},
    )
    monkeypatch.setattr(iod, "fetch_alpine_iso", lambda _release: base_iso)
    monkeypatch.setattr(iod, "fetch_alpine_packages", lambda _branch, _dest: packages)
    monkeypatch.setattr(oi, "run", fake_run)

    iod.build_live_cd(output, bundle)

    iso = output / "ezui-25.12.6-x86-64-live.iso"
    assert iso.read_bytes() == b"fake iso"
    assert (output / "sha256sums").read_text() == (
        f"{hashlib.sha256(b'fake iso').hexdigest()} *{iso.name}\n"
    )
    assert not list(output.glob(".ezui-live-cd-*"))
    assert len(calls) == 1
    argv = captured["argv"]
    assert argv[0] == "xorriso"
    assert argv[1:4] == ["-indev", str(base_iso), "-outdev"]
    assert argv[-8:] == [
        "-mv",
        "/boot/modloop-virt",
        "/boot/modloop-lts",
        "--",
        "-boot_image",
        "any",
        "replay",
        "-commit",
    ]


def test_build_live_cd_failure_preserves_existing_iso_and_cleans_stage(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    output = tmp_path / "live-cd"
    output.mkdir()
    iso = output / "ezui-25.12.6-x86-64-live.iso"
    iso.write_bytes(b"old iso")
    (output / "sha256sums").write_text("old sums")

    def fake_bake(version, uefi, ezui_tar, path):
        path.write_bytes(b"image")
        return "a" * 64

    def fail_run(argv, **kwargs):
        raise SystemExit("xorriso failed")

    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/ok/" + name)
    monkeypatch.setattr(iod, "bake_image", fake_bake)
    monkeypatch.setattr(
        iod,
        "fetch_alpine_release",
        lambda: {"branch": "v3.25", "version": "3.25.1", "file": "alpine-virt.iso"},
    )
    monkeypatch.setattr(iod, "fetch_alpine_iso", lambda _release: tmp_path / "base.iso")
    monkeypatch.setattr(
        iod,
        "fetch_alpine_packages",
        lambda _branch, _dest: _fake_alpine_packages(tmp_path / "apks"),
    )
    monkeypatch.setattr(oi, "run", fail_run)
    with pytest.raises(SystemExit, match="xorriso failed"):
        iod.build_live_cd(output, bundle)
    assert iso.read_bytes() == b"old iso"
    assert (output / "sha256sums").read_text() == "old sums"
    assert not list(output.glob(".ezui-live-cd-*"))


def test_build_live_cd_failure_removes_new_output_dirs(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    output = tmp_path / "new" / "nested" / "live-cd"
    monkeypatch.setattr(oi, "latest_version", lambda: "25.12.6")
    monkeypatch.setattr(iod.shutil, "which", lambda name: "/ok/" + name)
    monkeypatch.setattr(
        iod, "bake_image", lambda *_args: (_ for _ in ()).throw(SystemExit("bake failed"))
    )
    with pytest.raises(SystemExit, match="bake failed"):
        iod.build_live_cd(output, bundle)
    assert not output.exists()
    assert not (tmp_path / "new").exists()


def test_cli_build_live_cd_dispatches(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(
        iod,
        "build_live_cd",
        lambda output, ezui_tar: calls.append((output, ezui_tar)),
    )
    bundle = tmp_path / "bundle.tar.gz"
    iod.main(["--build-live-cd", str(tmp_path / "live-cd"), "--ezui-tar", str(bundle)])
    assert calls == [(tmp_path / "live-cd", bundle)]


def test_build_live_cd_requires_xorriso(tmp_path, monkeypatch):
    bundle = make_bundle(tmp_path / "bundle.tar.gz")
    monkeypatch.setattr(
        iod.shutil, "which", lambda name: None if name == "xorriso" else "/ok/" + name
    )
    with pytest.raises(SystemExit, match="missing required tools: xorriso"):
        iod.build_live_cd(tmp_path / "live-cd", bundle)


def test_cli_requires_one_target_mode_and_rejects_uefi_build(tmp_path):
    with pytest.raises(SystemExit):
        iod.main([])
    with pytest.raises(SystemExit):
        iod.main(["--build-live-cd", str(tmp_path / "live-cd"), "--uefi"])
    with pytest.raises(SystemExit):
        iod.main(["--build-live-cd", ""])
