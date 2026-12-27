"""adblock state, feed selection, and allow/block names."""

import json
import logging
import re
import threading
import time
from pathlib import Path

from ezui import paths
from ezui.core import feed_sanitize, feeds, files, uci
from ezui.core.application import ApplicationError
from ezui.core.network import ports as network_ports
from ezui.core.run import CommandError, run
from ezui.core.text import has_control

_DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_CACHE_SOURCE = re.compile(r"^[A-Za-z0-9_.-]+$")
_FEED_BACKUP_DIR = "/tmp/adblock-backup"
_CATEGORY_SOURCES = {
    option: feeds.PREFIX_PARENT[prefix] for prefix, option in feeds.UCI_CATEGORY.items()
}
log = logging.getLogger(__name__)


def _tags_for_row(extra: dict) -> list[str]:
    return feed_sanitize.sanitize_tags(extra.get("tags"))


def _raw_domain_count(row: dict, extra: dict) -> str:
    raw = str(row.get("size") or "").strip()
    if not raw and extra.get("domain_count"):
        raw = str(int(extra["domain_count"]))
    return raw


def _format_feed_help_paragraphs(text: str) -> str:
    """One sentence per line in the help popup (split on '. ')."""
    return text.strip().replace(". ", ".\n")


def help_with_domain_count(help_text: str, raw_size: str) -> str:
    approx = approx_domain_count(raw_size)
    if not approx:
        return _format_feed_help_paragraphs(help_text)
    base = help_text.strip()
    note = f"About {approx} domains."
    if not base:
        return note
    low = base.lower()
    if "domain" in low and approx.lower() in low:
        return _format_feed_help_paragraphs(base)
    if base.endswith("."):
        combined = f"{base} {note}"
    else:
        combined = f"{base}. {note}"
    return _format_feed_help_paragraphs(combined)


def _annotate_feed(row: dict, ai_enabled: bool | None = None) -> dict:
    """Block lists card: labels, help, stars, and bundle tags come from the feed catalog."""
    extra = feeds.meta_for(str(row["id"]))
    raw_size = _raw_domain_count(row, extra)

    def finish_help(text: str) -> str:
        return help_with_domain_count(text, raw_size)

    label = str(extra.get("label") or "").strip()
    help_text = str(extra.get("help") or "").strip()
    if label and help_text:
        row["label"] = label
        row["help"] = finish_help(help_text)
    else:
        row["label"] = str(row.get("id") or "")
        if ai_enabled is None:
            ai_enabled = feeds.ai_enabled()
        if ai_enabled:
            row["help"] = finish_help("We're fetching the description.")
        else:
            row["help"] = "Descriptions are turned off."
    tags = _tags_for_row(extra)
    row["star"] = "recommended" in tags
    row["tags_str"] = " ".join(tags)
    row["tags"] = tags
    return row


def status_text() -> str:
    try:
        return run(["/etc/init.d/adblock", "status"])
    except (CommandError, OSError) as exc:
        raise ApplicationError("adblock status inspection", saved=False) from exc


def catalog_feed_rows() -> list[dict]:
    """Full feed list for UI from adblock package files + cached enrichment."""
    return [{"id": row["id"], "size": row.get("size", "")} for row in feeds.catalog_rows()]


_FEED_SOURCE_ORDER = (
    ("hagezi", "HaGeZi", ("hag-", "hagezi")),
    ("stevenblack", "Steven Black", ("stb-", "stevenblack")),
    ("1hosts", "1Hosts", ("hst-", "1hosts")),
    ("ipfire", "IPFire", ("ipf-", "ipfire", "ipfire_dbl")),
)


def _feed_source_key(feed_id: str) -> str:
    fid = feed_id.lower()
    for key, _, prefixes in _FEED_SOURCE_ORDER:
        for prefix in prefixes:
            if fid == prefix or fid.startswith(prefix):
                return key
    return "external"


