"""What our requests look like on the wire.

Marktplaats answered every client the same way when measured (December 2026): a bare
`python-httpx` user agent got the same 200s as Chrome. A browser's user agent and the
site's own language still cost nothing and keep us from standing out should the firewall
ever start looking, so every request carries them. Nothing more: no rotating personas,
no client hints to keep consistent.
"""

from __future__ import annotations

from typing import Final

from marktplaats_monitor.marktplaats.models import SiteKey

USER_AGENT: Final = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"
)

# Each site in its own language; 2dehands and 2ememain are the same Belgian index shown in
# Dutch or French, and the language asked for decides the words in each listing row.
_LOCALE: Final[dict[SiteKey, str]] = {"nl": "nl-NL", "be-nl": "nl-BE", "be-fr": "fr-BE"}
_ACCEPT_LANGUAGE: Final[dict[SiteKey, str]] = {
    "nl": "nl-NL,nl;q=0.9,en;q=0.8",
    "be-nl": "nl-BE,nl;q=0.9,fr-BE;q=0.8,en;q=0.7",
    "be-fr": "fr-BE,fr;q=0.9,nl-BE;q=0.8,en;q=0.7",
}


def json_headers(site: SiteKey) -> dict[str, str]:
    """For the JSON endpoints the site's own pages call (search, seller profile)."""
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": _ACCEPT_LANGUAGE[site],
    }


def app_headers(site: SiteKey) -> dict[str, str]:
    """For the app's listing endpoint. `ecg-locale` picks the language of a Belgian listing."""
    headers = json_headers(site)
    headers["ecg-locale"] = _LOCALE[site]
    return headers


def page_headers(site: SiteKey) -> dict[str, str]:
    """For loading a page of the site itself, as a browser tab would."""
    return {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": _ACCEPT_LANGUAGE[site],
    }
