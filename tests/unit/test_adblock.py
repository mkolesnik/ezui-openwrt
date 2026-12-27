import json
from pathlib import Path

import pytest
from ezui.core.adblock import (
    _annotate_feed,
    approx_domain_count,
    format_domain_count,
    is_paused,
    parse_status,
    save_name_action,
    source_groups,
)


def test_is_paused_reads_status():
    assert is_paused("  + adblock_status  : paused\n")
    assert not is_paused("  + adblock_status  : enabled\n")
    assert not is_paused("  + adblock_status  : processing\n")


def test_save_enabled_holds_one_admission_and_registers_once(monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    from ezui.core import adblock

    calls: list[str] = []
    monkeypatch.setattr(adblock, "_mutation_guard", lambda: calls.append("guard") or nullcontext())
    monkeypatch.setattr(adblock, "_set_enabled", lambda _enabled: True)
    monkeypatch.setattr(adblock, "_register_restart", lambda: calls.append("register") or True)
    assert adblock.save_enabled(True) is True
    assert calls == ["guard", "register"]

    calls.clear()
    monkeypatch.setattr(adblock, "_set_enabled", lambda _enabled: False)
    assert adblock.save_enabled(False) is False
    assert calls == ["guard"]


def test_suspend_resume_skip_when_already_in_state(monkeypatch: pytest.MonkeyPatch):
    calls: list[str] = []
    monkeypatch.setattr(
        "ezui.core.adblock.status_text",
        lambda: "  + adblock_status  : paused\n",
    )
    monkeypatch.setattr(
        "ezui.core.adblock.run",
        lambda argv, **kw: calls.append(argv[1]),
    )
    from ezui.core.adblock import resume, suspend

    assert suspend() is False
    assert resume() is True
    assert calls == ["resume"]
    monkeypatch.setattr(
        "ezui.core.adblock.status_text",
        lambda: "  + adblock_status  : enabled\n",
    )
    calls.clear()
    assert resume() is False
    assert suspend() is True
    assert calls == ["suspend"]


@pytest.mark.parametrize(
    ("status", "uci_enabled", "restarting", "runtime", "switch"),
    [
        ("enabled", True, False, "running", True),
        ("paused", True, False, "paused", True),
        ("processing", True, False, "loading", True),
        ("disabled", True, False, "off", False),
        ("disabled", True, True, "loading", True),
        ("enabled", False, False, "off", True),
    ],
)
def test_live_view_runtime_state(
    status, uci_enabled, restarting, runtime, switch, monkeypatch: pytest.MonkeyPatch
):
    from ezui.core import adblock

    monkeypatch.setattr(adblock, "status_text", lambda: f"  + adblock_status  : {status}\n")
    monkeypatch.setattr(adblock, "is_enabled", lambda: uci_enabled)
    monkeypatch.setattr(adblock, "restarting", lambda: restarting)
    view = adblock.live_view()
    assert view["runtime"] == runtime
    assert view["enabled"] is switch


def test_live_view_reads_status_not_the_catalog(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import adblock

    status = "  + adblock_status  : enabled\n  + blocked_domains : 10\n"
    monkeypatch.setattr(adblock, "status_text", lambda: status)
    monkeypatch.setattr(adblock, "is_enabled", lambda: True)
    monkeypatch.setattr(adblock, "restarting", lambda: False)
    monkeypatch.setattr(
        adblock,
        "settings",
        lambda: (_ for _ in ()).throw(AssertionError("catalog settings should not load")),
    )
    assert adblock.live_view() == {
        "state": "enabled",
        "enabled": True,
        "domains": "10",
        "paused": False,
        "restarting": False,
        "runtime": "running",
        "application": {"state": "idle", "error": ""},
        "status_error": "",
    }


def test_status_endpoint_reads_runtime_once(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import adblock
    from ezui.web import adblock as web_adblock

    calls: list[str] = []
    status = "  + adblock_status  : enabled\n  + blocked_domains : 10\n"
    monkeypatch.setattr(adblock, "status_text", lambda: calls.append("read") or status)
    monkeypatch.setattr(adblock, "is_enabled", lambda: True)
    monkeypatch.setattr(adblock, "restarting", lambda: False)
    response = web_adblock.adblock_status(None)
    payload = json.loads(response.body)
    assert calls == ["read"]
    assert payload["state"] == "enabled"
    assert payload["domains"] == "10"
    assert payload["runtime"] == "running"
    assert "status_error" not in payload


def test_status_endpoint_keeps_status_io_failure_visible(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import adblock
    from ezui.core.application import ApplicationError
    from ezui.web import adblock as web_adblock

    def fail():
        raise ApplicationError("adblock status inspection", saved=False)

    monkeypatch.setattr(adblock, "status_text", fail)
    monkeypatch.setattr(adblock, "is_enabled", lambda: True)
    monkeypatch.setattr(adblock, "restarting", lambda: False)
    response = web_adblock.adblock_status(None)
    assert response.status_code == 503
    assert "status unavailable" in json.loads(response.body)["error"]


def test_parse_status_reads_the_count():
    text = "  + blocked_domains : 329 609\n  + adblock_status  : enabled\n"
    parsed = parse_status(text)
    assert parsed["domains"] == "329,609"
    assert format_domain_count("128402") == "128,402"
    assert parsed["state"] == "enabled"


def test_approx_domain_count():
    assert approx_domain_count("60000") == "60K"
    assert approx_domain_count("191234") == "191K"
    assert approx_domain_count("1100000") == "1.1M"
    assert approx_domain_count("128402") == "128K"
    assert approx_domain_count("") == ""


def test_annotate_feed_uses_catalog_meta_not_package_tokens(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.adblock.feeds.meta_for",
        lambda fid: {
            "help": "AdGuard DNS filter.",
            "label": "AdGuard",
            "llm_labeled": True,
            "tags": ["privacy"],
        },
    )
    row = {"id": "adguard", "descr": "general", "size": "128402"}
    _annotate_feed(row)
    assert row["help"] == "AdGuard DNS filter.\nAbout 128K domains."
    assert row["label"] == "AdGuard"
    assert row["tags"] == ["privacy"]


def test_annotate_feed_without_a_description_keeps_the_id_and_says_so_in_help(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "ezui.core.adblock.feeds.meta_for",
        lambda _fid: {"domain_count": 60500, "llm_labeled": False},
    )
    row = {"id": "adguard", "descr": "general", "size": "60500"}
    _annotate_feed(row)
    assert row["label"] == "adguard"
    assert row["help"] == "We're fetching the description.\nAbout 60K domains."


def test_annotate_feed_when_ai_descriptions_are_off(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ezui.core.adblock.feeds.meta_for",
        lambda _fid: {"domain_count": 60500, "llm_labeled": False},
    )
    monkeypatch.setattr("ezui.core.adblock.feeds.ai_enabled", lambda: False)
    row = {"id": "adguard", "descr": "general", "size": "60500"}
    _annotate_feed(row)
    assert row["label"] == "adguard"
    assert row["help"] == "Descriptions are turned off."


@pytest.mark.usefixtures("reachable_feed_hosts")
def test_source_groups_split_families(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True)
    (tmp_path / "etc" / "ezui").mkdir(parents=True, exist_ok=True)
    (folder / "adblock.feeds").write_text(
        json.dumps(
            {
                "hagezi": {
                    "descr": "compilation",
                    "size": "VAR",
                    "url": "https://example/hagezi/",
                },
                "stevenblack": {
                    "descr": "compilation",
                    "size": "VAR",
                    "url": "https://example/stb/",
                },
                "adguard": {
                    "descr": "ext",
                    "size": "S",
                    "url": "https://example/adguard.txt",
                },
            }
        ),
        encoding="utf-8",
    )
    (folder / "adblock.categories").write_text(
        "hag;multi-pro;wildcard/pro-onlydomains.txt\nstb;standard;hosts\n",
        encoding="utf-8",
    )
    from ezui.core.feeds import refresh_catalog

    (tmp_path / "etc" / "ezui").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "ezui.core.feeds.fetch_domain_count",
        lambda _url: 1500,
    )
    refresh_catalog(block=True)
    groups_out, external = source_groups()
    assert [g["id"] for g in groups_out] == ["hagezi", "stevenblack"]
    assert "Multi list" in groups_out[0]["about"]
    assert [f["id"] for f in groups_out[0]["feeds"]] == ["hag-multi-pro"]
    assert [f["id"] for f in external] == ["adguard"]


def _patch_name_action(monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    from ezui.core import adblock

    monkeypatch.setattr(adblock, "_mutation_guard", nullcontext)
    monkeypatch.setattr(adblock, "_register_restart", lambda: True)


def test_save_name_action_rejects_a_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _patch_name_action(monkeypatch)
    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True)
    (folder / "adblock.allowlist").write_text("# keep\n", encoding="utf-8")
    with pytest.raises(ValueError):
        save_name_action("allow", "add", domain="https://example.com")
    with pytest.raises(ValueError):
        save_name_action("allow", "add", domain="1.2.3.4")
    with pytest.raises(ValueError):
        save_name_action("allow", "add", domain="example.0")
    assert save_name_action("allow", "add", domain="Example.com") is True
    text = (folder / "adblock.allowlist").read_text(encoding="utf-8")
    assert text.startswith("# keep\n")
    assert "example.com" in text
    assert save_name_action("allow", "add", domain="example.com") is False


def test_save_name_action_has_no_ezui_domain_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _patch_name_action(monkeypatch)
    from ezui.core import adblock

    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True)
    names = [f"host{index}.example" for index in range(55)]
    for name in names:
        assert adblock.save_name_action("allow", "add", domain=name) is True
    saved = [
        line.strip()
        for line in (folder / "adblock.allowlist").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert saved == names


def test_save_name_action_edits_and_deletes_while_preserving_comments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _patch_name_action(monkeypatch)
    from ezui.core import adblock

    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True)
    target = folder / "adblock.allowlist"
    target.write_text("# keep\nlegacy line\nexisting.example\n", encoding="utf-8")
    assert adblock.save_name_action("allow", "add", domain="Only.example") is True
    assert (
        adblock.save_name_action("allow", "edit", old="only.example", domain="edited.example")
        is True
    )
    assert adblock.save_name_action("allow", "delete", domain="existing.example") is True
    assert target.read_text(encoding="utf-8") == "# keep\nlegacy line\nedited.example\n"
    assert adblock.save_name_action("allow", "delete", domain="existing.example") is False
    with pytest.raises(ValueError, match="not found"):
        adblock.save_name_action("allow", "edit", old="missing.example", domain="new.example")


def test_save_name_action_normalizes_unicode_domains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    _patch_name_action(monkeypatch)
    from ezui.core import adblock

    folder = tmp_path / "etc" / "adblock"
    folder.mkdir(parents=True)
    for domain in ["Bücher.Example", "例子.测试", "example.com.", "xn--zca.example"]:
        assert adblock.save_name_action("allow", "add", domain=domain) is True
    saved = [
        line.strip()
        for line in (folder / "adblock.allowlist").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert saved == [
        "xn--bcher-kva.example",
        "xn--fsqu00a.xn--0zwm56d",
        "example.com",
        "xn--zca.example",
    ]
    with pytest.raises(ValueError):
        adblock.save_name_action("allow", "add", domain="例子..测试")
    with pytest.raises(ValueError):
        adblock.save_name_action("allow", "add", domain="bad\u2028domain.example")
    with pytest.raises(ValueError):
        adblock.save_name_action("allow", "add", domain="example.com\n")


def test_save_global_flag_changes_only_requested_flag(monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    from ezui.core import adblock

    state = {"global": {".type": "global", "adb_safesearch": "1", "adb_nftforce": "0"}}
    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr(
        "ezui.core.uci.set_option",
        lambda _config, _section, option, value: state["global"].__setitem__(option, value),
    )
    monkeypatch.setattr("ezui.core.uci.commit", lambda _config: None)
    monkeypatch.setattr(adblock, "_mutation_guard", nullcontext)
    registers = []
    monkeypatch.setattr(adblock, "_register_restart", lambda: registers.append("restart") or True)

    assert adblock.save_global_flag("nftforce", True) is True
    assert state["global"] == {".type": "global", "adb_safesearch": "1", "adb_nftforce": "1"}
    assert registers == ["restart"]
    assert adblock.save_global_flag("nftforce", True) is False
    assert registers == ["restart"]
    with pytest.raises(ValueError):
        adblock.save_global_flag("unknown", True)


def test_sync_wan_target_updates_trigger_and_report_interface(monkeypatch: pytest.MonkeyPatch):
    from contextlib import nullcontext

    from ezui.core import adblock

    monkeypatch.setattr("ezui.core.network.ports.physical", lambda: ["eth1"])
    state = {"global": {".type": "global", "adb_trigger": "", "adb_repiface": "eth0"}}
    calls: list[tuple] = []

    def set_option(config, section, option, value):
        calls.append((config, section, option, value))
        state["global"][option] = value

    monkeypatch.setattr("ezui.core.uci.show", lambda _config: state)
    monkeypatch.setattr("ezui.core.uci.transaction", lambda _configs: nullcontext())
    monkeypatch.setattr("ezui.core.uci.set_option", set_option)
    monkeypatch.setattr("ezui.core.uci.commit", lambda config: calls.append(("commit", config)))

    network = {"wan": {"device": "eth1"}}
    assert adblock.sync_wan_target(network) is True
    assert calls == [
        ("adblock", "global", "adb_trigger", "wan"),
        ("adblock", "global", "adb_repiface", "eth1"),
        ("commit", "adblock"),
    ]

    calls.clear()
    assert adblock.sync_wan_target(network) is False
    assert calls == []


def test_wan_repiface_uses_physical_port_class(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import adblock

    monkeypatch.setattr("ezui.core.network.ports.physical", lambda: ["lan1"])
    network = {
        "wan": {".type": "interface", "device": "br-wan"},
        "br-wan": {".type": "device", "type": "bridge", "name": "br-wan", "ports": ["lan1"]},
    }
    assert adblock.wan_repiface(network) == "lan1"


def test_wan_repiface_handles_unbound_wan(monkeypatch: pytest.MonkeyPatch):
    from ezui.core import adblock

    monkeypatch.setattr("ezui.core.network.ports.physical", lambda: ["lan1"])
    assert adblock.wan_repiface({"wan": {".type": "interface", "proto": "dhcp"}}) == ""


def test_feed_selection_change_invalidates_only_affected_cached_lists(
    tmp_path, monkeypatch: pytest.MonkeyPatch, caplog
):
    import logging
    from contextlib import nullcontext

    from ezui.core import adblock

    monkeypatch.setenv("EZUI_ROOT", str(tmp_path))
    backup = tmp_path / "tmp/adblock-backup"
    backup.mkdir(parents=True)
    for source in ("hagezi", "adguard"):
        (backup / f"adb_list.{source}.gz").write_bytes(b"cached")
    state = {
        "global": {
            ".type": "adblock",
            "adb_feed": ["hagezi", "adguard"],
            "adb_hag_feed": ["wildcard/light-onlydomains.txt"],
        }
    }
    monkeypatch.setattr(adblock.uci, "transaction", lambda _configs: nullcontext())
    monkeypatch.setattr(adblock.uci, "show", lambda _config: {"global": dict(state["global"])})

    def set_option(_config, _section, option, value):
        state["global"][option] = value

    monkeypatch.setattr(adblock.uci, "set_option", set_option)
    monkeypatch.setattr(adblock.uci, "commit", lambda _config: None)
    selected = {}

    def to_uci(_active):
        return list(selected["top"]), dict(selected["cats"])

    monkeypatch.setattr(adblock.feeds, "ui_ids_to_uci", to_uci)
    monkeypatch.setattr(adblock.feeds, "active_ui_ids", lambda _global: ["old"])
    monkeypatch.setattr(adblock, "_load_feeds_json_keys", lambda: {"hagezi-pro", "adguard"})
    caplog.set_level(logging.INFO, logger="ezui.core.adblock")

    selected.update(
        top=["hagezi", "adguard"], cats={"adb_hag_feed": ["wildcard/pro-onlydomains.txt"]}
    )
    assert adblock._set_feeds(["hagezi-pro", "adguard"]) is True
    assert not (backup / "adb_list.hagezi.gz").exists()
    assert (backup / "adb_list.adguard.gz").exists()
    message = " ".join(record.getMessage() for record in caplog.records)
    assert "config saved: adblock feed selection: ['old'] -> ['hagezi-pro', 'adguard']" in message
    assert "invalidated cached lists: hagezi" in message

    caplog.clear()
    selected.update(top=["hagezi"], cats={"adb_hag_feed": ["wildcard/pro-onlydomains.txt"]})
    assert adblock._set_feeds(["hagezi-pro"]) is True
    assert not (backup / "adb_list.adguard.gz").exists()
    message = " ".join(record.getMessage() for record in caplog.records)
    assert "invalidated cached lists: adguard" in message

    caplog.clear()
    (backup / "adb_list.hagezi.gz").write_bytes(b"cached")
    selected.update(top=["hagezi"], cats={"adb_hag_feed": ["wildcard/pro-onlydomains.txt"]})
    assert adblock._set_feeds(["hagezi-pro"]) is False
    assert (backup / "adb_list.hagezi.gz").read_bytes() == b"cached"
    assert not caplog.records
