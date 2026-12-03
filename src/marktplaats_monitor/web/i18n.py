"""The dashboard in the reader's language: which language a request gets, and how to say
prices, distances and times in it.

The language is, in order: the one picked in Settings, a `?lang=` on the address (the setup
wizard's switcher, before anything is saved), then the browser's Accept-Language, then
Dutch. Templates call `t("web.key")` and the filters below without naming the language:
`install` binds them to the `lang` every page is rendered with.

Money arrives in whole cents and leaves as text only here, written the way each language
writes it: "€ 1.250" in Dutch, "€1,250" in English, "1 250 €" in French.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, tzinfo
from typing import Any, Final

from fastapi import Request
from jinja2 import Environment, pass_context
from jinja2.runtime import Context

from marktplaats_monitor.i18n import (
    DEFAULT_LANGUAGE,
    LANGUAGE_NAMES,
    LANGUAGES,
    Language,
    catalog,
    normalise,
    t,
)
from marktplaats_monitor.marktplaats.models import PriceType

# Strings the page scripts need, sent once per page in a JSON block (never in a script).
JS_PREFIX: Final = "web.js."

_NBSP: Final = "\u00a0"
_NARROW_NBSP: Final = "\u202f"
_KM: Final = 1000
_WHOLE_KM_FROM: Final = 10
_JUST_NOW_S: Final = 45
_HOUR_MIN: Final = 60
_DAY_H: Final = 24


def pick(setting: str | None, query: str | None, accept: str | None) -> Language:
    """The language for one request. A setting wins; an unknown code is skipped, not obeyed."""
    for chosen in (setting, query):
        if chosen and chosen.strip().lower() in LANGUAGES:
            return normalise(chosen)
    return normalise(accept)


def for_request(request: Request, setting: str | None) -> Language:
    """The language for this request, given the saved setting (None until one is picked)."""
    return pick(setting, request.query_params.get("lang"), request.headers.get("accept-language"))


def tn(key: str, n: int, language: Language, /, **values: object) -> str:
    """A counted phrase: `<key>.one` for exactly one, `<key>.other` for the rest, with `{n}`."""
    form = "one" if n == 1 else "other"
    return t(f"{key}.{form}", language, n=number(n, language), **values)


def number(n: int, language: Language) -> str:
    """A whole number with the language's thousands separator: 1.250, 1,250, 1 250."""
    text = f"{n:,}"
    if language == "nl":
        return text.replace(",", ".")
    if language == "fr":
        return text.replace(",", _NARROW_NBSP)
    return text


def money(cents: int, language: Language) -> str:
    """An amount in euros. Whole euros drop the cents ("€ 275"); others keep two ("€ 12,50")."""
    euros, rest = divmod(abs(cents), 100)
    amount = number(euros, language)
    if rest:
        mark = "." if language == "en" else ","
        amount = f"{amount}{mark}{rest:02d}"
    sign = "-" if cents < 0 else ""
    if language == "fr":
        return f"{sign}{amount}{_NBSP}€"
    if language == "en":
        return f"{sign}€{amount}"
    return f"{sign}€{_NBSP}{amount}"


# How Marktplaats words a price that is not a plain amount. The asking price of a "Bieden
# vanaf" listing is its minimum, so that one still shows money.
_PRICE_WORDS: Final[dict[str, str]] = {
    "FAST_BID": "web.price.bid",
    "FREE": "web.price.free",
    "SEE_DESCRIPTION": "web.price.see_description",
    "NOTK": "web.price.notk",
    "ON_REQUEST": "web.price.on_request",
    "EXCHANGE": "web.price.exchange",
    "RESERVED": "web.price.reserved",
}


def amount_input(cents: int | None, language: Language) -> str:
    """An amount as it goes back into a form field: "275", "12,50" (no euro sign)."""
    if cents is None:
        return ""
    euros, rest = divmod(cents, 100)
    if not rest:
        return str(euros)
    return f"{euros}{'.' if language == 'en' else ','}{rest:02d}"


def price(price_type: PriceType | str, cents: int | None, language: Language) -> str:
    """A listing's price as Marktplaats shows it: "€ 275", "Bieden vanaf € 200", "Gratis"."""
    if price_type == "MIN_BID" and cents:
        return t("web.price.min_bid", language, amount=money(cents, language))
    word = _PRICE_WORDS.get(price_type)
    if word:
        return t(word, language)
    if cents is None:
        return t("web.price.see_description", language)
    return money(cents, language)