def source_groups(rows: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """LuCI-style source families plus feeds that are not from a named bundle."""
    chosen = rows if rows is not None else catalog_feed_rows()
    buckets: dict[str, list[dict]] = {key: [] for key, _, _ in _FEED_SOURCE_ORDER}
    external: list[dict] = []
    ai_enabled = feeds.ai_enabled()
    for row in chosen:
        _annotate_feed(row, ai_enabled)
        key = _feed_source_key(row["id"])
        if key == "external":
            external.append(row)
        else:
            buckets[key].append(row)
    groups_out: list[dict] = []
    for key, name, _ in _FEED_SOURCE_ORDER:
        items = sorted(buckets[key], key=lambda item: item["label"].lower())
        if items:
            about = str((feeds.sources_meta().get(key) or {}).get("about") or "")
            groups_out.append(
                {
                    "id": key,
                    "name": name,
                    "about": about,
                    "feeds": items,
                }
            )
    external.sort(key=lambda item: item["label"].lower())
    return groups_out, external


def format_domain_count(raw: str) -> str:
    """adblock reports counts with spaces (e.g. 329 609); show 329,609 in the UI."""
    text = (raw or "").strip()
    if not text:
        return ""
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return text
    return f"{int(digits):,}"


def approx_domain_count(raw: str) -> str:
    """Rough size for feed help (60K, 191K, 1.1M)."""
    text = (raw or "").strip()
    digits = "".join(ch for ch in text if ch.isdigit())
    if not digits:
        return ""
    n = int(digits)
    if n <= 0:
        return ""
    if n >= 1_000_000:
        v = n / 1_000_000
        if v >= 10:
            return f"{int(round(v))}M"
        label = f"{v:.1f}".rstrip("0").rstrip(".")
        return f"{label}M"
    if n >= 1000:
        v = n / 1000
        if v >= 100:
            return f"{int(round(v))}K"
        if v >= 10:
            return f"{int(round(v))}K"
        label = f"{v:.1f}".rstrip("0").rstrip(".")
        return f"{label}K"
    return f"{n}"


def _is_paused_state(state: str) -> bool:
    return "suspend" in state or "pause" in state


def is_paused(status_text: str) -> bool:
    return _is_paused_state(parse_status(status_text or "").get("state", "").lower())


def _runtime_state(enabled: bool, state: str, restarting: bool) -> str:
    if restarting or "process" in state:
        return "loading"
    if _is_paused_state(state):
        return "paused"
    if enabled and state == "enabled":
        return "running"
    return "off"


def _ui_enabled_state(uci_enabled: bool, state: str, restarting: bool) -> bool:
    if restarting:
        return uci_enabled
    if state in {"disabled", "stopped", "error"}:
        return False
    if state == "enabled" or "pause" in state or "suspend" in state:
        return True
    return uci_enabled


def live_view() -> dict:
    """Switch, runtime, and domain count. Does not load the feed catalog."""
    status_error = ""
    try:
        raw = status_text()
    except ApplicationError:
        raw = ""
        status_error = "Adblock status unavailable. Application cannot be confirmed."
    parsed = parse_status(raw) if raw else {}
    state = str(parsed.get("state") or "").lower()
    uci_on = is_enabled()
    busy = restarting()
    return {
        "state": state,
        "enabled": _ui_enabled_state(uci_on, state, busy),
        "domains": str(parsed.get("domains") or "0"),
        "paused": _is_paused_state(state),
        "restarting": busy,
        "runtime": _runtime_state(uci_on, state, busy),
        "application": (
            {"state": "failed", "error": status_error} if status_error else application_status()
        ),
        "status_error": status_error,
    }


def parse_status(text: str) -> dict:
    fields = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip().lstrip("+").strip()] = value.strip()
    raw_domains = fields.get("blocked_domains", "")
    return {
        "state": fields.get("adblock_status", ""),
        "domains": format_domain_count(raw_domains),
    }


