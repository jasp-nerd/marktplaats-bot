"""Turning stored records into what the templates show.

Every page's template documents the context it takes; the shapes several pages share
(a search's line, one listing row, a search's colour) are built here, once.
"""

from __future__ import annotations

import zlib
from datetime import tzinfo
from typing import Any, Final

from marktplaats_monitor.db.models import FeedItem, Search
from marktplaats_monitor.db.searches import PALETTE
from marktplaats_monitor.engine import watchdog
from marktplaats_monitor.engine.health import SearchHealth
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats import taxonomy
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.web import i18n

SITE_LABELS: Final[dict[SiteKey, str]] = {
    "nl": "marktplaats.nl",
    "be-nl": "2dehands.be",
    "be-fr": "2ememain.be",
}
SITES: Final[list[tuple[SiteKey, str]]] = list(SITE_LABELS.items())
# The distances Marktplaats itself offers, in km.
RADII: Final = [3, 5, 10, 15, 25, 50, 75]

# The dashboard has seven search colours (CSS classes sc-1 to sc-7); the database keeps a
# colour as #RRGGBB so alerts can use it too. The first seven of the database's palette are
# the dashboard's seven, in order.
COLORS: Final = PALETTE[:7]

# Engine health in the words the dashboard's status pills use.
_STATUS: Final[dict[str, str]] = {
    "ok": "watching",
    "starting": "watching",
    "quiet": "quiet",
    "paused": "paused",
    "failing": "stuck",
    "backing_off": "stuck",
}
_REFUSALS: Final = frozenset({"blocked", "rate_limited"})
_AI_DECISIONS: Final = frozenset({"alert", "maybe", "skip"})


def site_label(site: SiteKey) -> str:
    return SITE_LABELS[site]


def duration(seconds: int, language: Language) -> str:
    """'25 minuten', 'ongeveer 3 uur'."""
    return watchdog.duration(seconds, language)


def color_slot(color: str | None) -> int:
    """A stored colour as one of the dashboard's seven (1-7). Any other colour, from the
    command line or an older version, gets a slot that stays the same for it."""
    if color is None:
        return 1
    upper = color.upper()
    if upper in PALETTE:
        return PALETTE.index(upper) % len(COLORS) + 1
    return zlib.crc32(upper.encode()) % len(COLORS) + 1


def color_hex(slot: int | str | None) -> str | None:
    """The colour to store for a slot the editor posted (1-7), or None to pick one."""
    try:
        number = int(slot or 0)
    except ValueError:
        return None
    return COLORS[number - 1] if 1 <= number <= len(COLORS) else None


def status(health: SearchHealth, *, alive: bool = True) -> str:
    """watching | quiet | stuck | stale | paused | blocked, for macros.status."""
    if health.search.paused:
        return "paused"
    if not alive:
        return "stale"
    if health.state.last_error_kind in _REFUSALS:
        return "blocked"
    return _STATUS[health.status]


def chip(search: Search) -> dict[str, Any]:
    return {"id": search.id, "name": search.name, "color": color_slot(search.color)}


def search_line(
    health: SearchHealth, language: Language, *, finds_today: int = 0, alive: bool = True
) -> dict[str, Any]:
    """A search as Vondsten and Status list it."""
    return {
        **chip(health.search),
        "status": status(health, alive=alive),
        "finds_today": finds_today,
        "why": health.describe(language),
    }


def summary(search: Search, language: Language) -> str:
    """What a search asks, in one line: "racefiets · Racefietsen · tot € 300 · 25 km van
    1012AB"."""
    spec, filters = search.spec, search.filters
    parts: list[str] = []
    category = next(
        (
            found
            for category_id in (*spec.l2_category_ids[:1], spec.l1_category_id)
            if category_id is not None and (found := taxonomy.category(spec.site, category_id))
        ),
        None,
    )
    if spec.query:
        parts.append(spec.query)
    if category is not None:
        parts.append(category.short_name)
    if not parts:
        parts.append(
            t("web.summary.seller" if spec.seller_ids else "web.summary.everything", language)
        )
    low, high = filters.min_price_cents, filters.max_price_cents
    for raw in spec.ranges:
        key, _, ends = raw.partition(":")
        if key == "PriceCents":
            start, _, end = ends.partition(":")
            low = low if low is not None else (int(start) if start.isdigit() else None)
            high = high if high is not None else (int(end) if end.isdigit() else None)
    if low is not None and high is not None:
        parts.append(
            t(
                "web.summary.between",
                language,
                low=i18n.money(low, language),
                high=i18n.money(high, language),
            )
        )
    elif high is not None:
        parts.append(t("web.summary.up_to", language, amount=i18n.money(high, language)))
    elif low is not None:
        parts.append(t("web.summary.from", language, amount=i18n.money(low, language)))
    if spec.postcode and spec.distance_m:
        parts.append(
            t(
                "web.summary.near",
                language,
                distance=i18n.distance(spec.distance_m, language),
                postcode=spec.postcode,
            )
        )
    return " · ".join(parts)


def ai_view(decision: str | None, *, pending: bool = False) -> dict[str, Any] | None:
    """The AI part of a listing row, or None when nobody asked."""
    if decision is None and not pending:
        return None
    return {
        "decision": decision if decision in _AI_DECISIONS else None,
        "pending": pending and decision is None,
        "summary": None,
        "fair_low_cents": None,
        "fair_high_cents": None,
        # What "Waarom?" opens: the wish's requirements checked ({text, status: met, unmet
        # or unknown}), the reasons, red flags and the question to ask.
        "requirements": [],
        "reasons": [],
        "red_flags": [],
        "ask_seller": None,
    }


def item(
    entry: FeedItem,
    language: Language,
    zone: tzinfo,
    *,
    now: int,
    deal_badges: bool = True,
    ai: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One listing row (macros.listing)."""
    listing = entry.listing
    deal = entry.deal_pct if deal_badges else None
    return {
        "id": listing.dedup_key,
        "item_id": listing.item_id,
        "url": listing.url,
        "title": listing.title,
        "description": listing.description,
        "photo": listing.photo_url,
        "photo_count": len(listing.photo_urls),
        "price_cents": listing.price_cents,
        "price_type": listing.price_type,
        "old_price_cents": None,
        "when": i18n.when(entry.first_seen_at, language, zone, now),
        "found_at": str(entry.first_seen_at),
        "distance_m": entry.distance_m if entry.distance_m is not None else listing.distance_m,
        "city": listing.city,
        "condition": listing.condition,
        "delivery": listing.delivery,
        "seller_id": listing.seller_id,
        "seller_name": listing.seller_name,
        "seller_business": listing.seller_business,
        "promoted": listing.promoted,
        "deal_pct": deal if deal is not None and deal > 0 else None,
        "saved": "saved" in entry.marks,
        "is_new": "seen" not in entry.marks,
        "search": {
            "id": entry.search_id,
            "name": entry.search_name or "",
            "color": color_slot(entry.search_color),
        },
        "ai": ai if ai is not None else ai_view(entry.ai_decision),
    }
