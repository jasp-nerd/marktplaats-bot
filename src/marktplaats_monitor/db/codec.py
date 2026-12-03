"""Turning rows into objects and back, in one place.

A listing is written from three places (a search's find, a watch event, a followed seller's
upload) and read from four (an alert, the feed, an export, an AI job); they all go through
these so a new column is one edit.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import aiosqlite

from marktplaats_monitor.marktplaats.models import Listing, ListingDetail

# The highest `seq` ever handed out, saved before housekeeping deletes listings. Without it
# a quiet month empties `listings` and numbering restarts below the cursor an open
# dashboard tab resumes from, so it would miss every find until the count caught up.
SEQ_FLOOR_KEY = "listing_seq_floor"

_NEXT_SEQ = (
    "(SELECT MAX(COALESCE((SELECT MAX(seq) FROM listings), 0), "
    f"COALESCE((SELECT CAST(value AS INTEGER) FROM state WHERE key = '{SEQ_FLOOR_KEY}'), 0)"
    ") + 1)"
)

LISTING_COLUMNS = (
    "dedup_key",
    "site",
    "item_id",
    "title",
    "url",
    "description",
    "price_cents",
    "price_type",
    "l1_category_id",
    "category_id",
    "city",
    "country_code",
    "latitude",
    "longitude",
    "date_label",
    "seller_id",
    "seller_name",
    "seller_verified",
    "seller_business",
    "photo_urls_json",
    "attributes_json",
    "condition",
    "delivery",
    "promoted",
    "reserved",
    "traits_json",
    "raw_json",
    "posted_at",
    "seller_since",
    "bid_count",
    "highest_bid_cents",
    "first_seen_at",
    "updated_at",
)

# Insert a listing, or refresh what may have changed about one already stored. The first
# sighting's seq and first_seen_at stay; dates from a page read are only ever filled in.
UPSERT_LISTING = (
    f"INSERT INTO listings ({', '.join(LISTING_COLUMNS)}, seq) "
    f"VALUES ({', '.join('?' * len(LISTING_COLUMNS))}, {_NEXT_SEQ}) "
    "ON CONFLICT(dedup_key) DO UPDATE SET "
    "title = excluded.title, url = excluded.url, "
    "description = COALESCE(excluded.description, listings.description), "
    "price_cents = excluded.price_cents, price_type = excluded.price_type, "
    "reserved = excluded.reserved, promoted = excluded.promoted, "
    "photo_urls_json = CASE WHEN excluded.photo_urls_json = '[]' "
    "  THEN listings.photo_urls_json ELSE excluded.photo_urls_json END, "
    "posted_at = COALESCE(listings.posted_at, excluded.posted_at), "
    "seller_since = COALESCE(listings.seller_since, excluded.seller_since), "
    "bid_count = COALESCE(excluded.bid_count, listings.bid_count), "
    "highest_bid_cents = COALESCE(excluded.highest_bid_cents, listings.highest_bid_cents), "
    "updated_at = excluded.updated_at"
)

# A price row whenever the price differs from the last one recorded for the listing.
RECORD_PRICE = (
    "INSERT INTO listing_prices (dedup_key, price_cents, price_type, seen_at) "
    "SELECT ?, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM listing_prices p "
    "WHERE p.dedup_key = ? AND p.price_cents IS ? AND p.price_type = ? "
    "AND p.seen_at = (SELECT MAX(seen_at) FROM listing_prices q WHERE q.dedup_key = ?))"
)


def now() -> int:
    return int(time.time())


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def loads_dict(raw: str | None) -> dict[str, Any]:
    value = json.loads(raw) if raw else {}
    return value if isinstance(value, dict) else {}


def loads_list(raw: str | None) -> list[Any]:
    value = json.loads(raw) if raw else []
    return value if isinstance(value, list) else []


def epoch(moment: datetime | None) -> int | None:
    return int(moment.timestamp()) if moment is not None else None


def placeholders(values: Sequence[Any]) -> str:
    return ",".join("?" * len(values))


def listing_values(
    listing: Listing, at: int, *, detail: ListingDetail | None = None, keep_raw: bool = False
) -> tuple[Any, ...]:
    """A listing (and what its page said, if read) in UPSERT_LISTING's column order."""
    return (
        listing.dedup_key,
        listing.site,
        listing.item_id,
        listing.title,
        listing.url,
        detail.description if detail and detail.description else listing.description,
        listing.price_cents,
        listing.price_type,
        listing.l1_category_id,
        listing.category_id,
        listing.city,
        listing.country_code,
        listing.latitude,
        listing.longitude,
        listing.date_label,
        listing.seller_id,
        listing.seller_name,
        int(listing.seller_verified),
        int(listing.seller_business),
        dumps(list(listing.photo_urls)),
        dumps(listing.attributes),
        listing.condition,
        listing.delivery,
        int(listing.promoted),
        int(listing.reserved),
        dumps(list(listing.traits)),
        dumps(listing.raw) if keep_raw and listing.raw else None,
        epoch(detail.posted_at) if detail else None,
        epoch(detail.seller_since) if detail else None,
        detail.bid_count if detail else None,
        detail.highest_bid_cents if detail else None,
        at,
        at,
    )


def price_values(listing: Listing, at: int) -> tuple[Any, ...]:
    """RECORD_PRICE's parameters for a listing seen at `at`."""
    key = listing.dedup_key
    return (key, listing.price_cents, listing.price_type, at, key, listing.price_cents,
            listing.price_type, key)  # fmt: skip


def listing_from_row(row: Mapping[str, Any] | aiosqlite.Row) -> Listing:
    """Rebuild a listing from a `listings` row (selected as l.*)."""
    return Listing(
        item_id=row["item_id"],
        site=row["site"],
        title=row["title"],
        url=row["url"],
        description=row["description"],
        price_cents=row["price_cents"],
        price_type=row["price_type"],
        l1_category_id=row["l1_category_id"],
        category_id=row["category_id"],
        city=row["city"],
        country_code=row["country_code"],
        latitude=row["latitude"],
        longitude=row["longitude"],
        date_label=row["date_label"],
        seller_id=row["seller_id"],
        seller_name=row["seller_name"],
        seller_verified=bool(row["seller_verified"]),
        seller_business=bool(row["seller_business"]),
        photo_urls=tuple(loads_list(row["photo_urls_json"])),
        attributes=loads_dict(row["attributes_json"]),
        condition=row["condition"],
        delivery=row["delivery"],
        promoted=bool(row["promoted"]),
        reserved=bool(row["reserved"]),
        traits=tuple(loads_list(row["traits_json"])),
    )


def utc_day(at: int) -> str:
    return datetime.fromtimestamp(at, tz=UTC).date().isoformat()