def _domain(text: str) -> str:
    raw = str(text or "")
    if has_control(raw):
        raise ValueError("bad domain")
    raw = raw.strip().removesuffix(".")
    try:
        domain = raw.lower().encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("bad domain") from None
    if len(domain) > 253 or not _DOMAIN.fullmatch(domain):
        raise ValueError("bad domain")
    labels = domain.split(".")
    if all(part.isdigit() for part in labels) or not labels[-1][:1].isalpha():
        raise ValueError("bad domain")
    return domain


def _list_parts(path: str) -> tuple[list[str], list[str]]:
    file = paths.p(path)
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    kept: list[str] = []
    names: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            kept.append(line)
            continue
        try:
            names.append(_domain(stripped))
        except ValueError:
            kept.append(line)
    return kept, names


def _names(path: str) -> list[str]:
    return _list_parts(path)[1]


def settings() -> dict:
    global_ = uci.show("adblock").get("global", {})
    feed_groups, external_feeds = source_groups(catalog_feed_rows())
    ai = feeds.ai_settings()
    return {
        "enabled": global_.get("adb_enabled") == "1",
        "safesearch": global_.get("adb_safesearch") == "1",
        "nftforce": global_.get("adb_nftforce") == "1",
        "ai_descriptions": ai["enabled"],
        "key_set": ai["key_set"],
        "key_preview": ai["key_preview"],
        "active": feeds.active_ui_ids(global_),
        "groups": feed_groups,
        "external_feeds": external_feeds,
        "allow": _names("/etc/adblock/adblock.allowlist"),
        "block": _names("/etc/adblock/adblock.blocklist"),
    }


def _device_text(value) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    parts = str(value or "").split()
    return parts[0] if parts else ""


def wan_repiface(network: dict | None = None) -> str:
    """Physical interface behind the logical WAN, for adblock reporting/triggers."""
    data = network if network is not None else uci.show("network")
    available = set(network_ports.physical())
    device = _device_text((data.get("wan") or {}).get("device"))
    if device in available:
        return device
    for body in data.values():
        if body.get(".type") != "device" or body.get("name") != device:
            continue
        if body.get("type") == "8021q":
            parent = _device_text(body.get("ifname"))
            return parent if parent in available else ""
        if body.get("type") == "bridge":
            for raw in uci.as_list(body.get("ports")):
                port = _device_text(raw).split(":", 1)[0].split("@", 1)[0]
                if port in available:
                    return port
    return ""


def sync_wan_target(network: dict | None = None, device: str = "") -> bool:
    """Keep adblock's WAN trigger/report interface on the current WAN."""
    data = uci.show("adblock")
    if "global" not in data:
        return False
    target = device or wan_repiface(network)
    with uci.transaction(["adblock"]):
        global_ = uci.show("adblock").get("global", {})
        changed = False
        if global_.get("adb_trigger") != "wan":
            uci.set_option("adblock", "global", "adb_trigger", "wan")
            changed = True
        if target and global_.get("adb_repiface") != target:
            uci.set_option("adblock", "global", "adb_repiface", target)
            changed = True
        if changed:
            uci.commit("adblock")
    return changed


def _maintenance_guard():
    from ezui.core import service_restart

    return service_restart.adblock_reservation()


def _mutation_guard():
    from ezui.core import service_restart

    return service_restart.mutation_guard()


def is_enabled() -> bool:
    return uci.show("adblock").get("global", {}).get("adb_enabled") == "1"


def save_enabled(enabled: bool) -> bool:
    """Save the enable state and register application when it changes."""
    with _mutation_guard():
        changed = _set_enabled(enabled)
        return _register_restart() if changed else False


def _set_enabled(enabled: bool) -> bool:
    value = "1" if enabled else "0"
    with uci.transaction(["adblock"]):
        if uci.show("adblock").get("global", {}).get("adb_enabled") == value:
            return False
        uci.set_option("adblock", "global", "adb_enabled", value)
        uci.commit("adblock")
    return True


