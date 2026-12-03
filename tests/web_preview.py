"""Every dashboard page rendered with made-up data, without the app or a database.

The templates document the context each route must give them; this module gives them that
context by hand. tests/unit/test_web_templates.py renders every page here in every language,
so a renamed variable or a missing translation fails a test instead of a page.

Run `uv run python -m tests.web_preview <folder>` to write the pages as HTML files (with
the static files linked next to them) and look at them in a browser:
`python -m http.server -d <folder>` then open http://localhost:8000/nl/index.html.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from jinja2 import Undefined
from jinja2.utils import missing

from marktplaats_monitor.i18n import LANGUAGES, Language
from marktplaats_monitor.web.templating import STATIC_DIR, TEMPLATES

Context = dict[str, Any]


class _Strict(Undefined):
    """A page that uses a context variable nobody gave it fails here. A missing key in a
    given dict ({{ form.x }}) stays empty, the way the templates rely on."""

    def _fail_if_top_level(self) -> None:
        if self._undefined_obj is missing:
            self._fail_with_undefined_error()

    def __str__(self) -> str:
        self._fail_if_top_level()
        return ""

    def __bool__(self) -> bool:
        self._fail_if_top_level()
        return False

    def __iter__(self) -> Any:
        self._fail_if_top_level()
        return iter(())


TEMPLATES.env.undefined = _Strict
TEMPLATES.env.globals.setdefault(
    "support_links",
    lambda place: {
        k: f"https://example.org/{k}?from={place}"
        for k in ("kofi", "sponsors", "star", "issue", "website")
    },
)


def _request(path: str) -> SimpleNamespace:
    return SimpleNamespace(url=SimpleNamespace(path=path), query_params={})


def shell(**overrides: Any) -> Context:
    """What core.shell gives every page, for a healthy app with three searches."""
    app: Context = {
        "version": "2.0.0",
        "searches_active": 3,
        "searches_total": 4,
        "next_check_s": 3,
        "tick": 0.4,
        "alive": True,
        "blocked": None,
        "new_version": None,
        "theme": "system",
        "auth": False,
        "exposed": False,
        "guess_timezone": False,
    }
    app.update(overrides)
    return app


SEARCHES: list[Context] = [
    {
        "id": 1,
        "name": "Racefiets 58 cm",
        "color": 1,
        "status": "watching",
        "finds_today": 6,
        "why": "Kijkt elke 5 seconden. Laatste vondst 4 min geleden.",
    },
    {
        "id": 2,
        "name": "Bakfiets",
        "color": 2,
        "status": "watching",
        "finds_today": 2,
        "why": "Kijkt elke 5 seconden.",
    },
    {
        "id": 3,
        "name": "PS5 tot € 300",
        "color": 3,
        "status": "quiet",
        "finds_today": 0,
        "why": "Al 3 dagen niets nieuws. Misschien te streng?",
    },
    {
        "id": 4,
        "name": "Fauteuil vintage",
        "color": 4,
        "status": "paused",
        "finds_today": 0,
        "why": "Op pauze sinds gisteren.",
    },
]


def _demo(name: str) -> str:
    return f"/static/img/demo/{name}.webp"


ITEMS: list[Context] = [
    {
        "id": 101,
        "item_id": "m2210001",
        "url": "https://www.marktplaats.nl/v/m2210001",
        "title": "Gazelle racefiets 58 cm, Shimano 105, net onderhouden",
        "description": "Mooie racefiets, framemaat 58. Shimano 105 groep, nieuwe ketting en "
        "banden. Ophalen in Utrecht, proefrit kan.",
        "photo": _demo("racefiets"),
        "photo_count": 6,
        "price_cents": 27500,
        "price_type": "FIXED",
        "old_price_cents": 32500,
        "when": "Vandaag 14:02",
        "found_at": "2026-12-03T14:02:00+01:00",
        "distance_m": 4200,
        "city": "Utrecht",
        "condition": "Gebruikt",
        "delivery": "Ophalen",
        "seller_id": 11,
        "seller_name": "Fietsen Frans",
        "seller_business": False,
        "promoted": False,
        "deal_pct": 18,
        "saved": True,
        "is_new": True,
        "search": SEARCHES[0],
        "ai": {
            "decision": "alert",
            "pending": False,
            "summary": "58 cm past bij 1,80 m, 105-groep zoals gevraagd, prijs aan de lage kant.",
            "fair_low_cents": 25000,
            "fair_high_cents": 35000,
            "requirements": [
                {"text": "Framemaat 55 tot 58", "status": "met"},
                {"text": "Maximaal € 300", "status": "met"},
                {"text": "Geen damesfiets", "status": "met"},
                {"text": "Recent onderhouden", "status": "unknown"},
            ],
            "reasons": ["Shimano 105, zoals je het liefst wilt."],
            "red_flags": [],
            "ask_seller": "Wanneer is hij voor het laatst onderhouden?",
        },
    },
    {
        "id": 102,
        "item_id": "m2210002",
        "url": "https://www.marktplaats.nl/v/m2210002",
        "title": "Bakfiets met huif, 3 versnellingen",
        "description": "Weinig gebruikt, regenhoes en bankje voor twee kinderen.",
        "photo": _demo("bakfiets"),
        "photo_count": 4,
        "price_cents": 125000,
        "price_type": "MIN_BID",
        "old_price_cents": None,
        "when": "Vandaag 13:48",
        "found_at": "2026-12-03T13:48:00+01:00",
        "distance_m": 12800,
        "city": "Amersfoort",
        "condition": "Zo goed als nieuw",
        "delivery": "Ophalen of Verzenden",
        "seller_id": 12,
        "seller_name": "Bakfietsenhuis",
        "seller_business": True,
        "promoted": True,
        "deal_pct": None,
        "saved": False,
        "is_new": False,
        "search": SEARCHES[1],
        "ai": {
            "decision": None,
            "pending": True,
            "summary": None,
            "fair_low_cents": None,
            "fair_high_cents": None,
            "requirements": [],
            "reasons": [],
            "red_flags": [],
            "ask_seller": None,
        },
    },
    {
        "id": 103,
        "item_id": "m2210003",
        "url": "https://www.marktplaats.nl/v/m2210003",
        "title": "PlayStation 5 met twee controllers",
        "description": "Disc-versie, doos en bon aanwezig.",
        "photo": _demo("console"),
        "photo_count": 3,
        "price_cents": None,
        "price_type": "FAST_BID",
        "old_price_cents": None,
        "when": "Gisteren 21:15",
        "found_at": "2026-12-02T21:15:00+01:00",
        "distance_m": None,
        "city": "Rotterdam",
        "condition": "Gebruikt",
        "delivery": "Verzenden",
        "seller_id": 13,
        "seller_name": "S.",
        "seller_business": False,
        "promoted": False,
        "deal_pct": None,
        "saved": False,
        "is_new": False,
        "search": SEARCHES[2],
        "ai": {
            "decision": "maybe",
            "pending": False,
            "summary": "Geen prijs, alleen bieden. Vraag of de bon op naam staat.",
            "fair_low_cents": 30000,
            "fair_high_cents": 38000,
            "requirements": [{"text": "Met twee controllers", "status": "met"}],
            "reasons": [],
            "red_flags": ["Geen prijs genoemd"],
            "ask_seller": None,
        },
    },
    {
        "id": 104,
        "item_id": "m2210004",
        "url": "https://www.marktplaats.nl/v/m2210004",
        "title": "Vintage fauteuil, groen fluweel",
        "description": None,
        "photo": _demo("fauteuil"),
        "photo_count": 1,
        "price_cents": 0,
        "price_type": "FREE",
        "old_price_cents": None,
        "when": "1 dec 09:30",
        "found_at": "2026-12-01T09:30:00+01:00",
        "distance_m": 800,
        "city": "Utrecht",
        "condition": None,
        "delivery": "Ophalen",
        "seller_id": None,
        "seller_name": None,
        "seller_business": False,
        "promoted": False,
        "deal_pct": None,
        "saved": False,
        "is_new": False,
        "search": SEARCHES[3],
        "ai": None,
    },
]


def feed(**overrides: Any) -> Context:
    page: Context = {
        "nav": "home",
        "searches": SEARCHES,
        "items": ITEMS,
        "empty": False,
        "view": "list",
        "show": "all",
        "search_filter": "",
        "sort": "newest",
        "min_cents": None,
        "max_cents": None,
        "price_errors": None,
        "filtered": False,
        "found_total": 1284,
        "found_today": 8,
        "has_hidden": True,
        "latest_seq": 104,
        "more": "103",
        "no_destinations": False,
        "last_check_s": 12,
        "waiting": 0,
        "q": None,
        "show_support": False,
    }
    page.update(overrides)
    return page


PREVIEW: Context = {
    "count_text": "37 te koop nu",
    "line": "nieuwste 4 min geleden",
    "items": [
        {"title": ITEMS[0]["title"], "price": "€ 275", "photo": ITEMS[0]["photo"], "when": "4 min"},
        {
            "title": ITEMS[1]["title"],
            "price": "€ 1.250",
            "photo": ITEMS[1]["photo"],
            "when": "1 uur",
        },
    ],
    "removed": ["12 van bedrijven", "3 gereserveerd"],
    "backtest": 5,
    "backtest_about": False,
    "error": None,
}


def _ob(step: int, **page: Any) -> Context:
    page.update(step=step, errors=page.get("errors"))
    return page


def _channels(**overrides: Any) -> Context:
    page: Context = {
        "kind": "telegram",
        "errors": None,
        "discord_saved": False,
        "apprise_saved": False,
        "telegram": {
            "configured": False,
            "bot": None,
            "paired": False,
            "chat": None,
            "dest_id": None,
            "rejected": None,
        },
        "ntfy": {
            "topic": "mm-7f3a9c2e",
            "server": "https://ntfy.sh",
            "subscribe_url": "ntfy://ntfy.sh/mm-7f3a9c2e",
        },
    }
    page.update(overrides)
    return page


def _ai(**overrides: Any) -> Context:
    page: Context = {
        "ai": {"connected": False, "preset": None, "label": None, "model": None, "key_hint": None},
        "detected": {"codex": True, "ollama": ["llama3.2", "qwen2.5"], "lmstudio": None},
        "key_presets": [
            {
                "id": "openrouter",
                "label": "OpenRouter",
                "key_url": "https://openrouter.ai/keys",
                "default_model": "google/gemini-2.5-flash",
            },
            {
                "id": "openai",
                "label": "OpenAI",
                "key_url": "https://platform.openai.com/api-keys",
                "default_model": "gpt-5-mini",
            },
        ],
        "openrouter_url": "/ai/openrouter/start?next=/welcome/ai",
        "command_example": "llm -m gpt-5-mini",
        "form": None,
        "errors": None,
    }
    page.update(overrides)
    return page


SITES = [("nl", "marktplaats.nl"), ("be-nl", "2dehands.be"), ("be-fr", "2ememain.be")]
RADII = [3, 5, 10, 15, 25, 50, 75]


def _search_form(**overrides: Any) -> Context:
    form: Context = {
        "name": "Racefiets 58 cm",
        "url": "",
        "site": "nl",
        "query": "racefiets 58",
        "l1_category_id": 445,
        "l2_category_id": 447,
        "postcode": "3511AB",
        "distance_km": 25,
        "attr_ids": {11},
        "include_terms": "shimano, 105",
        "include_scope": "title",
        "exclude_terms": "kapot, onderdelen",
        "exclude_scope": "title_description",
        "regex": "",
        "min_price_cents": 10000,
        "max_price_cents": 40000,
        "price_types": ["FIXED", "MIN_BID"],
        "skip_business": True,
        "skip_promoted": True,
        "skip_reserved": True,
        "skip_wanted": True,
        "require_photos": False,
        "skip_with_bids": False,
        "seller_min_age_days": None,
        "deal_only_pct": None,
        "interval_s": 5,
        "quiet_start": "23:00",
        "quiet_end": "07:00",
        "quiet_mode": "hold",
        "color": 1,
        "tags": "fiets",
        "notes": "",
        "ai_wish": "Framemaat 58, liefst Shimano 105.",
        "ai_mode": "annotate",
        "ai_photos": True,
        "route_all": False,
        "dest_ids": {1},
        "filled_from": "",
        "describe": "",
    }
    form.update(overrides)
    return form


def editor(**overrides: Any) -> Context:
    page: Context = {
        "nav": "searches",
        "search": {"id": 1, "name": "Racefiets 58 cm"},
        "form": _search_form(),
        "errors": None,
        "sites": SITES,
        "radii": RADII,
        "intervals": [2, 5, 10, 30, 60, 300],
        "categories": [
            {"id": 445, "name": "Fietsen en Brommers"},
            {"id": 1744, "name": "Spelcomputers en Games"},
        ],
        "subcategories": [{"id": 447, "name": "Racefietsen"}, {"id": 448, "name": "Bakfietsen"}],
        "facets": [
            {
                "key": "frame",
                "label": "Framemaat",
                "values": [
                    {"id": 11, "label": "57 cm of meer", "count": 412},
                    {"id": 12, "label": "53 tot 56 cm", "count": 380},
                ],
            }
        ],
        "price_type_choices": [
            "FIXED",
            "MIN_BID",
            "FAST_BID",
            "SEE_DESCRIPTION",
            "FREE",
            "EXCHANGE",
            "NOTK",
        ],
        "destinations": [
            {"id": 1, "kind": "telegram", "name": "Telegram"},
            {"id": 2, "kind": "discord", "name": "Discord #fietsen"},
        ],
        "preview": PREVIEW,
        "planned": False,
    }
    page.update(overrides)
    return page


def _row(search: Context, **more: Any) -> Context:
    row = dict(search)
    row.update(
        summary="racefiets · tot € 300 · 25 km van 3511",
        site_label="marktplaats.nl",
        interval_s=5,
        paused=search["status"] == "paused",
        muted_until=None,
        sends_to="Telegram",
        thumbs=[ITEMS[0]["photo"], ITEMS[1]["photo"]],
        ai=True,
    )
    row.update(more)
    return row


def searches_page() -> Context:
    rows = [_row(s) for s in SEARCHES]
    rows[2]["muted_until"] = "tot 15:30"
    rows[3]["thumbs"] = []
    return {"nav": "searches", "searches": rows}


def detail(tab: str = "finds") -> Context:
    s = _row(
        SEARCHES[0],
        source_url="https://www.marktplaats.nl/q/racefiets/",
        ai_mode="annotate",
        ai_wish="Framemaat 58.",
        rss_url="/rss/1?k=abc",
    )
    return {
        "nav": "searches",
        "s": s,
        "tab": tab,
        "numbers": {
            "today": 6,
            "yesterday": 9,
            "week": 41,
            "typical_price_cents": 32500,
            "sent_pct": 100,
        },
        "days": [
            {"label": d, "count": c}
            for d, c in zip(
                ["ma", "di", "wo", "do", "vr", "za", "zo"] * 2,
                [4, 7, 3, 9, 5, 12, 8, 6, 4, 0, 7, 10, 9, 6],
                strict=True,
            )
        ],
        "items": ITEMS[:2],
        "rejections": [
            {
                "when": "14:01",
                "title": "Racefiets 52 cm dames",
                "url": "https://www.marktplaats.nl/v/m1",
                "reason": "Bevat een uitgesloten woord: dames",
                "price_cents": 18000,
                "price_type": "FIXED",
            },
            {
                "when": "13:40",
                "title": "Fietsenwinkel: 40 racefietsen op voorraad",
                "url": "https://www.marktplaats.nl/v/m2",
                "reason": "Van een bedrijf",
                "price_cents": None,
                "price_type": "SEE_DESCRIPTION",
            },
        ],
        "reason_counts": [("Van een bedrijf", 31), ("Boven je maximumprijs", 12)],
        "timeline": [
            {
                "when": "Vandaag 14:02",
                "text": "Advertentie gevonden en verstuurd naar Telegram.",
                "kind": "ok",
            },
            {"when": "Vandaag 03:10", "text": "Marktplaats remde 2 minuten af.", "kind": "warn"},
        ],
        "quiet_morning": "Tot morgen 08:00",
    }


def alerts(**overrides: Any) -> Context:
    page = _channels()
    page.update(
        nav="alerts",
        quiet_until=None,
        quiet_morning="Tot morgen 08:00",
        destinations=[
            {
                "id": 1,
                "kind": "telegram",
                "name": "Telegram",
                "target": "@rein_bot in Rein-chat",
                "active": True,
                "paused_until": None,
                "problem": None,
                "last_ok": "2 min geleden",
                "routes": "Alle zoekopdrachten",
                "silent": False,
                "notify_status": True,
            },
            {
                "id": 2,
                "kind": "discord",
                "name": "Discord #fietsen",
                "target": "Discord-webhook ...4f2a",
                "active": True,
                "paused_until": None,
                "problem": "Discord kent deze webhook niet meer. Maak een nieuwe en plak hem hier.",
                "last_ok": "gisteren",
                "routes": "Racefiets 58 cm",
                "silent": True,
                "notify_status": False,
            },
            {
                "id": 3,
                "kind": "ntfy",
                "name": "Telefoon",
                "target": "ntfy.sh/mm-7f3a...",
                "active": True,
                "paused_until": "tot 15:30",
                "problem": None,
                "last_ok": None,
                "routes": "Bakfiets",
                "silent": False,
                "notify_status": False,
            },
        ],
        unsent=[
            {
                "when": "gisteren 21:15",
                "title": "PlayStation 5 met twee controllers",
                "place": "Discord #fietsen",
                "reason": "Discord zei: webhook onbekend.",
            }
        ],
    )
    page.update(overrides)
    return page


def watchlist(tab: str = "listings", **overrides: Any) -> Context:
    page: Context = {
        "nav": "watchlist",
        "tab": tab,
        "errors": None,
        "listings": [
            {
                "id": 1,
                "title": ITEMS[0]["title"],
                "url": ITEMS[0]["url"],
                "photo": ITEMS[0]["photo"],
                "price_cents": 27500,
                "price_type": "FIXED",
                "first_price_cents": 32500,
                "status": "active",
                "checked": "4 min geleden",
                "since": "1 dec",
            },
            {
                "id": 2,
                "title": ITEMS[3]["title"],
                "url": ITEMS[3]["url"],
                "photo": None,
                "price_cents": None,
                "price_type": "SEE_DESCRIPTION",
                "first_price_cents": None,
                "status": "reserved",
                "checked": "1 uur geleden",
                "since": "28 nov",
            },
        ],
        "sellers": [
            {
                "id": 11,
                "name": "Fietsen Frans",
                "url": "https://www.marktplaats.nl/u/11",
                "site_label": "marktplaats.nl",
                "checked": "6 min geleden",
                "new_today": 2,
            }
        ],
    }
    page.update(overrides)
    return page


def status(ok: bool = True) -> Context:
    checks = [
        {
            "key": "market",
            "state": "ok",
            "title": "Marktplaats",
            "text": "Antwoordt snel.",
            "when": "3 s geleden",
        },
        {
            "key": "delivery",
            "state": "ok" if ok else "bad",
            "title": "Meldingen",
            "text": "Alles komt aan." if ok else "Discord weigert de webhook.",
            "when": "2 min geleden",
        },
        {"key": "errors", "state": "ok", "title": "Fouten", "text": "Geen.", "when": None},
        {
            "key": "ai",
            "state": "ok" if ok else "warn",
            "title": "AI-oordeel",
            "text": "Werkt." if ok else "Dagbudget bijna op.",
            "when": None,
        },
    ]
    return {
        "nav": "status",
        "ok": ok,
        "checks": checks,
        "headline": "Alles werkt. De laatste check was 3 s geleden."
        if ok
        else "Meldingen naar Discord komen niet aan.",
        "sites": [
            {"key": "nl", "label": "marktplaats.nl", "state": "ok", "text": "0,4 s"},
            {
                "key": "be-nl",
                "label": "2dehands.be",
                "state": "ok" if ok else "warn",
                "text": "0,6 s" if ok else "Remt af, nog 2 min",
            },
        ],
        "searches": SEARCHES,
        "budget": {"used_per_s": "1,2", "limit_per_s": 3, "text": "1,2 van 3 per seconde"},
        "days": 7,
        "totals": {"found": 412, "sent": 398, "delivered_pct": 99, "today": 8},
        "per_day": [
            {"label": d, "count": c}
            for d, c in zip(
                ["ma", "di", "wo", "do", "vr", "za", "zo"],
                [40, 72, 31, 95, 50, 64, 60],
                strict=True,
            )
        ],
        "per_place": [
            {"name": "Telegram", "kind": "telegram", "sent": 398, "failed": 0},
            {"name": "Discord #fietsen", "kind": "discord", "sent": 120, "failed": 4},
        ],
    }


def settings(**overrides: Any) -> Context:
    page = _ai(
        ai={
            "connected": True,
            "preset": "openrouter",
            "label": "OpenRouter",
            "model": "google/gemini-2.5-flash",
            "key_hint": "sk-or-...a1f2",
        }
    )
    page.update(
        nav="settings",
        prefs={
            "language": "nl",
            "theme": "system",
            "timezone": "Europe/Amsterdam",
            "deal_badges": True,
            "update_check": True,
            "auto_update": False,
            "telemetry": True,
            "healthcheck_url": None,
            "request_budget": "4",
            "ai_daily_budget_cents": 50,
        },
        locked={"request_budget": "MARKTPLAATS_MONITOR_MAX_REQUESTS_PER_S"},
        timezones=["Europe/Amsterdam", "Europe/Brussels", "UTC"],
        ai_spent_today="Vandaag: $ 0.12.",
        access={
            "password": True,
            "phone": True,
            "container": False,
            "from_env": False,
            "host_from_env": False,
        },
        phone=["http://192.168.1.20:8686", "http://rein.local:8686"],
        listen_error=None,
        password_min=10,
        suggested_password="k7qm-4tzr-p9xe",  # gitleaks:allow (made up)
        machine={"login": True, "keep_awake": False},
        update={
            "version": "2.1.0",
            "notes": "https://github.com/x/y/releases",
            "can_upgrade": True,
            "restarts": True,
            "command": "uv tool upgrade marktplaats-monitor",
            "hint": "",
            "status": {"phase": "idle", "message": None, "boot": None},
        },
        version="2.0.0",
        blocked=[
            {
                "seller_id": 9,
                "market": "nl",
                "name": "Fietsen Outlet BV",
                "site_label": "marktplaats.nl",
                "since": "2 dec",
            }
        ],
        data_dir="~/Library/Application Support/marktplaats-monitor",
        can_stop=True,
        can_auto_update=True,
    )
    page.update(overrides)
    return page


SAMPLE = {
    "kind": "telegram",
    "name": "Rein",
    "photos": [ITEMS[0]["photo"]],
    "lines": [],
    "html": "<b>€ 275</b> Gazelle racefiets 58 cm<br>Utrecht · 4,2 km",
    "buttons": [["Openen", "Bewaren"]],
}
DISCORD_SAMPLE = {
    "kind": "discord",
    "name": "Rein",
    "photos": [ITEMS[0]["photo"]],
    "lines": [
        {"html": "<b>Gazelle racefiets 58 cm</b>", "small": False},
        {"html": "€ 275 · Utrecht", "small": True},
    ],
    "html": "",
    "buttons": [],
}

# name -> (template, context). The name is the file the preview writes.
PAGES: dict[str, tuple[str, Callable[[], Context]]] = {
    "index": ("index.html", feed),
    "index-grid": ("index.html", lambda: feed(view="grid")),
    "index-support": (
        "index.html",
        lambda: feed(show_support=True, filtered=True, min_cents=10000),
    ),
    "index-empty": ("index.html", lambda: feed(items=[], empty=True, no_destinations=True)),
    "index-none": ("index.html", lambda: feed(searches=[], items=[], empty=True)),
    "index-blocked": (
        "index.html",
        lambda: feed(
            app=shell(
                blocked={"site": "marktplaats.nl", "searches": 3, "for": "10 min", "long": True}
            )
        ),
    ),
    "index-update": ("index.html", lambda: feed(app=shell(new_version=settings()["update"]))),
    "welcome-hello": ("welcome-hello.html", lambda: _ob(1)),
    "welcome-alerts": ("welcome-alerts.html", lambda: _ob(2, **_channels())),
    "welcome-alerts-pair": (
        "welcome-alerts.html",
        lambda: _ob(
            2,
            **_channels(
                telegram={
                    "configured": True,
                    "bot": "@rein_bot",
                    "paired": False,
                    "chat": None,
                    "dest_id": 1,
                    "rejected": None,
                }
            ),
        ),
    ),
    "welcome-alerts-paired": (
        "welcome-alerts.html",
        lambda: _ob(
            2,
            **_channels(
                telegram={
                    "configured": True,
                    "bot": "@rein_bot",
                    "paired": True,
                    "chat": "Rein-chat",
                    "dest_id": 1,
                    "rejected": None,
                }
            ),
        ),
    ),
    "welcome-alerts-discord": (
        "welcome-alerts.html",
        lambda: _ob(
            2, **_channels(kind="discord", errors={"discord_url": "Dit is geen Discord-webhook."})
        ),
    ),
    "welcome-search": (
        "welcome-search.html",
        lambda: _ob(
            3,
            mode="link",
            form={
                "url": "",
                "query": "",
                "postcode": "",
                "distance_km": None,
                "max_price_cents": None,
                "site": "nl",
            },
            sites=SITES,
            radii=RADII,
            preview=None,
        ),
    ),
    "welcome-search-words": (
        "welcome-search.html",
        lambda: _ob(
            3,
            mode="words",
            form={
                "url": "",
                "query": "racefiets 58",
                "postcode": "3511AB",
                "distance_km": 25,
                "max_price_cents": 30000,
                "site": "nl",
            },
            sites=SITES,
            radii=RADII,
            preview=PREVIEW,
        ),
    ),
    "welcome-ai": ("welcome-ai.html", lambda: _ob(4, wish="", **_ai())),
    "welcome-ai-error": (
        "welcome-ai.html",
        lambda: _ob(
            4,
            wish="Framemaat 58",
            **_ai(
                form={"preset": "key", "key_preset": "openai", "model": "", "command": ""},
                errors={"api_key": "OpenAI kent deze sleutel niet."},
                detected={"codex": False, "ollama": None, "lmstudio": None},
            ),
        ),
    ),
    "welcome-test": (
        "welcome-test.html",
        lambda: _ob(5, dest={"kind": "telegram", "name": "Telegram"}, sent=False),
    ),
    "welcome-test-sent": (
        "welcome-test.html",
        lambda: _ob(5, dest={"kind": "discord", "name": "Discord"}, sent=True),
    ),
    "welcome-test-browser": ("welcome-test.html", lambda: _ob(5, dest=None, sent=False)),
    "welcome-ready": (
        "welcome-ready.html",
        lambda: _ob(
            6,
            summary={"search": "Racefiets 58 cm", "place": "Telegram", "ai": "OpenRouter"},
            machine={"login": True, "keep_awake": False},
            telemetry=True,
            telegram_bot="@rein_bot",
        ),
    ),
    "search-new": (
        "search-edit.html",
        lambda: editor(
            search=None,
            form=_search_form(
                name="", query="", l1_category_id=None, l2_category_id=None, attr_ids=set()
            ),
            subcategories=[],
            facets=[],
            preview=None,
        ),
    ),
    "search-new-planned": (
        "search-edit.html",
        lambda: editor(
            search=None,
            planned=True,
            form=_search_form(name="", describe="Racefiets voor 1,80 m, max € 300"),
        ),
    ),
    "search-edit": ("search-edit.html", editor),
    "search-edit-errors": (
        "search-edit.html",
        lambda: editor(
            ai_on=False,
            errors={
                "min_price_cents": "De minimumprijs is hoger dan de maximumprijs.",
                "include_terms": "Te veel woorden.",
            },
        ),
    ),
    "searches": ("searches.html", searches_page),
    "searches-none": ("searches.html", lambda: {"nav": "searches", "searches": []}),
    "search-detail": ("search-detail.html", detail),
    "search-detail-skipped": ("search-detail.html", lambda: detail("skipped")),
    "search-detail-health": ("search-detail.html", lambda: detail("health")),
    "alerts": ("alerts.html", alerts),
    "alerts-quiet": ("alerts.html", lambda: alerts(quiet_until="tot morgen 08:00", unsent=[])),
    "alerts-none": ("alerts.html", lambda: alerts(destinations=[], unsent=[])),
    "watchlist": ("watchlist.html", watchlist),
    "watchlist-sellers": ("watchlist.html", lambda: watchlist("sellers")),
    "watchlist-none": ("watchlist.html", lambda: watchlist(listings=[], sellers=[])),
    "status": ("status.html", status),
    "status-worried": ("status.html", lambda: status(ok=False)),
    "settings": ("settings.html", settings),
    "settings-plain": (
        "settings.html",
        lambda: settings(
            ai={"connected": False, "preset": None, "label": None, "model": None, "key_hint": None},
            access={
                "password": False,
                "phone": False,
                "container": True,
                "from_env": False,
                "host_from_env": False,
            },
            locked={"request_budget": "MARKTPLAATS_MONITOR_MAX_REQUESTS_PER_S"},
            can_stop=False,
            phone=[],
            update=None,
            blocked=[],
            ai_spent_today=None,
            machine={"login": None, "keep_awake": None},
        ),
    ),
    "login": (
        "login.html",
        lambda: {"next": "/", "error": None, "from_env": False, "container": False},
    ),
    "login-error": (
        "login.html",
        lambda: {
            "next": "/",
            "error": "Dat wachtwoord klopt niet.",
            "from_env": True,
            "container": True,
        },
    ),
    "error": (
        "error.html",
        lambda: {
            "title": "Niet gevonden",
            "message": "Deze zoekopdracht bestaat niet meer.",
            "no_way_back": False,
        },
    ),
    "stopped": (
        "stopped.html",
        lambda: {"how_to_start": "Open marktplaats-monitor weer vanuit je Programma's-map."},
    ),
    "offline": (
        "offline.html",
        lambda: {"how_to_start": "Open marktplaats-monitor weer vanuit je Programma's-map."},
    ),
    "card": ("partials/card.html", lambda: {"it": ITEMS[0]}),
    "sample-telegram": ("partials/sample_alert.html", lambda: {"a": SAMPLE}),
    "sample-discord": ("partials/sample_alert.html", lambda: {"a": DISCORD_SAMPLE}),
}


def render(name: str, language: Language) -> str:
    template, context = PAGES[name]
    page = context()
    page.setdefault("app", shell())
    page.setdefault("request", _request("/" + name))
    page.setdefault("flash", None)
    page.setdefault("ai_on", True)
    page["lang"] = language
    return TEMPLATES.get_template(template).render(page)


def main(folder: str) -> None:
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    static = out / "static"
    if not static.exists():
        static.symlink_to(STATIC_DIR)
    for language in LANGUAGES:
        (out / language).mkdir(exist_ok=True)
        for name in PAGES:
            (out / language / f"{name}.html").write_text(render(name, language), "utf-8")
    print(f"Wrote {len(PAGES) * len(LANGUAGES)} pages to {out}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "preview")
