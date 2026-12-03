"""Every dashboard page renders in every language, with every word translated.

The pages come from tests/web_preview.py, which gives each template the context its header
comment documents. A template that starts using a variable nobody gives it, a key missing
from a catalog, or an inline script or style (the Content-Security-Policy forbids them)
fails here instead of on someone's screen.
"""

from __future__ import annotations

import json
import re

import pytest

from marktplaats_monitor.i18n import LANGUAGES, Language
from marktplaats_monitor.web.templating import STATIC_DIR
from tests import web_preview

WEB = STATIC_DIR.parent
CATALOGS = WEB.parent / "i18n"


@pytest.fixture(scope="module", params=LANGUAGES)
def pages(request: pytest.FixtureRequest) -> dict[str, str]:
    language: Language = request.param
    return {name: web_preview.render(name, language) for name in web_preview.PAGES}


def test_every_page_renders_without_a_leaked_key(pages: dict[str, str]) -> None:
    for name, html in pages.items():
        leaked = re.findall(r"(?<![\w./-])(?:web|wizard)\.[a-z_]+\.[a-z0-9_.]+", html)
        assert not leaked, f"{name}: untranslated {sorted(set(leaked))[:5]}"


def test_pages_have_no_inline_script_or_style(pages: dict[str, str]) -> None:
    for name, html in pages.items():
        assert not re.search(r"\sstyle=", html), f"{name} has a style attribute"
        assert not re.search(r"\son[a-z]+=", html), f"{name} has an inline event handler"
        for attrs in re.findall(r"<script\b([^>]*)>", html):
            assert "src=" in attrs or 'type="application/json"' in attrs, (
                f"{name} has an inline script"
            )


def test_every_key_the_templates_and_scripts_use_exists() -> None:
    catalog: dict[str, str] = {}
    for file in (CATALOGS / "en").glob("*.json"):
        catalog.update(json.loads(file.read_text("utf-8")))
    missing: set[str] = set()
    for file in (WEB / "templates").rglob("*.html"):
        text = file.read_text("utf-8")
        for key in re.findall(r"\bt\(\s*[\"']([a-z0-9_.]+)[\"']", text):
            if key not in catalog and not key.endswith((".", "_")):
                missing.add(key)
        for key in re.findall(r"\btn\(\s*[\"']([a-z0-9_.]+)[\"']", text):
            missing.update(k for k in (f"{key}.one", f"{key}.other") if k not in catalog)
    for file in (WEB / "static" / "js").rglob("*.js"):
        text = file.read_text("utf-8")
        for key in re.findall(r"\bstr\(\"([a-z0-9_.]+)\"", text):
            if f"web.js.{key}" not in catalog:
                missing.add(f"web.js.{key}")
        for key in re.findall(r"\bstrn\(\"([a-z0-9_.]+)\"", text):
            missing.update(
                k for k in (f"web.js.{key}.one", f"web.js.{key}.other") if k not in catalog
            )
    assert not missing, sorted(missing)
