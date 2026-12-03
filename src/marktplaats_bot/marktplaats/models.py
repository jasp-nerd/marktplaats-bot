"""The shape of a listing, a seller, and a re-read listing page.

Every `Listing` field comes out of one search response row, so an alert never needs a
second request. Parsing is deliberately forgiving: Marktplaats renames and reshapes fields
without warning, and a missing city should cost you the city line, not the alert.

Money is whole euro cents (`int`) everywhere: Marktplaats itself counts in cents
(`priceInfo.priceCents`), and integers compare, sum and store without rounding surprises.

Search rows carry no timestamp, only a localised day label ("Vandaag", "13 aug 26"). The
exact placement time lives on the listing page (`ListingDetail.posted_at`) and is fetched
only when a filter or the alert needs it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

# Which index a listing lives in. 2dehands.be and 2ememain.be are one Belgian index shown in
# Dutch or French, so they share item ids; marktplaats.nl is a separate index.
SiteKey = Literal["nl", "be-nl", "be-fr"]

# Marktplaats' own price types (`priceInfo.priceType`). UNKNOWN is ours, for anything new.
PriceType = Literal[
    "FIXED",  # Vraagprijs
    "MIN_BID",  # Bieden vanaf: price_cents is the asking minimum
    "FAST_BID",  # Bieden: no amount
    "FREE",  # Gratis
    "SEE_DESCRIPTION",  # Zie omschrijving
    "NOTK",  # n.o.t.k.
    "ON_REQUEST",  # Op aanvraag
    "EXCHANGE",  # Ruilen
    "RESERVED",  # Gereserveerd
    "UNKNOWN",
]


class ParseError(ValueError):
    """A listing was missing something we cannot sensibly invent, such as its id."""


class Listing(BaseModel):
    """One listing, as much as a search response row tells us about it."""

    model_config = ConfigDict(frozen=True)

    # 'm2472871848' (private seller) or 'a1533245711' (Admarkt, a business). A string, as
    # Marktplaats writes it; the letter carries meaning.
    item_id: str
    site: SiteKey
    title: str
    url: str

    # Search rows truncate this to ~200 characters; the listing page has all of it.
    description: str | None = None

    price_cents: int | None = None
    price_type: PriceType = "UNKNOWN"

    l1_category_id: int | None = None
    category_id: int | None = None

    city: str | None = None
    country_code: str | None = None
    # Only present when the search had a postcode and a distance; None otherwise.
    distance_m: int | None = None
    latitude: float | None = None
    longitude: float | None = None

    # The localised day label from the row ("Vandaag", "Gisteren", "13 aug 26").
    date_label: str | None = None

    seller_id: int | None = None
    seller_name: str | None = None
    seller_verified: bool = False
    # A business: an Admarkt ('a') id, a webshop link, or Marktplaats calling it a trader.
    seller_business: bool = False

    # Every photo, cover first, at a size that reads well on a phone ($_85, ~48 KB).
    photo_urls: tuple[str, ...] = ()

    # Localised key -> value pairs ('condition' -> 'Gebruikt', 'brand' -> 'Gazelle', ...).
    attributes: dict[str, str] = {}
    condition: str | None = None
    # 'Ophalen', 'Verzenden' or 'Ophalen of Verzenden', as Marktplaats words it.
    delivery: str | None = None

    # Paid placement (DAGTOPPER, TOPADVERTENTIE). With the `offeredSince` window a promoted row
    # is still genuinely new (bought at placement), so this is shown, not filtered by default.
    promoted: bool = False
    reserved: bool = False
    traits: tuple[str, ...] = ()

    # The seller's own highlight sticker on the row ("Moet nu weg", "Beste deal"), if any.
    opval_sticker: str | None = None
    # A "Gezocht" (wanted) ad: someone looking to buy, not selling. Marktplaats has no field
    # for this (the app's `adType` says OFFERED for these too, measured December 2026), so it
    # is read from the title's wording; see `parse.looks_wanted`.
    is_wanted: bool = False

    raw: dict[str, Any] | None = None

    @property
    def photo_url(self) -> str | None:
        return self.photo_urls[0] if self.photo_urls else None

    @property
    def dedup_key(self) -> str:
        """The same ad on 2dehands and 2ememain is one ad: key on the index, not the host."""
        index = "nl" if self.site == "nl" else "be"
        return f"{index}:{self.item_id}"


ListingStatus = Literal["active", "reserved", "gone"]


class ListingDetail(BaseModel):
    """A single listing re-read from its own page (VIP), for watching and enriching.

    Fetched with one request (`POST app/vip/v4/item/{id}`, ~370 ms), only when a filter, a
    watch or the AI verdict needs what search rows lack.
    """

    model_config = ConfigDict(frozen=True)

    item_id: str
    site: SiteKey
    title: str | None = None
    description: str | None = None
    price_cents: int | None = None
    price_type: PriceType = "UNKNOWN"
    status: ListingStatus = "active"
    # When the seller placed it (UTC). The search index shows it ~4-8 s later.
    posted_at: datetime | None = None
    view_count: int | None = None
    favorite_count: int | None = None
    bid_count: int = 0
    highest_bid_cents: int | None = None
    photo_urls: tuple[str, ...] = ()
    attributes: dict[str, str] = {}
    shippable: bool | None = None
    buyer_protection: bool | None = None
    seller_id: int | None = None
    seller_name: str | None = None
    seller_business: bool | None = None
    # When the seller's account was opened: young accounts with bargain prices are the
    # classic scam pattern, so this feeds both a filter and the AI's red flags.
    seller_since: datetime | None = None
    seller_listing_count: int | None = None
    seller_verified: bool | None = None


class SellerProfile(BaseModel):
    """What the public seller endpoints say about a seller. Cached; fetched only on demand."""

    model_config = ConfigDict(frozen=True)

    seller_id: int
    site: SiteKey
    name: str | None = None
    business: bool = False
    since: datetime | None = None
    listing_count: int | None = None
    bank_account_verified: bool | None = None
    phone_verified: bool | None = None
    identity_verified: bool | None = None
    review_count: int | None = None
    # Stars out of 5 as Marktplaats shows them (3.7), None without reviews.
    rating: float | None = None


DiagnosisProblem = Literal["offline", "blocked", "rate_limited", "api_changed", "unexpected"]


class Diagnosis(BaseModel):
    """Whether Marktplaats can be reached from this computer, in words a person can act on."""

    model_config = ConfigDict(frozen=True)

    site: SiteKey
    reachable: bool
    search_ok: bool
    http_status: int | None
    message: str
    elapsed_ms: int
    problem: DiagnosisProblem | None = None