def _set_global(safesearch: bool, nftforce: bool) -> bool:
    ss = "1" if safesearch else "0"
    nf = "1" if nftforce else "0"
    with uci.transaction(["adblock"]):
        global_ = uci.show("adblock").get("global", {})
        if global_.get("adb_safesearch") == ss and global_.get("adb_nftforce") == nf:
            return False
        uci.set_option("adblock", "global", "adb_safesearch", ss)
        uci.set_option("adblock", "global", "adb_nftforce", nf)
        uci.commit("adblock")
    return True


def save_global_flag(flag: str, enabled: bool) -> bool:
    """Set one global adblock flag from explicit desired state."""
    if flag not in {"safesearch", "nftforce"} or not isinstance(enabled, bool):
        raise ValueError("bad adblock setting")
    with _mutation_guard():
        global_ = uci.show("adblock").get("global", {})
        safesearch = global_.get("adb_safesearch") == "1"
        nftforce = global_.get("adb_nftforce") == "1"
        if flag == "safesearch":
            safesearch = enabled
        else:
            nftforce = enabled
        changed = _set_global(safesearch, nftforce)
        return _register_restart() if changed else False


def save_feeds(active: list[str]) -> bool:
    """Save the selected feed set and register application when it changes."""
    with _mutation_guard():
        changed = _set_feeds(active)
        return _register_restart() if changed else False


def _feed_cache_path(source: str) -> Path | None:
    if not _CACHE_SOURCE.fullmatch(source):
        return None
    return paths.p(_FEED_BACKUP_DIR) / f"adb_list.{source}.gz"


def _invalidate_cached_lists(sources: set[str]) -> list[str]:
    removed = []
    for source in sorted(sources):
        path = _feed_cache_path(source)
        if path is None:
            continue
        if not path.exists() and not path.is_symlink():
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            log.error(
                "config save failed: adblock cached list invalidation %s (%s)",
                source,
                type(exc).__name__,
            )
            raise ApplicationError("adblock cached list invalidation", saved=False) from exc
        removed.append(source)
    return removed


def _set_feeds(active: list[str]) -> bool:
    wanted_ui = list(dict.fromkeys(str(name).strip() for name in active if str(name).strip()))
    try:
        wanted_top, wanted_cats = feeds.ui_ids_to_uci(wanted_ui)
    except ValueError:
        raise ValueError("unknown feed") from None
    if not _load_feeds_json_keys():
        raise ValueError("feed list unavailable")
    with uci.transaction(["adblock"]):
        global_ = uci.show("adblock").get("global", {})
        old_ui = feeds.active_ui_ids(global_)
        changed = False
        affected: set[str] = set()
        current_top = uci.as_list(global_.get("adb_feed"))
        if set(current_top) != set(wanted_top):
            uci.set_option("adblock", "global", "adb_feed", wanted_top)
            changed = True
            affected.update(str(name) for name in set(current_top) ^ set(wanted_top))
        for option, values in wanted_cats.items():
            current = uci.as_list(global_.get(option))
            if set(current) != set(values):
                uci.set_option("adblock", "global", option, values)
                changed = True
                source = _CATEGORY_SOURCES.get(option)
                if source:
                    affected.add(source)
        for option in (
            "adb_hag_feed",
            "adb_hst_feed",
            "adb_ipf_feed",
            "adb_stb_feed",
            "adb_utc_feed",
        ):
            if option in wanted_cats:
                continue
            if uci.as_list(global_.get(option)):
                uci.set_option("adblock", "global", option, [])
                changed = True
                source = _CATEGORY_SOURCES.get(option)
                if source:
                    affected.add(source)
        if changed:
            invalidated = _invalidate_cached_lists(affected)
            uci.commit("adblock")
            detail = f"; invalidated cached lists: {', '.join(invalidated)}" if invalidated else ""
            log.info(
                "config saved: adblock feed selection: %s -> %s%s",
                old_ui,
                wanted_ui,
                detail,
            )
    return changed


