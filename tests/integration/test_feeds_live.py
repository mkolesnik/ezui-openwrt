"""Real fetch and Pollinations calls. Needs the public internet and POLLINATIONS_API_KEY."""

import json
import os
from pathlib import Path

import pytest
from ezui.core.feeds import catalog_rows, meta_for, refresh_catalog

MID = (
    "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/doh-vpn-proxy-bypass.txt"
)
SMALL = "https://raw.githubusercontent.com/hagezi/dns-blocklists/main/wildcard/nosafesearch.txt"
MISSING = (
    "https://raw.githubusercontent.com/StevenBlack/hosts/master/this-file-does-not-exist-ezui.txt"
)


def _setup_live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str | None = None):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True)
    (tmp_path / "etc" / "ezui").mkdir(parents=True)
    if key is not None:
        (tmp_path / "etc" / "ezui" / "pollinations.key").write_text(key + "\n", encoding="utf-8")
    package = {
        "adguard": {"url": MID, "descr": "general"},
        "nosafesearch": {"url": SMALL, "descr": "general"},
        "missing": {"url": MISSING, "descr": "general"},
    }
    raw = json.dumps(package)
    feed_file = folder / "adblock.feeds"
    feed_file.write_text(raw, encoding="utf-8")
    (folder / "adblock.categories").write_text("", encoding="utf-8")

    from ezui.core import feeds

    feeds._cache = None
    feeds._bound_root = None
    feeds._worker = None
    feeds._stop.clear()
    feeds._stage_blocked = False
    feeds._llm_models = []
    feeds._llm_model_at = 0.0
    feeds._llm_model_failed_at = 0.0
    feeds._llm_started = 0.0
    return feeds, feed_file, raw, tmp_path / "etc" / "ezui" / "feed_catalog.json"


def test_real_fetch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    feeds, feed_file, raw, cache_path = _setup_live(tmp_path, monkeypatch)
    refresh_catalog(block=True)
    assert feed_file.read_text(encoding="utf-8") == raw

    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    standalone = saved["categories"]["standalone"]
    assert standalone["adguard"]["size"] >= 1000
    assert standalone["adguard"]["state"] == "fill_meta"
    assert standalone["nosafesearch"]["state"] == "done"
    assert standalone["nosafesearch"]["size"] < 1000
    assert standalone["missing"]["state"] == "missing"


def test_real_fetch_and_llm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    key = os.environ.get("POLLINATIONS_API_KEY", "").strip()
    if not key:
        pytest.skip("POLLINATIONS_API_KEY is required for live Pollinations calls")
    feeds, feed_file, raw, cache_path = _setup_live(tmp_path, monkeypatch, key=key)
    refresh_catalog(block=True)
    assert feed_file.read_text(encoding="utf-8") == raw

    feeds._run_llm()
    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    entry = saved["categories"]["standalone"]["adguard"]
    assert entry["name"]
    assert entry["desc"]
    assert entry["state"] == "done"
    assert entry["tags"]

    assert {row["id"] for row in catalog_rows()} == {"adguard"}
    meta = meta_for("adguard")
    assert meta["llm_labeled"] is True
    assert meta["domain_count"] >= 1000
    assert feed_file.read_text(encoding="utf-8") == raw
