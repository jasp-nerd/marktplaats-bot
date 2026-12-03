"""What makes a listing a deal.

One definition, used everywhere a listing is called cheap: the search filters, the
per-destination routing and every alert's badge. In vinted-bot they once kept their own
thresholds (the badge said "deal" at 20%, a destination's "only deals" meant something
else), and a tier that means different things in two places is a tier nobody can route on.

Nothing here does I/O or knows about the database. Money is integer cents.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from typing import Literal, get_args

# How far under the search's typical price a listing has to be for each tier. Smaller gaps
# are noise: the median wobbles by that much between checks.
STEAL_PCT = 40
DEAL_PCT = 20

Tier = Literal["steal", "deal", "normal"]
TIERS: tuple[Tier, ...] = get_args(Tier)

# A median of a handful of listings says more about luck than about the market.
TYPICAL_PRICE_MIN_SAMPLES = 15


def deal_percent(price_cents: int | None, typical_cents: int | None) -> int | None:
    """How far under the typical price a price is, in whole percent; negative if over."""
    if price_cents is None or typical_cents is None or typical_cents <= 0:
        return None
    return round((typical_cents - price_cents) * 100 / typical_cents)


def tier_for(pct: int | None) -> Tier:
    """The tier for a distance under the typical price. No typical price is no claim."""
    if pct is None:
        return "normal"
    if pct >= STEAL_PCT:
        return "steal"
    if pct >= DEAL_PCT:
        return "deal"
    return "normal"


def typical_price(prices_cents: Iterable[int]) -> int | None:
    """The median of prices a search has seen, once there are enough to mean anything."""
    prices = list(prices_cents)
    if len(prices) < TYPICAL_PRICE_MIN_SAMPLES:
        return None
    return round(statistics.median(prices))
