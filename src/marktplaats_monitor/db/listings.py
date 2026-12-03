"""What searches found: each search's seen-set, its typical price, and recording a check.

`record_check` is the heart of the reliability story. Everything one check decided (the
listings, the verdicts, the reasons, the alerts for every destination, the search's state)
is written in one transaction: either a find is recorded and its alerts are queued, or
neither happened and the next check finds it again.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import aiosqlite

from marktplaats_monitor import deals
from marktplaats_monitor.db.codec import (
    RECORD_PRICE,
    UPSERT_LISTING,
    dumps,
    listing_values,
    now,
    placeholders,
    price_values,
    utc_day,
)
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import Decision, Search
from marktplaats_monitor.marktplaats.models import Listing

TYPICAL_PRICE_WINDOW_S = 14 * 86_400

# The verdicts whose price says something about the market this search watches. A listing
# turned down for being no deal still counts: it is how a deals-only search learns.
_PRICE_SAMPLE = (
    "verdict IN ('sent', 'quiet', 'summarized') "
    "OR (verdict = 'seeded' AND reason IS NULL) "
    "OR (verdict = 'skipped' AND reason = 'not_a_deal')"
)

# Every active destination that takes this search's alerts. RSS is read, not sent to, so it
# never gets an outbox row.
_ROUTED = (
    "SELECT d.id FROM destinations d WHERE d.active = 1 AND d.kind != 'rss' AND ("
    "  (SELECT route_all FROM searches WHERE id = :search) = 1"
    "  OR d.id IN (SELECT destination_id FROM search_destinations WHERE search_id = :search))"
)

# How many listing keys a morning summary carries; the count says how many there were.
SUMMARY_KEYS = 10


async def store_listings(
    conn: aiosqlite.Connection,
    listings: Iterable[tuple[Listing, Decision | None]],
    at: int,
    *,
    keep_raw: bool = False,
) -> None:
    """Insert or refresh listings inside a transaction, and note any new price."""
    rows = list(listings)
    await conn.executemany(
        UPSERT_LISTING,
        [
            listing_values(
                listing, at, detail=decision.detail if decision else None, keep_raw=keep_raw
            )
            for listing, decision in rows
        ],
    )
    await conn.executemany(RECORD_PRICE, [price_values(listing, at) for listing, _ in rows])


class SearchChangedError(Exception):
    """The search was edited while it was being checked, so the check is out of date.

    An edit that changes what a search fetches makes its next check silent again; a check
    of the old version finishing after the edit must not record a success on top of that,
    or the first check of the new version would announce everything it finds.
    """


class Listings:
    def __init__(self, db: Database, *, keep_raw: bool = False) -> None:
        self._db = db
        self._keep_raw = keep_raw

    async def seen(self, search_id: int, keys: Sequence[str]) -> set[str]:
        """Which of these listings this search has already decided about.

        Per search, not global: a listing another search found is still news to this one.
        The outbox's one-per-destination rule stops anyone hearing about it twice.
        """
        if not keys:
            return set()
        rows = await self._db.fetch_all(
            f"SELECT dedup_key FROM search_listings WHERE search_id = ? "
            f"AND dedup_key IN ({placeholders(keys)})",
            (search_id, *keys),
        )
        return {row["dedup_key"] for row in rows}

    async def typical_price(self, search_id: int, *, at: int | None = None) -> int | None:
        """The median asking price of what this search saw in the last two weeks.

        Only fixed prices and "bieden vanaf" minimums: a free listing or a swap is not a
        price, and averaging them in drags the median towards zero.
        """
        since = (at if at is not None else now()) - TYPICAL_PRICE_WINDOW_S
        rows = await self._db.fetch_all(
            "SELECT sl.price_cents FROM search_listings sl "
            "JOIN search_state s ON s.search_id = sl.search_id "
            f"WHERE sl.search_id = ? AND ({_PRICE_SAMPLE}) "
            "AND sl.price_type IN ('FIXED', 'MIN_BID') AND sl.price_cents > 0 "
            "AND sl.created_at >= ? AND sl.created_at >= s.history_from",
            (search_id, since),
        )
        return deals.typical_price(row["price_cents"] for row in rows)

    async def record_check(
        self,
        search: Search,
        decisions: Sequence[Decision],
        *,
        at: int,
        window_from_ms: int | None,
        catch_up_at: int | None = None,
    ) -> int:
        """Store one successful check of one search. Returns how many alerts were queued.

        `decisions` holds only listings the search had not seen. Listings that are sent, or
        held for a morning summary, are stored in full; the rest only in the seen-set.
        `catch_up_at`, for a check after a long gap that only recorded its finds: when to
        send one message saying how many of them matched (a moment after `at` holds it,
        as quiet hours do).
        Raises `SearchChangedError`, recording nothing, when `search` is no longer the
        version stored.
        """
        kept = [d for d in decisions if d.verdict in ("sent", "quiet")]
        queued = 0
        async with self._db.transaction() as conn:
            await _ensure_current(conn, search)
            if kept:
                await store_listings(
                    conn, ((d.listing, d) for d in kept), at, keep_raw=self._keep_raw
                )
            await conn.executemany(
                "INSERT OR IGNORE INTO search_listings (search_id, dedup_key, verdict, reason, "
                "price_cents, price_type, distance_m, typical_price_cents, ai_state, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        search.id,
                        d.listing.dedup_key,
                        d.verdict,
                        d.reason,
                        d.listing.price_cents,
                        d.listing.price_type,
                        d.listing.distance_m,
                        d.typical_price_cents,
                        "pending" if d.ai_pending else None,
                        at,
                    )
                    for d in decisions
                ],
            )
            await _write_rejections(
                conn, search.id, [d for d in decisions if d.verdict == "skipped"], at
            )
            for decision in decisions:
                if decision.verdict == "sent":
                    queued += await _queue_alerts(conn, search.id, decision, at)
            if catch_up_at is not None:
                await _queue_catch_up(conn, search.id, decisions, at, catch_up_at)
            await _record_success(conn, search.id, decisions, at, window_from_ms)
        return queued

    async def queue_summary(self, search: Search, *, at: int | None = None) -> int:
        """After quiet hours in summary mode: one message about what matched meanwhile.

        Returns how many listings it covers (0: nothing to say, nothing queued).
        """
        moment = at if at is not None else now()
        async with self._db.transaction() as conn:
            async with conn.execute(
                "SELECT dedup_key FROM search_listings WHERE search_id = ? AND verdict = 'quiet' "
                "ORDER BY created_at DESC",
                (search.id,),
            ) as cursor:
                keys = [row["dedup_key"] for row in await cursor.fetchall()]
            if not keys:
                return 0
            payload = dumps(
                {"search_id": search.id, "count": len(keys), "keys": keys[:SUMMARY_KEYS]}
            )
            await conn.execute(
                "INSERT INTO outbox (kind, search_id, destination_id, payload_json, "
                f"next_attempt_at, created_at) SELECT 'summary', :search, id, :payload, :at, :at "
                f"FROM ({_ROUTED})",
                {"search": search.id, "payload": payload, "at": moment},
            )
            await conn.execute(
                "UPDATE search_listings SET verdict = 'summarized' "
                "WHERE search_id = ? AND verdict = 'quiet'",
                (search.id,),
            )
        return len(keys)

    async def set_ai_state(self, search_id: int, dedup_key: str, state: str) -> None:
        await self._db.execute(
            "UPDATE search_listings SET ai_state = ? WHERE search_id = ? AND dedup_key = ?",
            (state, search_id, dedup_key),
        )


async def _ensure_current(conn: aiosqlite.Connection, search: Search) -> None:
    async with conn.execute(
        "SELECT spec_key, updated_at FROM searches WHERE id = ?", (search.id,)
    ) as cursor:
        row = await cursor.fetchone()
    # A search deleted meanwhile is the caller's to notice: its rows have nowhere to go.
    if row is not None and (row["spec_key"], row["updated_at"]) != (
        search.spec_key,
        search.updated_at,
    ):
        raise SearchChangedError


async def _queue_alerts(
    conn: aiosqlite.Connection, search_id: int, decision: Decision, at: int
) -> int:
    cursor = await conn.execute(
        "INSERT OR IGNORE INTO outbox (kind, dedup_key, search_id, destination_id, silent, "
        "held_until, next_attempt_at, created_at) "
        f"SELECT 'listing', :key, :search, id, :silent, :held, :due, :at FROM ({_ROUTED})",
        {
            "key": decision.listing.dedup_key,
            "search": search_id,
            "silent": int(decision.silent),
            "held": decision.held_until,
            "due": decision.send_at or at,
            "at": at,
        },
    )
    return max(cursor.rowcount, 0)


async def _queue_catch_up(
    conn: aiosqlite.Connection,
    search_id: int,
    decisions: Sequence[Decision],
    at: int,
    due: int,
) -> None:
    """One `summary` per destination about the matches a catch-up only recorded."""
    # Oldest first in `decisions`; a summary lists the newest first.
    keys = [
        d.listing.dedup_key
        for d in reversed(decisions)
        if d.verdict == "seeded" and d.reason is None
    ]
    if not keys:
        return
    payload = dumps(
        {
            "search_id": search_id,
            "count": len(keys),
            "keys": keys[:SUMMARY_KEYS],
            "reason": "catch_up",
        }
    )
    await conn.execute(
        "INSERT INTO outbox (kind, search_id, destination_id, payload_json, held_until, "
        "next_attempt_at, created_at) SELECT 'summary', :search, id, :payload, :held, :due, :at "
        f"FROM ({_ROUTED})",
        {
            "search": search_id,
            "payload": payload,
            "held": due if due > at else None,
            "due": due,
            "at": at,
        },
    )


async def _write_rejections(
    conn: aiosqlite.Connection, search_id: int, skipped: Sequence[Decision], at: int
) -> None:
    if not skipped:
        return
    await conn.executemany(
        "INSERT INTO rejections (search_id, dedup_key, reason, params_json, title, price_cents, "
        "price_type, photo_url, url, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        # The price with the reason: "over the price limit" beside the price it was judged
        # at, never an older one.
        "ON CONFLICT(search_id, dedup_key) DO UPDATE SET reason = excluded.reason, "
        "params_json = excluded.params_json, title = excluded.title, "
        "price_cents = excluded.price_cents, price_type = excluded.price_type, "
        "photo_url = excluded.photo_url, url = excluded.url, created_at = excluded.created_at",
        [
            (
                search_id,
                d.listing.dedup_key,
                d.reason or "unknown",
                dumps(dict(d.params)),
                d.listing.title,
                d.listing.price_cents,
                d.listing.price_type,
                d.listing.photo_url,
                d.listing.url,
                at,
            )
            for d in skipped
        ],
    )


async def _record_success(
    conn: aiosqlite.Connection,
    search_id: int,
    decisions: Sequence[Decision],
    at: int,
    window_from_ms: int | None,
) -> None:
    new = len(decisions)
    matches = sum(1 for d in decisions if d.verdict in ("sent", "quiet"))
    await conn.execute(
        "UPDATE search_state SET last_check_at = :at, last_success_at = :at, last_error = NULL, "
        "last_error_kind = NULL, consecutive_failures = 0, backoff_until = NULL, "
        "last_window_from_ms = COALESCE(:window, last_window_from_ms), "
        "last_new_at = CASE WHEN :new > 0 THEN :at ELSE last_new_at END, "
        "checks_total = checks_total + 1, listings_seen_total = listings_seen_total + :new "
        "WHERE search_id = :search",
        {"at": at, "window": window_from_ms, "new": new, "search": search_id},
    )
    await conn.execute(
        "INSERT INTO search_daily (day, search_id, checks, new_listings, matches) "
        "SELECT :day, id, 1, :new, :matches FROM searches WHERE id = :search "
        "ON CONFLICT(day, search_id) DO UPDATE SET checks = checks + 1, "
        "new_listings = new_listings + :new, matches = matches + :matches",
        {"day": utc_day(at), "new": new, "matches": matches, "search": search_id},
    )
