import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError


def test_load_defaults_and_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    from ezui.config import load, save

    cfg = load()
    assert cfg.listen_interfaces == ["lan"]
    assert cfg.port == 80
    assert cfg.ai_descriptions is True
    assert cfg.trusted_rebind_domains is False
    assert cfg.cast_discovery is False
    assert cfg.auto_update is False
    assert cfg.auto_update_cadence == "daily"
    assert cfg.auto_update_time == "04:00"
    assert cfg.auto_update_weekday == "mon"
    assert cfg.auto_update_month_day == "1"
    assert cfg.auto_update_unit == "days"
    assert cfg.auto_update_interval == 1
    assert cfg.auto_update_anchor == ""
    cfg.session_minutes = 90
    cfg.ai_descriptions = False
    cfg.trusted_rebind_domains = True
    cfg.cast_discovery = True
    cfg.auto_update = True
    cfg.auto_update_cadence = "custom"
    cfg.auto_update_time = "23:45"
    cfg.auto_update_weekday = "sun"
    cfg.auto_update_month_day = "last"
    cfg.auto_update_unit = "weeks"
    cfg.auto_update_interval = 4
    cfg.auto_update_anchor = "2026-12-21"
    save(cfg)
    again = load()
    assert again.session_minutes == 90
    assert again.ai_descriptions is False
    assert again.trusted_rebind_domains is True
    assert again.cast_discovery is True
    assert again.auto_update is True
    assert again.auto_update_cadence == "custom"
    assert again.auto_update_time == "23:45"
    assert again.auto_update_weekday == "sun"
    assert again.auto_update_month_day == "last"
    assert again.auto_update_unit == "weeks"
    assert again.auto_update_interval == 4
    assert again.auto_update_anchor == "2026-12-21"
    assert (tmp_path / "etc/ezui/config.yaml").exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("auto_update_cadence", "hourly"),
        ("auto_update_time", "24:00"),
        ("auto_update_weekday", "funday"),
        ("auto_update_month_day", "29"),
        ("auto_update_unit", "years"),
        ("auto_update_interval", 0),
        ("auto_update_interval", 7),
        ("auto_update_interval", "01"),
        ("auto_update_anchor", "2026-02-30"),
    ],
)
def test_rejects_invalid_auto_update_schedule(field: str, value):
    from ezui.config import Config

    with pytest.raises(ValidationError):
        Config(**{field: value})


def test_rejects_same_ports_and_bad_names():
    from ezui.config import Config

    with pytest.raises(ValidationError):
        Config(port=80, luci_port=80)
    with pytest.raises(ValidationError):
        Config(listen_interfaces=["bad name"])
    with pytest.raises(ValidationError):
        Config(listen_interfaces=["lan\n"])
    with pytest.raises(ValidationError):
        Config(wan_zone="wan\n")


def test_config_read_modify_write_ownership_serializes_callers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    from ezui import config

    first_loaded = threading.Event()
    second_attempted = threading.Event()

    def first():
        with config.ownership():
            cfg = config.load()
            first_loaded.set()
            assert second_attempted.wait(timeout=5)
            cfg.session_minutes = 90
            config.save(cfg)

    def second():
        assert first_loaded.wait(timeout=5)
        second_attempted.set()
        with config.ownership():
            cfg = config.load()
            assert cfg.session_minutes == 90
            cfg.session_minutes = 60
            config.save(cfg)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_job = pool.submit(first)
        second_job = pool.submit(second)
        first_job.result(timeout=5)
        second_job.result(timeout=5)
    assert config.load().session_minutes == 60


def test_config_snapshot_does_not_deadlock_with_uci_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    from ezui import config
    from ezui.core import uci

    config_ready = threading.Event()
    uci_attempted = threading.Event()
    uci_loaded_config = threading.Event()

    def config_writer():
        with config.ownership():
            config_ready.set()
            assert uci_attempted.wait(timeout=5)
            with uci._LOCK:
                return config.load().session_minutes

    def uci_owner():
        assert config_ready.wait(timeout=5)
        with uci._LOCK:
            uci_attempted.set()
            config.load()
            uci_loaded_config.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(config_writer)
        reader = pool.submit(uci_owner)
        assert reader.result(timeout=5) is None
        assert writer.result(timeout=5) == 60
    assert uci_loaded_config.is_set()
