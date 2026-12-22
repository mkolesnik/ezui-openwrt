"""JSON-backed UI translations shared by server templates and browser code."""

from __future__ import annotations

import json
import re
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

SUPPORTED = ("en", "ru")
_CATALOG_DIR = Path(__file__).resolve().parent / "static" / "i18n"
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_language: ContextVar[str] = ContextVar("ezui_language", default="en")


def current_lang() -> str:
    return _language.get()


def set_lang(lang: str):
    return _language.set(lang if lang in SUPPORTED else "en")


def reset_lang(token) -> None:
    _language.reset(token)


@lru_cache
def catalog(lang: str) -> dict[str, str]:
    selected = normalize_lang(lang)
    if selected is None:
        return {}
    path = _CATALOG_DIR / f"{selected}.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def normalize_lang(value: str | None) -> str | None:
    if not value:
        return None
    base = str(value).replace("_", "-").split("-", 1)[0].lower()
    return base if base in SUPPORTED else None


def resolve_lang(cookie: str | None, accept_language: str | None) -> str:
    selected = normalize_lang(cookie)
    if selected:
        return selected
    candidates: list[tuple[float, int, str]] = []
    for index, part in enumerate(str(accept_language or "").split(",")):
        pieces = part.split(";")
        selected = normalize_lang(pieces[0].strip())
        if not selected:
            continue
        quality = 1.0
        for parameter in pieces[1:]:
            key, _, value = parameter.strip().partition("=")
            if key.lower() != "q":
                continue
            try:
                quality = float(value)
            except ValueError:
                quality = 0.0
        if quality > 0:
            candidates.append((-quality, index, selected))
    return min(candidates)[2] if candidates else "en"


def fill(template: str, params: dict | None = None) -> str:
    params = params or {}

    def replace(match: re.Match[str]) -> str:
        value = params.get(match.group(1), match.group(0))
        return match.group(0) if value is None else str(value)

    return _PLACEHOLDER.sub(replace, str(template))


def t(lang: str, key: str, **params) -> str:
    value = catalog(lang).get(str(key)) or catalog("en").get(str(key)) or str(key)
    return fill(value, params)


@lru_cache
def _english_keys() -> dict[str, str]:
    return {value: key for key, value in catalog("en").items()}


@lru_cache
def _templates() -> list[tuple[re.Pattern[str], str]]:
    templates = []
    for key, value in catalog("en").items():
        if "{" not in value:
            continue
        parts = _PLACEHOLDER.split(value)
        pattern = "".join(
            re.escape(part) if index % 2 == 0 else r"([\s\S]+?)" for index, part in enumerate(parts)
        )
        templates.append((re.compile(f"^{pattern}$"), key))
    return templates


def _translate_known(lang: str, value: str) -> str | None:
    key = _english_keys().get(value)
    if key:
        return t(lang, key)
    for pattern, key in _templates():
        match = pattern.match(value)
        if match:
            names = _PLACEHOLDER.findall(catalog("en")[key])
            return t(lang, key, **dict(zip(names, match.groups(), strict=False)))
    return None


def message(lang: str, text: str) -> str:
    """Translate a stable English UI message, preserving unknown text."""
    value = str(text or "")
    translated = _translate_known(lang, value)
    if translated is not None:
        return translated
    title, separator, body = value.partition("\n\n")
    if separator:
        translated = _translate_known(lang, title)
        if translated is not None:
            return translated + separator + body
    return value
