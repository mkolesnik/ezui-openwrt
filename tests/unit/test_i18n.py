import json
import re
from pathlib import Path

from ezui import i18n

ROOT = Path(__file__).resolve().parents[2]


def _json(name: str):
    return json.loads((ROOT / "ezui" / "static" / "i18n" / name).read_text(encoding="utf-8"))


def test_supported_languages_are_english_and_russian():
    assert i18n.SUPPORTED == ("en", "ru")


def test_catalogs_have_identical_keys_and_placeholders():
    en = i18n.catalog("en")
    ru = i18n.catalog("ru")
    assert set(en) == set(ru)
    assert all(isinstance(value, str) and value for value in ru.values())
    for key, value in en.items():
        assert set(i18n._PLACEHOLDER.findall(value)) == set(i18n._PLACEHOLDER.findall(ru[key])), key


def test_intents_cover_every_key():
    keys = {row["key"] for row in _json("intents.json")}
    assert keys == set(i18n.catalog("en"))


def test_russian_copy_has_no_em_or_en_dashes():
    for value in i18n.catalog("ru").values():
        assert "\u2014" not in value
        assert "\u2013" not in value


def test_duplicate_english_values_share_one_russian_translation():
    en = i18n.catalog("en")
    ru = i18n.catalog("ru")
    groups: dict[str, list[str]] = {}
    for key, value in en.items():
        groups.setdefault(value, []).append(key)
    for value, keys in groups.items():
        assert len({ru[key] for key in keys}) == 1, value


def test_safe_firewall_help_escapes_bracket_tokens():
    keys = (
        "firewall.rules_wan_help_2",
        "firewall.rules_wan_help_3",
        "firewall.rules_net_help_2",
        "firewall.rules_net_help_3",
        "firewall.global_rules_help_2",
    )
    for lang in i18n.SUPPORTED:
        catalog = i18n.catalog(lang)
        for key in keys:
            value = catalog[key]
            remainder = re.sub(r"</?b>|<br\s*/?>", "", value)
            assert "<" not in remainder, (lang, key, value)
            assert ">" not in remainder, (lang, key, value)
            assert "&lt;" in value and "&gt;" in value, (lang, key, value)


def test_language_resolution_prefers_cookie_then_accept_language():
    assert i18n.resolve_lang("ru", "en-US") == "ru"
    assert i18n.resolve_lang(None, "ru-RU,ru;q=0.9,en;q=0.8") == "ru"
    assert i18n.resolve_lang(None, "en;q=0.5,ru;q=0.9") == "ru"
    assert i18n.resolve_lang(None, "ru;q=0,en") == "en"
    assert i18n.resolve_lang("fr", "en-US") == "en"
    assert i18n.resolve_lang(None, None) == "en"


def test_translation_and_fallback():
    assert i18n.t("ru", "nav.dashboard") == "Обзор"
    assert i18n.t("ru", "missing.key") == "missing.key"
    assert i18n.t("../en", "nav.dashboard") == "Dashboard"
    assert i18n.catalog("../en") == {}
    assert i18n.fill("Hello {name}", {"name": "Мир"}) == "Hello Мир"
    assert i18n.fill("Hello {name}") == "Hello {name}"
    assert i18n.fill("Hello {name}", None) == "Hello {name}"
    assert i18n.fill("Hello {name}", {"name": None}) == "Hello {name}"


def test_message_translation_preserves_unknown_text_and_body():
    assert i18n.message("ru", "Dashboard") == "Обзор"
    assert i18n.message("ru", "Untranslated message") == "Untranslated message"
    assert i18n.message("ru", "Dashboard\n\nbody") == "Обзор\n\nbody"
    assert (
        i18n.message("ru", "Click Delete again to remove printer")
        == "Нажмите «Удалить» ещё раз, чтобы удалить printer"
    )
