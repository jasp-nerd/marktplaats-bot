"""What the dashboard, the RSS feeds and an export read: found listings, marks, "not sent".

A listing is in the feed when a search announced it (or held it for a morning summary), or a
followed seller turned it up. Listings a first check recorded silently, or that were stored
only so a watched listing's alert could render, are not finds.
"""

from __future__ import annotations

from typing import Any, Literal

import aiosqlite

from marktplaats_monitor.db.codec import listing_from_row, loads_dict, now, placeholders
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import FeedItem, Mark, MarkFilter, RejectionRecord

FeedSort = Literal["newest", "cheapest", "deal"]

_FOUND = "('sent', 'quiet', 'summarized')"

# A listing is shown under the first search that announced it, with that search's typical
# price and distance: two searches can disagree about what the same listing is worth.
_SELECT = (
    "SELECT l.*, fsl.search_id AS feed_search_id, s.name AS feed_search_name, "
    "s.color AS feed_search_color, fsl.typical_price_cents AS feed_typical, "
    "fsl.distance_m AS feed_distance, av.decision AS ai_decision, "
    "(SELECT group_concat(m.mark) FROM listing_marks m WHERE m.dedup_key = l.dedup_key) "
    "AS marks FROM listings l "
    "LEFT JOIN search_listings fsl ON fsl.rowid = ("
    "  SELECT sl.rowid FROM search_listings sl WHERE sl.dedup_key = l.dedup_key "
    f"  AND sl.verdict IN {_FOUND} ORDER BY sl.created_at, sl.search_id LIMIT 1) "
    "LEFT JOIN searches s ON s.id = fsl.search_id "
    "LEFT JOIN ai_verdicts av ON av.id = fsl.ai_verdict_id "
)
_IN_FEED = "(fsl.search_id IS NOT NULL OR l.watch_id IS NOT NULL)"

_MARK_CLAUSES: dict[MarkFilter, str] = {
    "visible": "NOT EXISTS (SELECT 1 FROM listing_marks x WHERE x.dedup_key = l.dedup_key "
    "AND x.mark = 'hidden')",
    "saved": "EXISTS (SELECT 1 FROM listing_marks x WHERE x.dedup_key = l.dedup_key "
    "AND x.mark = 'saved')",
    "hidden": "EXISTS (SELECT 1 FROM listing_marks x WHERE x.dedup_key = l.dedup_key "
    "AND x.mark = 'hidden')",
    "unseen": "NOT EXISTS (SELECT 1 FROM listing_marks x WHERE x.dedup_key = l.dedup_key "
    "AND x.mark IN ('seen', 'hidden'))",
    "all": "1 = 1",
}

# Sorted in SQL over everything that matches: vinted-bot sorted the newest 240 in Python,
# so "cheapest" was the cheapest of the last few days only.
_ORDER: dict[FeedSort, str] = {
    "newest": "l.seq DESC",
    "cheapest": "l.price_cents IS NULL, l.price_cents, l.seq DESC",
    "deal": "(fsl.typical_price_cents IS NULL OR l.price_cents IS NULL), "
    "(fsl.typical_price_cents - l.price_cents) * 1.0 / fsl.typical_price_cents DESC, l.seq DESC",
}


def _item(row: aiosqlite.Row) -> FeedItem:
    marks = frozenset(m for m in (row["marks"] or "").split(",") if m)
    return FeedItem(
        seq=row["seq"],
        listing=listing_from_row(row),
        first_seen_at=row["first_seen_at"],
        search_id=row["feed_search_id"],
        search_name=row["feed_search_name"],
        search_color=row["feed_search_color"],
        watch_id=row["watch_id"],
        typical_price_cents=row["feed_typical"],
        distance_m=row["feed_distance"],
        marks=marks,  # type: ignore[arg-type]  # only the CHECKed mark names are stored
        ai_decision=row["ai_decision"],
    )


