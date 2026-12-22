"""Adblock feed list: package filter, sizes, cache, and background LLM text.

One worker thread. The in-memory cache is only touched while holding the lock.
Each list has a state: unknown, missing (404), fill_meta, fill_tags, or done.
A short list is done and keeps its size. A 404 is missing. Either is tried
again after 30 days. Any other fetch failure waits for the next page load.
github.com gates the count stage and gen.pollinations.ai gates descriptions.
If a gate is down, that stage stops and the other lists are left as they are.
A list host that does not answer is skipped for this visit.
The page only lists done feeds of at least 1,000 names, plus fill_ rows.
Empty default fields are not written. A catalog that is not this version is ignored.
The Pollinations client reads its API key from /etc/ezui/pollinations.key and
discovers free text models from the public catalog. Usable models are ranked
by catalog health and capability metadata; invalid responses fall back to the
next model. A result that does not parse is retried at once. The Pollinations
call itself waits out whatever is left of the 3s gap. Transport failures back off.
"""

from __future__ import annotations

import email.utils
import fcntl
import json
import logging
import math
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ezui import config as config_module
from ezui import paths
from ezui.core import feed_sanitize, files, uci

log = logging.getLogger(__name__)

CACHE_VERSION = 3
CACHE_FILE = "feed_catalog.json"
MIN_DOMAIN_COUNT = 1000
FETCH_MAX_AGE_S = 30 * 24 * 3600
ATTEMPTS = 10
LLM_BACKOFF_S = 30.0
LLM_GAP_S = 3.0
BACKOFF_CAP_S = 120.0
SPLIT_AT = 7
GET_TIMEOUT_S = 180.0
CONNECT_TIMEOUT_S = 5.0
LLM_TIMEOUT_S = 300.0
LLM_KEY_CHECK_TIMEOUT_S = 10.0
FEED_MAX_BYTES = 128 * 1024 * 1024
FEED_MAX_LINE = 64 * 1024
FEED_WORK_S = 600.0
LLM_MAX_RESPONSE = 1_000_000
LLM_MAX_ERROR = 64 * 1024
LLM_BASE = "https://gen.pollinations.ai"
LLM_URL = f"{LLM_BASE}/v1/chat/completions"
LLM_MODELS_URL = f"{LLM_BASE}/text/models?free=true"
LLM_KEY_URL = f"{LLM_BASE}/account/key"
LLM_KEY_FILE = "pollinations.key"
LLM_KEY_MAX_BYTES = 1024
KEY_PREVIEW_CHARS = 4
KEY_INVALID_ERROR = "Enter a valid API key using letters, numbers, and symbols without spaces."
AI_KEY_REQUIRED_ERROR = "AI API key is required to turn on AI descriptions."
AI_KEY_REJECTED_ERROR = "The AI API key was rejected. Check the key and try again."
AI_KEY_CHECK_FAILED_ERROR = (
    "Could not verify the AI API key. Check the router's internet connection and try again."
)
REFRESH_NEEDS_AI = "Turn on AI to describe block lists and add an API key first."
REFRESH_FAILED = "Could not refresh descriptions. Try again."
AI_SAVE_FAILED = "AI descriptions settings could not be saved. Try again."
LLM_MODEL_CACHE_S = 3600.0
LLM_MODEL_RETRY_S = 300.0
LLM_MODELS_MAX = 1_000_000
LLM_MODEL_FALLBACKS = 4
LLM_RETRY_ATTEMPTS = 2
LLM_RETRY_MAX_S = 60.0
LLM_REQUEST_BUDGET_S = 300.0
LLM_STAGE_BUDGET_S = 600.0
FETCH_CANARY = ("github.com", 443)
LLM_CANARY = ("gen.pollinations.ai", 443)
PROBE_BACKOFF_S = (300, 1800, 7200, 43200, 86400)
STAGE_ERROR = (
    "Failed to initialize some of the block lists information. However, you can still use them."
)

PREFIX_PARENT: dict[str, str] = {
    "hag": "hagezi",
    "hst": "1hosts",
    "ipf": "ipfire_dbl",
    "stb": "stevenblack",
    "utc": "utcapitole",
}
PARENT_FEEDS = frozenset(PREFIX_PARENT.values())
PARENT_TO_CATEGORY: dict[str, str] = {
    "hagezi": "hagezi",
    "1hosts": "1hosts",
    "stevenblack": "stevenblack",
    "ipfire_dbl": "ipfire",
}
CATEGORY_ORDER = ("standalone", "hagezi", "1hosts", "stevenblack", "ipfire")
UCI_CATEGORY: dict[str, str] = {
    "hag": "adb_hag_feed",
    "hst": "adb_hst_feed",
    "ipf": "adb_ipf_feed",
    "stb": "adb_stb_feed",
    "utc": "adb_utc_feed",
}
_SOURCE_ABOUT: dict[str, str] = {
    "hagezi": (
        "HaGeZi lists block ads, trackers, malware, and other unwanted sites.\n"
        "Pick one Multi list.\n"
        "Bigger lists block more, and they are more likely to break a site.\n"
        "The other rows are extras you can add, such as gambling or social networks."
    ),
    "stevenblack": (
        "Steven Black's list blocks ads and malware.\n"
        "You can add fake news, gambling, porn, or social networks separately.\n"
        "Lists that mix those together are under Advanced."
    ),
    "1hosts": (
        "1Hosts blocks ads and trackers.\n"
        "Lite is the smaller list.\n"
        "Xtra blocks more and is more likely to break a site."
    ),
    "ipfire_dbl": (
        "IPFire lists are split by topic.\n"
        "Turn on a topic to block that kind of site, such as ads or malware."
    ),
}

DESC_SYSTEM = (
    "You are analyzing OpenWrt adblock blocklist feeds.\n"
    "Write short blurbs for the router feeds page.\n"
    "Output ONLY VALID JSON, no other text. No markdown, fences, role, reasoning, "
    "commentary, or extra keys.\n"
    "Do not explain your choices; return results in the exact shape shown. Shape:\n"
    '{"<feed id #1 from input>":{"label":"<friendly label>","help":"<short help text>"},'
    '"<feed id #2 from input>":{...},...}\n'
    "Example:\n"
    '{"bubu":{"label":"Bubu\'s Blocklist","help":"A versatile list for blocking general ads, '
    'popups, and structural tracking domains."}}\n'
    "Each feed key must have the object with label and help.\n"
    "- label: short human-readable list name for the UI (not the raw feed id).\n"
    "- help: Audience is a non-technical home router admin - make it Simple, friendly; "
    "focus on why to enable the list, Up to 240 characters; line breaks allowed.\n"
    "No bullets, markdown, or HTML.\n"
    "One feed object per feed id in the user message."
)


def _tags_system() -> str:
    path = Path(__file__).with_name("feed_llm_tags_system_prompt.txt")
    return path.read_text(encoding="utf-8")


