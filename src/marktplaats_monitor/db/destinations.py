"""Destinations (where alerts go) and routing (which searches and watches go where).

Routing is explicit. A search either goes to every active destination, including ones added
later (`route_all`), or to the ones chosen for it, which may be none. vinted-bot read "none
ticked" as "everywhere", so unticking the last box broadcast a search to every channel.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

import aiosqlite

from marktplaats_monitor.db.codec import dumps, loads_dict, now, placeholders
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import Destination, DestinationKind

Owner = Literal["search", "watch"]

# The owner table, its routing table and the routing table's owner column.
_TABLES: dict[Owner, tuple[str, str, str]] = {
    "search": ("searches", "search_destinations", "search_id"),
    "watch": ("watches", "watch_destinations", "watch_id"),
}


def _destination(row: aiosqlite.Row) -> Destination:
    return Destination(
        id=row["id"],
        kind=row["kind"],
        name=row["name"],
        config=loads_dict(row["config_json"]),
        active=bool(row["active"]),
        notify_status=bool(row["notify_status"]),
        failure_count=row["failure_count"],
        deactivated_reason=row["deactivated_reason"],
        paused_until=row["paused_until"],
        paused_reason=row["paused_reason"],
        last_success_at=row["last_success_at"],
    )


class Destinations:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def add(
        self,
        *,
        kind: DestinationKind,
        name: str,
        config: dict[str, Any],
        notify_status: bool | None = None,
    ) -> int:
        """Store a destination. Status notices are on when no other active destination gets
        them yet, so "every search is failing" reaches somebody."""
        async with self._db.transaction() as conn:
            if notify_status is None:
                async with conn.execute(
                    "SELECT 1 FROM destinations WHERE active = 1 AND notify_status = 1 LIMIT 1"
                ) as cursor:
                    notify_status = kind != "rss" and await cursor.fetchone() is None
            cursor = await conn.execute(
                "INSERT INTO destinations (kind, name, config_json, notify_status, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (kind, name, dumps(config), int(notify_status), now()),
            )
            return cursor.lastrowid or 0

    async def all(self, *, active_only: bool = False) -> list[Destination]:
        sql = "SELECT * FROM destinations"
        if active_only:
            sql += " WHERE active = 1"
        return [_destination(row) for row in await self._db.fetch_all(sql + " ORDER BY id")]

    async def get(self, destination_id: int) -> Destination | None:
        row = await self._db.fetch_one("SELECT * FROM destinations WHERE id = ?", (destination_id,))
        return _destination(row) if row else None

    async def set_config(self, destination_id: int, config: dict[str, Any]) -> None:
        await self._db.execute(
            "UPDATE destinations SET config_json = ? WHERE id = ?", (dumps(config), destination_id)
        )

    async def merge_config(self, destination_id: int, changes: dict[str, Any]) -> None:
        """Change some keys of a destination's config and keep the rest, in one transaction.

        Telegram pairing used to overwrite the whole config and lose the style and tiers
        chosen before the chat was paired.
        """
        async with self._db.transaction() as conn:
            async with conn.execute(
                "SELECT config_json FROM destinations WHERE id = ?", (destination_id,)
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return
            merged = {**loads_dict(row["config_json"]), **changes}
            await conn.execute(
                "UPDATE destinations SET config_json = ? WHERE id = ?",
                (dumps(merged), destination_id),
            )

    async def rename(self, destination_id: int, name: str) -> None:
        await self._db.execute(
            "UPDATE destinations SET name = ? WHERE id = ?", (name, destination_id)
        )

    async def set_notify_status(self, destination_id: int, enabled: bool) -> None:
        await self._db.execute(
            "UPDATE destinations SET notify_status = ? WHERE id = ?",
            (int(enabled), destination_id),
        )

    async def set_active(self, destination_id: int, active: bool) -> None:
        """Switch a destination back on (or off by hand); a reactivation clears the reason."""
        await self._db.execute(
            "UPDATE destinations SET active = ?, deactivated_reason = NULL, failure_count = 0 "
            "WHERE id = ?",
            (int(active), destination_id),
        )

    async def deactivate(self, destination_id: int, reason: str) -> None:
        """Stop sending to a destination for good, and drop what was queued for it.

        Used when the far end says the target is gone: a deleted webhook, a bot the user
        blocked. Retrying those forever is what gets an address rate-limited or banned.
        """
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE destinations SET active = 0, deactivated_reason = ? WHERE id = ?",
                (reason[:500], destination_id),
            )
            await conn.execute(
                "UPDATE outbox SET status = 'cancelled', last_error = ?, lease_expires_at = NULL "
                "WHERE destination_id = ? AND status IN ('pending', 'sending')",
                (f"destination disabled: {reason[:200]}", destination_id),
            )

    async def note_failure(self, destination_id: int) -> int:
        """Count a failed delivery. Returns the count, for auto-pausing a broken channel."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE destinations SET failure_count = failure_count + 1 WHERE id = ?",
                (destination_id,),
            )
            async with conn.execute(
                "SELECT failure_count FROM destinations WHERE id = ?", (destination_id,)
            ) as cursor:
                row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def note_success(self, destination_id: int) -> None:
        """A delivery or a test got through: the failure count and any pause are over."""
        await self._db.execute(
            "UPDATE destinations SET failure_count = 0, paused_until = NULL, "
            "paused_reason = NULL, last_success_at = ? WHERE id = ?",
            (now(), destination_id),
        )

    async def pause(self, destination_id: int, *, until: int, reason: str) -> None:
        """Send nothing to a destination until `until`, because its server asked.

        What is queued waits rather than failing; anything stale by then expires on its own.
        """
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE destinations SET paused_until = ?, paused_reason = ? WHERE id = ?",
                (until, reason[:500], destination_id),
            )
            await conn.execute(
                "UPDATE outbox SET status = 'pending', lease_expires_at = NULL, "
                "next_attempt_at = MAX(next_attempt_at, ?), last_error = ? "
                "WHERE destination_id = ? AND status IN ('pending', 'sending')",
                (until, reason[:500], destination_id),
            )

    async def delete(self, destination_id: int) -> None:
        await self._db.execute("DELETE FROM destinations WHERE id = ?", (destination_id,))

    async def status_destination_ids(self) -> list[int]:
        rows = await self._db.fetch_all(
            "SELECT id FROM destinations WHERE active = 1 AND notify_status = 1 ORDER BY id"
        )
        return [row["id"] for row in rows]

    # --- Routing ------------------------------------------------------------------

    async def set_routes(
        self, owner: Owner, owner_id: int, destination_ids: Iterable[int], *, route_all: bool
    ) -> list[int]:
        """Replace where a search or watch sends, in one go. Returns the chosen ids as stored.

        `route_all` sends to every active destination, now and later, and the list is kept
        for when it is switched off. Ids that name no destination are dropped rather than
        failing halfway, which once left a search half-routed after a stale form.
        """
        table, routes, column = _TABLES[owner]
        wanted = sorted(set(destination_ids))
        async with self._db.transaction() as conn:
            await conn.execute(
                f"UPDATE {table} SET route_all = ? WHERE id = ?", (int(route_all), owner_id)
            )
            await conn.execute(f"DELETE FROM {routes} WHERE {column} = ?", (owner_id,))
            if wanted:
                await conn.execute(
                    f"INSERT INTO {routes} ({column}, destination_id) "
                    f"SELECT ?, id FROM destinations WHERE id IN ({placeholders(wanted)}) "
                    f"AND EXISTS (SELECT 1 FROM {table} WHERE id = ?)",
                    (owner_id, *wanted, owner_id),
                )
        return await self.chosen(owner, owner_id)

    async def chosen(self, owner: Owner, owner_id: int) -> list[int]:
        """The destinations picked for a search or watch (whatever `route_all` says)."""
        _, routes, column = _TABLES[owner]
        rows = await self._db.fetch_all(
            f"SELECT destination_id FROM {routes} WHERE {column} = ? ORDER BY destination_id",
            (owner_id,),
        )
        return [row["destination_id"] for row in rows]

    async def routed(self, owner: Owner, owner_id: int) -> list[int]:
        """Where a search's or watch's alerts actually go now: active destinations only."""
        table, routes, column = _TABLES[owner]
        rows = await self._db.fetch_all(
            f"SELECT d.id FROM destinations d WHERE d.active = 1 AND d.kind != 'rss' AND ("
            f"(SELECT route_all FROM {table} WHERE id = :owner) = 1 OR d.id IN "
            f"(SELECT destination_id FROM {routes} WHERE {column} = :owner)) ORDER BY d.id",
            {"owner": owner_id},
        )
        return [row["id"] for row in rows]
