import json
from pathlib import Path

import pytest
from ezui.core.feeds import (
    active_ui_ids,
    catalog_rows,
    invalidate_catalog_cache,
    refresh_catalog,
    ui_ids_to_uci,
)


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_ui_ids_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    adblock = tmp_path / "etc" / "adblock"
    adblock.mkdir(parents=True)
    (tmp_path / "etc" / "ezui").mkdir(parents=True, exist_ok=True)
    (adblock / "adblock.feeds").write_text(
        json.dumps(
            {
                "hagezi": {"descr": "compilation", "size": "VAR", "url": "https://example/"},
                "adguard": {"descr": "general", "size": "S"},
            }
        ),
        encoding="utf-8",
    )
    (adblock / "adblock.categories").write_text(
        "hag;multi-pro;wildcard/pro-onlydomains.txt\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "ezui.core.feeds.fetch_domain_count",
        lambda _url: 1500,
    )
    refresh_catalog(block=True)
    top, cats = ui_ids_to_uci(["adguard", "hag-multi-pro"])
    assert top == ["adguard", "hagezi"]
    assert cats["adb_hag_feed"] == ["wildcard/pro-onlydomains.txt"]

    global_ = {
        "adb_feed": ["adguard", "hagezi"],
        "adb_hag_feed": ["wildcard/pro-onlydomains.txt"],
    }
    assert active_ui_ids(global_) == ["adguard", "hag-multi-pro"]


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_catalog_rows_without_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A list stays off the page until its domain count is known."""
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    adblock = tmp_path / "etc" / "adblock"
    adblock.mkdir(parents=True)
    (tmp_path / "etc" / "ezui").mkdir(parents=True, exist_ok=True)
    (adblock / "adblock.feeds").write_text(
        json.dumps(
            {
                "adguard": {
                    "descr": "general",
                    "size": "S",
                    "url": "https://example/adguard.txt",
                },
            }
        ),
        encoding="utf-8",
    )
    (adblock / "adblock.categories").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        "ezui.core.feeds.fetch_domain_count",
        lambda _url: 1500,
    )
    monkeypatch.setattr("ezui.core.feeds.ensure_catalog_daemon", lambda: None)
    invalidate_catalog_cache()
    assert catalog_rows() == []
    refresh_catalog(block=True)
    rows = catalog_rows()
    assert len(rows) >= 1
    assert any(row["id"] == "adguard" for row in rows)


def test_ui_ids_to_uci_orders_categories_by_package_catalog(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    adblock = tmp_path / "etc" / "adblock"
    adblock.mkdir(parents=True)
    (adblock / "adblock.feeds").write_text(
        json.dumps({"ipfire_dbl": {"descr": "compilation", "size": "VAR", "url": "https://e/"}}),
        encoding="utf-8",
    )
    (adblock / "adblock.categories").write_text(
        "ipf;ads;ads/domains.txt\n"
        "ipf;malware;malware/domains.txt\n"
        "ipf;phishing;phishing/domains.txt\n"
        "ipf;porn;porn/domains.txt\n",
        encoding="utf-8",
    )
    top, cats = ui_ids_to_uci(["ipf-porn", "ipf-phishing", "ipf-ads", "ipf-malware"])
    assert top == ["ipfire_dbl"]
    assert cats == {
        "adb_ipf_feed": [
            "ads/domains.txt",
            "malware/domains.txt",
            "phishing/domains.txt",
            "porn/domains.txt",
        ]
    }
