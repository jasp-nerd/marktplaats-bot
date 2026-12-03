"""The numbers behind the stats page and the status views."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

from marktplaats_monitor.db.codec import now
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import (
    Activity,
    DailyChecks,
    DailyFinds,
    DailyMedian,
    DeliveryCounts,
    HeatCell,
    Totals,
)


def _percentile(sorted_values: list[int], fraction: float) -> int:
    index = min(len(sorted_values) - 1, round(fraction * (len(sorted_values) - 1)))
    return sorted_values[index]


class Stats:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def activity(self, tz: ZoneInfo, *, days: int = 30, at: int | None = None) -> Activity:
        """Finds per day per search, when they happen, what they cost, how fast we were.

        One read of recent finds, grouped in Python: SQLite has no time zones, and the whole
        point of "finds by hour" is the reader's own clock.
        """
        since = (at if at is not None else now()) - days * 86_400
        rows = await self._db.fetch_all(
            "SELECT sl.search_id, sl.created_at, sl.price_cents, sl.price_type, l.posted_at "
            "FROM search_listings sl LEFT JOIN listings l ON l.dedup_key = sl.dedup_key "
            "WHERE sl.verdict IN ('sent', 'quiet', 'summarized') AND sl.created_at >= ?",
            (since,),
        )
        finds: dict[tuple[str, int], int] = defaultdict(int)
        heat: dict[tuple[int, int], int] = defaultdict(int)
        prices: dict[tuple[str, int], list[int]] = defaultdict(list)
        latencies: list[int] = []
        for row in rows:
            local = datetime.fromtimestamp(row["created_at"], tz)
            day = local.date().isoformat()
            finds[(day, row["search_id"])] += 1
            heat[(local.weekday(), local.hour)] += 1
            if row["price_cents"] and row["price_type"] in ("FIXED", "MIN_BID"):
                prices[(day, row["search_id"])].append(row["price_cents"])
            if row["posted_at"] is not None and row["created_at"] >= row["posted_at"]:
                latencies.append(row["created_at"] - row["posted_at"])
        latencies.sort()
        return Activity(
            daily_finds=[
                DailyFinds(day=day, search_id=search_id, count=count)
                for (day, search_id), count in sorted(finds.items())
            ],
            heatmap=[
                HeatCell(weekday=weekday, hour=hour, count=count)
                for (weekday, hour), count in sorted(heat.items())
            ],
            daily_medians=[
                DailyMedian(day=day, search_id=search_id, median_cents=round(statistics.median(v)))
                for (day, search_id), v in sorted(prices.items())
            ],
            latency_p50_s=_percentile(latencies, 0.5) if latencies else None,
            latency_p90_s=_percentile(latencies, 0.9) if latencies else None,
            latency_samples=len(latencies),
        )

    async def daily_checks(
        self, *, days: int = 30, search_id: int | None = None
    ) -> list[DailyChecks]:
        """Checks, failures, new listings and matches per search per UTC day."""
        rows = await self._db.fetch_all(
            "SELECT * FROM search_daily WHERE day >= date('now', ?) "
            "AND (? IS NULL OR search_id = ?) ORDER BY day, search_id",
            (f"-{days} days", search_id, search_id),
        )
        return [
            DailyChecks(
                day=row["day"],
                search_id=row["search_id"],
                checks=row["checks"],
                failures=row["failures"],
                new_listings=row["new_listings"],
                matches=row["matches"],
            )
            for row in rows
        ]

    async def delivery_counts(self) -> list[DeliveryCounts]:
        """Sent, failed and waiting notifications per destination, over the kept history."""
        rows = await self._db.fetch_all(
            "SELECT d.id, d.name, d.kind, "
            "SUM(o.status = 'sent') AS sent, SUM(o.status = 'failed') AS failed, "
            "SUM(o.status IN ('pending', 'sending')) AS pending "
            "FROM destinations d LEFT JOIN outbox o ON o.destination_id = d.id "
            "GROUP BY d.id ORDER BY d.id"
        )
        return [
            DeliveryCounts(
                destination_id=row["id"],
                name=row["name"],
                kind=row["kind"],
                sent=row["sent"] or 0,
                failed=row["failed"] or 0,
                pending=row["pending"] or 0,
            )
            for row in rows
        ]

    async def delivery_for_search(self, search_id: int) -> DeliveryCounts:
        """Sent, failed and waiting alerts for one search, across its destinations."""
        row = await self._db.fetch_one(
            "SELECT SUM(status = 'sent') AS sent, SUM(status = 'failed') AS failed, "
            "SUM(status IN ('pending', 'sending')) AS pending FROM outbox WHERE search_id = ?",
            (search_id,),
        )
        return DeliveryCounts(
            destination_id=0,
            name="",
            kind="",
            sent=(row["sent"] if row else 0) or 0,
            failed=(row["failed"] if row else 0) or 0,
            pending=(row["pending"] if row else 0) or 0,
        )

    async def totals(self, tz: ZoneInfo) -> Totals:
        """The headline numbers. "Today" starts at midnight on the reader's clock."""
        midnight = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        row = await self._db.fetch_one(
            "SELECT "
            "(SELECT COUNT(*) FROM searches) AS searches, "
            "(SELECT COUNT(*) FROM searches WHERE paused = 0) AS active_searches, "
            "(SELECT COUNT(DISTINCT dedup_key) FROM search_listings "
            "  WHERE verdict IN ('sent', 'quiet', 'summarized')) AS listings_found, "
            "(SELECT COUNT(DISTINCT dedup_key) FROM search_listings "
            "  WHERE verdict IN ('sent', 'quiet', 'summarized') AND created_at >= ?) "
            "  AS found_today, "
            "(SELECT COUNT(*) FROM outbox WHERE status = 'sent') AS sent, "
            "(SELECT COUNT(*) FROM outbox WHERE status IN ('pending', 'sending')) AS pending, "
            "(SELECT COUNT(*) FROM watches WHERE active = 1) AS watches, "
            "(SELECT COUNT(*) FROM blocked_sellers) AS blocked",
            (int(midnight.timestamp()),),
        )
        if row is None:  # pragma: no cover - an aggregate always returns one row
            raise RuntimeError("SQLite returned no row for an aggregate")
        return Totals(
            searches=row["searches"],
            active_searches=row["active_searches"],
            listings_found=row["listings_found"],
            found_today=row["found_today"],
            notifications_sent=row["sent"],
            notifications_pending=row["pending"],
            watches=row["watches"],
            blocked_sellers=row["blocked"],
        )
