"""Offline archive integrity and resource bounds."""

import gzip
import io
import json
import tarfile

import pytest
from ezui.core import archive


def backup(entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        for name, data in entries:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return gzip.compress(output.getvalue())


def test_stages_exact_bytes_without_active_publication(tmp_path):
    value = b"devel_unauth: true\n"
    result = archive.unpack(backup([("etc/ezui/config.yaml", value)]), tmp_path)
    assert [(name, path.read_bytes()) for name, path in result] == [("etc/ezui/config.yaml", value)]
    assert sorted(path.name for path in tmp_path.iterdir()) == ["1"]


def test_lan_transition_journal_is_rejected_on_import(tmp_path):
    with pytest.raises(ValueError, match="Unsupported backup path"):
        archive.unpack(
            backup([("etc/ezui/lan-transition/" + "a" * 32 + "/manifest.json", b"private")]),
            tmp_path,
        )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "name",
    [
        "/etc/config/test",
        "etc/config/../test",
        "etc//config/test",
        "etc/ezui/unknown",
    ],
    ids=["absolute", "parent", "noncanonical", "unknown"],
)
def test_rejects_unsafe_names_before_staging(tmp_path, name):
    with pytest.raises(ValueError):
        archive.unpack(backup([(name, b"secret")]), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_duplicate_cannot_replace_first_payload(tmp_path):
    with pytest.raises(ValueError, match="Duplicate"):
        archive.unpack(
            backup([("etc/config/test", b"first"), ("etc/config/test", b"second")]), tmp_path
        )
    assert (tmp_path / "1").read_bytes() == b"first"
    assert not (tmp_path / "2").exists()


@pytest.mark.parametrize(
    "suffix", [b"junk", gzip.compress(b"second")], ids=["garbage", "concatenated"]
)
def test_rejects_gzip_tail_before_staging(tmp_path, suffix):
    with pytest.raises(ValueError, match="Trailing"):
        archive.unpack(backup([("etc/config/test", b"value")]) + suffix, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_gzip_checksum_failure_precedes_staging(tmp_path):
    data = bytearray(backup([("etc/config/test", b"value")]))
    data[-8] ^= 1
    with pytest.raises(ValueError, match="compression"):
        archive.unpack(bytes(data), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_metadata_read_is_bounded_before_payload_allocation(tmp_path):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        member = tarfile.TarInfo("pax")
        member.type = tarfile.XHDTYPE
        member.size = archive.MAX_METADATA + 1
        tar.addfile(member, io.BytesIO(b"x" * member.size))
    with pytest.raises(ValueError, match="metadata"):
        archive.unpack(gzip.compress(output.getvalue()), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_large_valid_config_is_not_limited_to_small_fixture_size(tmp_path):
    from ezui.config import Config

    value = b"listen_interfaces:\n  - " + b"x" * 100_000 + b"\n"
    model = archive.validate_yaml(value, "etc/ezui/config.yaml")
    assert isinstance(model, Config)
    assert len(model.listen_interfaces[0]) == 100_000


def test_recursive_yaml_is_refused_before_model_construction():
    with pytest.raises(ValueError, match="configuration"):
        archive.validate_yaml(b"parental: &a {block_all: *a}", "etc/ezui/config.yaml")


def test_large_valid_child_preserves_repeated_model_accepted_windows():
    days = range(7)
    document = b"id: deadbeef\nname: Large\nmode: schedule\ndevices: []\nschedule:\n"
    for day in days:
        document += f"  {day}:\n".encode() + b"    - ['09:00', '10:00']\n" * 1000
    assert len(document) > 64 * 1024
    child = archive.validate_yaml(document, "etc/ezui/profiles/deadbeef.yaml")
    assert all(len(child.schedule[day]) == 1000 for day in days)


@pytest.mark.parametrize("clock", ["-1:00", "00:-1", "24:01"])
def test_archive_child_intake_rejects_bad_clocks(clock):
    value = {
        "id": "deadbeef",
        "name": "Child",
        "mode": "schedule",
        "devices": [],
        "schedule": {day: [["00:00", "24:00"]] for day in range(7)},
    }
    value["schedule"][0] = [[clock, "10:00"]]
    with pytest.raises(ValueError, match="configuration"):
        archive.validate_yaml(json.dumps(value).encode(), "etc/ezui/profiles/deadbeef.yaml")


@pytest.mark.parametrize("excess", [False, True], ids=["exact-member-limit", "member-plus-one"])
def test_member_size_boundary(tmp_path, monkeypatch, excess):
    monkeypatch.setattr(archive, "MAX_MEMBER", 4096)
    data = b"x" * (4096 + int(excess))
    blob = backup([("etc/config/owned", data)])
    if excess:
        with pytest.raises(ValueError, match="member too large"):
            archive.unpack(blob, tmp_path)
        assert list(tmp_path.iterdir()) == []
    else:
        result = archive.unpack(blob, tmp_path)
        assert result[0][1].read_bytes() == data


def test_nonzero_tar_padding_is_not_ignored(tmp_path):
    raw = bytearray(gzip.decompress(backup([("etc/config/owned", b"x")])))
    raw[513] = 1
    with pytest.raises(ValueError, match="padding"):
        archive.unpack(gzip.compress(raw), tmp_path)


def test_hidden_second_tar_archive_is_not_ignored(tmp_path):
    raw = gzip.decompress(backup([("etc/config/owned", b"x")]))
    second = gzip.decompress(backup([("etc/config/other", b"y")]))
    with pytest.raises(ValueError, match="trailer"):
        archive.unpack(gzip.compress(raw + second), tmp_path)


def test_pax_size_override_cannot_bypass_member_limit(tmp_path):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        member = tarfile.TarInfo("etc/config/owned")
        member.size = 1
        member.pax_headers = {"size": str(archive.MAX_MEMBER + 1)}
        tar.addfile(member, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="member too large"):
        archive.unpack(gzip.compress(output.getvalue()), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_gnu_longname_is_resolved_before_destination_validation(tmp_path):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        body = b"etc/config/owned\0"
        longname = tarfile.TarInfo("././@LongLink")
        longname.type = tarfile.GNUTYPE_LONGNAME
        longname.size = len(body)
        tar.addfile(longname, io.BytesIO(body))
        member = tarfile.TarInfo("untrusted-short-name")
        member.size = 1
        tar.addfile(member, io.BytesIO(b"x"))
    result = archive.unpack(gzip.compress(output.getvalue()), tmp_path)
    assert result[0][0] == "etc/config/owned"
    assert result[0][1].read_bytes() == b"x"


def test_pax_extension_padding_must_be_zero(tmp_path):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        member = tarfile.TarInfo("etc/config/owned")
        member.size = 1
        member.pax_headers = {"mtime": "1.123"}
        tar.addfile(member, io.BytesIO(b"x"))
    raw = bytearray(output.getvalue())
    extension = tarfile.TarInfo.frombuf(raw[:512], "utf-8", "strict")
    raw[512 + extension.size] = 1
    with pytest.raises(ValueError, match="extension padding"):
        archive.unpack(gzip.compress(raw), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_yaml_encoding_matches_real_utf8_consumer():
    with pytest.raises(ValueError, match="configuration"):
        archive.validate_yaml("devel_unauth: true\n".encode("utf-16"), "etc/ezui/config.yaml")


@pytest.mark.parametrize("excess", [False, True], ids=["exact", "one-over"])
def test_compressed_byte_limit_before_payload_staging(tmp_path, monkeypatch, excess):
    blob = backup([("etc/config/owned", b"bytes")])
    monkeypatch.setattr(archive, "MAX_ARCHIVE", len(blob) - int(excess))
    if excess:
        with pytest.raises(ValueError, match="archive too large"):
            archive.unpack(io.BytesIO(blob), tmp_path)
        assert list(tmp_path.iterdir()) == []
    else:
        result = archive.unpack(io.BytesIO(blob), tmp_path)
        assert result[0][1].read_bytes() == b"bytes"


@pytest.mark.parametrize("excess", [False, True], ids=["exact", "one-over"])
def test_raw_tar_limit_before_payload_staging(tmp_path, monkeypatch, excess):
    blob = backup([("etc/config/owned", b"bytes")])
    monkeypatch.setattr(archive, "MAX_RAW", len(gzip.decompress(blob)) - int(excess))
    if excess:
        with pytest.raises(ValueError, match="expands too large"):
            archive.unpack(blob, tmp_path)
        assert list(tmp_path.iterdir()) == []
    else:
        result = archive.unpack(blob, tmp_path)
        assert result[0][1].read_bytes() == b"bytes"


@pytest.mark.parametrize(
    "size",
    [archive.MAX_MEMBER, archive.MAX_MEMBER + 1],
    ids=["actual-8MiB", "actual-8MiB-plus-one"],
)
def test_actual_member_limit(tmp_path, size):
    blob = backup([("etc/config/owned", b"x" * size)])
    if size > archive.MAX_MEMBER:
        with pytest.raises(ValueError, match="member too large"):
            archive.unpack(blob, tmp_path)
        assert list(tmp_path.iterdir()) == []
    else:
        result = archive.unpack(blob, tmp_path)
        assert result[0][1].stat().st_size == size


@pytest.mark.parametrize("limit", [4, 3], ids=["exact", "cumulative-plus-one"])
def test_cumulative_payload_limit(tmp_path, monkeypatch, limit):
    monkeypatch.setattr(archive, "MAX_PAYLOAD", limit)
    blob = backup([("etc/config/one", b"ab"), ("etc/config/two", b"cd")])
    if limit == 4:
        result = archive.unpack(blob, tmp_path)
        assert [path.read_bytes() for _, path in result] == [b"ab", b"cd"]
    else:
        with pytest.raises(ValueError, match="payload too large"):
            archive.unpack(blob, tmp_path)
        assert sorted(path.name for path in tmp_path.iterdir()) == ["1"]
        assert (tmp_path / "1").read_bytes() == b"ab"


@pytest.mark.parametrize("limit", [2, 1], ids=["exact", "count-plus-one"])
def test_member_count_limit(tmp_path, monkeypatch, limit):
    monkeypatch.setattr(archive, "MAX_MEMBERS", limit)
    blob = backup([("etc/config/one", b"ab"), ("etc/config/two", b"cd")])
    if limit == 2:
        result = archive.unpack(blob, tmp_path)
        assert [name for name, _ in result] == ["etc/config/one", "etc/config/two"]
    else:
        with pytest.raises(ValueError, match="excessive"):
            archive.unpack(blob, tmp_path)
        assert list(tmp_path.iterdir()) == [tmp_path / "1"]


@pytest.mark.parametrize("excess", [False, True], ids=["exact-metadata", "metadata-plus-one"])
def test_cumulative_metadata_limit(tmp_path, monkeypatch, excess):
    # One member header and terminal header are both charged, even without PAX.
    monkeypatch.setattr(archive, "MAX_METADATA", 1024 - int(excess))
    blob = backup([("etc/config/one", b"ab")])
    if excess:
        with pytest.raises(ValueError, match="metadata too large"):
            archive.unpack(blob, tmp_path)
    else:
        result = archive.unpack(blob, tmp_path)
        assert result[0][1].read_bytes() == b"ab"


def test_hidden_extension_chain_uses_final_path_and_cumulative_budget(tmp_path, monkeypatch):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:", format=tarfile.USTAR_FORMAT) as tar:
        for name in (b"etc/config/first\0", b"etc/config/final\0"):
            extension = tarfile.TarInfo("././@LongLink")
            extension.type = tarfile.GNUTYPE_LONGNAME
            extension.size = len(name)
            tar.addfile(extension, io.BytesIO(name))
        member = tarfile.TarInfo("placeholder")
        member.size = 1
        tar.addfile(member, io.BytesIO(b"x"))
    blob = gzip.compress(output.getvalue())
    result = archive.unpack(blob, tmp_path)
    # GNU recursively processes nested extensions; outer extension wins.
    assert result[0][0] == "etc/config/first" and result[0][1].read_bytes() == b"x"
    limited = tmp_path / "limited"
    limited.mkdir()
    monkeypatch.setattr(archive, "MAX_METADATA", 1536)
    with pytest.raises(ValueError, match="metadata too large"):
        archive.unpack(blob, limited)
    assert list(limited.iterdir()) == []


@pytest.mark.parametrize("kind", ["gnu", "pax-map", "pax-10"], ids=str)
def test_sparse_variants_cannot_publish(tmp_path, kind):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        member = tarfile.TarInfo("etc/config/owned")
        content = b"x"
        if kind == "gnu":
            member.type = tarfile.GNUTYPE_SPARSE
        elif kind == "pax-map":
            member.pax_headers = {"GNU.sparse.map": "0,1", "GNU.sparse.size": "1"}
        else:
            member.pax_headers = {
                "GNU.sparse.major": "1",
                "GNU.sparse.minor": "0",
                "GNU.sparse.realsize": "1",
                "GNU.sparse.name": member.name,
            }
            content = b"1\n0\n1\n".ljust(512, b"\0") + b"x"
        member.size = len(content)
        tar.addfile(member, io.BytesIO(content))
    with pytest.raises(ValueError):
        archive.unpack(gzip.compress(output.getvalue()), tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("version", ["true", "'1'", "2"], ids=["boolean", "string", "future"])
def test_unsupported_config_versions_are_refused_without_staging_result(tmp_path, version):
    with pytest.raises(ValueError, match="configuration"):
        archive.unpack(
            backup([("etc/ezui/config.yaml", f"version: {version}\n".encode())]), tmp_path
        )


def test_config_version_default_and_child_identity():
    assert archive.validate_yaml(b"devel_unauth: true\n", "etc/ezui/config.yaml").version == 1
    document = b"id: deadbeef\nname: Child\nmode: schedule\ndevices: []\nschedule:\n" + b"".join(
        f"  {day}: []\n".encode() for day in range(7)
    )
    assert archive.validate_yaml(document, "etc/ezui/profiles/deadbeef.yaml").id == "deadbeef"
    with pytest.raises(ValueError, match="configuration"):
        archive.validate_yaml(document, "etc/ezui/profiles/cafebabe.yaml")


@pytest.mark.parametrize(
    "document",
    [
        b"name: Child\nmode: schedule\ndevices: []\nschedule: {}\n",
        b"id: deadbeef\nname: Child\nmode: schedule\ndevices: []\n"
        b"schedule:\n  0:\n    - ['09:00']\n",
    ],
    ids=["missing-id", "short-window"],
)
def test_archive_child_intake_rejects_missing_or_malformed_fields(document):
    with pytest.raises(ValueError, match="configuration"):
        archive.validate_yaml(document, "etc/ezui/profiles/deadbeef.yaml")


def test_ancillary_only_archive_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="Unsupported backup path"):
        archive.unpack(backup([("etc/ezui/feed_catalog.json", b"cache")]), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_legacy_installer_backup_directory_is_rejected(tmp_path):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:") as tar:
        member = tarfile.TarInfo("etc/ezui/backup")
        member.type = tarfile.DIRTYPE
        tar.addfile(member)
    with pytest.raises(ValueError, match="Invalid backup directory"):
        archive.unpack(gzip.compress(output.getvalue()), tmp_path)
    assert list(tmp_path.iterdir()) == []
