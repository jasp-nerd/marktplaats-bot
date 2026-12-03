"""Found listings as CSV or JSON, for a spreadsheet or someone else's script.

Shared by `marktplaats-monitor export` and the dashboard's download button, so both produce the
same columns in the same order. Blocked sellers' finds are left out, as everywhere else.

CSV starts with a byte order mark: without one Excel reads the file as the local code page
and shows "Zo goed als nieuw, één keer gebruikt" with mangled accents. Other spreadsheets
and Python's csv module (with encoding="utf-8-sig") read it fine.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from typing import Any, Literal

from marktplaats_monitor.db.models import FeedItem

ExportFormat = Literal["csv", "json"]

_BOM = "\ufeff"

COLUMNS = (
    "item_id",
    "site",
    "title",
    "price",
    "price_type",
    "typical_price",
    "deal_pct",
    "condition",
    "delivery",
    "city",
    "distance_km",
    "search",
    "seller",
    "business_seller",
    "marks",
    "found_at",
    "url",
    "photo_url",
)

_SITE_HOSTS = {"nl": "marktplaats.nl", "be-nl": "2dehands.be", "be-fr": "2ememain.be"}


def _iso(epoch: int | None) -> str | None:
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat() if epoch is not None else None


def _euros(cents: int | None) -> str | None:
    """Cents as "15.00": a string, so a spreadsheet or a script never sees a float."""
    return f"{cents // 100}.{cents % 100:02d}" if cents is not None else None


def _record(entry: FeedItem) -> dict[str, Any]:
    listing = entry.listing
    return {
        "item_id": listing.item_id,
        "site": _SITE_HOSTS[listing.site],
        "title": listing.title,
        "price": _euros(listing.price_cents),
        "price_type": listing.price_type,
        "typical_price": _euros(entry.typical_price_cents),
        "deal_pct": entry.deal_pct,
        "condition": listing.condition,
        "delivery": listing.delivery,
        "city": listing.city,
        "distance_km": round(entry.distance_m / 1000, 1) if entry.distance_m is not None else None,
        "search": entry.search_name,
        "seller": listing.seller_name,
        "business_seller": listing.seller_business,
        "marks": ",".join(sorted(entry.marks)) or None,
        "found_at": _iso(entry.first_seen_at),
        "url": listing.url,
        "photo_url": listing.photo_url,
    }


def render(entries: list[FeedItem], fmt: ExportFormat) -> str:
    """Render listings in the chosen format, newest first as given."""
    records = [_record(entry) for entry in entries]
    if fmt == "json":
        return json.dumps(records, ensure_ascii=False, indent=2) + "\n"
    buffer = io.StringIO()
    buffer.write(_BOM)
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows({key: _cell(value) for key, value in record.items()} for record in records)
    return buffer.getvalue()


# What makes a spreadsheet read a cell as a formula rather than text.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: Any) -> Any:
    """A CSV cell that a spreadsheet will show, not run.

    Titles and seller names are whatever a seller typed, and a title such as
    `=HYPERLINK(...)` would otherwise run as a formula when the export is opened in Excel
    or LibreOffice. A leading apostrophe is the convention both read as "this is text".
    Only strings are touched, so a negative deal percentage stays a number.
    """
    if isinstance(value, str) and value.startswith(_FORMULA_STARTS):
        return "'" + value
    return value
