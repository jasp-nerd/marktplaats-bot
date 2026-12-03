"""Keeping the database small: every prune in one place, run hourly by the app.

vinted-bot never pruned outbox history, its seller cache or a few state keys, and every
stats query scanned the outbox, so a busy install slowed down month by month.
"""

from __future__ import annotations

from dataclasses import dataclass

from marktplaats_monitor.db.codec import SEQ_FLOOR_KEY, now
from marktplaats_monitor.db.connection import Database

# Delivered, failed and cancelled alerts are history once the dashboard's "delivered" view
# has had its say; stats are counted per day in search_daily.
OUTBOX_HISTORY_S = 7 * 86_400
# "Why wasn't this sent?" only needs recent history, per search, so one busy search cannot
# push every other search's reasons out.
REJECTIONS_PER_SEARCH = 200
REJECTIONS_MAX_AGE_S = 7 * 86_400
STATUS_NOTICE_MAX_AGE_S = 86_400
# The AI budget is per day; a week of the spend ledger is plenty to look back on.
AI_SPEND_MAX_AGE_S = 7 * 86_400
SEARCH_DAILY_KEEP_DAYS = 400
# The furthest back a check's offeredSince window reaches: three intervals of a search
# checked once a day (engine/poller.py). A seen-set entry younger than that is kept
# whatever the retention, or a listing could come back as new.
SEEN_MIN_KEEP_S = 3 * 86_400


@dataclass(frozen=True, slots=True)
class Pruned:
    listings: int
    search_listings: int
    outbox: int
    rejections: int


class Housekeeping:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def prune(self, *, retention_days: int, at: int | None = None) -> Pruned:
        """Forget what is older than the retention, except what someone still needs.

        Kept: saved listings, watched listings, and listings an alert is still waiting to
        go out for (vinted-bot deleted those, and the alert could never render). A search's
        seen-set is safe to forget once it is older than the furthest the offeredSince
        window reaches back (`SEEN_MIN_KEEP_S`), so an old listing cannot come back as new.
        """
        moment = at if at is not None else now()
        cutoff = moment - retention_days * 86_400
        async with self._db.transaction() as conn:
            outbox = await conn.execute(
                "DELETE FROM outbox WHERE status IN ('sent', 'failed', 'cancelled') "
                "AND created_at < ?",
                (moment - OUTBOX_HISTORY_S,),
            )
            seen = await conn.execute(
                "DELETE FROM search_listings WHERE created_at < ?",
                (min(cutoff, moment - SEEN_MIN_KEEP_S),),
            )
            # The highest seq, kept so numbering never restarts below an open feed's cursor.
            await conn.execute(
                "INSERT INTO state (key, value) SELECT ?, CAST(MAX(seq) AS TEXT) FROM listings "
                "WHERE true HAVING MAX(seq) IS NOT NULL "
                "ON CONFLICT(key) DO UPDATE SET value = CAST(MAX("
                "CAST(value AS INTEGER), CAST(excluded.value AS INTEGER)) AS TEXT)",
                (SEQ_FLOOR_KEY,),
            )
            listings = await conn.execute(
                "DELETE FROM listings WHERE first_seen_at < ? "
                "AND dedup_key NOT IN (SELECT dedup_key FROM listing_marks WHERE mark = 'saved') "
                "AND NOT EXISTS (SELECT 1 FROM watches w WHERE w.kind = 'listing' "
                "  AND w.target_id = listings.item_id "
                "  AND w.market = CASE WHEN listings.site = 'nl' THEN 'nl' ELSE 'be' END) "
                "AND NOT EXISTS (SELECT 1 FROM outbox o WHERE o.dedup_key = listings.dedup_key "
                "  AND o.status IN ('pending', 'sending'))",
                (cutoff,),
            )
            old_rejections = await conn.execute(
                "DELETE FROM rejections WHERE created_at < ?", (moment - REJECTIONS_MAX_AGE_S,)
            )
            excess = await conn.execute(
                "DELETE FROM rejections WHERE id IN (SELECT id FROM (SELECT id, ROW_NUMBER() "
                "OVER (PARTITION BY search_id ORDER BY created_at DESC, id DESC) AS newest "
                "FROM rejections) WHERE newest > ?)",
                (REJECTIONS_PER_SEARCH,),
            )
            await conn.execute(
                "DELETE FROM status_notices WHERE created_at < ?",
                (moment - STATUS_NOTICE_MAX_AGE_S,),
            )
            await conn.execute("DELETE FROM web_sessions WHERE expires_at < ?", (moment,))
            await conn.execute(
                "DELETE FROM ai_spend WHERE created_at < ?", (moment - AI_SPEND_MAX_AGE_S,)
            )
            await conn.execute(
                "DELETE FROM watch_seen WHERE seen_at < ? AND watch_id IN "
                "(SELECT id FROM watches WHERE active = 0)",
                (cutoff,),
            )
            await conn.execute(
                "DELETE FROM search_daily WHERE day < date(?, 'unixepoch', ?)",
                (moment, f"-{SEARCH_DAILY_KEEP_DAYS} days"),
            )
        return Pruned(
            listings=max(listings.rowcount, 0),
            search_listings=max(seen.rowcount, 0),
            outbox=max(outbox.rowcount, 0),
            rejections=max(old_rejections.rowcount, 0) + max(excess.rowcount, 0),
        )

    async def optimize(self) -> None:
        """Let SQLite refresh its statistics and fold the write-ahead log back in.

        Without a checkpoint now and then the -wal file of a database written every few
        seconds grows for as long as a reader keeps it from being reset.
        """
        await self._db.execute("PRAGMA optimize")
        await self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
