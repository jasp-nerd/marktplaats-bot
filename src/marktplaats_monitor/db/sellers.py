"""The seller blocklist: never alert on these sellers again, in any search."""

from __future__ import annotations

from marktplaats_monitor.db.codec import now
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import BlockedSeller, Market


class Sellers:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def block(
        self, market: Market, seller_id: int, *, name: str | None = None, reason: str | None = None
    ) -> int:
        """Block a seller, and drop the alerts about them still waiting to go out.

        Someone who blocks a seller from an alert does not want the next three of their
        listings delivered first. Returns how many queued alerts were dropped.
        """
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO blocked_sellers (market, seller_id, name, reason, created_at) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(market, seller_id) DO UPDATE SET "
                "name = COALESCE(excluded.name, name), reason = excluded.reason",
                (market, seller_id, name, reason, now()),
            )
            cursor = await conn.execute(
                "UPDATE outbox SET status = 'cancelled', last_error = 'seller blocked' "
                "WHERE status = 'pending' AND kind = 'listing' AND dedup_key IN ("
                "  SELECT dedup_key FROM listings WHERE seller_id = ? "
                "  AND (CASE WHEN site = 'nl' THEN 'nl' ELSE 'be' END) = ?)",
                (seller_id, market),
            )
            return max(cursor.rowcount, 0)

    async def unblock(self, market: Market, seller_id: int) -> None:
        await self._db.execute(
            "DELETE FROM blocked_sellers WHERE market = ? AND seller_id = ?", (market, seller_id)
        )

    async def all(self) -> list[BlockedSeller]:
        rows = await self._db.fetch_all("SELECT * FROM blocked_sellers ORDER BY created_at DESC")
        return [
            BlockedSeller(
                market=row["market"],
                seller_id=row["seller_id"],
                name=row["name"],
                reason=row["reason"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def blocked(self) -> frozenset[tuple[Market, int]]:
        """Every blocked seller as (market, seller id), for the judge."""
        rows = await self._db.fetch_all("SELECT market, seller_id FROM blocked_sellers")
        return frozenset((row["market"], row["seller_id"]) for row in rows)
