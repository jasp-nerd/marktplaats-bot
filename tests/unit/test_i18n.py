"""The three catalogs stay in step, and lookups never crash a page or an alert."""

from __future__ import annotations

import re
import string
from importlib import resources

import pytest

from marktplaats_monitor.i18n import LANGUAGES, Language, catalog, normalise, t


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def test_every_language_has_every_key() -> None:
    keys = {language: set(catalog(language)) for language in LANGUAGES}
    for language in LANGUAGES:
        assert keys[language] == keys["nl"], f"{language}.json differs from nl.json"


def test_translations_use_the_same_placeholders() -> None:
    for key, text in catalog("nl").items():
        for language in ("en", "fr"):
            assert placeholders(catalog(language)[key]) == placeholders(text), (language, key)


def test_keys_are_dotted_lowercase_names() -> None:
    for key in catalog("nl"):
        assert re.fullmatch(r"[a-z0-9_]+(\.[a-z0-9_]+)+", key), key


def test_every_language_has_the_same_files() -> None:
    root = resources.files("marktplaats_monitor.i18n")
    names = {
        lang: sorted(e.name for e in root.joinpath(lang).iterdir() if e.name.endswith(".json"))
        for lang in LANGUAGES
    }
    assert names["en"] == names["nl"] == names["fr"]


@pytest.mark.parametrize("key", ["web.searches.add", "wizard.search.link"])
@pytest.mark.parametrize("language", LANGUAGES)
def test_asking_for_a_link_names_every_site(key: str, language: Language) -> None:
    for site in ("Marktplaats", "2dehands", "2ememain"):
        assert site in t(key, language), (language, key, site)


def test_missing_key_falls_back_to_the_key() -> None:
    assert t("no.such.key", "fr") == "no.such.key"


def test_missing_placeholder_value_keeps_the_text() -> None:
    assert t("app.name", "nl", unused=1) == "marktplaats-monitor"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "nl"),
        ("", "nl"),
        ("fr-BE,fr;q=0.9,en;q=0.8", "fr"),
        ("en_GB", "en"),
        ("de-DE,de;q=0.9,en;q=0.5", "en"),
        ("de-DE", "nl"),
    ],
)
def test_normalise(header: str | None, expected: str) -> None:
    assert normalise(header) == expected
