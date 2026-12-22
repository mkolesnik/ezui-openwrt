"""Adblock global UCI flags."""

from pathlib import Path

import pytest
from ezui.core.adblock import settings


def test_settings_reads_nftforce(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "ezui.core.uci.show",
        lambda _cfg: {
            "global": {
                ".type": "adblock",
                "adb_enabled": "1",
                "adb_safesearch": "0",
                "adb_nftforce": "1",
                "adb_feed": "adguard",
            }
        },
    )
    monkeypatch.setattr("ezui.core.adblock._names", lambda _path: [])
    current = settings()
    assert current["nftforce"] is True
    assert current["safesearch"] is False
    assert current["ai_descriptions"] is True
    assert current["key_set"] is False
    assert current["key_preview"] == ""