TAGS_SYSTEM = _tags_system()

_lock = threading.RLock()
_cache: dict | None = None
_bound_root: str | None = None
_worker: threading.Thread | None = None
_worker_lock = threading.Lock()
_stop = threading.Event()
_wake = threading.Event()
_busy = False
_flock_fd: int | None = None
_flock_root: str | None = None
_stage_blocked = False
_llm_started = 0.0
_llm_gap = threading.Lock()
_llm_model_lock = threading.Lock()
_llm_model_at = 0.0
_llm_model_failed_at = 0.0
_llm_models: list[str] = []


class MissingFeed(Exception):
    """The list URL returned HTTP 404."""


class LLMConfigError(RuntimeError):
    """Pollinations key or model configuration cannot generate feed text."""


class _LLMHTTPError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_LLM_OPENER = urllib.request.build_opener(_NoRedirect)


@dataclass(frozen=True)
class PackageFeed:
    category: str
    fetch_url: str


@dataclass(frozen=True)
class CategoryEntry:
    prefix: str
    slug: str
    uci_value: str
    ui_id: str
    parent: str


def _feeds_path() -> Path:
    custom = paths.p("/etc/adblock/adblock.custom.feeds")
    if custom.is_file() and custom.stat().st_size > 0:
        try:
            json.loads(custom.read_text(encoding="utf-8"))
            return custom
        except json.JSONDecodeError:
            pass
    return paths.p("/etc/adblock/adblock.feeds")


def _categories_path() -> Path:
    return paths.p("/etc/adblock/adblock.categories")


def _cache_path() -> Path:
    return paths.config_dir() / CACHE_FILE