def _load_feeds_json_keys() -> set[str]:
    path = paths.p("/etc/adblock/adblock.custom.feeds")
    if path.is_file() and path.stat().st_size > 0:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return set(data.keys())
        except json.JSONDecodeError:
            pass
    path = paths.p("/etc/adblock/adblock.feeds")
    if not path.is_file():
        return set()
    data = json.loads(path.read_text(encoding="utf-8"))
    return set(data.keys()) if isinstance(data, dict) else set()


def save_name_action(kind: str, action: str, *, domain: str = "", old: str = "") -> bool:
    """Add, edit, or delete one allow/block domain from explicit input."""
    if kind not in {"allow", "block"}:
        raise ValueError("bad list")
    path = f"/etc/adblock/adblock.{kind}list"
    with _mutation_guard():
        current = _names(path)
        if action == "add":
            target = _domain(domain)
            if target in current:
                return False
            names = [*current, target]
        elif action == "edit":
            source = _domain(old)
            target = _domain(domain)
            if source == target:
                return False
            if source not in current:
                if target in current:
                    return False
                raise ValueError("domain was not found")
            names = [target if item == source else item for item in current]
        elif action == "delete":
            target = _domain(domain)
            if target not in current:
                return False
            names = [item for item in current if item != target]
        else:
            raise ValueError("unknown domain action")
        changed = _save_names(kind, names)
        return _register_restart() if changed else False


def _clean_names(names: list[str]) -> list[str]:
    clean = []
    for name in names:
        text = _domain(name)
        if text not in clean:
            clean.append(text)
    return clean


def sync_managed_allowlist(domains: list[str], enabled: bool) -> bool:
    """Add or remove managed allowlist domains, preserving unrelated lines."""
    managed = []
    for domain in domains:
        text = _domain(domain)
        if text not in managed:
            managed.append(text)
    managed_set = set(managed)
    path = "/etc/adblock/adblock.allowlist"
    file = paths.p(path)
    with files.file_lock(file):
        try:
            old_text = file.read_text(encoding="utf-8")
        except FileNotFoundError:
            old_text = ""
        kept = []
        removed: list[str] = []
        for line in old_text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and stripped.lower() in managed_set:
                removed.append(stripped.lower())
                continue
            kept.append(line)
        present = {
            line.strip().lower()
            for line in kept
            if line.strip() and not line.strip().startswith("#")
        }
        added: list[str] = []
        if enabled:
            for domain in managed:
                if domain not in present:
                    kept.append(domain)
                    present.add(domain)
                    added.append(domain)
        if not removed and not added:
            return False
        new_text = ("\n".join(kept) + "\n") if kept else ""
        if new_text == old_text:
            return False
        try:
            files.write_atomic(file, new_text, mode=0o644)
        except OSError as exc:
            log.warning(
                "config save failed: adblock allowlist /etc/adblock/adblock.allowlist (%s)",
                type(exc).__name__,
            )
            raise ApplicationError("adblock allowlist write", saved=False) from exc
        parts = []
        if added:
            parts.append("added " + ", ".join(dict.fromkeys(added)))
        if removed:
            parts.append("removed " + ", ".join(dict.fromkeys(removed)))
        log.info(
            "config saved: /etc/adblock/adblock.allowlist: %s",
            "; ".join(parts),
        )
        return True


def _save_names(kind: str, names: list[str]) -> bool:
    if kind not in {"allow", "block"}:
        raise ValueError("bad list")
    path = f"/etc/adblock/adblock.{kind}list"
    file = paths.p(path)
    with files.file_lock(file):
        kept, current = _list_parts(path)
        clean = _clean_names(names)
        new_text = ("\n".join([*kept, *clean]) + "\n") if kept or clean else ""
        try:
            old_text = file.read_text(encoding="utf-8")
        except FileNotFoundError:
            old_text = ""
        if old_text == new_text:
            return False
        try:
            files.write_atomic(file, new_text, mode=0o644)
        except OSError as exc:
            log.warning(
                "config save failed: adblock %slist %s (%s)",
                kind,
                path,
                type(exc).__name__,
            )
            raise ApplicationError("adblock list write", saved=False) from exc
        added = list(dict.fromkeys(domain for domain in clean if domain not in current))
        removed = list(dict.fromkeys(domain for domain in current if domain not in clean))
        parts = []
        if added:
            parts.append("added " + ", ".join(added))
        if removed:
            parts.append("removed " + ", ".join(removed))
        if not parts:
            parts.append("reordered")
        log.info("config saved: %s: %s", path, "; ".join(parts))
        return True


