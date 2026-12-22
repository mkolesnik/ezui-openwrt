"""Bounded backup archive decoding, without touching active configuration."""

import io
import re
import tarfile
import tempfile
import zlib
from contextlib import contextmanager
from pathlib import PurePosixPath

import yaml

MAX_ARCHIVE = 20 * 1024 * 1024
MAX_MEMBER = 8 * 1024 * 1024
MAX_PAYLOAD = 40 * 1024 * 1024
MAX_RAW = 48 * 1024 * 1024
MAX_METADATA = 1024 * 1024
MAX_MEMBERS = 1024
CHUNK = 64 * 1024


class ArchiveError(ValueError):
    """Fixed safe archive rejection, without uploaded values in its message."""


def destination(name: str) -> bool:
    """Return whether name is current persistent state; legacy members are not imported."""
    parts = PurePosixPath(name).parts
    if name != "/".join(parts) or any(part in {".", ".."} for part in parts):
        raise ArchiveError("Invalid backup path")
    if len(name) > 256 or name.startswith("/"):
        raise ArchiveError("Invalid backup path")
    if re.fullmatch(r"etc/config/[A-Za-z0-9_]+", name):
        return True
    if name in {"etc/ezui/config.yaml", "etc/ezui/pollinations.key"} or re.fullmatch(
        r"etc/ezui/profiles/[0-9a-f]{8}\.yaml", name
    ):
        return True
    if name == "etc/tailscale/tailscaled.state":
        return True
    if name in {
        "etc/ezui/feed_catalog.json",
        "etc/ezui/feeds.lock",
        "etc/ezui/lan-transition.json",
        "etc/ezui/backup/uhttpd",
    } or name.startswith("etc/ezui/lan-transition/"):
        return False
    raise ArchiveError("Unexpected backup path")


def validate_yaml(data: bytes, name: str):
    """Budget parser events before constructing YAML objects or validating models."""
    depth = events = 0
    try:
        text = data.decode("utf-8")
        for event in yaml.parse(text):
            events += 1
            if isinstance(event, yaml.AliasEvent):
                # Backups never need aliases; reject expansion and recursion alike.
                raise ArchiveError("Backup YAML aliases are unsupported")
            if isinstance(event, (yaml.SequenceStartEvent, yaml.MappingStartEvent)):
                depth += 1
            elif isinstance(event, (yaml.SequenceEndEvent, yaml.MappingEndEvent)):
                depth -= 1
            if events > 200_000 or depth > 32:
                raise ArchiveError("Backup YAML too complex")
        value = yaml.safe_load(text)
        if not isinstance(value, dict) or not value:
            raise ArchiveError("Invalid backup configuration")
        if name == "etc/ezui/config.yaml":
            from ezui.config import Config

            version = value.get("version", 1)
            if type(version) is not int or version != 1:
                raise ArchiveError("Unsupported backup configuration version")
            return Config.model_validate(value)
        from ezui.core.parental import Child

        return Child.from_dict(value, expected_id=PurePosixPath(name).stem)
    except (
        yaml.YAMLError,
        UnicodeError,
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
    ) as exc:
        raise ArchiveError("Invalid backup configuration") from exc


class _Headers:
    """Bound hidden PAX/GNU reads before tarfile allocates extension payloads."""

    def __init__(self, handle):
        self.handle = handle
        self.budget = MAX_METADATA
        self.payload = False
        self.extension_size = None

    def read(self, size):
        if size < 0 or size > self.budget:
            raise ArchiveError("Backup metadata too large")
        data = self.handle.read(size)
        self.budget -= len(data)
        if not self.payload:
            if self.extension_size is not None:
                if any(data[self.extension_size :]):
                    raise ArchiveError("Nonzero backup extension padding")
                self.extension_size = None
            elif size == 512 and any(data):
                # Public header decoder, used only to inspect extension framing.
                # tarfile still owns PAX/GNU record parsing and override rules.
                info = tarfile.TarInfo.frombuf(data, "utf-8", "surrogateescape")
                if info.type in (
                    tarfile.XHDTYPE,
                    tarfile.XGLTYPE,
                    tarfile.GNUTYPE_LONGNAME,
                    tarfile.GNUTYPE_LONGLINK,
                ):
                    if info.size < 0 or info.size > self.budget:
                        raise ArchiveError("Backup metadata too large")
                    self.extension_size = info.size
        return data

    def seek(self, *args):
        return self.handle.seek(*args)

    def tell(self):
        return self.handle.tell()


