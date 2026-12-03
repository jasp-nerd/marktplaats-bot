"""Every word a person reads, in Dutch, English and French.

Dutch is the first language: most people who use Marktplaats read Dutch, and the Belgian
2ememain site is French. English is the fallback for a key a catalog lacks, so a missing
translation shows readable text instead of a key.

Each language is a folder of flat JSON files (`nl/app.json`, `nl/alert.json`, `nl/web.json`
...), one per area of the app so parallel work never edits the same file. Keys are dotted
names such as `alert.price.free` and must be unique across a language's files. Values use `str.format` placeholders: `t("alert.found_after", "nl", s=6)`.
A test keeps the three catalogs in step, so adding a key means adding it everywhere.
"""

from __future__ import annotations

import json
from functools import cache
from importlib import resources
from typing import Final, Literal

Language = Literal["nl", "en", "fr"]
LANGUAGES: Final[tuple[Language, ...]] = ("nl", "en", "fr")
DEFAULT_LANGUAGE: Final[Language] = "nl"
FALLBACK_LANGUAGE: Final[Language] = "en"

# How each language names itself, for the language picker.
LANGUAGE_NAMES: Final[dict[Language, str]] = {"nl": "Nederlands", "en": "English", "fr": "Français"}


@cache
def catalog(language: Language) -> dict[str, str]:
    """One language's strings. Cached: the files ship inside the package and never change."""
    merged: dict[str, str] = {}
    folder = resources.files(__name__).joinpath(language)
    for entry in sorted(folder.iterdir(), key=lambda e: e.name):
        if not entry.name.endswith(".json"):
            continue
        data = json.loads(entry.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"i18n/{language}/{entry.name} must be a JSON object")
        for key, value in data.items():
            if key in merged:
                raise ValueError(f"i18n/{language}: key {key!r} is defined twice")
            merged[str(key)] = str(value)
    return merged


def normalise(value: str | None) -> Language:
    """A language code from a setting or an Accept-Language header, or the default.

    Accepts 'nl', 'nl-BE', 'fr_BE', 'en-GB;q=0.8' and full headers; the first supported
    language wins.
    """
    if not value:
        return DEFAULT_LANGUAGE
    for part in value.split(","):
        code = part.split(";")[0].strip().lower().replace("_", "-").split("-")[0]
        if code in LANGUAGES:
            return code
    return DEFAULT_LANGUAGE


def t(key: str, language: Language = DEFAULT_LANGUAGE, /, **values: object) -> str:
    """The text for `key` in `language`, with placeholders filled in.

    Falls back to English, then to the key itself, so a gap is visible but never crashes a
    page or an alert. A placeholder the caller forgot is left as `{name}` for the same reason.
    """
    text = catalog(language).get(key) or catalog(FALLBACK_LANGUAGE).get(key) or key
    if not values:
        return text
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        return text


__all__ = [
    "DEFAULT_LANGUAGE",
    "FALLBACK_LANGUAGE",
    "LANGUAGES",
    "LANGUAGE_NAMES",
    "Language",
    "catalog",
    "normalise",
    "t",
]
