"""Hostname, SSH, time, backup, and reboot."""

import io
import logging
import re
import shutil
import tarfile
import threading
from pathlib import Path

from ezui import config as config_module
from ezui import paths
from ezui.core import application, auth, discovery, files, sshkeys, uci
from ezui.core.application import ApplicationError
from ezui.core.run import CommandError, run
from ezui.core.text import has_control

_HOST = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_TZ_LABEL = re.compile(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$")
_ZONE_PAIR = re.compile(r"'((?:\\'|[^'])+)':\s*'((?:\\'|[^'])*)'")
_ZONEINFO_PATH = "/usr/share/ucode/luci/zoneinfo.uc"
_RESTORE_LOCK = threading.Lock()
_restore_restart = {"state": "unknown", "error": ""}
log = logging.getLogger(__name__)
_FALLBACK_TIMEZONES = {
    "UTC": "GMT0",
    "America/New_York": "EST5EDT,M3.2.0,M11.1.0",
    "America/Chicago": "CST6CDT,M3.2.0,M11.1.0",
    "America/Denver": "MST7MDT,M3.2.0,M11.1.0",
    "America/Los_Angeles": "PST8PDT,M3.2.0,M11.1.0",
    "Europe/London": "GMT0BST,M3.5.0/1,M10.5.0",
    "Europe/Berlin": "CET-1CEST,M3.5.0,M10.5.0",
    "Asia/Jerusalem": "IST-2IDT,M3.4.4/26,M10.5.0",
    "Asia/Tokyo": "JST-9",
}


def _uci(config: str) -> dict:
    try:
        return uci.show(config)
    except CommandError:
        return {}


def _system_section(sections: dict) -> str | None:
    for name, body in sections.items():
        if body.get(".type") == "system":
            return name
    return None


def _parse_zoneinfo(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for match in _ZONE_PAIR.finditer(text):
        label = match.group(1).replace("\\'", "'")
        posix = match.group(2).replace("\\'", "'")
        if _TZ_LABEL.fullmatch(label):
            out[label] = posix
    return out


def load_timezones() -> dict[str, str]:
    path = paths.p(_ZONEINFO_PATH)
    zones: dict[str, str] = {}
    try:
        if path.is_file():
            zones = _parse_zoneinfo(path.read_text(encoding="utf-8"))
    except OSError:
        zones = {}
    if not zones:
        zones = dict(_FALLBACK_TIMEZONES)
    zones.setdefault("UTC", "GMT0")
    return zones


def _current_zone(zones: dict[str, str], sections: dict | None = None) -> str:
    for body in (_uci("system") if sections is None else sections).values():
        if body.get(".type") != "system":
            continue
        name = str(body.get("zonename") or "").strip()
        if name in zones:
            return name
        posix = str(body.get("timezone") or "").strip()
        if posix:
            for label, value in zones.items():
                if value == posix:
                    return label
        break
    tz_path = paths.p("/etc/TZ")
    tz_raw = tz_path.read_text(encoding="utf-8").strip() if tz_path.exists() else ""
    if tz_raw:
        for label, value in zones.items():
            if value == tz_raw:
                return label
    return "UTC" if "UTC" in zones else next(iter(zones))


def current_timezone() -> str:
    """Canonical router timezone name for display formatting."""
    return _current_zone(load_timezones())


def _ssh_key_rows(snapshot: sshkeys.Snapshot) -> tuple[list[dict], int]:
    keys = []
    invalid_keys = 0
    for line in snapshot.lines:
        if line.kind == sshkeys.KIND_INVALID:
            invalid_keys += 1
        if line.key is None or line.kind not in {sshkeys.KIND_KEY, sshkeys.KIND_DISABLED}:
            continue
        key = line.key
        fingerprint = key.fingerprint
        keys.append(
            {
                "index": line.index,
                "enabled": line.enabled,
                "fingerprint": fingerprint,
                "short_fingerprint": (
                    fingerprint if len(fingerprint) <= 21 else fingerprint[:20] + "…"
                ),
                "comment": key.comment,
                "display_comment": key.display_comment,
                "key_type": key.key_type,
                "options": key.options,
                "blob": key.blob,
                "expires_at": key.expires_at,
                "special": key.special,
            }
        )
    return keys, invalid_keys


def page() -> dict:
    zones = load_timezones()
    system = _uci("system")
    zone = _current_zone(zones, system)
    snapshot = sshkeys.snapshot()
    keys, invalid_keys = _ssh_key_rows(snapshot)
    dropbear = _uci("dropbear").get("main", {})
    cfg = config_module.load()
    hostname = "OpenWrt"
    for body in system.values():
        if body.get(".type") == "system":
            hostname = str(body.get("hostname") or hostname)
    return {
        "hostname": hostname,
        "cast_discovery": bool(getattr(cfg, "cast_discovery", False)),
        "ssh": dropbear.get("enable") == "1",
        "trusted_rebind_domains": bool(getattr(cfg, "trusted_rebind_domains", False)),
        "ssh_password": _dropbear_flag(dropbear, "PasswordAuth")
        and _dropbear_flag(dropbear, "RootPasswordAuth"),
        "ssh_keys": keys,
        "ssh_keys_version": snapshot.version,
        "ssh_key_invalid": invalid_keys,
        "key_expiry_days": list(sshkeys.EXPIRY_DAYS),
        "key_expiry_hours": list(sshkeys.EXPIRY_HOURS),
        "timezone": zone,
        "timezones": sorted(zones),
        "week_start": getattr(cfg, "week_start", "mon"),
        "auto_update": bool(cfg.auto_update),
        "auto_update_cadence": cfg.auto_update_cadence,
        "auto_update_time": cfg.auto_update_time,
        "auto_update_weekday": cfg.auto_update_weekday,
        "auto_update_month_day": cfg.auto_update_month_day,
        "auto_update_unit": cfg.auto_update_unit,
        "auto_update_interval": cfg.auto_update_interval,
        "weekdays": list(config_module.WEEKDAYS),
        "month_days": list(config_module.UPDATE_MONTH_DAYS),
        "update_units": list(config_module.UPDATE_UNITS),
        "update_intervals": list(config_module.UPDATE_INTERVALS),
        "password_set": auth.password_is_set(),
    }


def _dropbear_flag(main: dict, option: str) -> bool:
    value = main.get(option)
    if value is None:
        return True
    return str(value).strip().lower() not in {"0", "off", "false", "no", "disabled"}


def _save_hostname(name: str) -> bool:
    raw = str(name or "")
    if has_control(raw):
        raise ValueError("bad hostname")
    name = raw.strip()
    if not _HOST.fullmatch(name):
        raise ValueError("bad hostname")
    with uci.transaction(["system"]):
        snapshot = uci.show("system")
        section = _system_section(snapshot)
        if section is None:
            raise ValueError("system section missing")
        current = snapshot[section].get("hostname")
        if str(current or "") == name:
            return False
        uci.set_option("system", section, "hostname", name)
        uci.commit("system")
    application.apply_command(["/etc/init.d/system", "reload"], "hostname application")
    application.apply_command(["/etc/init.d/dnsmasq", "reload"], "hostname DNS application")
    from ezui.core import tailscale

    tailscale.sync_if_enabled()
    return True


def _save_ssh(enabled: bool, password_auth: bool) -> bool:
    enable_value = "1" if enabled else "0"
    auth_value = "on" if password_auth else "off"
    with uci.transaction(["dropbear"]):
        main = uci.show("dropbear").get("main", {})
        updates = []
        if main.get("enable") != enable_value:
            updates.append(("enable", enable_value))
        for option in ("PasswordAuth", "RootPasswordAuth"):
            if main.get(option) != auth_value:
                updates.append((option, auth_value))
        if not updates:
            return False
        for option, value in updates:
            uci.set_option("dropbear", "main", option, value)
        uci.commit("dropbear")
    application.apply_command(["/etc/init.d/dropbear", "restart"], "SSH settings application")
    return True


def _save_keys(plan: sshkeys.Plan) -> bool:
    return sshkeys.commit_save(plan)


def save_key_action(
    action: str,
    index: int,
    fingerprint: str,
    version: str,
    *,
    preset: str = "",
    confirm_last: bool = False,
) -> dict:
    plan = sshkeys.prepare_action(
        action,
        index,
        fingerprint,
        version,
        preset=preset,
        confirm_last=confirm_last,
    )
    try:
        sshkeys.commit_save(plan)
    except OSError as exc:
        raise ApplicationError("SSH key update", saved=False) from exc
    snapshot = sshkeys.snapshot()
    keys, invalid_keys = _ssh_key_rows(snapshot)
    return {
        "ssh_keys_version": snapshot.version,
        "ssh_key_invalid": invalid_keys,
        "keys": keys,
    }


_TRUSTED_REBIND_DOMAINS = ("sslip.io", "nip.io")


def _dnsmasq_section(sections: dict) -> tuple[str, dict] | None:
    for section, body in sections.items():
        if body.get(".type") == "dnsmasq":
            return section, body
    return None


def _write_rebind_domains(enabled: bool) -> tuple[bool, bool]:
    from ezui.core import adblock

    with uci.transaction(["dhcp"]):
        snapshot = uci.show("dhcp")
        found = _dnsmasq_section(snapshot)
        if found is None:
            raise ValueError("dnsmasq section missing")
        section, body = found
        current = uci.as_list(body.get("rebind_domain"))
        managed = {domain.lower() for domain in _TRUSTED_REBIND_DOMAINS}
        if enabled:
            present = {str(item).strip().lower() for item in current}
            desired = list(current)
            for domain in _TRUSTED_REBIND_DOMAINS:
                if domain not in present:
                    desired.append(domain)
                    present.add(domain)
        else:
            desired = [item for item in current if str(item).strip().lower() not in managed]
        dns_changed = desired != current
        if dns_changed:
            if desired:
                uci.set_option("dhcp", section, "rebind_domain", desired)
            else:
                uci.delete("dhcp", section, "rebind_domain")
            uci.commit("dhcp")
    allow_changed = adblock.sync_managed_allowlist(list(_TRUSTED_REBIND_DOMAINS), enabled)
    return dns_changed, allow_changed


def _apply_rebind_services(dns_changed: bool, allow_changed: bool) -> None:
    if dns_changed:
        application.apply_command(
            ["/etc/init.d/dnsmasq", "reload"], "trusted DNS domains application"
        )
    if allow_changed:
        application.apply_command(
            ["/etc/init.d/adblock", "restart"], "adblock trusted DNS domains application"
        )


def _save_rebind(enabled: bool) -> bool:
    dns_changed, allow_changed = _write_rebind_domains(enabled)
    with config_module.ownership():
        cfg = config_module.load()
        config_changed = bool(getattr(cfg, "trusted_rebind_domains", False)) != enabled
        if config_changed:
            cfg.trusted_rebind_domains = enabled
            config_module.save(cfg)
    if not config_changed and not dns_changed and not allow_changed:
        return False
    _apply_rebind_services(dns_changed, allow_changed)
    return True


def _router_date() -> str:
    from datetime import date

    return date.today().isoformat()


def _save_auto_update(
    enabled: bool,
    cadence: str,
    time: str,
    weekday: str,
    month_day: str,
    unit: str,
    interval: int,
) -> bool:
    with config_module.ownership():
        cfg = config_module.load()
        schedule = (cadence, time, weekday, month_day, unit, interval)
        custom_timing = (
            cfg.auto_update_cadence,
            cfg.auto_update_time,
            cfg.auto_update_unit,
            cfg.auto_update_interval,
        )
        current = (
            cfg.auto_update_cadence,
            cfg.auto_update_time,
            cfg.auto_update_weekday,
            cfg.auto_update_month_day,
            cfg.auto_update_unit,
            cfg.auto_update_interval,
        )
        anchor = cfg.auto_update_anchor
        old_anchor = anchor
        if cadence == "custom":
            if enabled and (
                not cfg.auto_update
                or custom_timing != (cadence, time, unit, interval)
                or not anchor
            ):
                anchor = _router_date()
        elif anchor:
            anchor = ""
        if (cfg.auto_update, *current, old_anchor) == (enabled, *schedule, anchor):
            return False
        cfg.auto_update = enabled
        cfg.auto_update_cadence = cadence
        cfg.auto_update_time = time
        cfg.auto_update_weekday = weekday
        cfg.auto_update_month_day = month_day
        cfg.auto_update_unit = unit
        cfg.auto_update_interval = interval
        cfg.auto_update_anchor = anchor
        config_module.save(cfg)
        return True


def reconcile_saved_rebind_domains() -> bool:
    """Apply saved trusted-domain toggle and derived entries at startup."""
    from ezui.core import service_restart

    with service_restart.mutation_guard():
        cfg = config_module.load()
        enabled = bool(getattr(cfg, "trusted_rebind_domains", False))
        dns_changed, allow_changed = _write_rebind_domains(enabled)
        if dns_changed or allow_changed:
            _apply_rebind_services(dns_changed, allow_changed)
        return dns_changed or allow_changed


def save_general(
    name: str,
    ssh: bool,
    password_auth: bool,
    trusted_rebind_domains: bool,
    keys: list[dict] | None,
    keys_version: str = "",
    confirm_last: bool = False,
    *,
    cast_discovery: bool = False,
    auto_update: bool = False,
    auto_update_cadence: str = "daily",
    auto_update_time: str = "04:00",
    auto_update_weekday: str = "mon",
    auto_update_month_day: str = "1",
    auto_update_unit: str = "days",
    auto_update_interval: int = 1,
) -> bool:
    from ezui.core import service_restart

    with service_restart.mutation_guard():
        return _save_general(
            name,
            ssh,
            password_auth,
            trusted_rebind_domains,
            keys,
            keys_version,
            confirm_last,
            cast_discovery=cast_discovery,
            auto_update=auto_update,
            auto_update_cadence=auto_update_cadence,
            auto_update_time=auto_update_time,
            auto_update_weekday=auto_update_weekday,
            auto_update_month_day=auto_update_month_day,
            auto_update_unit=auto_update_unit,
            auto_update_interval=auto_update_interval,
        )


def _save_general(
    name: str,
    ssh: bool,
    password_auth: bool,
    trusted_rebind_domains: bool,
    keys: list[dict] | None,
    keys_version: str = "",
    confirm_last: bool = False,
    *,
    cast_discovery: bool = False,
    auto_update: bool = False,
    auto_update_cadence: str = "daily",
    auto_update_time: str = "04:00",
    auto_update_weekday: str = "mon",
    auto_update_month_day: str = "1",
    auto_update_unit: str = "days",
    auto_update_interval: int = 1,
) -> bool:
    raw = str(name or "")
    if has_control(raw):
        raise ValueError("bad hostname")
    name = raw.strip()
    if not _HOST.fullmatch(name):
        raise ValueError("bad hostname")
    (
        auto_update_cadence,
        auto_update_time,
        auto_update_weekday,
        auto_update_month_day,
        auto_update_unit,
        auto_update_interval,
        _,
    ) = config_module.validate_update_schedule(
        auto_update_cadence,
        auto_update_time,
        auto_update_weekday,
        auto_update_month_day,
        auto_update_unit,
        auto_update_interval,
    )
    key_plan = None
    if keys is not None:
        key_plan = sshkeys.prepare_save(keys, keys_version, confirm_last=confirm_last)
    try:
        changed = _save_hostname(name)
    except ApplicationError as exc:
        exc.add_context("SSH and key changes not saved")
        raise
    try:
        changed = _save_ssh(ssh, password_auth) or changed
    except uci.ConflictError as exc:
        failure = ApplicationError(
            "SSH configuration conflict; inspect UCI state before saving", saved=False
        )
        failure.add_context(
            "Hostname saved and applied; SSH and key changes not saved"
            if changed
            else "Hostname unchanged; SSH and key changes not saved"
        )
        raise failure from exc
    except ApplicationError as exc:
        exc.add_context(
            "Hostname saved and applied; key changes not saved"
            if changed
            else "Hostname unchanged; key changes not saved"
        )
        raise
    if key_plan is not None:
        try:
            changed = _save_keys(key_plan) or changed
        except OSError as exc:
            raise ApplicationError(
                "key file write; key changes not saved, hostname and SSH settings processed",
                saved=False,
            ) from exc
        except ValueError as exc:
            failure = ApplicationError("key file conflict; key changes not saved", saved=False)
            failure.add_context(
                "Hostname and SSH settings processed; inspect SSH keys before saving again"
            )
            raise failure from exc
    try:
        changed = _save_rebind(trusted_rebind_domains) or changed
    except uci.ConflictError as exc:
        failure = ApplicationError(
            "DNS domain configuration conflict; inspect UCI state before saving",
            saved=False,
        )
        failure.add_context(
            "Hostname, SSH, and key changes processed; DNS domain changes not saved"
        )
        raise failure from exc
    except ApplicationError as exc:
        if exc.saved:
            exc.add_context("Hostname, SSH, and key settings processed")
        else:
            exc.add_context(
                "Hostname, SSH, and key changes processed; DNS domain changes not saved"
            )
        raise
    except (OSError, ValueError) as exc:
        failure = ApplicationError("DNS domain settings save", saved=False)
        failure.add_context(
            "Hostname, SSH, and key changes processed; DNS domain changes not saved"
        )
        raise failure from exc
    try:
        changed = discovery.set_enabled(cast_discovery) or changed
    except ApplicationError as exc:
        if exc.saved:
            exc.add_context("Hostname, SSH, key, and DNS settings processed")
        else:
            exc.add_context(
                "Hostname, SSH, key, and DNS changes processed; cast and discovery not saved"
            )
        raise
    except (OSError, ValueError) as exc:
        failure = ApplicationError("cast and discovery settings save", saved=False)
        failure.add_context(
            "Hostname, SSH, key, and DNS changes processed; cast and discovery not saved"
        )
        raise failure from exc
    try:
        changed = (
            _save_auto_update(
                auto_update,
                auto_update_cadence,
                auto_update_time,
                auto_update_weekday,
                auto_update_month_day,
                auto_update_unit,
                auto_update_interval,
            )
            or changed
        )
    except (OSError, ValueError) as exc:
        failure = ApplicationError("automatic update settings save", saved=False)
        failure.add_context(
            "Hostname, SSH, key, DNS, and cast and discovery settings processed; "
            "automatic update settings not saved"
        )
        raise failure from exc
    return changed


def apply_general() -> None:
    from ezui.core import service_restart

    with service_restart.mutation_guard():
        _apply_general()


def _apply_general() -> None:
    from ezui.core import uci

    with uci.application_guard(["system", "dropbear", "dhcp"], applying=True):
        pass
    cfg = config_module.load()
    enabled = bool(getattr(cfg, "trusted_rebind_domains", False))
    _write_rebind_domains(enabled)
    application.apply_command(["/etc/init.d/system", "reload"], "system settings application")
    application.apply_command(["/etc/init.d/dnsmasq", "reload"], "system DNS settings application")
    application.apply_command(["/etc/init.d/dropbear", "restart"], "SSH settings application")
    application.apply_command(
        ["/etc/init.d/adblock", "restart"], "adblock trusted DNS domains application"
    )
    try:
        discovery.apply_saved()
    except ApplicationError as exc:
        if exc.saved:
            raise
        failure = ApplicationError("cast and discovery application", saved=True)
        failure.add_context("Saved settings could not be fully applied")
        raise failure from exc
    from ezui.core import tailscale

    tailscale.sync_if_enabled()
    log.info("config applied: settings general")


def _apply_process_timezone(posix: str) -> None:
    import ctypes
    import os
    import time

    try:
        os.environ["TZ"] = posix
        tzset = getattr(time, "tzset", None)
        if tzset is not None:
            tzset()
            return
        library = ctypes.CDLL(None)
        tzset = getattr(library, "tzset", None)
        if tzset is None:
            raise OSError("process timezone update unavailable")
        tzset()
    except (OSError, AttributeError) as exc:
        log.warning("config apply failed: timezone (%s)", type(exc).__name__)
        raise ApplicationError("running timezone application", saved=True) from exc


def _save_timezone(label: str, posix: str) -> bool:
    new_text = posix + "\n"
    path = paths.p("/etc/TZ")
    try:
        old_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        old_text = ""
    except OSError as exc:
        raise ApplicationError("timezone file inspection", saved=False) from exc
    with uci.transaction(["system"]):
        snapshot = uci.show("system")
        section = _system_section(snapshot)
        if section is None:
            raise ValueError("system section missing")
        body = snapshot[section]
        current_name = str(body.get("zonename") or "")
        current_posix = str(body.get("timezone") or "")
        if current_name == label and current_posix == posix and old_text == new_text:
            return False
        uci.set_option("system", section, "zonename", label)
        uci.set_option("system", section, "timezone", posix)
        uci.commit("system")
    try:
        if old_text != new_text:
            files.write_atomic(path, new_text, mode=0o644)
    except OSError as exc:
        log.warning("config save failed: /etc/TZ (%s)", type(exc).__name__)
        raise ApplicationError("saved timezone file application") from exc
    if old_text != new_text:
        log.info(
            "config saved: /etc/TZ: %r -> %r",
            old_text.strip(),
            new_text.strip(),
        )
    application.apply_command(["/etc/init.d/system", "reload"], "timezone application")
    _apply_process_timezone(posix)
    return True


def apply_time() -> None:
    from ezui.core import service_restart

    with service_restart.mutation_guard():
        _apply_time()


def _apply_time() -> None:
    from ezui.core import uci

    with uci.application_guard(["system"], applying=True):
        try:
            snapshot = uci.show("system")
        except (CommandError, OSError) as exc:
            log.warning("config apply failed: saved system inspection (%s)", type(exc).__name__)
            raise ApplicationError("saved system inspection", saved=False) from exc
        section = _system_section(snapshot)
        if section is None:
            log.warning("config apply failed: saved system section missing")
            raise ApplicationError(
                "saved system section missing; inspect configuration", saved=False
            )
        body = snapshot[section]
        posix = str(body.get("timezone") or "GMT0")
        try:
            files.write_atomic(paths.p("/etc/TZ"), posix + "\n", mode=0o644)
        except OSError as exc:
            log.warning("config apply failed: saved timezone file (%s)", type(exc).__name__)
            raise ApplicationError("saved timezone file application") from exc
    application.apply_command(["/etc/init.d/system", "reload"], "time settings application")
    _apply_process_timezone(posix)
    log.info("config applied: settings time")


def _save_week_start(value: str) -> bool:
    from ezui import config as config_module

    with config_module.ownership():
        cfg = config_module.load()
        if getattr(cfg, "week_start", "mon") == value:
            return False
        cfg.week_start = value
        config_module.save(cfg)
        return True


def save_time(timezone: str, week_start: str, *, client_ms: int | None = None) -> bool:
    """Complete Time-card save: validate all inputs, then apply in order."""
    from ezui.core import service_restart

    zones = load_timezones()
    posix = zones.get(timezone)
    if posix is None or not _TZ_LABEL.fullmatch(timezone):
        raise ValueError("bad timezone")
    if week_start not in {"sun", "mon"}:
        raise ValueError("bad week start")
    if client_ms is not None and (not isinstance(client_ms, int) or client_ms < 1_000_000_000_000):
        raise ValueError("bad time")

    with service_restart.mutation_guard():
        try:
            changed = _save_timezone(timezone, posix)
        except ApplicationError as exc:
            exc.add_context("Week-start and clock changes not processed")
            raise
        try:
            changed = _save_week_start(week_start) or changed
        except OSError as exc:
            failure = ApplicationError("week-start write; requested change not saved", saved=False)
            failure.add_context("Timezone processed; clock action not attempted")
            raise failure from exc
        if client_ms is not None:
            try:
                changed = sync_clock_from_client(client_ms) or changed
            except ApplicationError as exc:
                exc.add_context("Timezone and week start processed; clock action failed")
                raise
        return changed


def sync_clock_from_client(ms: int) -> bool:
    import time

    if ms < 1_000_000_000_000:
        raise ValueError("bad time")
    sec = int(ms / 1000)
    if abs(sec - int(time.time())) <= 2:
        return False
    application.apply_command(["date", f"@{sec}"], "clock synchronization", saved=False)
    return True


def change_password(current: str, new: str) -> None:
    if auth.password_is_set() and not auth.verify("root", current):
        log.warning("config save failed: root password change (wrong current password)")
        raise ValueError("current password is wrong")
    try:
        auth.validate_new_password(new)
    except ValueError:
        log.warning("config save failed: root password change (invalid password)")
        raise
    try:
        auth.set_root_password(new)
    except (CommandError, OSError) as exc:
        raise ApplicationError("password change", saved=False) from exc


def backup_archive() -> bytes:
    from ezui.core import archive, restore

    buf = io.BytesIO()
    count = total = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for folder in ("config", "ezui"):
            base = paths.p(f"/etc/{folder}")
            if not base.exists():
                continue
            for path in sorted(base.rglob("*")):
                if path.is_symlink():
                    raise ValueError("Backup source contains links")
                if path.is_file():
                    arc = f"etc/{folder}/{path.relative_to(base).as_posix()}"
                    if not archive.destination(arc):
                        continue
                    restore.safe_destination(arc)
                    size = path.stat().st_size
                    count += 1
                    total += size
                    if (
                        size > archive.MAX_MEMBER
                        or total > archive.MAX_PAYLOAD
                        or count > archive.MAX_MEMBERS
                    ):
                        raise ValueError("Backup exceeds restore limits")
                    if arc.endswith(".yaml"):
                        archive.validate_yaml(path.read_bytes(), arc)
                    tar.add(path, arcname=arc, recursive=False)
        state_file = paths.p("/etc/tailscale/tailscaled.state")
        if state_file.is_file():
            arc = "etc/tailscale/tailscaled.state"
            restore.safe_destination(arc)
            size = state_file.stat().st_size
            count += 1
            total += size
            if (
                size > archive.MAX_MEMBER
                or total > archive.MAX_PAYLOAD
                or count > archive.MAX_MEMBERS
            ):
                raise ValueError("Backup exceeds restore limits")
            tar.add(state_file, arcname=arc, recursive=False)
    data = buf.getvalue()
    # Same final structural and schema restrictions as import, including PAX
    # metadata, gzip/raw bounds and complete trailer validation.
    import tempfile

    with tempfile.TemporaryDirectory(prefix="ezui-export-") as work:
        entries = archive.unpack(data, Path(work))
        restore.validate_uci(entries, Path(work))
    return data


def restore_archive(data) -> None:
    from ezui.core import lan_transition, parental

    with parental.policy_ownership(), lan_transition.operation(["network", "dhcp", "firewall"]):
        _restore_archive(data)


def _restore_tailscale_start() -> None:
    from ezui.core import tailscale

    try:
        run([tailscale.INIT, "start"], check=False, timeout=15)
    except (CommandError, OSError) as exc:
        log.warning("Tailscale start recovery failed (%s)", type(exc).__name__)


def _restore_archive(data) -> None:
    import tempfile

    from ezui.core import archive, restore

    work = None
    tailscale_stopped = False
    tailscale_was_enabled = False
    try:
        work = tempfile.mkdtemp(prefix="ezui-archive-")
        folder = Path(work)
        entries = archive.unpack(data, folder)
        parsed = restore.validate_uci(entries, folder)
        configs = list(parsed)
        try:
            restore.check_policy(entries, parsed)
        except (CommandError, OSError) as exc:
            log.warning("config save failed: restore validation (%s)", type(exc).__name__)
            raise ApplicationError("restore policy inspection", saved=False) from exc
        except ValueError as exc:
            log.warning("config save failed: restore validation (%s)", type(exc).__name__)
            raise
        if any(name == "etc/tailscale/tailscaled.state" for name, _path in entries):
            from ezui.core import tailscale

            if paths.p(tailscale.INIT).is_file():
                tailscale_was_enabled = tailscale.enabled()
                try:
                    run([tailscale.INIT, "stop"], timeout=15)
                except (CommandError, OSError) as exc:
                    log.warning(
                        "config apply failed: restore Tailscale stop (%s)", type(exc).__name__
                    )
                    if tailscale_was_enabled:
                        _restore_tailscale_start()
                    raise
                tailscale_stopped = True
        try:
            restore.publish(entries, configs, lambda: restore.check_policy(entries, parsed))
        except BaseException:
            if tailscale_stopped and tailscale_was_enabled:
                _restore_tailscale_start()
            raise
    except (CommandError, OSError) as exc:
        raise ApplicationError("restore preparation", saved=False) from exc
    finally:
        if work is not None:
            try:
                shutil.rmtree(work)
            except OSError as cleanup:
                import logging

                logging.getLogger(__name__).warning(
                    "Restore staging cleanup failed at %s (%s)", work, type(cleanup).__name__
                )
    try:
        apply_restored()
    except ApplicationError as exc:
        log.warning("config apply failed: restored settings (%s)", type(exc).__name__)
        if tailscale_stopped:
            from ezui.core import tailscale

            if tailscale.enabled():
                _restore_tailscale_start()
        if exc.saved:
            raise
        # Archive bytes are already published; a clean-state refusal cannot
        # turn this into an unsaved operation or invite archive replay.
        failure = ApplicationError(f"restored settings application: {exc.action}")
        failure.recovery_incomplete = exc.recovery_incomplete
        failure.recovery_uncertain = exc.recovery_uncertain
        with _RESTORE_LOCK:
            _restore_restart.update(state="failed", error=str(failure))
        raise failure from exc
    except BaseException:
        if tailscale_stopped:
            from ezui.core import tailscale

            if tailscale.enabled():
                _restore_tailscale_start()
        raise


def apply_restored() -> None:
    """Apply current saved restored settings, never replay archive or actions."""
    from ezui.core import lan_transition, parental, service_restart

    with (
        service_restart.mutation_guard(),
        parental.policy_ownership(),
        lan_transition.operation(["network", "dhcp", "firewall"]),
    ):
        _apply_restored()


def _apply_restored() -> None:
    commands = (
        ["/etc/init.d/network", "reload"],
        ["/etc/init.d/dnsmasq", "restart"],
        ["/etc/init.d/firewall", "reload"],
        ["/etc/init.d/dropbear", "restart"],
        ["/etc/init.d/uhttpd", "restart"],
    )
    try:
        from ezui.core import adblock, parental, tailscale, uci

        try:
            parental.control.load()
        except parental.PolicyApplyError as exc:
            # Archive bytes are already published; policy application carries
            # its own saved/uncertain facts separately.
            failure = ApplicationError("restored parental policy application", saved=True)
            failure.recovery_incomplete = exc.recovery_incomplete
            failure.recovery_uncertain = exc.recovery_uncertain
            raise failure from exc
        with uci.application_guard(
            [
                "network",
                "wireless",
                "dhcp",
                "firewall",
                "dropbear",
                "uhttpd",
                "system",
                "adblock",
                "tailscale",
            ],
            applying=True,
        ):
            pass
        for cmd in commands:
            application.apply_command(cmd, f"restored {Path(cmd[0]).name} settings application")
        tailscale.apply_restored()
        # Fixed supported components, not arbitrary init scripts inferred from
        # archive package names. Never queue work that EZUI restart can discard.
        if (paths.uci_config_dir() / "system").exists():
            apply_time()
        try:
            parental.control.save_all()
        except parental.PolicyApplyError as exc:
            # Archive bytes are already published; policy application carries
            # its own saved/uncertain facts separately.
            failure = ApplicationError("restored parental policy application", saved=True)
            failure.recovery_incomplete = exc.recovery_incomplete
            failure.recovery_uncertain = exc.recovery_uncertain
            raise failure from exc
        if (paths.uci_config_dir() / "adblock").exists():
            adblock.apply_current()
    except ApplicationError as exc:
        log.warning("config apply failed: restored settings (%s)", type(exc).__name__)
        with _RESTORE_LOCK:
            _restore_restart.update(state="failed", error=str(exc))
        raise
    log.info("config applied: restored settings")


def restored_restart_status() -> dict:
    with _RESTORE_LOCK:
        return dict(_restore_restart)


def mark_restored_restart() -> None:
    with _RESTORE_LOCK:
        _restore_restart.update(state="pending", error="")


def restart_restored_ui() -> None:
    from ezui.core import lan_transition, service_restart

    with service_restart.mutation_guard(), lan_transition.operation(["network"]):
        _restart_restored_ui()


def _restart_restored_ui() -> None:
    # A successful init action requests a restart; it does not prove readiness.
    try:
        application.apply_command(["/etc/init.d/ezui", "restart"], "restored EZUI restart request")
    except ApplicationError:
        log.warning("config apply failed: restored EZUI restart request")
        with _RESTORE_LOCK:
            _restore_restart.update(
                state="failed", error="Saved restore remains, but EZUI restart request failed."
            )
    else:
        with _RESTORE_LOCK:
            _restore_restart.update(state="requested", error="")


def reboot() -> None:
    """Request a machine restart; a successful command is not readiness proof."""
    from ezui.core import service_restart

    service_restart.ensure_not_active(allow_reboot=True)
    application.apply_command(["/sbin/reboot"], "router restart request", saved=False)
