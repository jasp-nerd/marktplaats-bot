"""Watched listings and followed sellers."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

import aiosqlite

from marktplaats_monitor import validation
from marktplaats_monitor.db.codec import dumps, now, placeholders
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.listings import store_listings
from marktplaats_monitor.db.models import OutboxKind, Watch, WatchKind, market_of
from marktplaats_monitor.marktplaats.models import Listing, SiteKey

_ROUTED = (
    "SELECT d.id FROM destinations d WHERE d.active = 1 AND d.kind != 'rss' AND ("
    "  (SELECT route_all FROM watches WHERE id = :watch) = 1"
    "  OR d.id IN (SELECT destination_id FROM watch_destinations WHERE watch_id = :watch))"
)


def _watch(row: aiosqlite.Row) -> Watch:
    return Watch(
        id=row["id"],
        kind=row["kind"],
        site=row["site"],
        target_id=row["target_id"],
        label=row["label"],
        last_price_cents=row["last_price_cents"],
        last_price_type=row["last_price_type"],
        last_status=row["last_status"],
        last_checked_at=row["last_checked_at"],
        next_check_at=row["next_check_at"],
        last_error=row["last_error"],
        active=bool(row["active"]),
        route_all=bool(row["route_all"]),
        created_at=row["created_at"],
    )


class Watches:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def add(
        self,
        *,
        kind: WatchKind,
        site: SiteKey,
        target_id: str,
        label: str,
        destination_ids: Iterable[int] = (),
        route_all: bool = True,
    ) -> int:
        """Start watching a listing or a seller; the first check is due straight away.

        Raises `InvalidInputError` if the same thing is already watched.
        """
        at = now()
        label = validation.parse_name(label, fallback=f"{kind} {target_id}")
        async with self._db.transaction() as conn:
            async with conn.execute(
                "SELECT 1 FROM watches WHERE kind = ? AND market = ? AND target_id = ?",
                (kind, market_of(site), target_id),
            ) as cursor:
                if await cursor.fetchone() is not None:
                    raise validation.InvalidInputError(
                        "target_id", "That is already being watched."
                    )
            cursor = await conn.execute(
                "INSERT INTO watches (kind, site, market, target_id, label, route_all, "
                "next_check_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (kind, site, market_of(site), target_id, label, int(route_all), at, at),
            )
            watch_id = cursor.lastrowid or 0
            await conn.executemany(
                "INSERT OR IGNORE INTO watch_destinations (watch_id, destination_id) "
                "SELECT ?, id FROM destinations WHERE id = ?",
                [(watch_id, destination_id) for destination_id in destination_ids],
            )
        return watch_id

    async def all(self, *, active_only: bool = False) -> list[Watch]:
        sql = "SELECT * FROM watches"
        if active_only:
            sql += " WHERE active = 1"
        return [_watch(row) for row in await self._db.fetch_all(sql + " ORDER BY id")]

    async def get(self, watch_id: int) -> Watch | None:
        row = await self._db.fetch_one("SELECT * FROM watches WHERE id = ?", (watch_id,))
        return _watch(row) if row else None

    async def update(self, watch_id: int, *, label: str, active: bool) -> None:
        await self._db.execute(
            "UPDATE watches SET label = ?, active = ? WHERE id = ?",
            (validation.parse_name(label, fallback=f"watch {watch_id}"), int(active), watch_id),
        )

    async def delete(self, watch_id: int) -> None:
        await self._db.execute("DELETE FROM watches WHERE id = ?", (watch_id,))

    async def due(self, *, at: int, limit: int) -> list[Watch]:
        rows = await self._db.fetch_all(
            "SELECT * FROM watches WHERE active = 1 AND next_check_at <= ? "
            "ORDER BY next_check_at LIMIT ?",
            (at, limit),
        )
        return [_watch(row) for row in rows]

    async def record_check(
        self,
        watch_id: int,
        *,
        next_check_at: int,
        price_cents: int | None = None,
        price_type: str | None = None,
        status: str | None = None,
        error: str | None = None,
        active: bool = True,
    ) -> None:
        """Note a watch's check. A failed check keeps the last good price and status."""
        await self._db.execute(
            "UPDATE watches SET last_checked_at = ?, next_check_at = ?, "
            "last_price_cents = COALESCE(?, last_price_cents), "
            "last_price_type = COALESCE(?, last_price_type), "
            "last_status = COALESCE(?, last_status), last_error = ?, active = ? WHERE id = ?",
            (
                now(),
                next_check_at,
                price_cents,
                price_type,
                status,
                error[:500] if error else None,
                int(active),
                watch_id,
            ),
        )

    async def queue_event(
        self, watch: Watch, listing: Listing, *, kind: OutboxKind, payload: dict[str, Any]
    ) -> int:
        """Queue a price drop, reservation or removal of a watched listing.

        The listing is stored (or refreshed) so the alert renders from the same row as every
        other alert. Returns how many destinations it was queued for.
        """
        at = now()
        async with self._db.transaction() as conn:
            await store_listings(conn, [(listing, None)], at)
            cursor = await conn.execute(
                "INSERT INTO outbox (kind, dedup_key, watch_id, destination_id, payload_json, "
                f"next_attempt_at, created_at) SELECT :kind, :key, :watch, id, :payload, :at, :at "
                f"FROM ({_ROUTED})",
                {
                    "kind": kind,
                    "key": listing.dedup_key,
                    "watch": watch.id,
                    "payload": dumps(payload),
                    "at": at,
                },
            )
            return max(cursor.rowcount, 0)

    async def seen_items(self, watch_id: int, item_ids: Sequence[str]) -> set[str]:
        """Which of a followed seller's listings this watch has already seen."""
        if not item_ids:
            return set()
        rows = await self._db.fetch_all(
            f"SELECT item_id FROM watch_seen WHERE watch_id = ? "
            f"AND item_id IN ({placeholders(item_ids)})",
            (watch_id, *item_ids),
        )
        return {row["item_id"] for row in rows}

    async def record_seller_uploads(
        self, watch: Watch, new: Sequence[Listing], *, announce: Sequence[Listing]
    ) -> int:
        """Remember a followed seller's new listings and queue the ones worth announcing.

        The seen-set lives with the watch, not with the stored listings, so a listing is
        announced once however long it stays for sale, even after housekeeping has
        forgotten the stored copy. Returns how many alerts were queued.
        """
        at = now()
        queued = 0
        async with self._db.transaction() as conn:
            await conn.executemany(
                "INSERT OR IGNORE INTO watch_seen (watch_id, item_id, seen_at) VALUES (?, ?, ?)",
                [(watch.id, listing.item_id, at) for listing in new],
            )
            if not announce:
                return 0
            await store_listings(conn, [(listing, None) for listing in announce], at)
            await conn.executemany(
                "UPDATE listings SET watch_id = COALESCE(watch_id, ?) WHERE dedup_key = ?",
                [(watch.id, listing.dedup_key) for listing in announce],
            )
            for listing in announce:
                cursor = await conn.execute(
                    "INSERT INTO outbox (kind, dedup_key, watch_id, destination_id, "
                    "next_attempt_at, created_at) SELECT 'seller_upload', :key, :watch, id, "
                    f":at, :at FROM ({_ROUTED})",
                    {"key": listing.dedup_key, "watch": watch.id, "at": at},
                )
                queued += max(cursor.rowcount, 0)
        return queued
