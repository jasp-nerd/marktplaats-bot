"""Stand-ins for Marktplaats and the clock, for the engine's tests.

`FakeClient` answers like `MarktplaatsClient` from listings a test lines up, and records
what it was asked, so a test asserts on requests rather than on mocks calling mocks.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from marktplaats_monitor.marktplaats.client import PAGE_SIZE, SearchPage
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec

SPEC = SearchSpec(site="nl", query="fiets")


def listing(item_id: str | int = "m1", **fields: Any) -> Listing:
    """A listing as a search row gives it. A bare number becomes a private 'm' id."""
    key = f"m{item_id}" if isinstance(item_id, int) else item_id
    values: dict[str, Any] = {
        "item_id": key,
        "site": "nl",
        "title": f"Gazelle fiets {key}",
        "url": f"https://www.marktplaats.nl/v/fietsen/{key}-gazelle",
        "price_cents": 10_000,
        "price_type": "FIXED",
        "city": "Utrecht",
        "seller_id": 1,
        "seller_name": "Anna",
        "photo_urls": (f"https://images.marktplaats.com/{key}.jpg",),
    }
    values.update(fields)
    return Listing(**values)


@dataclass
class SearchCall:
    spec: SearchSpec
    since_ms: int | None
    offset: int


class FakeClock:
    """A clock tests move by hand. Starts on a weekday afternoon, UTC."""

    def __init__(self, now: float = 1_780_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@dataclass
class FakeClient:
    """Answers searches from `rows` (newest first) and listing reads from `details`.

    `total` overrides what Marktplaats would say the whole result holds; `errors` are
    raised, in order, by the next searches before any rows are served.
    """

    rows: list[Listing] = field(default_factory=list)
    total: int | None = None
    details: dict[str, ListingDetail] = field(default_factory=dict)
    sellers: dict[int, list[Listing]] = field(default_factory=dict)
    errors: list[Exception] = field(default_factory=list)
    detail_errors: list[Exception] = field(default_factory=list)
    searches: list[SearchCall] = field(default_factory=list)
    detail_reads: list[str] = field(default_factory=list)
    seller_reads: list[int] = field(default_factory=list)

    def add(self, *listings: Listing) -> None:
        """New listings arrive: they go to the top, newest first."""
        self.rows[:0] = list(reversed(listings))

    async def search(
        self, spec: SearchSpec, *, since_ms: int | None, offset: int = 0
    ) -> SearchPage:
        self.searches.append(SearchCall(spec, since_ms, offset))
        if self.errors:
            raise self.errors.pop(0)
        page = self.rows[offset : offset + PAGE_SIZE]
        return SearchPage(
            listings=tuple(page), total=self.total if self.total is not None else len(self.rows)
        )

    async def listing(self, site: SiteKey, item_id: str) -> ListingDetail:
        self.detail_reads.append(item_id)
        if self.detail_errors:
            raise self.detail_errors.pop(0)
        return self.details.get(item_id) or ListingDetail(item_id=item_id, site=site)

    async def seller_listings(self, site: SiteKey, seller_id: int) -> list[Listing]:
        del site
        self.seller_reads.append(seller_id)
        if self.errors:
            raise self.errors.pop(0)
        return list(self.sellers.get(seller_id, []))


def listings(ids: Iterable[int], **fields: Any) -> list[Listing]:
    """Several listings, in the order given."""
    return [listing(item_id, **fields) for item_id in ids]
