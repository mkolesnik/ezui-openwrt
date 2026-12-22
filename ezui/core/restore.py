"""Validate and publish an overlay backup under one recovery owner."""

import json
import logging
import os
import secrets
import shutil
import stat
import tempfile
from pathlib import Path

from ezui import paths
from ezui.core import archive, uci
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError, run

log = logging.getLogger(__name__)


def check_policy(entries, parsed: dict) -> None:
    """Refuse unsupported listener and network/Wi-Fi changes."""
    from ezui import config as config_module

    current = config_module.load()
    candidate = current
    incoming = dict(entries)
    if "etc/ezui/config.yaml" in incoming:
        candidate = archive.validate_yaml(
            incoming["etc/ezui/config.yaml"].read_bytes(), "etc/ezui/config.yaml"
        )
    if any(
        getattr(candidate, field) != getattr(current, field)
        for field in (
            "listen_interfaces",
            "port",
            "luci_port",
            "wan_zone",
        )
    ):
        raise ValueError("Listener changes through restore are not supported yet")
    # LAN-card recovery does not cover arbitrary archive device/Wi-Fi changes.
    # Equality avoids an incomplete netifd device-producer dependency solver.
    for config in ("network", "wireless"):
        if config not in parsed:
            continue
        try:
            existing = uci.show(config)
        except CommandError as exc:
            if exc.returncode != 1 or exc.stderr.strip() != "uci: Entry not found":
                raise
            raise ValueError(
                "Network/Wi-Fi changes through restore are temporarily unsupported"
            ) from exc
        if list(parsed[config].items()) != list(existing.items()):
            raise ValueError("Network/Wi-Fi changes through restore are temporarily unsupported")
    if "firewall" in parsed:
        old = uci.show("firewall")

        def wan_members(sections):
            return [
                body.get("network")
                for body in sections.values()
                if body.get(".type") == "zone" and body.get("name") == current.wan_zone
            ]

        if wan_members(old) != wan_members(parsed["firewall"]):
            raise ValueError("WAN listener dependencies cannot change through restore")


def safe_destination(name: str) -> Path:
    target = paths.p("/" + name)
    current = paths.root()
    for part in Path(name).parts:
        current /= part
        if current.is_symlink():
            raise ValueError("Backup destination contains a link")
        if current.exists() and (
            (current != target and not current.is_dir())
            or (current == target and not current.is_file())
        ):
            raise ValueError("Backup destination has incompatible type")
    return target


def validate_uci(entries, folder: Path) -> dict:
    """Real UCI parses isolated uniquely named packages, never active config."""
    config = folder / "config"
    override = folder / "override"
    delta = folder / "delta"
    for directory in (config, override, delta):
        directory.mkdir(mode=0o700)
    parsed = {}
    for name, staged in entries:
        if not name.startswith("etc/config/"):
            continue
        package = "ezui_restore_" + secrets.token_hex(12)
        if (paths.p("/tmp/.uci") / package).exists():
            raise ApplicationError("private restore package has foreign staged state", saved=False)
        shutil.copyfile(staged, config / package)
        try:
            output = run(
                [
                    "uci",
                    "-c",
                    str(config),
                    "-C",
                    str(override),
                    "-t",
                    str(delta),
                    "-X",
                    "show",
                    package,
                ]
            )
        except (CommandError, UnicodeError) as exc:
            raise ValueError("Invalid backup UCI configuration") from exc
        parsed[name.rsplit("/", 1)[1]] = uci.parse_show(output)
    return parsed