def distance(metres: int, language: Language) -> str:
    """How far away: "800 m", "2,5 km", "14 km". Tenths only where they still mean something."""
    if metres < _KM:
        return f"{max(round(metres, -2), 100)}{_NBSP}m"
    km = metres / _KM
    if km < _WHOLE_KM_FROM:
        text = f"{km:.1f}".rstrip("0").rstrip(".")
        if language != "en":
            text = text.replace(".", ",")
        return f"{text}{_NBSP}km"
    return f"{number(round(km), language)}{_NBSP}km"


def ago(seconds: int, language: Language) -> str:
    """How long ago, in the shortest words that are still true: "zojuist", "3 min geleden"."""
    if seconds < _JUST_NOW_S:
        return t("web.time.just_now", language)
    minutes = round(seconds / 60)
    if minutes < _HOUR_MIN:
        return t("web.time.minutes_ago", language, n=minutes)
    hours = round(seconds / 3600)
    if hours < _DAY_H:
        return t("web.time.hours_ago", language, n=hours)
    return tn("web.time.days_ago", round(seconds / 86400), language)


def when(timestamp: int, language: Language, zone: tzinfo, now: int | None = None) -> str:
    """The moment a listing was found, as Marktplaats dates its rows: "Vandaag 14:02",
    "Gisteren 09:10", "3 dec 14:02"."""
    moment = datetime.fromtimestamp(timestamp, UTC).astimezone(zone)
    today = datetime.fromtimestamp(now if now is not None else time.time(), UTC).astimezone(zone)
    clock = moment.strftime("%H:%M")
    days = (today.date() - moment.date()).days
    if days == 0:
        return t("web.time.today_at", language, time=clock)
    if days == 1:
        return t("web.time.yesterday_at", language, time=clock)
    month = t(f"web.month.{moment.month}", language)
    return t("web.time.date_at", language, day=moment.day, month=month, time=clock)


def day_month(timestamp: int, language: Language, zone: tzinfo) -> str:
    """A calendar day that reads well inside a sentence: "3 dec 2026", never "Vandaag"."""
    moment = datetime.fromtimestamp(timestamp, UTC).astimezone(zone)
    return f"{moment.day} {t(f'web.month.{moment.month}', language)} {moment.year}"


def js_strings(language: Language) -> dict[str, str]:
    """Every `web.js.*` string, keyed without the prefix, for the page scripts."""
    merged = {k: v for k, v in catalog("en").items() if k.startswith(JS_PREFIX)}
    merged.update({k: v for k, v in catalog(language).items() if k.startswith(JS_PREFIX)})
    return {key.removeprefix(JS_PREFIX): text for key, text in merged.items()}


def _lang(context: Context) -> Language:
    value = context.get("lang")
    return value if value in LANGUAGES else DEFAULT_LANGUAGE


def install(env: Environment) -> None:
    """Give templates `t`, `tn` and the formatting filters, bound to the page's `lang`."""

    @pass_context
    def t_(context: Context, key: str, /, **values: Any) -> str:
        return t(key, _lang(context), **values)

    @pass_context
    def tn_(context: Context, key: str, n: int, /, **values: Any) -> str:
        return tn(key, n, _lang(context), **values)

    @pass_context
    def money_(context: Context, cents: int) -> str:
        return money(cents, _lang(context))

    @pass_context
    def price_(context: Context, cents: int | None, price_type: str = "FIXED") -> str:
        return price(price_type, cents, _lang(context))

    @pass_context
    def amount_(context: Context, cents: int | None) -> str:
        return amount_input(cents, _lang(context))

    @pass_context
    def km_(context: Context, metres: int) -> str:
        return distance(metres, _lang(context))

    @pass_context
    def num_(context: Context, n: int) -> str:
        return number(n, _lang(context))

    @pass_context
    def ago_(context: Context, seconds: int) -> str:
        return ago(seconds, _lang(context))

    @pass_context
    def js_strings_(context: Context) -> dict[str, str]:
        return js_strings(_lang(context))

    env.globals.update(
        t=t_,
        tn=tn_,
        js_strings=js_strings_,
        languages=LANGUAGE_NAMES,
        default_lang=DEFAULT_LANGUAGE,
    )
    env.filters.update(money=money_, amount=amount_, price=price_, km=km_, num=num_, ago=ago_)