_PENDING = False
_RESTART_LOCK = threading.Lock()
_RESTART_ERROR = ""
_RESTART_CAUSE: Exception | None = None
_RESTART_SUCCEEDED = False
_ACTION = threading.Lock()


def _register_restart() -> bool:
    """Register one pending application; callers hold mutation admission."""
    global _PENDING, _RESTART_ERROR, _RESTART_CAUSE, _RESTART_SUCCEEDED
    flag = paths.p("/tmp/ezui-adblock.restart")
    with _RESTART_LOCK:
        if _PENDING:
            return False
        try:
            files.write_atomic(flag, "1")
        except OSError as exc:
            _PENDING = False
            _RESTART_ERROR = (
                "Adblock settings saved, but application could not be queued. Use Restart to retry."
            )
            _RESTART_CAUSE = exc
            _RESTART_SUCCEEDED = False
            log.warning("config apply failed: adblock queue register (%s)", type(exc).__name__)
            raise ApplicationError("adblock queue registration") from exc
        _PENDING = True
        _RESTART_ERROR = ""
        _RESTART_CAUSE = None
        _RESTART_SUCCEEDED = False
        log.info("config queued: adblock restart")
        return True


def request_restart() -> bool:
    """Register one explicit Restart; the route schedules its worker."""
    with _mutation_guard():
        return _register_restart()


def application_status() -> dict:
    with _RESTART_LOCK:
        state = (
            "pending"
            if _PENDING
            else ("failed" if _RESTART_ERROR else ("success" if _RESTART_SUCCEEDED else "idle"))
        )
        return {"state": state, "error": _RESTART_ERROR}


def _finish_restart(error: Exception | None, *, completed: bool) -> None:
    global _PENDING, _RESTART_ERROR, _RESTART_CAUSE, _RESTART_SUCCEEDED
    flag = paths.p("/tmp/ezui-adblock.restart")
    if not completed and error is None:
        error = ApplicationError("adblock application did not complete")
    with _RESTART_LOCK:
        _PENDING = False
        if error:
            _RESTART_ERROR = "Saved adblock settings could not be applied. Use Restart to retry."
            _RESTART_CAUSE = error
            _RESTART_SUCCEEDED = False
            log.warning("config apply failed: adblock (%s)", type(error).__name__)
        else:
            _RESTART_ERROR = ""
            _RESTART_CAUSE = None
            _RESTART_SUCCEEDED = True
            log.info("config applied: adblock")
        try:
            flag.unlink(missing_ok=True)
        except OSError as exc:
            _RESTART_SUCCEEDED = False
            if _RESTART_CAUSE is not None:
                _RESTART_CAUSE.add_note("Adblock status cleanup failed")
            else:
                _RESTART_CAUSE = exc
                _RESTART_ERROR = (
                    "Adblock application status could not be recorded. "
                    "Inspect and use Restart to retry."
                )