def publish(entries, configs: list[str], validate) -> None:
    """Snapshot all paths, prepare all replacements, then publish or recover all."""
    from ezui.core import parental

    with parental.policy_ownership(), uci.application_guard(configs):
        try:
            validate()
        except (CommandError, OSError) as exc:
            log.warning("config save failed: restore validation (%s)", type(exc).__name__)
            raise ApplicationError("restore policy inspection", saved=False) from exc
        except ValueError as exc:
            log.warning("config save failed: restore validation (%s)", type(exc).__name__)
            raise
        try:
            evidence = Path(tempfile.mkdtemp(prefix="ezui-restore-"))
        except OSError as exc:
            raise ApplicationError("restore backup allocation", saved=False) from exc
        saved = []
        prepared = []
        directories = []
        changed_names: list[str] = []
        retain = False
        publishing = False
        try:
            for index, (name, staged) in enumerate(entries):
                target = safe_destination(name)
                old = evidence / str(index)
                mode = 0o644 if name.startswith("etc/config/") else 0o600
                original = None
                if target.exists():
                    original = stat.S_IMODE(target.stat().st_mode)
                    unsafe = stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX | 0o133
                    if not original & unsafe:
                        mode = original
                if name == "etc/tailscale/tailscaled.state":
                    mode = 0o600
                if target.exists():
                    shutil.copyfile(target, old)
                    old.chmod(0o600)
                else:
                    old = None
                saved.append((name, target, old, original))
                if old is None or old.read_bytes() != staged.read_bytes():
                    changed_names.append(name)
                missing = []
                parent = target.parent
                while not parent.exists():
                    missing.append(parent)
                    parent = parent.parent
                for parent in reversed(missing):
                    parent.mkdir(mode=0o700)
                    directories.append(parent)
                fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
                temporary = Path(tmp)
                prepared.append((target, temporary))
                with os.fdopen(fd, "wb") as output, staged.open("rb") as source:
                    os.fchmod(output.fileno(), mode)
                    shutil.copyfileobj(source, output, archive.CHUNK)
                    output.flush()
                    os.fsync(output.fileno())
            (evidence / "manifest.json").write_text(
                json.dumps(
                    [
                        {"path": name, "backup": old.name if old else None, "mode": mode}
                        for name, _, old, mode in saved
                    ]
                ),
                encoding="utf-8",
            )
            (evidence / "manifest.json").chmod(0o600)
            publishing = True
            for target, temporary in prepared:
                os.replace(temporary, target)
            log.info(
                "config saved: restore published: %s",
                ", ".join(changed_names) if changed_names else "no content changes",
            )
        except Exception as exc:
            failures = []
            if publishing:
                log.warning("config save failed: restore publish (%s)", type(exc).__name__)
                # Recovery evidence stays protected until every path is restored.
                retain = True
                from ezui.core import files

                for _, target, old, mode in saved:
                    try:
                        if old is None:
                            target.unlink(missing_ok=True)
                        else:
                            files.write_atomic(target, old.read_bytes(), mode)
                    except OSError as recovery:
                        failures.append(recovery)
            for _, temporary in prepared:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as cleanup:
                    failures.append(cleanup)
            for parent in reversed(directories):
                try:
                    parent.rmdir()
                except OSError as cleanup:
                    failures.append(cleanup)
            if failures:
                retain = True
                log.error(
                    "config save failed: restore rollback incomplete (%s)", type(exc).__name__
                )
                changed = damaged = uncertain = False
                for _name, target, old, _mode in saved:
                    try:
                        if old is None:
                            if target.exists():
                                changed = True
                        elif not target.exists():
                            damaged = True
                        elif target.read_bytes() != old.read_bytes():
                            changed = True
                    except OSError:
                        uncertain = True
                raise uci.retain_recovery(
                    evidence,
                    configs,
                    failures,
                    saved=changed,
                    uncertain=uncertain or damaged,
                ) from exc
            elif publishing:
                log.warning("config save failed: restore rolled back (%s)", type(exc).__name__)
            else:
                log.warning("config save failed: restore prepare (%s)", type(exc).__name__)
            retain = False
            if isinstance(exc, OSError):
                raise ApplicationError("restore publication", saved=False) from exc
            raise
        finally:
            if not retain:
                try:
                    shutil.rmtree(evidence)
                except OSError as cleanup:
                    log.warning(
                        "Restore backup cleanup failed at %s (%s)", evidence, type(cleanup).__name__
                    )