@contextmanager
def decoded(data):
    """Yield fully verified raw tar; accept exactly one complete gzip stream."""
    source = io.BytesIO(data) if isinstance(data, bytes) else data
    with tempfile.TemporaryFile() as raw:
        decoder = zlib.decompressobj(31)
        total = 0
        try:
            compressed = 0
            while pending := source.read(CHUNK):
                compressed += len(pending)
                if compressed > MAX_ARCHIVE:
                    raise ArchiveError("Backup archive too large")
                while pending:
                    block = decoder.decompress(pending, CHUNK)
                    pending = decoder.unconsumed_tail
                    total += len(block)
                    if total > MAX_RAW:
                        raise ArchiveError("Backup archive expands too large")
                    raw.write(block)
                    if decoder.unused_data:
                        raise ArchiveError("Trailing or concatenated backup data")
            if not decoder.eof or total % 512:
                raise ArchiveError("Truncated backup archive")
        except zlib.error as exc:
            raise ArchiveError("Invalid backup compression") from exc
        raw.seek(0)
        yield raw


def unpack(data, folder):
    """Stage all regular payloads; return accepted names only after integrity checks."""
    accepted = []
    seen = set()
    payload = 0
    with decoded(data) as raw:
        reader = _Headers(raw)
        try:
            with tarfile.open(fileobj=reader, mode="r:") as tar:
                for member in tar:
                    if len(seen) >= MAX_MEMBERS or member.name in seen:
                        raise ArchiveError("Duplicate or excessive backup members")
                    seen.add(member.name)
                    if member.isdir():
                        if (
                            member.name
                            not in {
                                "etc",
                                "etc/config",
                                "etc/ezui",
                                "etc/ezui/profiles",
                                "etc/tailscale",
                            }
                            or member.size
                        ):
                            raise ArchiveError("Invalid backup directory")
                        continue
                    if not member.isfile() or member.sparse is not None:
                        raise ArchiveError("Backup contains unsupported member type")
                    if not destination(member.name):
                        raise ArchiveError("Unsupported backup path")
                    if member.size < 0 or member.size > MAX_MEMBER:
                        raise ArchiveError("Backup member too large")
                    payload += member.size
                    if payload > MAX_PAYLOAD:
                        raise ArchiveError("Backup payload too large")
                    target = folder / str(len(seen))
                    metadata_remaining = reader.budget
                    reader.budget = MAX_RAW
                    reader.payload = True
                    with tar.extractfile(member) as source, target.open("wb") as output:
                        remaining = member.size
                        while remaining:
                            block = source.read(min(CHUNK, remaining))
                            if not block:
                                raise ArchiveError("Truncated backup payload")
                            output.write(block)
                            remaining -= len(block)
                    padding = (-member.size) % 512
                    raw.seek(member.offset_data + member.size)
                    if any(raw.read(padding)):
                        raise ArchiveError("Nonzero backup payload padding")
                    if member.name.endswith(".yaml"):
                        validate_yaml(target.read_bytes(), member.name)
                    accepted.append((member.name, target))
                    reader.budget = metadata_remaining
                    reader.payload = False
                # tarfile stops on its first zero header. Require full two-block
                # terminator and zero padding, rather than ignoring trailing tar.
                raw.seek(tar.offset)
                trailing = 0
                while block := raw.read(CHUNK):
                    if any(block):
                        raise ArchiveError("Nonzero backup trailer")
                    trailing += len(block)
                if trailing < 1024:
                    raise ArchiveError("Missing backup trailer")
        except ArchiveError:
            raise
        except (tarfile.TarError, RecursionError, ValueError, OverflowError) as exc:
            raise ArchiveError("Invalid backup tar") from exc
    if not accepted:
        raise ArchiveError("Backup contains no configuration")
    return accepted
