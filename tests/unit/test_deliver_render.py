"""How an alert reads, decided once for every channel, in Dutch, English and French."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.deliver.render import (
    BRAND_COLOUR,
    DEAL_COLOUR,
    INK_COLOUR,
    ListingView,
    account_age,
    bundle,
    format_distance,
    format_money,
    parse_colour,
    price_text,
    view,
)
from marktplaats_monitor.i18n import Language
from marktplaats_monitor.marktplaats.models import ListingDetail, PriceType
from tests.unit.deliver_helpers import NOW, alert, listing

# --- Money and distance ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("cents", "language", "expected"),
    [
        (27500, "nl", "€\u00a0275"),
        (27500, "en", "€275"),
        (27500, "fr", "275\u00a0€"),
        (1250, "nl", "€\u00a012,50"),
        (1250, "en", "€12.50"),
        (125000, "nl", "€\u00a01.250"),
        (125000, "en", "€1,250"),
        (125000, "fr", "1\u202f250\u00a0€"),
        (5, "nl", "€\u00a00,05"),
    ],
)
def test_money_is_written_the_way_each_language_writes_it(
    cents: int, language: Language, expected: str
) -> None:
    assert format_money(cents, language) == expected


@pytest.mark.parametrize(
    ("metres", "language", "expected"),
    [
        (840, "nl", "840 m"),
        (4200, "nl", "4,2 km"),
        (4200, "en", "4.2 km"),
        (4000, "nl", "4 km"),
        (37400, "fr", "37 km"),
    ],
)
def test_distance_is_precise_nearby_and_rounded_further_away(
    metres: int, language: Language, expected: str
) -> None:
    assert format_distance(metres, language) == expected


# --- Price types ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("price_type", "cents", "nl", "en", "fr"),
    [
        ("FIXED", 27500, "€\u00a0275", "€275", "275\u00a0€"),
        ("MIN_BID", 5000, "Bieden vanaf €\u00a050", "Bids from €50", "Offre à partir de 50\u00a0€"),
        ("MIN_BID", None, "Bieden", "Make an offer", "Faire une offre"),
        ("FAST_BID", None, "Bieden", "Make an offer", "Faire une offre"),
        ("FREE", 0, "Gratis", "Free", "Gratuit"),
        ("SEE_DESCRIPTION", None, "Zie omschrijving", "See description", "Voir description"),
        ("NOTK", None, "n.o.t.k.", "Price negotiable", "\u00c0 convenir"),
        ("ON_REQUEST", None, "Op aanvraag", "On request", "Sur demande"),
        ("EXCHANGE", None, "Ruilen", "Swap", "Échange"),
        ("RESERVED", 27500, "Gereserveerd", "Reserved", "Réservé"),
        ("UNKNOWN", None, "Prijs onbekend", "Price unknown", "Prix inconnu"),
        ("UNKNOWN", 1999, "€\u00a019,99", "€19.99", "19,99\u00a0€"),
    ],
)
def test_each_price_type_reads_as_marktplaats_words_it(
    price_type: PriceType, cents: int | None, nl: str, en: str, fr: str
) -> None:
    worded = {lang: price_text(price_type, cents, lang) for lang in ("nl", "en", "fr")}
    assert worded == {"nl": nl, "en": en, "fr": fr}


def test_the_listing_page_price_wins_over_the_search_row() -> None:
    detail = ListingDetail(item_id="m1", site="nl", price_cents=25000, price_type="MIN_BID")
    assert view(alert(detail=detail)).price == "Bieden vanaf €\u00a0250"


def test_a_free_listing_never_gets_a_deal_badge() -> None:
    free = listing(price_type="FREE", price_cents=0)
    assert view(alert(item=free, deal_pct=100)).deal_badge is None


# --- Deals, drops and kinds -----------------------------------------------------------


def test_a_notably_cheap_listing_gets_the_badge_and_the_highlight() -> None:
    rendered = view(alert(deal_pct=32, typical_price_cents=40000))
    assert (rendered.deal_badge, rendered.tier, rendered.accent) == (
        "32% onder de gebruikelijke prijs",
        "deal",
        DEAL_COLOUR,
    )


def test_a_small_gap_is_not_called_a_deal() -> None:
    rendered = view(alert(deal_pct=8, search_color="#336699"))
    assert (rendered.deal_badge, rendered.accent) == (None, 0x336699)


def test_a_search_without_a_colour_gets_the_action_blue() -> None:
    assert view(alert()).accent == BRAND_COLOUR


def test_a_price_drop_shows_the_old_price_and_how_much_it_fell() -> None:
    rendered = view(alert(kind="price_drop", previous_price_cents=30000))
    assert (rendered.headline, rendered.previous_price, rendered.price) == (
        "Prijs 8% verlaagd",
        "€\u00a0300",
        "€\u00a0275",
    )


@pytest.mark.parametrize(
    ("kind", "headline", "available"),
    [
        ("reserved", "Gereserveerd", False),
        ("unreserved", "Weer beschikbaar", True),
        ("gone", "Niet meer te koop", False),
        ("seller_upload", "Nieuw van Sanne", True),
        ("listing", None, True),
        ("ai_update", None, True),
    ],
)
def test_each_event_says_why_it_exists(kind: str, headline: str | None, available: bool) -> None:
    rendered = view(alert(kind=kind))
    assert (rendered.headline, rendered.available) == (headline, available)


def test_a_listing_no_longer_for_sale_is_drawn_in_ink() -> None:
    assert view(alert(kind="gone", deal_pct=50)).accent == INK_COLOUR


# --- Facts ----------------------------------------------------------------------------


def test_place_reads_city_then_distance() -> None:
    assert view(alert()).place == "Utrecht · 4,2 km"


def test_a_search_without_postcode_has_no_distance() -> None:
    assert view(alert(item=listing(distance_m=None))).place == "Utrecht"


def test_seller_line_says_private_or_business_verified_and_account_age() -> None:
    since = datetime.fromtimestamp(NOW, tz=UTC) - timedelta(days=3 * 365 + 10)
    detail = ListingDetail(item_id="m1", site="nl", seller_since=since, seller_verified=True)
    rendered = view(alert(detail=detail, language="en"))
    assert rendered.seller == "Sanne · Private seller · Verified · Active 3 years"


def test_a_business_says_so() -> None:
    rendered = view(alert(item=listing(seller_business=True, seller_name="Fietsen Frans")))
    assert rendered.seller == "Fietsen Frans · Bedrijf"


@pytest.mark.parametrize(
    ("days", "language", "expected"),
    [
        (5, "nl", "Nieuw account"),
        (31, "nl", "1 maand actief"),
        (95, "nl", "3 maanden actief"),
        (400, "en", "Active 1 year"),
        (800, "fr", "Actif depuis 2 ans"),
    ],
)
def test_account_age_in_words(days: int, language: Language, expected: str) -> None:
    now = datetime(2026, 12, 3, tzinfo=UTC)
    assert account_age(now - timedelta(days=days), language, now=now) == expected


def test_promoted_sticker_and_wanted_ads_are_tagged() -> None:
    tagged = listing(promoted=True, opval_sticker="Moet nu weg", is_wanted=True)
    assert view(alert(item=tagged)).tags == ("Gezocht", "Topadvertentie", "“Moet nu weg”")


def test_bids_show_the_highest_and_how_many() -> None:
    detail = ListingDetail(
        item_id="m1",
        site="nl",
        price_type="MIN_BID",
        price_cents=5000,
        bid_count=3,
        highest_bid_cents=6200,
    )
    assert view(alert(detail=detail)).bids == "Hoogste bod €\u00a062 · 3 biedingen"


def test_found_after_placing_only_when_the_placement_time_is_known() -> None:
    assert view(alert(posted_at=NOW - 9)).speed == "Gevonden 9 s na plaatsen"
    assert view(alert()).speed is None


def test_a_catch_up_find_hours_later_does_not_claim_speed() -> None:
    assert view(alert(posted_at=NOW - 5 * 3600)).speed is None


def test_minutes_after_placing_read_in_minutes() -> None:
    assert (
        view(alert(posted_at=NOW - 150, language="en")).speed == "Found 2 min after it was placed"
    )


# --- Links ----------------------------------------------------------------------------


def test_links_open_the_listing_and_the_app() -> None:
    rendered = view(alert(item=listing("m2472737334")))
    assert (rendered.url, rendered.app_url) == (
        "https://www.marktplaats.nl/v/fietsen/racefietsen/m2472737334-gazelle",
        "https://link.marktplaats.nl/m2472737334",
    )


def test_a_2ememain_listing_links_to_2ememain() -> None:
    belgian = listing("m2133604612", site="be-fr", url="/v/x/m2133604612-velo")
    rendered = view(alert(item=belgian))
    assert (rendered.url, rendered.app_url, rendered.market) == (
        "https://www.2ememain.be/m2133604612",
        "https://link.2ememain.be/m2133604612",
        "be",
    )


def test_a_link_that_is_no_listing_page_has_no_app_link_of_its_own() -> None:
    sample = listing(url="https://www.marktplaats.nl/q/racefiets/")
    assert view(alert(item=sample)).app_url == "https://www.marktplaats.nl/q/racefiets/"


# --- AI -------------------------------------------------------------------------------


def verdict(**fields: object) -> Verdict:
    values: dict[str, object] = {
        "decision": "maybe",
        "summary": "Frame 56 cm, past waarschijnlijk.",
        "reasons": (),
        "requirements": (),
        "fair_price_low_cents": 22000,
        "fair_price_high_cents": 32000,
        "price_label": "fair",
        "red_flags": ("alleen verzenden", "geen framemaat", "nieuw account", "vierde"),
        "ask_seller": "Wat is de framemaat?",
        "model": "test",
        "cost_usd": None,
        "ms": 10,
    }
    values.update(fields)
    return Verdict.model_validate(values)


def test_the_ai_verdict_reads_as_decision_estimate_flags_and_question() -> None:
    ai = view(alert(verdict=verdict())).ai
    assert ai is not None
    assert (ai.headline, ai.price, ai.red_flags, ai.ask) == (
        "AI: twijfelgeval.",
        "AI-schatting: €\u00a0220 tot €\u00a0320 (redelijke prijs)",
        ("Let op: alleen verzenden", "Let op: geen framemaat", "Let op: nieuw account"),
        "Vraag de verkoper: Wat is de framemaat?",
    )


def test_an_estimate_without_a_range_is_left_out() -> None:
    ai = view(alert(verdict=verdict(fair_price_low_cents=None))).ai
    assert ai is not None and ai.price is None


def test_a_pending_verdict_is_announced_and_the_button_hidden() -> None:
    rendered = view(alert(ai_pending=True, ai_offered=True))
    assert (rendered.ai_pending, rendered.ai_offered) == ("AI-oordeel volgt", False)


def test_the_ai_button_is_offered_only_without_a_verdict() -> None:
    assert view(alert(ai_offered=True)).ai_offered
    assert not view(alert(ai_offered=True, verdict=verdict())).ai_offered


# --- Clipping and colours -------------------------------------------------------------


def test_long_titles_are_cut_with_an_ellipsis() -> None:
    title = view(alert(item=listing(title="racefiets " * 40))).title
    assert (len(title), title[-1]) == (120, "…")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("#116db4", 0x116DB4), ("116DB4", 0x116DB4), ("blue", None), (None, None)],
)
def test_search_colours(value: str | None, expected: int | None) -> None:
    assert parse_colour(value) == expected


# --- Bundling -------------------------------------------------------------------------


def views(count: int, **fields: Any) -> list[ListingView]:
    return [view(alert(i, **fields)) for i in range(1, count + 1)]


def test_auto_sends_the_first_finds_alone_and_digests_the_rest() -> None:
    groups = bundle(views(7), "auto", digest_after=5)
    assert [len(group) for group in groups] == [1, 1, 1, 1, 1, 2]


def test_one_message_per_round() -> None:
    assert [len(group) for group in bundle(views(4), "round", digest_after=5)] == [4]


def test_one_message_per_listing() -> None:
    assert [len(group) for group in bundle(views(7), "single", digest_after=5)] == [1] * 7


def test_price_drops_and_edits_are_never_bundled() -> None:
    batch = [*views(2), view(alert(9, kind="price_drop")), view(alert(10, edit_ref="tg:1:2:p"))]
    groups = bundle(batch, "round", digest_after=1)
    assert [[v.outbox_id for v in group] for group in groups] == [[1, 2], [9], [10]]


def test_a_single_find_is_never_a_digest() -> None:
    assert [len(group) for group in bundle(views(1), "round", digest_after=0)] == [1]


def test_every_language_renders_the_same_facts() -> None:
    lines = {lang: view(replace(alert(), language=lang)).details for lang in ("nl", "en", "fr")}
    assert {lang: len(found) for lang, found in lines.items()} == {"nl": 3, "en": 3, "fr": 3}
