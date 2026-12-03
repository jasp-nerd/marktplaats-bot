"""The one definition of a deal: how far under what a search usually finds."""

from __future__ import annotations

import pytest

from marktplaats_monitor.deals import (
    TYPICAL_PRICE_MIN_SAMPLES,
    deal_percent,
    tier_for,
    typical_price,
)


@pytest.mark.parametrize(
    ("price_cents", "tier"),
    [(540, "steal"), (600, "steal"), (790, "deal"), (850, "normal"), (1200, "normal")],
)
def test_tiers_follow_the_distance_from_the_typical_price(price_cents: int, tier: str) -> None:
    assert tier_for(deal_percent(price_cents, 1000)) == tier


def test_without_a_typical_price_a_listing_is_normal() -> None:
    assert tier_for(deal_percent(500, None)) == "normal"


def test_without_a_price_there_is_no_deal() -> None:
    assert deal_percent(None, 1000) is None


def test_dearer_than_usual_is_a_negative_percentage() -> None:
    assert deal_percent(1200, 1000) == -20


def test_the_typical_price_is_the_median_once_there_are_enough_finds() -> None:
    prices = [1000] * (TYPICAL_PRICE_MIN_SAMPLES - 1) + [99_999]

    assert typical_price(prices) == 1000


def test_too_few_finds_have_no_typical_price() -> None:
    """A handful of listings is not a market: one cheap find would make everything a deal."""
    assert typical_price([1000] * (TYPICAL_PRICE_MIN_SAMPLES - 1)) is None