class Feed:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def items(
        self,
        *,
        search_id: int | None = None,
        mark: MarkFilter = "visible",
        text: str | None = None,
        min_price_cents: int | None = None,
        max_price_cents: int | None = None,
        before_seq: int | None = None,
        since: int | None = None,
        sort: FeedSort = "newest",
        limit: int = 60,
        offset: int = 0,
        without_blocked: bool = True,
    ) -> list[FeedItem]:
        """Found listings filtered the way the dashboard's grid needs, newest first.

        `before_seq` pages backwards from a cursor; `since` is a first-seen epoch. Text
        matches title, seller and city, ignoring case. Blocked sellers are left out by
        default, in SQL, so a page is never short.
        """
        clauses = [_IN_FEED, _MARK_CLAUSES[mark]]
        params: list[Any] = []
        if search_id is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM search_listings x WHERE x.dedup_key = l.dedup_key "
                f"AND x.search_id = ? AND x.verdict IN {_FOUND})"
            )
            params.append(search_id)
        if text and text.strip():
            needle = f"%{text.strip().lower()}%"
            clauses.append(
                "(LOWER(l.title) LIKE ? OR LOWER(COALESCE(l.seller_name, '')) LIKE ? "
                "OR LOWER(COALESCE(l.city, '')) LIKE ?)"
            )
            params.extend([needle, needle, needle])
        if min_price_cents is not None:
            clauses.append("l.price_cents >= ?")
            params.append(min_price_cents)
        if max_price_cents is not None:
            clauses.append("l.price_cents <= ?")
            params.append(max_price_cents)
        if before_seq is not None:
            clauses.append("l.seq < ?")
            params.append(before_seq)
        if since is not None:
            clauses.append("l.first_seen_at >= ?")
            params.append(since)
        if without_blocked:
            clauses.append(
                "(l.seller_id IS NULL OR NOT EXISTS (SELECT 1 FROM blocked_sellers b "
                "WHERE b.seller_id = l.seller_id "
                "AND b.market = CASE WHEN l.site = 'nl' THEN 'nl' ELSE 'be' END))"
            )
        rows = await self._db.fetch_all(
            f"{_SELECT} WHERE {' AND '.join(clauses)} ORDER BY {_ORDER[sort]} LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return [_item(row) for row in rows]

    async def all_found(self, *, search_id: int | None = None) -> list[FeedItem]:
        """Every stored find, newest first, for export. LIMIT -1 is SQLite for "no limit"."""
        return await self.items(search_id=search_id, mark="all", limit=-1)

    async def after(self, cursor: int, *, limit: int = 50) -> list[FeedItem]:
        """Finds after a cursor, oldest first: what a live feed appends next.

        The cursor is `FeedItem.seq`; start from `latest_seq()`.
        """
        rows = await self._db.fetch_all(
            f"{_SELECT} WHERE {_IN_FEED} AND l.seq > ? ORDER BY l.seq LIMIT ?", (cursor, limit)
        )
        return [_item(row) for row in rows]

    async def get(self, dedup_key: str) -> FeedItem | None:
        """One stored listing as the feed shows it, for per-card actions and AI jobs."""
        row = await self._db.fetch_one(f"{_SELECT} WHERE l.dedup_key = ?", (dedup_key,))
        return _item(row) if row else None

    async def latest_seq(self) -> int:
        value = await self._db.fetch_value(
            "SELECT MAX(COALESCE((SELECT MAX(seq) FROM listings), 0), "
            "COALESCE((SELECT CAST(value AS INTEGER) FROM state "
            "WHERE key = 'listing_seq_floor'), 0))"
        )
        return int(value or 0)

    async def price_history(self, dedup_key: str) -> list[tuple[int, int | None, str]]:
        """(seen at, price in cents, price type) for every price change, oldest first."""
        rows = await self._db.fetch_all(
            "SELECT seen_at, price_cents, price_type FROM listing_prices WHERE dedup_key = ? "
            "ORDER BY seen_at",
            (dedup_key,),
        )
        return [(row["seen_at"], row["price_cents"], row["price_type"]) for row in rows]

    # --- Marks ----------------------------------------------------------------------

    async def set_mark(self, dedup_key: str, mark: Literal["saved", "hidden"] | None) -> None:
        """Save or hide a listing; None clears both. Saved and hidden exclude each other."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "DELETE FROM listing_marks WHERE dedup_key = ? AND mark IN ('saved', 'hidden')",
                (dedup_key,),
            )
            if mark is not None:
                await conn.execute(
                    "INSERT INTO listing_marks (dedup_key, mark, created_at) "
                    "SELECT dedup_key, ?, ? FROM listings WHERE dedup_key = ?",
                    (mark, now(), dedup_key),
                )

    async def mark_seen(self, dedup_keys: list[str]) -> None:
        if not dedup_keys:
            return
        mark: Mark = "seen"
        await self._db.execute(
            "INSERT OR IGNORE INTO listing_marks (dedup_key, mark, created_at) "
            f"SELECT dedup_key, ?, ? FROM listings WHERE dedup_key IN ({placeholders(dedup_keys)})",
            (mark, now(), *dedup_keys),
        )

    # --- Per search -----------------------------------------------------------------

    async def rejections(
        self, search_id: int, *, limit: int = 100, reason: str | None = None
    ) -> list[RejectionRecord]:
        """The listings a search skipped most recently, and why; only `reason` if given."""
        rows = await self._db.fetch_all(
            "SELECT * FROM rejections WHERE search_id = ? AND (? IS NULL OR reason = ?) "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (search_id, reason, reason, limit),
        )
        return [
            RejectionRecord(
                id=row["id"],
                search_id=row["search_id"],
                dedup_key=row["dedup_key"],
                reason=row["reason"],
                params=loads_dict(row["params_json"]),
                title=row["title"],
                price_cents=row["price_cents"],
                price_type=row["price_type"],
                photo_url=row["photo_url"],
                url=row["url"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def rejection_counts(self, search_id: int, *, since: int) -> dict[str, int]:
        """How many listings each reason turned away since a moment, for "why so quiet?"."""
        rows = await self._db.fetch_all(
            "SELECT reason, COUNT(*) AS n FROM rejections WHERE search_id = ? AND created_at >= ? "
            "GROUP BY reason ORDER BY n DESC",
            (search_id, since),
        )
        return {row["reason"]: row["n"] for row in rows}

    async def sent_percent(self, search_id: int, *, since: int) -> int | None:
        """Of the new listings a search judged since a moment, the share it announced rather
        than filtered out, in whole percent. None before it has judged anything."""
        row = await self._db.fetch_one(
            f"SELECT SUM(verdict IN {_FOUND}) AS found, SUM(verdict = 'skipped') AS skipped "
            "FROM search_listings WHERE search_id = ? AND created_at >= ?",
            (search_id, since),
        )
        found, skipped = (row["found"] or 0, row["skipped"] or 0) if row else (0, 0)
        if found + skipped == 0:
            return None
        return round(100 * found / (found + skipped))

    async def finds_count(self, search_id: int) -> int:
        value = await self._db.fetch_value(
            f"SELECT COUNT(*) FROM search_listings WHERE search_id = ? AND verdict IN {_FOUND}",
            (search_id,),
        )
        return int(value or 0)

    async def newest_find_at(self) -> dict[int, int]:
        """When each search last announced something, for "quiet for five hours"."""
        rows = await self._db.fetch_all(
            "SELECT search_id, MAX(created_at) AS newest FROM search_listings "
            f"WHERE verdict IN {_FOUND} GROUP BY search_id"
        )
        return {row["search_id"]: row["newest"] for row in rows}