def settle() -> bool:
    """Reconcile durable application state left by a crashed EZUI worker."""
    global _PENDING, _RESTART_ERROR, _RESTART_CAUSE, _RESTART_SUCCEEDED
    from ezui.core import service_restart

    with _RESTART_LOCK:
        if _PENDING or _RESTART_ERROR:
            return _PENDING
    if service_restart.reconcile_adblock():
        failure = service_restart.adblock_recovery_error()
        if not failure:
            return True
    else:
        failure = service_restart.adblock_recovery_error()
    if failure:
        with _RESTART_LOCK:
            _PENDING = False
            _RESTART_ERROR = failure
            _RESTART_CAUSE = ApplicationError(failure)
            _RESTART_SUCCEEDED = False
            try:
                paths.p("/tmp/ezui-adblock.restart").unlink(missing_ok=True)
            except OSError:
                _RESTART_CAUSE.add_note("Adblock queue cleanup failed")
        return False
    flag = paths.p("/tmp/ezui-adblock.restart")
    if not flag.exists():
        return False
    if _live_pid():
        if service_restart.reserve_adblock_recovery():
            return True
    with _RESTART_LOCK:
        _PENDING = False
        try:
            flag.unlink(missing_ok=True)
        except OSError as exc:
            _RESTART_ERROR = "Previous adblock application could not be reconciled. Retry."
            _RESTART_CAUSE = exc
            _RESTART_SUCCEEDED = False
            return False
        _RESTART_ERROR = "Previous adblock application did not complete. Retry."
        _RESTART_CAUSE = ApplicationError("adblock application interrupted")
        _RESTART_SUCCEEDED = False
    return False


def _live_pid() -> str:
    file = paths.p("/var/run/adblock/adblock.pid")
    try:
        pid = file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not pid.isdigit() or not paths.p(f"/proc/{pid}").exists():
        return ""
    return pid


