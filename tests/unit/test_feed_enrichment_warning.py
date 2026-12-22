import json
from pathlib import Path

import pytest
from ezui.core.feeds import feed_init_status


def _ready(done: bool) -> dict:
    entry = {"size": 2000, "fetched_at": 1, "state": "done" if done else "fill_meta"}
    if done:
        entry["name"] = "Name"
        entry["desc"] = "Help"
        entry["tags"] = ["privacy"]
    return entry


def _write(tmp_path: Path, entries: dict) -> None:
    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True, exist_ok=True)
    (tmp_path / "etc" / "ezui").mkdir(parents=True, exist_ok=True)
    feeds = {fid: {"url": f"https://example/{fid}.txt", "descr": "general"} for fid in entries}
    (folder / "adblock.feeds").write_text(json.dumps(feeds), encoding="utf-8")
    (folder / "adblock.categories").write_text("", encoding="utf-8")
    categories = {key: {} for key in ("standalone", "hagezi", "1hosts", "stevenblack", "ipfire")}
    categories["standalone"] = entries
    (tmp_path / "etc" / "ezui" / "feed_catalog.json").write_text(
        json.dumps(
            {
                "version": 3,
                "categories": categories,
                "category_tags_key": {key: "" for key in categories},
            }
        ),
        encoding="utf-8",
    )


def test_progress_is_a_third_per_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    _write(tmp_path, {"kept": _ready(False), "wait": {"size": 0, "fetched_at": 0}})
    from ezui.core import feeds

    feeds._cache = None
    feeds._bound_root = None
    assert feed_init_status()["pct"] == 16

    _write(tmp_path, {"kept": _ready(False)})
    feeds._cache = None
    assert feed_init_status()["pct"] == 33

    _write(tmp_path, {"kept": _ready(True)})
    feeds._cache = None
    status = feed_init_status()
    assert status["pct"] == 100
    assert status["done"] is True
    assert status["feeds"][0]["tags"] == ["privacy"]

    labeled = _ready(False)
    labeled["state"] = "fill_tags"
    labeled["name"] = "Name"
    labeled["desc"] = "Help"
    _write(tmp_path, {"kept": labeled, "wait": {}})
    feeds._cache = None
    status = feed_init_status()
    assert status["pct"] == 50
    assert status["done"] is False
    assert "tags" not in status["feeds"][0]
