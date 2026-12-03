"""Deciding whether one listing is worth telling someone about.

A pure function of the listing, what its page said (if it was read), the search's filters
and a little context (the blocklist, the search's typical price, the time). No I/O, so every
rule is tested on its own and the dry run (`marktplaats-monitor check`) judges exactly as a
live check would.

The checks run cheapest first. Two of them need the listing's own page (the seller's
account age, and whether anyone has bid yet), which costs a request; `judge` says so with
`needs_detail` instead of guessing, and the caller asks again with the page.

Every "no" carries a reason code and its values, because a search that stays quiet should
be able to say why, in the reader's language (`describe`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from marktplaats_monitor import i18n
from marktplaats_monitor.db.models import Market, market_of
from marktplaats_monitor.deals import deal_percent
from marktplaats_monitor.engine.filters import TextRules
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail
from marktplaats_monitor.rules import PRICED_TYPES, SearchFilters

Reason = Literal[
    "blocked_seller",
    "wanted",
    "business",
    "promoted",
    "reserved",
    "no_photos",
    "price_type",
    "excluded_word",
    "missing_word",
    "regex",
    "over_budget",
    "under_minimum",
    "too_far",
    "gone",
    "has_bids",
    "young_account",
    "not_a_deal",
    "muted",
    "quiet_hours",
    "ai_skip",
]

_DAY_S = 86_400


@dataclass(frozen=True, slots=True)
class Verdict:
    send: bool
    reason: Reason | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    # Everything cheap passed, and a filter needs the listing's own page to decide.
    needs_detail: bool = False


SEND = Verdict(send=True)
NEEDS_DETAIL = Verdict(send=False, needs_detail=True)


def skip(reason: Reason, **params: Any) -> Verdict:
    return Verdict(send=False, reason=reason, params=params)


@dataclass(frozen=True, slots=True)
class Context:
    """What judging needs beyond the listing and the filters."""

    now: datetime
    blocked: frozenset[tuple[Market, int]] = frozenset()
    typical_price_cents: int | None = None


def judge(
    listing: Listing,
    filters: SearchFilters,
    context: Context,
    *,
    detail: ListingDetail | None = None,
    words: TextRules | None = None,
) -> Verdict:
    """Send or skip, and why. Pass `words` when judging many listings for one search."""
    rules = words or TextRules(filters)
    verdict = (
        _origin(listing, filters, context)
        or _shape(listing, filters)
        or _words(listing, rules)
        or _price(listing, filters)
        or _distance(listing, filters)
    )
    if verdict is not None:
        return verdict
    if filters.needs_detail or detail is not None:
        if detail is None:
            return NEEDS_DETAIL
        if (verdict := _from_page(detail, filters, context)) is not None:
            return verdict
    return _deal(listing, filters, context) or SEND


def _origin(listing: Listing, filters: SearchFilters, context: Context) -> Verdict | None:
    if listing.seller_id is not None and (market_of(listing.site), listing.seller_id) in (
        context.blocked
    ):
        return skip("blocked_seller", seller=listing.seller_name or str(listing.seller_id))
    # "Gezocht" ads are filed with the offers and are never what an alert is for.
    if filters.skip_wanted and listing.is_wanted:
        return skip("wanted")
    if filters.skip_business and listing.seller_business:
        return skip("business", seller=listing.seller_name or "")
    if filters.skip_promoted and listing.promoted:
        return skip("promoted")
    return None


def _shape(listing: Listing, filters: SearchFilters) -> Verdict | None:
    if filters.skip_reserved and (listing.reserved or listing.price_type == "RESERVED"):
        return skip("reserved")
    if filters.require_photos and not listing.photo_urls:
        return skip("no_photos")
    if filters.price_types and listing.price_type not in filters.price_types:
        return skip("price_type", price_type=listing.price_type)
    return None


def _words(listing: Listing, rules: TextRules) -> Verdict | None:
    miss = rules.check(listing)
    if miss is None:
        return None
    if miss.reason == "regex":
        return skip("regex", pattern=miss.word)
    return skip(
        "excluded_word" if miss.reason == "excluded_word" else "missing_word", word=miss.word
    )


def _price(listing: Listing, filters: SearchFilters) -> Verdict | None:
    """The price limits, on what the listing asks.

    A listing without an amount to compare ("Bieden" without a minimum, "n.o.t.k.", a swap)
    passes: a filter that cannot be judged lets the listing through, and the price type
    filter is how someone says they do not want those. Free counts as zero.
    """
    if filters.min_price_cents is None and filters.max_price_cents is None:
        return None
    if listing.price_type not in PRICED_TYPES:
        return None
    price = 0 if listing.price_type == "FREE" else listing.price_cents
    if price is None:
        return None
    if filters.max_price_cents is not None and price > filters.max_price_cents:
        return skip("over_budget", price_cents=price, limit_cents=filters.max_price_cents)
    if filters.min_price_cents is not None and price < filters.min_price_cents:
        return skip("under_minimum", price_cents=price, limit_cents=filters.min_price_cents)
    return None


def _distance(listing: Listing, filters: SearchFilters) -> Verdict | None:
    if filters.max_distance_m is None or listing.distance_m is None or listing.distance_m < 0:
        return None
    if listing.distance_m > filters.max_distance_m:
        return skip("too_far", distance_m=listing.distance_m, limit_m=filters.max_distance_m)
    return None


def _from_page(detail: ListingDetail, filters: SearchFilters, context: Context) -> Verdict | None:
    if detail.status == "gone":
        return skip("gone")
    if filters.skip_with_bids and detail.bid_count > 0:
        return skip("has_bids", bids=detail.bid_count)
    if filters.seller_min_age_days is not None and detail.seller_since is not None:
        days = int((context.now - detail.seller_since).total_seconds() // _DAY_S)
        if days < filters.seller_min_age_days:
            return skip("young_account", days=max(days, 0), min_days=filters.seller_min_age_days)
    return None


def _deal(listing: Listing, filters: SearchFilters, context: Context) -> Verdict | None:
    """For deals-only searches: far enough under what this search usually sees?"""
    if filters.deal_only_pct is None:
        return None
    pct = deal_percent(listing.price_cents, context.typical_price_cents)
    if pct is None or listing.price_type not in ("FIXED", "MIN_BID"):
        return skip("not_a_deal", want=filters.deal_only_pct)
    if pct < filters.deal_only_pct:
        return skip(
            "not_a_deal",
            pct=pct,
            typical_cents=context.typical_price_cents,
            want=filters.deal_only_pct,
        )
    return None


# --- Saying why, in the reader's language --------------------------------------------


def euros(cents: int, language: i18n.Language) -> str:
    """'€ 12,50' (nl), '€12.50' (en), '12,50 €' (fr). Whole euros drop the cents."""
    whole, rest = divmod(abs(cents), 100)
    sign = "-" if cents < 0 else ""
    if language == "en":
        amount = f"{whole:,}" + (f".{rest:02d}" if rest else "")
        return f"{sign}€{amount}"
    grouped = f"{whole:,}".replace(",", "." if language == "nl" else " ")
    amount = grouped + (f",{rest:02d}" if rest else ",-" if language == "nl" else "")
    return f"{sign}€ {amount}" if language == "nl" else f"{sign}{amount} €"


def describe(reason: str, params: Mapping[str, Any], language: i18n.Language = "nl") -> str:
    """One sentence saying why a listing was not sent, from its stored reason and values."""
    values: dict[str, Any] = dict(params)
    for key in ("price_cents", "limit_cents", "typical_cents"):
        if isinstance(values.get(key), int):
            values[key.removesuffix("_cents")] = euros(values[key], language)
    for key in ("distance_m", "limit_m"):
        if isinstance(values.get(key), int):
            values[key.removesuffix("_m") + "_km"] = f"{values[key] / 1000:.1f}".rstrip("0").rstrip(
                "."
            )
    if reason == "not_a_deal" and "pct" not in values:
        return i18n.t("skip.not_a_deal.no_history", language, **values)
    return i18n.t(f"skip.{reason}", language, **values)
