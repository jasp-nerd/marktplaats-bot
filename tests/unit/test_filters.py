"""Judging one listing: every filter, the reason it gives, and the order they run in."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from marktplaats_monitor.engine.judge import Context, Verdict, describe, euros, judge
from marktplaats_monitor.marktplaats.models import ListingDetail
from marktplaats_monitor.rules import SearchFilters
from tests.fakes import listing

NOW = datetime(2026, 12, 3, 14, 0, tzinfo=UTC)


def verdict(filters: dict[str, Any], *, detail: ListingDetail | None = None, **row: Any) -> Verdict:
    context = Context(now=NOW, typical_price_cents=row.pop("typical", None))
    blocked = row.pop("blocked", None)
    if blocked is not None:
        context = Context(now=NOW, blocked=frozenset({blocked}))
    return judge(listing(**row), SearchFilters(**filters), context, detail=detail)


def reason(filters: dict[str, Any], **row: Any) -> str | None:
    found = verdict(filters, **row)
    assert not found.needs_detail
    return None if found.send else found.reason


# --- Words -------------------------------------------------------------------------


def test_every_included_term_must_appear() -> None:
    filters = {"include_terms": ["gazelle", "heren"]}

    assert reason(filters, title="Gazelle herenfiets") is None
    assert reason(filters, title="Gazelle damesfiets") == "missing_word"


def test_an_included_term_can_offer_alternatives() -> None:
    assert reason({"include_terms": ["e-bike|elektrisch"]}, title="Elektrische fiets") is None


def test_included_terms_ignore_accents_and_case() -> None:
    assert reason({"include_terms": ["cafe"]}, title="CAFÉ-tafel") is None


@pytest.mark.parametrize(
    ("title", "term"), [("Levi\u2019s 501", "levi's"), ("Levi's", "levi\u2019s")]
)
def test_curly_and_straight_apostrophes_match_each_other(title: str, term: str) -> None:
    assert reason({"include_terms": [term]}, title=title) is None


def test_an_included_word_matches_longer_words_starting_with_it() -> None:
    assert reason({"include_terms": ["fiets"]}, title="Twee fietsen") is None


def test_an_included_word_does_not_match_inside_another_word() -> None:
    assert reason({"include_terms": ["fiets"]}, title="Bakfietsje") == "missing_word"


@pytest.mark.parametrize("term", ['"fiets"', "\u201cfiets\u201d"])
def test_a_quoted_included_word_must_appear_as_a_whole_word(term: str) -> None:
    assert reason({"include_terms": [term]}, title="Twee fietsen") == "missing_word"
    assert reason({"include_terms": [term]}, title="Een fiets") is None


def test_excluded_words_match_whole_words_only() -> None:
    filters = {"exclude_terms": ["kapot"]}

    assert reason(filters, title="Fiets, kapot") == "excluded_word"
    assert reason(filters, title="Fiets met kapotte band") is None


def test_a_trailing_star_matches_any_ending() -> None:
    assert reason({"exclude_terms": ["onderdeel*"]}, title="Onderdelen gazelle") is None
    assert reason({"exclude_terms": ["onderde*"]}, title="Onderdelen gazelle") == "excluded_word"


def test_words_can_be_looked_for_in_the_description_too() -> None:
    title_only = {"exclude_terms": ["defect"]}
    everywhere = {"exclude_terms": ["defect"], "exclude_scope": "title_description"}

    assert reason(title_only, description="Versnelling defect") is None
    assert reason(everywhere, description="Versnelling defect") == "excluded_word"


def test_the_regex_must_match_the_title() -> None:
    filters = {"regex": r"\b(28|29) ?inch\b"}

    assert reason(filters, title="Mountainbike 29 inch") is None
    assert reason(filters, title="Mountainbike 26 inch") == "regex"


# --- What kind of listing ----------------------------------------------------------


def test_wanted_ads_are_skipped_by_default_and_can_be_kept() -> None:
    assert reason({}, is_wanted=True) == "wanted"
    assert reason({"skip_wanted": False}, is_wanted=True) is None


def test_businesses_are_skipped_only_when_asked() -> None:
    assert reason({}, seller_business=True) is None
    assert reason({"skip_business": True}, seller_business=True) == "business"


def test_promoted_listings_are_kept_unless_asked() -> None:
    """With the offeredSince window a promoted row is really new, so it is shown."""
    assert reason({}, promoted=True) is None
    assert reason({"skip_promoted": True}, promoted=True) == "promoted"


@pytest.mark.parametrize("row", [{"reserved": True}, {"price_type": "RESERVED"}])
def test_reserved_listings_are_skipped_by_default(row: dict[str, Any]) -> None:
    assert reason({}, **row) == "reserved"
    assert reason({"skip_reserved": False}, **row) is None


def test_listings_without_photos_can_be_skipped() -> None:
    assert reason({"require_photos": True}, photo_urls=()) == "no_photos"


def test_blocked_sellers_are_skipped() -> None:
    assert reason({}, seller_id=7, blocked=("nl", 7)) == "blocked_seller"
    assert reason({}, seller_id=8, blocked=("nl", 7)) is None


def test_a_blocked_belgian_seller_is_blocked_on_both_belgian_sites() -> None:
    assert reason({}, site="be-fr", seller_id=7, blocked=("be", 7)) == "blocked_seller"


# --- Prices ------------------------------------------------------------------------


def test_the_price_limits_compare_cents() -> None:
    filters = {"min_price_cents": 2_000, "max_price_cents": 15_000}

    assert reason(filters, price_cents=15_000) is None
    assert reason(filters, price_cents=15_001) == "over_budget"
    assert reason(filters, price_cents=1_999) == "under_minimum"


def test_a_listing_without_an_amount_passes_the_price_limits() -> None:
    """'Bieden' with no amount, n.o.t.k., a swap: the price type filter is for those."""
    filters = {"max_price_cents": 5_000}

    assert reason(filters, price_type="FAST_BID", price_cents=None) is None
    assert reason(filters, price_type="NOTK", price_cents=None) is None


def test_free_counts_as_zero() -> None:
    assert reason({"min_price_cents": 100}, price_type="FREE", price_cents=None) == "under_minimum"


def test_only_the_chosen_price_types_pass() -> None:
    filters = {"price_types": ["FIXED", "FREE"]}

    assert reason(filters, price_type="FREE", price_cents=None) is None
    assert reason(filters, price_type="MIN_BID") == "price_type"


# --- Distance and the listing's own page --------------------------------------------


def test_a_distance_limit_needs_a_distance_to_judge() -> None:
    filters = {"max_distance_m": 10_000}

    assert reason(filters, distance_m=12_000) == "too_far"
    assert reason(filters, distance_m=None) is None


def test_filters_on_the_page_ask_for_it_only_after_everything_cheap_passed() -> None:
    filters = {"seller_min_age_days": 30, "max_price_cents": 5_000}

    assert verdict(filters, price_cents=9_000).reason == "over_budget"
    assert verdict(filters, price_cents=4_000).needs_detail


def test_a_young_account_is_skipped_once_the_page_says_so() -> None:
    young = ListingDetail(item_id="m1", site="nl", seller_since=NOW - timedelta(days=3))
    old = ListingDetail(item_id="m1", site="nl", seller_since=NOW - timedelta(days=400))

    found = verdict({"seller_min_age_days": 30}, detail=young)
    assert (found.send, found.reason, found.params) == (
        False,
        "young_account",
        {"days": 3, "min_days": 30},
    )
    assert verdict({"seller_min_age_days": 30}, detail=old).send


def test_listings_with_bids_can_be_skipped() -> None:
    bids = ListingDetail(item_id="m1", site="nl", bid_count=2)

    assert verdict({"skip_with_bids": True}, detail=bids).reason == "has_bids"


def test_a_listing_gone_by_the_time_its_page_is_read_is_skipped() -> None:
    gone = ListingDetail(item_id="m1", site="nl", status="gone")

    assert verdict({"skip_with_bids": True}, detail=gone).reason == "gone"


# --- Deals -------------------------------------------------------------------------


def test_a_deal_only_search_wants_a_big_enough_discount() -> None:
    filters = {"deal_only_pct": 20}

    assert reason(filters, price_cents=7_000, typical=10_000) is None
    assert reason(filters, price_cents=9_000, typical=10_000) == "not_a_deal"


def test_without_history_nothing_is_called_a_deal() -> None:
    found = verdict({"deal_only_pct": 20}, price_cents=100)

    assert (found.reason, dict(found.params)) == ("not_a_deal", {"want": 20})


# --- Saying why --------------------------------------------------------------------


def test_reasons_are_told_in_the_readers_language() -> None:
    params = {"price_cents": 15_050, "limit_cents": 15_000}

    assert describe("over_budget", params, "nl") == "€ 150,50 is meer dan je maximum van € 150,-."
    assert "€150.50" in describe("over_budget", params, "en")
    assert "150,50 €" in describe("over_budget", params, "fr")


def test_euros_are_written_the_local_way() -> None:
    assert (euros(125_000, "nl"), euros(125_050, "en"), euros(999, "fr")) == (
        "€ 1.250,-",
        "€1,250.50",
        "9,99 €",
    )


def test_every_reason_has_a_sentence_in_every_language() -> None:
    reasons = [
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
    values = {
        "seller": "Anna",
        "price_type": "FIXED",
        "word": "kapot",
        "pattern": "x",
        "price_cents": 100,
        "limit_cents": 50,
        "distance_m": 1000,
        "limit_m": 500,
        "bids": 2,
        "days": 1,
        "min_days": 30,
        "pct": 5,
        "typical_cents": 200,
        "want": 20,
    }
    for language in ("nl", "en", "fr"):
        for code in reasons:
            text = describe(code, values, language)
            assert text and "{" not in text and not text.startswith("skip."), (language, code)