def runtime_identity(pid: str | None = None) -> dict | None:
    """Validate the current adblock PID against proc identity and command line."""
    if pid is None and not paths.p("/var/run/adblock/adblock.pid").exists():
        return None
    pid = pid or _live_pid()
    if not pid:
        return None
    proc = paths.p(f"/proc/{pid}")
    if not proc.exists():
        return None
    try:
        command = (
            proc.joinpath("cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        )
        stat = proc.joinpath("stat").read_text(encoding="utf-8")
    except OSError:
        return {"pid": pid, "known": False}
    if not command.strip() or "adblock" not in command.lower():
        return None
    fields = stat.rsplit(")", 1)[-1].split()
    if len(fields) <= 19 or not fields[19].isdigit():
        return {"pid": pid, "known": False}
    return {"pid": pid, "start": fields[19], "cmdline": command, "known": True}


def _wait_pid(done, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while not done():
        if time.monotonic() >= deadline:
            raise ApplicationError("adblock completion timeout")
        time.sleep(0.25)


def _run_restart() -> bool:
    # init.d returns as soon as procd forks, and exits 1 when a script is already running.
    try:
        run(["/etc/init.d/adblock", "restart"], timeout=30)
    except CommandError as exc:
        if exc.returncode == 1 and _live_pid():
            return False
        raise ApplicationError("adblock restart") from exc
    return True


def _runtime_info() -> dict | None:
    path = paths.p("/var/run/adblock/adblock.runtime.json")
    try:
        if path.stat().st_size > 65536:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _reconcile_applied_feeds() -> None:
    global_ = uci.show("adblock").get("global", {})
    expected = sorted(set(str(name) for name in uci.as_list(global_.get("adb_feed"))))
    info = _runtime_info()
    if info is None:
        log.warning("config apply failed: adblock runtime state unavailable")
        raise ApplicationError("adblock runtime reconciliation")
    active = info.get("active_feeds")
    active_list = sorted(set(str(item) for item in active)) if isinstance(active, list) else []
    if active_list == ["-"]:
        active_list = []
    if active_list != expected:
        log.warning(
            "config apply failed: adblock feed reconciliation expected=%s active=%s",
            ",".join(expected) or "none",
            ",".join(active_list) or "none",
        )
        raise ApplicationError("adblock runtime reconciliation")
    missing = []
    for source in expected:
        cache = _feed_cache_path(source)
        if cache is None or not cache.exists():
            missing.append(source)
    if missing:
        log.warning("config apply failed: adblock cached list missing for %s", ",".join(missing))
        raise ApplicationError("adblock runtime reconciliation")
    log.info(
        "config applied: adblock feeds=%s blocked_domains=%s",
        ",".join(expected) or "none",
        str(info.get("blocked_domains") or "0"),
    )


def _restart_and_wait() -> None:
    """Run one restart, and if adblock refused it, run again after that script exits."""
    from ezui.core import service_restart

    before = _live_pid()
    if not _run_restart():
        busy = _live_pid()
        if busy:
            _wait_pid(lambda: _live_pid() != busy, 300)
        if not _run_restart():
            raise ApplicationError("adblock restart remains busy")
    started = time.monotonic()
    deadline = started + 300
    spawned = ""
    while time.monotonic() < deadline:
        pid = _live_pid()
        if pid and pid != before:
            spawned = pid
            operation_id = service_restart.current_adblock_operation()
            if operation_id:
                service_restart.record_adblock_runtime(
                    operation_id, runtime_identity(spawned) or {}
                )
            break
        if not pid and time.monotonic() - started >= 5:
            break
        time.sleep(0.25)
    if spawned:
        _wait_pid(lambda: _live_pid() != spawned, max(0.0, deadline - time.monotonic()))
    elif _live_pid():
        raise ApplicationError("adblock completion timeout")
    while True:
        try:
            raw = status_text()
            enabled = is_enabled()
        except CommandError as exc:
            raise ApplicationError("adblock completion inspection") from exc
        state = parse_status(raw).get("state", "").lower()
        if enabled:
            complete = state == "enabled" or is_paused(raw)
        else:
            complete = state in {"disabled", "stopped"}
        if complete:
            break
        if state not in {"processing", "loading"} or time.monotonic() >= deadline:
            raise ApplicationError("adblock runtime verification")
        # The OpenWrt restart action clears its pidfile before the worker
        # finishes downloading and assembling lists; wait for a terminal state.
        time.sleep(0.25)
    if enabled and state == "enabled":
        _reconcile_applied_feeds()


def _restart_checked() -> None:
    from ezui.core import uci

    with uci.application_guard(["adblock"], applying=True):
        pass
    _restart_and_wait()


def apply_current() -> None:
    """Synchronous checked application, completed before a restore restarts EZUI."""
    with _ACTION:
        with _maintenance_guard():
            try:
                _restart_checked()
            except OSError as exc:
                log.warning("config apply failed: adblock (%s)", type(exc).__name__)
                raise ApplicationError("adblock restart") from exc
            except ApplicationError as exc:
                log.warning("config apply failed: adblock (%s)", type(exc).__name__)
                raise
            log.info("config applied: adblock")


def restart() -> None:
    with _ACTION:
        try:
            with _maintenance_guard():
                error = None
                completed = False
                try:
                    _restart_checked()
                    completed = True
                except Exception as exc:
                    error = exc
                finally:
                    _finish_restart(error, completed=completed)
        except ApplicationError as exc:
            # A queued request can race a newly reserved service restart. Retire
            # its durable adblock marker while still reporting the conflict.
            _finish_restart(exc, completed=False)
            raise


def restarting() -> bool:
    with _RESTART_LOCK:
        if _PENDING:
            return True
    pending = settle()
    with _RESTART_LOCK:
        if _RESTART_ERROR:
            return False
    return pending or paths.p("/tmp/ezui-adblock.restart").exists()


def suspend() -> bool:
    with _ACTION:
        with _maintenance_guard():
            if is_paused(status_text()):
                return False
            try:
                run(["/etc/init.d/adblock", "suspend"], timeout=60)
            except (CommandError, OSError) as exc:
                log.warning("config apply failed: adblock pause (%s)", type(exc).__name__)
                raise ApplicationError("adblock pause", saved=False) from exc
            log.info("config applied: adblock paused")
            return True


def resume() -> bool:
    with _ACTION:
        with _maintenance_guard():
            if not is_paused(status_text()):
                return False
            try:
                run(["/etc/init.d/adblock", "resume"], timeout=60)
            except (CommandError, OSError) as exc:
                log.warning("config apply failed: adblock resume (%s)", type(exc).__name__)
                raise ApplicationError("adblock resume", saved=False) from exc
            log.info("config applied: adblock resumed")
            return True