def _load_package_feeds() -> dict:
    path = _feeds_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _category_lines() -> list[tuple[str, str, str, str]]:
    path = _categories_path()
    if not path.is_file():
        return []
    out: list[tuple[str, str, str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = [part.strip() for part in stripped.split(";")]
        if len(parts) < 2 or parts[0] == "utc":
            continue
        prefix, slug = parts[0], parts[1]
        suffix = parts[2] if len(parts) > 2 and parts[2] else slug
        out.append((prefix, slug, suffix, f"{prefix}-{slug}"))
    return out


def _variant_filter(ids: list[str]) -> list[str]:
    """Drop an id when another id in the same family is a strict prefix of it."""
    families: dict[str, list[str]] = {}
    for fid in ids:
        family = "standalone" if "-" not in fid else fid.split("-", 1)[0]
        families.setdefault(family, []).append(fid)
    kept: list[str] = []
    for group in families.values():
        group = sorted(set(group))
        drop: set[str] = set()
        for left in group:
            for right in group:
                if left != right and left.startswith(right):
                    drop.add(left)
        kept.extend(fid for fid in group if fid not in drop)
    return sorted(kept)


def package_truth() -> dict[str, PackageFeed]:
    feeds = _load_package_feeds()
    found: dict[str, PackageFeed] = {}
    for name, body in feeds.items():
        if name in PARENT_FEEDS:
            continue
        info = body if isinstance(body, dict) else {}
        url = str(info.get("url") or "").strip()
        if not url:
            continue
        found[name] = PackageFeed(
            category="standalone",
            fetch_url=url,
        )
    for prefix, _slug, uci_value, ui_id in _category_lines():
        parent = PREFIX_PARENT.get(prefix)
        if not parent:
            continue
        base = str((feeds.get(parent) or {}).get("url") or "").strip()
        if not base:
            continue
        found[ui_id] = PackageFeed(
            category=PARENT_TO_CATEGORY.get(parent, "standalone"),
            fetch_url=base + uci_value,
        )
    keep = set(_variant_filter(list(found)))
    return {fid: found[fid] for fid in keep}


def _blank() -> dict:
    return {}


def _stored(entry: dict) -> dict:
    """Drop empty defaults. unknown is the state when the field is omitted."""
    out: dict = {}
    for key, value in entry.items():
        if key == "state" and value == "unknown":
            continue
        if value in ("", 0, False, None, [], {}):
            continue
        out[key] = value
    return out


def _state(entry: dict) -> str:
    return str(entry.get("state") or "unknown")


def _large(entry: dict) -> bool:
    return int(entry.get("size") or 0) >= MIN_DOMAIN_COUNT


def _on_page(entry: dict) -> bool:
    state = _state(entry)
    if state.startswith("fill_"):
        return True
    return state == "done" and _large(entry)


def _tag_member(entry: dict) -> bool:
    return _large(entry) and _state(entry) in {"fill_meta", "fill_tags", "done"}


def _empty_cache() -> dict:
    return {
        "version": CACHE_VERSION,
        "categories": {key: {} for key in CATEGORY_ORDER},
        "category_tags_key": {key: "" for key in CATEGORY_ORDER},
        "host_backoff": {},
    }


def _read_disk() -> dict:
    path = _cache_path()
    if not path.is_file():
        return _empty_cache()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return _empty_cache()
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return _empty_cache()
    if not isinstance(data.get("categories"), dict):
        return _empty_cache()
    data.setdefault("category_tags_key", {})
    if not isinstance(data.get("host_backoff"), dict):
        data["host_backoff"] = {}
    for key in CATEGORY_ORDER:
        data["categories"].setdefault(key, {})
        data["category_tags_key"].setdefault(key, "")
    return data


def _memory() -> dict:
    """Caller holds _lock."""
    global _cache, _bound_root
    root = str(paths.root())
    if _bound_root != root:
        _cache = None
        _bound_root = root
    if _cache is None:
        _cache = _read_disk()
    return _cache


def _save(cache: dict) -> None:
    categories: dict = {}
    for key in CATEGORY_ORDER:
        bucket: dict = {}
        for fid, entry in (cache["categories"].get(key) or {}).items():
            slim = _stored(entry)
            if slim:
                bucket[fid] = slim
        if bucket:
            categories[key] = bucket
    tags = {key: value for key, value in (cache.get("category_tags_key") or {}).items() if value}
    hosts = cache.get("host_backoff") or {}
    body: dict = {"version": CACHE_VERSION, "categories": categories}
    if tags:
        body["category_tags_key"] = tags
    if hosts:
        body["host_backoff"] = hosts
    files.write_atomic(
        _cache_path(),
        json.dumps(body, indent=2, ensure_ascii=False) + "\n",
    )


def invalidate_catalog_cache() -> None:
    global _cache, _bound_root
    with _lock:
        _cache = None
        _bound_root = None
        _cache_path().unlink(missing_ok=True)


def _sync_structure(cache: dict, truth: dict[str, PackageFeed]) -> None:
    for category in CATEGORY_ORDER:
        bucket = cache["categories"].setdefault(category, {})
        for fid in list(bucket):
            pkg = truth.get(fid)
            if pkg is None or pkg.category != category:
                del bucket[fid]
    for fid, pkg in truth.items():
        bucket = cache["categories"].setdefault(pkg.category, {})
        if fid not in bucket:
            bucket[fid] = _blank()
    for category in CATEGORY_ORDER:
        bucket = cache["categories"].get(category) or {}
        live_key = ",".join(sorted(fid for fid, entry in bucket.items() if _tag_member(entry)))
        stored = str((cache.get("category_tags_key") or {}).get(category) or "")
        if stored and stored != live_key:
            for entry in bucket.values():
                if _state(entry) == "done" and _large(entry):
                    entry["state"] = "fill_tags"


def _needs_fetch(entry: dict, now: int) -> bool:
    if entry.get("fetch_failed"):
        return False
    if _state(entry) == "unknown" or not entry.get("fetched_at"):
        return True
    return (now - int(entry["fetched_at"])) > FETCH_MAX_AGE_S


def _pending_fetches(cache: dict, truth: dict[str, PackageFeed]) -> list[tuple[str, str]]:
    now = int(time.time())
    pending: list[tuple[str, str]] = []
    for category in CATEGORY_ORDER:
        bucket = cache["categories"].get(category) or {}
        for fid, entry in bucket.items():
            pkg = truth.get(fid)
            if pkg and _needs_fetch(entry, now):
                pending.append((fid, pkg.fetch_url))
    return pending


def _clip(text: str, limit: int = 2000) -> str:
    raw = str(text or "")
    if len(raw) <= limit:
        return raw
    return raw[:limit] + "…"


def _read_bounded(handle, limit: int, deadline: float) -> bytes:
    """Read a response body within a byte and total-work budget."""
    chunks: list[bytes] = []
    total = 0
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError("response work exceeded budget")
        chunk = handle.read(min(65536, limit + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise ValueError("response exceeds size budget")
        chunks.append(chunk)
    return b"".join(chunks)


def fetch_domain_count(url: str) -> int:
    """Stream a list and count non-comment lines. 404 raises MissingFeed."""
    shown = url[:200]
    request = urllib.request.Request(url, headers={"User-Agent": "EZUI-feeds/1"})
    deadline = time.monotonic() + FEED_WORK_S
    try:
        response = urllib.request.urlopen(request, timeout=GET_TIMEOUT_S)
    except urllib.error.HTTPError as exc:
        log.debug("feed GET %s status=%s", shown, exc.code)
        if exc.code == 404:
            raise MissingFeed(url) from exc
        raise
    count = 0
    pending = b""
    total = 0
    discarding = False
    status = int(getattr(response, "status", 200) or 200)
    with response:
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError("feed list work exceeded budget")
            chunk = response.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > FEED_MAX_BYTES:
                raise ValueError("feed list exceeds size budget")
            if discarding:
                _line, separator, chunk = chunk.partition(b"\n")
                if not separator:
                    continue
                discarding = False
            pending += chunk
            lines = pending.split(b"\n")
            pending = lines[-1]
            for line in lines[:-1]:
                text = line.strip()
                if text and not text.startswith(b"#"):
                    count += 1
            if len(pending) > FEED_MAX_LINE:
                if pending.strip() and not pending.strip().startswith(b"#"):
                    count += 1
                pending = b""
                discarding = True
    tail = pending.strip()
    if tail and not tail.startswith(b"#"):
        count += 1
    log.debug("feed GET %s status=%s lines=%s", shown, status, count)
    return count


def _backoff(attempt: int, base: float, *, honor_stop: bool, deadline: float | None = None) -> bool:
    """Sleep. Return True when the worker should stop."""
    delay = min(base * (2 ** (attempt - 1)), BACKOFF_CAP_S)
    if deadline is not None:
        delay = min(delay, max(0.0, deadline - time.monotonic()))
    if honor_stop:
        return _stop.wait(delay)
    time.sleep(delay)
    return False


def _fetch_once(url: str) -> tuple[str, int]:
    """One try. A later page load asks again. 404 and short lists wait 30 days."""
    try:
        return "ok", fetch_domain_count(url)
    except MissingFeed:
        return "missing", 0
    except Exception as exc:
        log.warning("feed list failed %s: %s", url[:120], exc)
        return "failed", 0


def _apply_fetch(cache: dict, fid: str, kind: str, count: int, url: str) -> None:
    for category in CATEGORY_ORDER:
        bucket = cache["categories"].get(category) or {}
        entry = bucket.get(fid)
        if entry is None:
            continue
        now = int(time.time())
        if kind == "failed":
            entry["fetch_failed"] = True
            return
        entry.pop("fetch_failed", None)
        if kind == "missing":
            entry.clear()
            entry["state"] = "missing"
            entry["fetched_at"] = now
            log.info("feed list %s missing %s", fid, url[:120])
            return
        if kind != "ok":
            return
        entry["size"] = count
        entry["fetched_at"] = now
        if count < MIN_DOMAIN_COUNT:
            entry["state"] = "done"
            entry.pop("name", None)
            entry.pop("desc", None)
            entry.pop("tags", None)
            log.info("feed list %s done short %s lines", fid, count)
            return
        if entry.get("name") and entry.get("desc"):
            if _state(entry) not in {"fill_meta", "fill_tags", "done"}:
                entry["state"] = "fill_tags"
        else:
            entry["state"] = "fill_meta"
        log.info("feed list %s %s lines", fid, count)
        return


def _sync_and_fetch(*, honor_stop: bool) -> bool:
    """Fetch pending lists. Return False when github.com is unreachable."""
    with _lock:
        cache = _memory()
        truth = package_truth()
        _sync_structure(cache, truth)
        pending = _pending_fetches(cache, truth)
        _save(cache)
    if not pending:
        return True
    seen: dict[tuple[str, int], bool] = {}
    if not _host_ready(FETCH_CANARY[0], FETCH_CANARY[1], seen):
        log.warning("feed counts stopped, %s unreachable", FETCH_CANARY[0])
        _block_stage()
        return False
    for fid, url in pending:
        if honor_stop and _stop.is_set():
            return True
        log.debug("feed GET %s", url[:200])
        host, port = _url_endpoint(url)
        if not host or not _host_ready(host, port, seen):
            with _lock:
                _apply_fetch(cache, fid, "failed", 0, url)
                _save(cache)
            continue
        kind, count = _fetch_once(url)
        with _lock:
            _apply_fetch(cache, fid, kind, count, url)
            _save(cache)
    return True


def _llm_pending(cache: dict) -> bool:
    return bool(_next_desc_ids(cache) or _next_tag_category(cache))


def _work_pending() -> bool:
    with _lock:
        if _stage_blocked:
            return False
        cache = _memory()
        truth = package_truth()
        _sync_structure(cache, truth)
        if _pending_fetches(cache, truth):
            return True
        return ai_enabled() and _llm_pending(cache)


def _block_stage() -> None:
    global _stage_blocked
    with _lock:
        _stage_blocked = True


def _probe_host(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_S):
            return True
    except OSError as exc:
        log.warning("feed host unreachable %s:%s: %s", host, port, exc)
        return False


def _host_ready(host: str, port: int, seen: dict[tuple[str, int], bool]) -> bool:
    key = (host.lower(), port)
    if key in seen:
        return seen[key]
    now = int(time.time())
    backoff_key = f"{host.lower()}|{port}"
    with _lock:
        entry = (_memory().get("host_backoff") or {}).get(backoff_key) or {}
        blocked = int(entry.get("retry_at") or 0) > now
    if blocked:
        seen[key] = False
        return False
    up = _probe_host(host, port)
    seen[key] = up
    with _lock:
        cache = _memory()
        hosts = cache.setdefault("host_backoff", {})
        if up:
            changed = hosts.pop(backoff_key, None) is not None
        else:
            failures = int((hosts.get(backoff_key) or {}).get("failures") or 0) + 1
            delay = PROBE_BACKOFF_S[min(failures, len(PROBE_BACKOFF_S)) - 1]
            hosts[backoff_key] = {"failures": failures, "retry_at": now + delay}
            changed = True
        if changed:
            _save(cache)
    return up


def _url_endpoint(url: str) -> tuple[str, int]:
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if parsed.port:
        return host, parsed.port
    if parsed.scheme == "http":
        return host, 80
    return host, 443


def _key_path() -> Path:
    return paths.config_dir() / LLM_KEY_FILE


def _valid_key_text(value: object, limit: int = LLM_KEY_MAX_BYTES - 1) -> str | None:
    key = str(value or "").strip()
    if not key or len(key) > limit:
        return None
    if any(not (33 <= ord(char) <= 126) for char in key):
        return None
    if not any(char.isalnum() for char in key):
        return None
    return key


def _pollinations_key() -> str:
    path = _key_path()
    try:
        with path.open("rb") as handle:
            raw = handle.read(LLM_KEY_MAX_BYTES + 1)
    except OSError as exc:
        raise LLMConfigError(f"Pollinations API key missing at {path}") from exc
    if len(raw) > LLM_KEY_MAX_BYTES:
        raise LLMConfigError("Pollinations API key is too large")
    try:
        decoded = raw.decode("utf-8").strip()
    except UnicodeError as exc:
        raise LLMConfigError("Pollinations API key is not UTF-8") from exc
    key = _valid_key_text(decoded, LLM_KEY_MAX_BYTES)
    if key is None:
        raise LLMConfigError("Pollinations API key is empty or malformed")
    return key


def ai_enabled() -> bool:
    return bool(config_module.load().ai_descriptions)


def _key_preview(key: str) -> str:
    if len(key) <= KEY_PREVIEW_CHARS:
        return "…"
    return f"{key[:KEY_PREVIEW_CHARS]}…"


def ai_settings() -> dict:
    enabled = ai_enabled()
    try:
        key = _pollinations_key()
    except LLMConfigError:
        return {"enabled": enabled, "key_set": False, "key_preview": ""}
    return {"enabled": enabled, "key_set": True, "key_preview": _key_preview(key)}


def key_input(value: object) -> str | None:
    """Validate a submitted API key; an empty value means no replacement."""
    if not str(value or "").strip():
        return None
    key = _valid_key_text(value)
    if key is None:
        raise ValueError(KEY_INVALID_ERROR)
    return key


def _check_ai_key(key: str) -> None:
    request = urllib.request.Request(
        LLM_KEY_URL,
        headers={
            "User-Agent": "EZUI-feeds/1",
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Cache-Control": "no-cache",
        },
    )
    deadline = time.monotonic() + LLM_KEY_CHECK_TIMEOUT_S
    try:
        with _llm_urlopen(request, timeout=LLM_KEY_CHECK_TIMEOUT_S) as response:
            body = _read_bounded(response, LLM_MAX_ERROR, deadline).decode(
                "utf-8", errors="replace"
            )
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        if status in {401, 403}:
            raise ValueError(AI_KEY_REJECTED_ERROR) from None
        log.warning("ai key check failed status=%s", status)
        raise ValueError(AI_KEY_CHECK_FAILED_ERROR) from None
    except Exception as exc:
        log.warning("ai key check failed: %s", type(exc).__name__)
        raise ValueError(AI_KEY_CHECK_FAILED_ERROR) from None
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("valid") is True:
        return
    if isinstance(data, dict) and data.get("valid") is False:
        raise ValueError(AI_KEY_REJECTED_ERROR)
    log.warning("ai key check returned an unexpected response")
    raise ValueError(AI_KEY_CHECK_FAILED_ERROR)


def check_ai_settings(enabled: bool, key_value: object) -> str | None:
    """Validate the AI toggle/key pair and return a new key to save, if any."""
    if not enabled:
        return None
    key = key_input(key_value)
    if key is None:
        try:
            _pollinations_key()
        except LLMConfigError:
            raise ValueError(AI_KEY_REQUIRED_ERROR) from None
        return None
    _check_ai_key(key)
    return key


def apply_ai_settings(enabled: bool, new_key: str | None) -> bool:
    """Persist validated AI settings; turning AI off deletes the key."""
    changed = False
    try:
        with config_module.ownership():
            cfg = config_module.load()
            if bool(cfg.ai_descriptions) != bool(enabled):
                cfg.ai_descriptions = bool(enabled)
                config_module.save(cfg)
                changed = True
            if not enabled:
                path = _key_path()
                existed = path.exists() or path.is_symlink()
                path.unlink(missing_ok=True)
                if existed:
                    changed = True
                    log.info("config saved: AI API key removed")
            elif new_key is not None:
                try:
                    current = _pollinations_key()
                except LLMConfigError:
                    current = None
                if current != new_key:
                    files.write_atomic(_key_path(), new_key + "\n", mode=0o600)
                    changed = True
                    log.info("config saved: AI API key updated")
    except OSError as exc:
        log.error("config save failed: AI settings (%s)", type(exc).__name__)
        raise ValueError(AI_SAVE_FAILED) from exc
    if changed:
        global _stage_blocked
        with _lock:
            _stage_blocked = False
        _wake.set()
        ensure_catalog_daemon()
    return changed


def refresh_descriptions() -> bool:
    """Mark generated feed text for regeneration while keeping it visible until replaced."""
    if not ai_enabled():
        raise ValueError(REFRESH_NEEDS_AI)
    try:
        _pollinations_key()
    except LLMConfigError:
        raise ValueError(REFRESH_NEEDS_AI) from None
    with _lock:
        cache = _memory()
        truth = package_truth()
        _sync_structure(cache, truth)
        changed = False
        for category in CATEGORY_ORDER:
            bucket = cache["categories"].get(category) or {}
            for entry in bucket.values():
                if not _large(entry) or _state(entry) not in {"fill_meta", "fill_tags", "done"}:
                    continue
                if _state(entry) == "fill_meta":
                    continue
                changed = True
                entry["state"] = "fill_meta"
        if changed:
            try:
                _save(cache)
            except OSError as exc:
                global _cache
                _cache = None
                log.error("config save failed: feed description refresh (%s)", type(exc).__name__)
                raise ValueError(REFRESH_FAILED) from exc
            log.info("config saved: feed description refresh queued")
        global _stage_blocked
        _stage_blocked = False
    _wake.set()
    ensure_catalog_daemon()
    return changed


def _model_score(model: dict) -> float:
    """Proxy for free-model capability; runtime validation and fallback correct bad picks."""
    health = model.get("health") if isinstance(model.get("health"), dict) else {}
    status = str(health.get("status") or "unknown")
    try:
        success = float(health.get("success_rate") or 0.0)
        context = int(model.get("context_length") or 0)
        rpm = float(model.get("per_user_rpm") or 0.0)
        requests = float(health.get("requests") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    text = f"{model.get('title') or ''} {model.get('description') or ''}"
    match = re.search(r"\b(\d+(?:\.\d+)?)\s*B\b", text)
    params = float(match.group(1)) if match else 0.0
    score = {"healthy": 30.0, "unknown": 10.0, "degraded": 0.0}.get(status, 0.0)
    score += min(10.0, success / 10.0)
    if model.get("reasoning"):
        score += 8.0
    if model.get("tools"):
        score += 2.0
    if context:
        score += min(20.0, math.log2(max(context, 1)) * 1.2)
    score += min(5.0, rpm / 4.0)
    if params:
        score += min(8.0, math.log2(max(params, 1.0)) * 4.0)
    score += min(3.0, math.log10(requests + 1.0))
    return score


def _free_models() -> list[str]:
    global _llm_model_at, _llm_model_failed_at, _llm_models
    now = time.monotonic()
    with _llm_model_lock:
        if _llm_models and now - _llm_model_at < LLM_MODEL_CACHE_S:
            return list(_llm_models)
        if now < _llm_model_failed_at:
            raise RuntimeError("Pollinations model list fetch cooling down")
    request = urllib.request.Request(
        LLM_MODELS_URL,
        headers={"User-Agent": "EZUI-feeds/1", "Accept": "application/json"},
    )
    try:
        deadline = time.monotonic() + 30.0
        with urllib.request.urlopen(request, timeout=30) as response:
            body = _read_bounded(response, LLM_MODELS_MAX, deadline).decode(
                "utf-8", errors="replace"
            )
        data = json.loads(body)
    except Exception as exc:
        with _llm_model_lock:
            _llm_model_failed_at = now + LLM_MODEL_RETRY_S
            if _llm_models:
                _llm_model_at = now - LLM_MODEL_CACHE_S + LLM_MODEL_RETRY_S
                log.warning("llm model list fetch failed, using cache: %s", exc)
                return list(_llm_models)
        raise RuntimeError(f"Pollinations model list failed: {exc}") from exc
    ranked: list[tuple[float, str]] = []
    for model in data if isinstance(data, list) else []:
        if not isinstance(model, dict):
            continue
        if model.get("category") != "text" or model.get("paid_only") or model.get("is_specialized"):
            continue
        outputs = model.get("output_modalities")
        endpoints = model.get("supported_endpoints")
        if not isinstance(outputs, list) or "text" not in outputs:
            continue
        if not isinstance(endpoints, list) or "/v1/chat/completions" not in endpoints:
            continue
        health = model.get("health") if isinstance(model.get("health"), dict) else {}
        if health.get("status") == "down":
            continue
        name = str(model.get("name") or "").strip()
        if not name or any(char.isspace() for char in name):
            continue
        ranked.append((_model_score(model), name))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    names = [name for _score, name in ranked][:LLM_MODEL_FALLBACKS]
    if not names:
        raise RuntimeError("no free Pollinations text models available")
    with _llm_model_lock:
        _llm_models = names
        _llm_model_at = now
        _llm_model_failed_at = 0.0
    log.info("llm free models ranked: %s", ", ".join(names))
    return list(names)


def _promote_llm_model(model: str) -> None:
    with _llm_model_lock:
        if model in _llm_models:
            _llm_models.remove(model)
            _llm_models.insert(0, model)


def _wait_llm_gap() -> None:
    """Start the next Pollinations call at least 3s after the previous one started."""
    global _llm_started
    with _llm_gap:
        now = time.monotonic()
        wait = _llm_started + LLM_GAP_S - now
        if wait > 0:
            if _stop.wait(wait):
                return
            now = time.monotonic()
        _llm_started = now


def _llm_content(body: str) -> str | None:
    try:
        obj = json.loads(body)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None
    choices = obj.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [
                item["text"]
                for item in content
                if isinstance(item, dict) and isinstance(item.get("text"), str)
            ]
            if parts:
                return "".join(parts)
    for key in ("content", "text", "response"):
        value = obj.get(key)
        if isinstance(value, str):
            return value
    return None


def _retry_after_seconds(value: str) -> float:
    raw = str(value or "").strip()
    if not raw:
        return 0.0
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_tz(raw)
        if parsed is None:
            return 0.0
        return max(0.0, float(email.utils.mktime_tz(parsed)) - time.time())
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _llm_budget_error(content: str) -> bool:
    lowered = str(content or "").lower()
    return any(
        marker in lowered
        for marker in (
            "too little budget",
            "raise the key budget",
            "insufficient_balance",
            "insufficient balance",
            "payment_required",
        )
    )


def _llm_urlopen(request: urllib.request.Request, timeout: float):
    return _LLM_OPENER.open(request, timeout=timeout)


def _llm_post(model: str, data: bytes, key: str, deadline: float) -> str:
    for attempt in range(1, LLM_RETRY_ATTEMPTS + 1):
        if time.monotonic() >= deadline:
            raise TimeoutError("llm request work budget exceeded")
        _wait_llm_gap()
        if _stop.is_set():
            raise RuntimeError("llm request stopped")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("llm request work budget exceeded")
        request = urllib.request.Request(
            LLM_URL,
            data=data,
            headers={
                "User-Agent": "EZUI-feeds/1",
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Cache-Control": "no-cache",
            },
            method="POST",
        )
        try:
            with _llm_urlopen(request, timeout=min(LLM_TIMEOUT_S, remaining)) as response:
                return _read_bounded(response, LLM_MAX_RESPONSE, deadline).decode(
                    "utf-8", errors="replace"
                )
        except urllib.error.HTTPError as exc:
            retry_after = str(exc.headers.get("Retry-After") or "").strip()
            wait = _retry_after_seconds(retry_after)
            remaining = deadline - time.monotonic()
            delay = min(wait, LLM_RETRY_MAX_S, max(0.0, remaining))
            if exc.code in {402, 429, 503} and delay > 0 and attempt < LLM_RETRY_ATTEMPTS:
                log.warning(
                    "llm rate limited model=%s status=%s retry_after=%s",
                    model,
                    exc.code,
                    retry_after,
                )
                exc.close()
                if _stop.wait(delay):
                    raise RuntimeError("llm request stopped") from exc
                continue
            body = _read_bounded(exc, LLM_MAX_ERROR, deadline).decode("utf-8", errors="replace")
            raise _LLMHTTPError(exc.code, _clip(body)) from exc
    raise RuntimeError(f"llm retries exhausted for {model}")


def _llm_request(
    user_prompt: str,
    system: str,
    validate: Callable[[str], bool] | None = None,
) -> str:
    log.debug(
        "llm request user_chars=%s system_chars=%s user=%s",
        len(user_prompt),
        len(system),
        _clip(user_prompt),
    )
    key = _pollinations_key()
    models = _free_models()
    deadline = time.monotonic() + LLM_REQUEST_BUDGET_S
    last_error = "no free models"
    last_content: str | None = None
    budget_error = False
    for model in models:
        if _stop.is_set():
            raise RuntimeError("llm request stopped")
        if time.monotonic() >= deadline:
            last_error = "llm request work budget exceeded"
            break
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0,
            "seed": int(time.time()),
        }
        data = json.dumps(payload).encode("utf-8")
        try:
            body = _llm_post(model, data, key, deadline)
        except _LLMHTTPError as exc:
            if exc.status in {401, 403}:
                raise LLMConfigError(f"Pollinations rejected the API key: {exc}") from exc
            if exc.status == 402:
                budget_error = True
            last_error = f"{model}: {exc}"
            log.warning("llm model failed %s", _clip(last_error, 400))
            continue
        except Exception as exc:
            if _stop.is_set():
                raise RuntimeError("llm request stopped") from exc
            last_error = f"{model}: {type(exc).__name__}: {exc}"
            log.warning("llm model failed %s", _clip(last_error, 400))
            if isinstance(exc, TimeoutError) and time.monotonic() >= deadline:
                break
            continue
        log.debug("llm response model=%s body=%s", model, _clip(body))
        content = _llm_content(body)
        if content is None:
            last_error = f"{model}: no text content"
            log.warning("llm model failed %s", last_error)
            continue
        if _llm_budget_error(content):
            budget_error = True
            last_error = f"{model}: Pollinations key budget too low"
            log.warning("llm model failed %s", last_error)
            continue
        valid = _json_object(content) is not None
        if valid and validate is not None:
            valid = validate(content)
        if not valid:
            if content.strip() and (
                last_content is None
                or (_json_object(last_content) is None and _json_object(content) is not None)
            ):
                last_content = content
            last_error = f"{model}: incomplete or invalid JSON content"
            log.warning("llm model failed %s content=%s", last_error, _clip(content))
            continue
        _promote_llm_model(model)
        log.info("llm model used: %s", model)
        return content
    if budget_error:
        raise LLMConfigError("Pollinations key budget or balance cannot cover requests")
    if last_content is not None:
        return last_content
    raise RuntimeError(f"llm request failed: {last_error}")


def _json_object(text: str) -> dict | None:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    start = raw.find("{")
    if start < 0:
        return None
    try:
        obj, _end = json.JSONDecoder().raw_decode(raw, start)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _nested_object(obj: dict) -> dict | None:
    for key in ("content", "text", "message", "response"):
        value = obj.get(key)
        if isinstance(value, str):
            found = _json_object(value)
            if found:
                return found
        if isinstance(value, dict):
            return value
    return None


def _desc_map(text: str) -> dict | None:
    obj = _json_object(text)
    if obj is None:
        return None
    if obj and all(isinstance(value, dict) for value in obj.values()):
        return obj
    nested = _nested_object(obj)
    if nested and nested is not obj and all(isinstance(value, dict) for value in nested.values()):
        return nested
    return None


def _tags_map(text: str) -> dict | None:
    obj = _json_object(text)
    if obj is None:
        return None
    if obj and all(isinstance(value, list) for value in obj.values()):
        return obj
    nested = _nested_object(obj)
    if nested and all(isinstance(value, list) for value in nested.values()):
        return nested
    return None


def _ids_prompt(ids: list[str]) -> str:
    return json.dumps(ids, ensure_ascii=False, separators=(",", ":"))


def _find_entry(cache: dict, fid: str) -> dict | None:
    for category in CATEGORY_ORDER:
        entry = (cache["categories"].get(category) or {}).get(fid)
        if entry is not None:
            return entry
    return None


def _clean_desc(item: object) -> tuple[str, str] | None:
    if not isinstance(item, dict):
        return None
    label = feed_sanitize.sanitize_label(str(item.get("label") or ""))
    help_text = feed_sanitize.sanitize_text(str(item.get("help") or ""))
    if not label or not help_text:
        return None
    return label, help_text


def _store_desc(cache: dict, fid: str, item: dict) -> bool:
    entry = _find_entry(cache, fid)
    if entry is None:
        return False
    cleaned = _clean_desc(item)
    if cleaned is None:
        return False
    entry["name"], entry["desc"] = cleaned
    entry["state"] = "fill_tags"
    return True


def _desc_validator(ids: list[str]) -> Callable[[str], bool]:
    def accepts(text: str) -> bool:
        mapping = _desc_map(text)
        return mapping is not None and all(_clean_desc(mapping.get(fid)) for fid in ids)

    return accepts


def _tags_validator(ids: list[str]) -> Callable[[str], bool]:
    def accepts(text: str) -> bool:
        mapping = _tags_map(text)
        return mapping is not None and all(isinstance(mapping.get(fid), list) for fid in ids)

    return accepts


def _next_desc_ids(cache: dict) -> list[str]:
    for category in CATEGORY_ORDER:
        pending = [
            fid
            for fid, entry in (cache["categories"].get(category) or {}).items()
            if _state(entry) == "fill_meta"
        ]
        if pending:
            return sorted(pending)
    return []


def _next_tag_category(cache: dict) -> tuple[str, list[str]] | None:
    for category in CATEGORY_ORDER:
        bucket = cache["categories"].get(category) or {}
        if any(_state(entry) == "fill_meta" for entry in bucket.values()):
            return None
        ids = sorted(
            fid
            for fid, entry in bucket.items()
            if _state(entry) in {"fill_tags", "done"} and _large(entry)
        )
        if any(_state(bucket[fid]) == "fill_tags" for fid in ids):
            return category, ids
    return None


def _run_desc(ids: list[str], deadline: float | None = None) -> bool:
    if not ids:
        return True
    pending = list(ids)
    for attempt in range(1, ATTEMPTS + 1):
        if _stop.is_set():
            return False
        if not ai_enabled():
            return False
        if deadline is not None and time.monotonic() >= deadline:
            log.error("feed desc gave up after work budget feeds=%s", len(pending))
            return False
        try:
            raw = _llm_request(_ids_prompt(pending), DESC_SYSTEM, _desc_validator(pending))
        except LLMConfigError as exc:
            log.error("feed desc stopped: %s", exc)
            _block_stage()
            return False
        except Exception as exc:
            log.warning(
                "feed desc failed attempt %s/%s feeds=%s: %s",
                attempt,
                ATTEMPTS,
                len(pending),
                exc,
            )
            if attempt == ATTEMPTS or _backoff(
                attempt, LLM_BACKOFF_S, honor_stop=True, deadline=deadline
            ):
                log.error("feed desc gave up feeds=%s", len(pending))
                return False
            continue
        mapping = _desc_map(raw)
        if mapping is None:
            if len(pending) >= SPLIT_AT:
                mid = len(pending) // 2
                log.info("feed desc split %s feeds", len(pending))
                return _run_desc(pending[:mid], deadline) and _run_desc(pending[mid:], deadline)
            log.warning(
                "feed desc unparsable attempt %s/%s feeds=%s",
                attempt,
                ATTEMPTS,
                len(pending),
            )
            if attempt == ATTEMPTS or _stop.is_set():
                log.error("feed desc gave up feeds=%s", len(pending))
                return False
            continue
        incomplete: list[str] = []
        with _lock:
            cache = _memory()
            for fid in pending:
                item = mapping.get(fid)
                if not isinstance(item, dict) or not _store_desc(cache, fid, item):
                    incomplete.append(fid)
            _save(cache)
        if not incomplete:
            log.info("feed desc saved %s", len(pending))
            return True
        pending = incomplete
        log.info("feed desc missing label or help, retry %s", pending)
        if attempt == ATTEMPTS or _stop.is_set():
            log.error("feed desc gave up feeds=%s", len(pending))
            return False
    return False


def _run_tags(category: str, ids: list[str], deadline: float | None = None) -> bool:
    for attempt in range(1, ATTEMPTS + 1):
        if _stop.is_set():
            return False
        if not ai_enabled():
            return False
        if deadline is not None and time.monotonic() >= deadline:
            log.error("feed tags gave up after work budget %s", category)
            return False
        try:
            raw = _llm_request(_ids_prompt(ids), TAGS_SYSTEM, _tags_validator(ids))
        except LLMConfigError as exc:
            log.error("feed tags stopped %s: %s", category, exc)
            _block_stage()
            return False
        except Exception as exc:
            log.warning(
                "feed tags failed attempt %s/%s %s: %s",
                attempt,
                ATTEMPTS,
                category,
                exc,
            )
            if attempt == ATTEMPTS or _backoff(
                attempt, LLM_BACKOFF_S, honor_stop=True, deadline=deadline
            ):
                log.error("feed tags gave up %s", category)
                return False
            continue
        mapping = _tags_map(raw)
        if mapping is None or any(fid not in mapping for fid in ids):
            log.warning("feed tags unparsable attempt %s/%s %s", attempt, ATTEMPTS, category)
            if attempt == ATTEMPTS or _stop.is_set():
                log.error("feed tags gave up %s", category)
                return False
            continue
        with _lock:
            cache = _memory()
            bucket = cache["categories"].get(category) or {}
            for fid in ids:
                entry = bucket.get(fid)
                if entry is None:
                    continue
                entry["tags"] = feed_sanitize.sanitize_tags(mapping.get(fid))
                entry["state"] = "done"
            cache.setdefault("category_tags_key", {})[category] = ",".join(sorted(ids))
            _save(cache)
        log.info("feed tags saved %s feeds=%s", category, len(ids))
        return True
    return False


def _run_llm() -> None:
    deadline = time.monotonic() + LLM_STAGE_BUDGET_S
    while not _stop.is_set():
        if not ai_enabled():
            return
        if time.monotonic() >= deadline:
            log.error("feed text stage exceeded work budget")
            _block_stage()
            return
        with _lock:
            cache = _memory()
            desc_ids = _next_desc_ids(cache)
            tags = None if desc_ids else _next_tag_category(cache)
        if desc_ids:
            if not _run_desc(desc_ids, deadline):
                if not _stop.is_set() and ai_enabled():
                    _block_stage()
                return
            continue
        if tags:
            category, ids = tags
            if not _run_tags(category, ids, deadline):
                if not _stop.is_set() and ai_enabled():
                    _block_stage()
                return
            continue
        return


def _worker_main() -> None:
    try:
        if not _sync_and_fetch(honor_stop=True):
            return
        if _stop.is_set():
            return
        if not ai_enabled():
            return
        with _lock:
            need_llm = _llm_pending(_memory())
        if not need_llm:
            return
        try:
            _pollinations_key()
        except LLMConfigError as exc:
            log.warning("feed descriptions stopped, %s", exc)
            _block_stage()
            return
        if not _host_ready(LLM_CANARY[0], LLM_CANARY[1], {}):
            log.warning("feed descriptions stopped, %s unreachable", LLM_CANARY[0])
            _block_stage()
            return
        _run_llm()
    except Exception:
        log.exception("feed worker failed")
        _block_stage()


def _set_busy(value: bool) -> None:
    global _busy
    with _worker_lock:
        _busy = value


def _worker_loop() -> None:
    """One thread for the process. It waits between passes and is never replaced while alive."""
    while not _stop.is_set():
        try:
            with _lock:
                blocked = _stage_blocked
            if blocked or not _work_pending():
                _wake.wait(60)
                _wake.clear()
                continue
            _set_busy(True)
            try:
                _worker_main()
            finally:
                _set_busy(False)
        except Exception:
            log.exception("feed worker failed")
            _wake.wait(60)
            _wake.clear()


def _acquire_flock() -> bool:
    global _flock_fd, _flock_root
    root = str(paths.root())
    if _flock_fd is not None and _flock_root == root:
        return True
    if _flock_fd is not None:
        os.close(_flock_fd)
        _flock_fd = None
    paths.config_dir().mkdir(parents=True, exist_ok=True)
    fd = os.open(paths.config_dir() / "feeds.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    _flock_fd = fd
    _flock_root = root
    return True


def ensure_catalog_daemon() -> None:
    """Start the feed worker if it is not already running. A live worker is never replaced."""
    global _worker
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            _wake.set()
            return
        if not _work_pending():
            return
        if not _acquire_flock():
            return
        _stop.clear()
        _worker = threading.Thread(target=_worker_loop, daemon=True, name="ezui-feeds")
        _worker.start()
        log.info("feed worker started")


def stop_catalog_daemon() -> None:
    _stop.set()
    _wake.set()


def refresh_catalog(*, block: bool = False) -> None:
    if block:
        _sync_and_fetch(honor_stop=False)
        return
    ensure_catalog_daemon()


def _rows_from(cache: dict, truth: dict[str, PackageFeed]) -> list[dict]:
    rows: list[dict] = []
    for category in CATEGORY_ORDER:
        bucket = cache["categories"].get(category) or {}
        for fid, entry in bucket.items():
            pkg = truth.get(fid)
            if pkg is None or not _on_page(entry):
                continue
            row: dict = {
                "id": fid,
                "size": str(entry.get("size") or ""),
            }
            rows.append(row)
    return rows


def catalog_rows() -> list[dict]:
    with _lock:
        cache = _memory()
        truth = package_truth()
        _sync_structure(cache, truth)
        rows = _rows_from(cache, truth)
    ensure_catalog_daemon()
    return rows


def meta_for(feed_id: str) -> dict:
    with _lock:
        cache = _memory()
        entry = _find_entry(cache, feed_id) or {}
        return {
            "label": str(entry.get("name") or ""),
            "help": str(entry.get("desc") or ""),
            "tags": list(entry.get("tags") or []),
            "domain_count": int(entry.get("size") or 0),
            "llm_labeled": _state(entry) == "done" and _large(entry),
        }


def sources_meta() -> dict[str, dict]:
    return {
        "hagezi": {"about": _SOURCE_ABOUT["hagezi"]},
        "stevenblack": {"about": _SOURCE_ABOUT["stevenblack"]},
        "1hosts": {"about": _SOURCE_ABOUT["1hosts"]},
        "ipfire": {"about": _SOURCE_ABOUT["ipfire_dbl"]},
    }


def release_failed_fetches() -> None:
    """Page load: try lists that failed last time. A progress poll does not call this."""
    global _stage_blocked
    with _worker_lock:
        if _busy:
            return
    with _lock:
        _stage_blocked = False
        cache = _memory()
        changed = False
        for category in CATEGORY_ORDER:
            for entry in (cache["categories"].get(category) or {}).values():
                if entry.pop("fetch_failed", None):
                    changed = True
        if changed:
            _save(cache)
    _wake.set()


def _ratio(done: int, total: int) -> float:
    if total <= 0:
        return 1.0
    return done / total


def feed_init_status() -> dict:
    """Three equal steps: counts, descriptions, tags. Failed fetches wait for the next page load."""
    with _lock:
        cache = _memory()
        truth = package_truth()
        _sync_structure(cache, truth)
        ai = ai_enabled()
        total = 0
        decided = 0
        meta: list[dict] = []
        for category in CATEGORY_ORDER:
            for fid, entry in (cache["categories"].get(category) or {}).items():
                if fid not in truth:
                    continue
                total += 1
                if entry.get("fetch_failed") or _state(entry) != "unknown":
                    decided += 1
                if _large(entry) and _state(entry) in {"fill_meta", "fill_tags", "done"}:
                    meta.append(entry)
        if ai:
            desc_done = sum(1 for entry in meta if _state(entry) in {"fill_tags", "done"})
            tagged = sum(1 for entry in meta if _state(entry) == "done")
        else:
            desc_done = len(meta)
            tagged = len(meta)
        shown = len(meta)
        if not shown:
            desc_ratio = 1.0 if decided == total else 0.0
            tag_ratio = desc_ratio
        else:
            desc_ratio = _ratio(desc_done, shown)
            tag_ratio = _ratio(tagged, shown) if desc_done == shown else 0.0
        pct = int((_ratio(decided, total) + desc_ratio + tag_ratio) / 3 * 100)
        done = total > 0 and decided == total and desc_done == shown and tagged == shown
        if total == 0:
            done = True
            pct = 100
        feeds = []
        for category in CATEGORY_ORDER:
            for fid, entry in (cache["categories"].get(category) or {}).items():
                if fid not in truth or _state(entry) not in {"fill_tags", "done"}:
                    continue
                if not _on_page(entry):
                    continue
                row = {
                    "id": fid,
                    "label": str(entry.get("name") or ""),
                    "help": str(entry.get("desc") or ""),
                    "size": int(entry.get("size") or 0),
                }
                if _state(entry) == "done":
                    row["tags"] = list(entry.get("tags") or [])
                feeds.append(row)
        blocked = _stage_blocked
    if not done and not blocked:
        ensure_catalog_daemon()
    return {
        "pct": pct,
        "done": done,
        "feeds": feeds,
        "error": STAGE_ERROR if blocked else "",
    }


def category_index() -> dict[str, CategoryEntry]:
    out: dict[str, CategoryEntry] = {}
    for prefix, slug, uci_value, ui_id in _category_lines():
        parent = PREFIX_PARENT.get(prefix, "")
        out[ui_id] = CategoryEntry(
            prefix=prefix,
            slug=slug,
            uci_value=uci_value,
            ui_id=ui_id,
            parent=parent,
        )
    return out


def active_ui_ids(global_section: dict) -> list[str]:
    top = uci.as_list(global_section.get("adb_feed"))
    value_to_ui = {(cat.parent, cat.uci_value): cat.ui_id for cat in category_index().values()}
    active: list[str] = []
    for name in top:
        if name not in PARENT_FEEDS:
            active.append(name)
    for prefix, option in UCI_CATEGORY.items():
        parent = PREFIX_PARENT[prefix]
        if parent not in top:
            continue
        for value in uci.as_list(global_section.get(option)):
            ui = value_to_ui.get((parent, value))
            if ui:
                active.append(ui)
            elif value:
                active.append(f"{prefix}-{value}")
    return list(dict.fromkeys(active))


def ui_ids_to_uci(ui_ids: list[str]) -> tuple[list[str], dict[str, list[str]]]:
    known_top = set(_load_package_feeds())
    index = category_index()
    category_order = {ui_id: position for position, ui_id in enumerate(index)}
    top: list[str] = []
    cats: dict[str, list[tuple[str, int]]] = {opt: [] for opt in UCI_CATEGORY.values()}
    for raw in dict.fromkeys(ui_ids):
        fid = str(raw).strip()
        if not fid:
            continue
        if fid in known_top and fid not in PARENT_FEEDS:
            top.append(fid)
            continue
        cat = index.get(fid)
        if cat:
            if cat.parent not in top:
                top.append(cat.parent)
            cats[UCI_CATEGORY[cat.prefix]].append((cat.uci_value, category_order[fid]))
            continue
        if fid in known_top:
            top.append(fid)
            continue
        raise ValueError("unknown feed")
    for parent in PARENT_FEEDS:
        if parent not in top:
            continue
        prefixes = [prefix for prefix, owner in PREFIX_PARENT.items() if owner == parent]
        if not any(cats[UCI_CATEGORY[prefix]] for prefix in prefixes):
            top = [name for name in top if name != parent]
    unique_top = list(dict.fromkeys(top))
    unique_cats = {}
    for key, items in cats.items():
        if not items:
            continue
        positions = {}
        for value, position in items:
            positions.setdefault(value, position)
        unique_cats[key] = [
            value for value, _position in sorted(positions.items(), key=lambda item: item[1])
        ]
    return unique_top, unique_cats
