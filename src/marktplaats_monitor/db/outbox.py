"""The outbox: alerts waiting for a destination to accept them, and status notices.

Rows are claimed in order with a lease. A worker that dies mid-send (a crash, or a sender
raising something unexpected) leaves its rows 'sending' with a lease that runs out, and the
next claim takes them back: vinted-bot only looked at leases at startup, so such alerts sat
there until they expired.
"""

from __future__ import annotations

from dataclasses import dataclass

import aiosqlite

from marktplaats_monitor.db.codec import listing_from_row, loads_dict, now, placeholders
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import PendingNotification, StatusNotice

LEASE_S = 120
# Status notices kept waiting per destination; older ones make way for newer.
STATUS_NOTICES_KEEP = 10

# Due now: pending and its time has come, or claimed by a worker whose lease ran out.
_DUE = (
    "((o.status = 'pending' AND o.next_attempt_at <= :now) "
    " OR (o.status = 'sending' AND o.lease_expires_at < :now))"
)
# An AI update edits a message, so it waits until that message is out.
_READY = "(o.kind != 'ai_update' OR orig.status = 'sent')"

_CLAIM = (
    "SELECT o.id AS outbox_id, o.destination_id, o.kind AS outbox_kind, o.attempts, "
    "o.search_id AS outbox_search_id, o.watch_id AS outbox_watch_id, o.silent, "
    "o.payload_json, o.dedup_key AS outbox_key, orig.sent_ref AS reply_ref, "
    "s.name AS search_name, s.color AS search_color, w.label AS watch_label, "
    "sl.created_at AS detected_at, sl.typical_price_cents, sl.distance_m AS search_distance_m, "
    "sl.ai_state, av.verdict_json, l.* "
    "FROM outbox o "
    "LEFT JOIN outbox orig ON orig.id = o.reply_to "
    "LEFT JOIN listings l ON l.dedup_key = o.dedup_key "
    "LEFT JOIN searches s ON s.id = o.search_id "
    "LEFT JOIN watches w ON w.id = o.watch_id "
    "LEFT JOIN search_listings sl ON sl.search_id = o.search_id AND sl.dedup_key = o.dedup_key "
    "LEFT JOIN ai_verdicts av ON av.id = sl.ai_verdict_id "
)


def _pending(row: aiosqlite.Row) -> PendingNotification:
    listing = listing_from_row(row) if row["outbox_key"] is not None else None
    if listing is not None and row["search_distance_m"] is not None:
        listing = listing.model_copy(update={"distance_m": row["search_distance_m"]})
    verdict = loads_dict(row["verdict_json"]) if row["verdict_json"] else None
    return PendingNotification(
        outbox_id=row["outbox_id"],
        destination_id=row["destination_id"],
        kind=row["outbox_kind"],
        attempts=row["attempts"],
        listing=listing,
        search_id=row["outbox_search_id"],
        source_name=row["search_name"] or row["watch_label"] or "",
        search_color=row["search_color"],
        watch_id=row["outbox_watch_id"],
        detected_at=row["detected_at"] or (row["first_seen_at"] if listing else None),
        posted_at=row["posted_at"] if listing else None,
        typical_price_cents=row["typical_price_cents"],
        distance_m=row["search_distance_m"],
        silent=bool(row["silent"]),
        payload=loads_dict(row["payload_json"]),
        reply_ref=row["reply_ref"],
        ai_state=row["ai_state"],
        ai_verdict=verdict,
        bid_count=row["bid_count"] if listing else None,
        highest_bid_cents=row["highest_bid_cents"] if listing else None,
        seller_since=row["seller_since"] if listing else None,
    )


@dataclass(frozen=True, slots=True)
class FailedAlert:
    """An alert that could not be delivered, as the Alerts page lists it."""

    created_at: int
    destination_id: int
    destination_name: str
    # The listing's title, or the search's name for a summary.
    title: str
    error: str | None


class Outbox:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def destinations_with_work(self, *, at: int | None = None) -> list[int]:
        rows = await self._db.fetch_all(
            f"SELECT DISTINCT o.destination_id FROM outbox o "
            f"LEFT JOIN outbox orig ON orig.id = o.reply_to WHERE {_DUE} AND {_READY}",
            {"now": at if at is not None else now()},
        )
        return [row["destination_id"] for row in rows]

    async def claim(
        self, destination_id: int, limit: int, *, lease_s: int = LEASE_S, at: int | None = None
    ) -> list[PendingNotification]:
        """Take the next few notifications for a destination, oldest first, under a lease."""
        moment = at if at is not None else now()
        async with self._db.transaction() as conn:
            async with conn.execute(
                f"{_CLAIM} WHERE o.destination_id = :destination AND {_DUE} AND {_READY} "
                "ORDER BY o.id LIMIT :limit",
                {"destination": destination_id, "now": moment, "limit": limit},
            ) as cursor:
                rows = list(await cursor.fetchall())
            if rows:
                await conn.executemany(
                    "UPDATE outbox SET status = 'sending', lease_expires_at = ? WHERE id = ?",
                    [(moment + lease_s, row["outbox_id"]) for row in rows],
                )
        return [_pending(row) for row in rows]

    async def mark_sent(self, outbox_ids: list[int], *, refs: dict[int, str] | None = None) -> None:
        """Delivered. `refs` keeps the destination's message id per row, for later edits."""
        if not outbox_ids:
            return
        moment = now()
        known = refs or {}
        await self._db.execute_many(
            "UPDATE outbox SET status = 'sent', sent_at = ?, lease_expires_at = NULL, "
            "sent_ref = ? WHERE id = ?",
            [(moment, known.get(outbox_id), outbox_id) for outbox_id in outbox_ids],
        )

    async def mark_retry(
        self, outbox_ids: list[int], *, delay_s: float, error: str, attempted: bool = True
    ) -> None:
        """Put notifications back in the queue, counting a try only if one was made."""
        if not outbox_ids:
            return
        next_attempt = int(now() + delay_s)
        await self._db.execute_many(
            "UPDATE outbox SET status = 'pending', attempts = attempts + ?, "
            "next_attempt_at = ?, lease_expires_at = NULL, last_error = ? WHERE id = ?",
            [(int(attempted), next_attempt, error[:500], outbox_id) for outbox_id in outbox_ids],
        )

    async def mark_failed(self, outbox_ids: list[int], error: str) -> None:
        if not outbox_ids:
            return
        await self._db.execute_many(
            "UPDATE outbox SET status = 'failed', lease_expires_at = NULL, last_error = ? "
            "WHERE id = ?",
            [(error[:500], outbox_id) for outbox_id in outbox_ids],
        )

    async def mark_cancelled(self, outbox_ids: list[int], reason: str) -> None:
        """Take notifications out of the queue on purpose: not sent, and not a failure.

        For alerts a destination asked not to get, such as a non-deal for one that only
        wants steals. Counting those as failures made healthy destinations look broken.
        """
        if not outbox_ids:
            return
        await self._db.execute_many(
            "UPDATE outbox SET status = 'cancelled', lease_expires_at = NULL, last_error = ? "
            "WHERE id = ?",
            [(reason[:500], outbox_id) for outbox_id in outbox_ids],
        )

    async def discard_pending_for(self, destination_id: int, reason: str) -> int:
        """Throw away what is queued for a destination without sending it."""
        return await self._db.execute(
            "UPDATE outbox SET status = 'cancelled', last_error = ? "
            "WHERE destination_id = ? AND status = 'pending'",
            (reason[:500], destination_id),
        )

    async def expire_stale(self, older_than_minutes: int, *, at: int | None = None) -> int:
        """Drop notifications too old to be worth sending.

        An alert about a listing from two hours ago is not news, and a destination that was
        offline should not dump its whole backlog on return. Age counts from the end of
        quiet hours for anything held through them. A lease that ran out long ago counts
        too: its worker is not coming back. One that was tried and kept failing is
        `failed`, with its last error, so the Alerts page shows it.
        """
        cutoff = (at if at is not None else now()) - older_than_minutes * 60
        return await self._db.execute(
            "UPDATE outbox SET status = CASE WHEN attempts > 0 THEN 'failed' ELSE 'cancelled' "
            "END, last_error = CASE WHEN attempts > 0 THEN last_error "
            "ELSE 'expired before delivery' END, lease_expires_at = NULL "
            "WHERE status IN ('pending', 'sending') AND COALESCE(held_until, created_at) < ?",
            (cutoff,),
        )

    async def depth(self) -> int:
        value = await self._db.fetch_value(
            "SELECT COUNT(*) FROM outbox WHERE status IN ('pending', 'sending')"
        )
        return int(value or 0)

    async def due_now(self, at: int) -> int:
        """Notifications being sent, or waiting to be sent, right now.

        Not the whole outbox: one held for quiet hours is safe in the database across a
        restart, and counting it would keep anyone with overnight quiet hours from ever
        being updated at night.
        """
        value = await self._db.fetch_value(
            "SELECT COUNT(*) FROM outbox WHERE status = 'sending' "
            "OR (status = 'pending' AND next_attempt_at <= ?)",
            (at,),
        )
        return int(value or 0)

    async def last_sent_at(self) -> int | None:
        value = await self._db.fetch_value("SELECT MAX(sent_at) FROM outbox WHERE status = 'sent'")
        return int(value) if value is not None else None

    async def last_sent_by_destination(self) -> dict[int, int]:
        """When each destination last took an alert, by destination id."""
        rows = await self._db.fetch_all(
            "SELECT destination_id, MAX(sent_at) AS at FROM outbox "
            "WHERE status = 'sent' AND sent_at IS NOT NULL GROUP BY destination_id"
        )
        return {row["destination_id"]: int(row["at"]) for row in rows}

    async def failed_since(self, since: int, *, limit: int = 50) -> list[FailedAlert]:
        """Alerts given up on since `since`, newest first."""
        rows = await self._db.fetch_all(
            "SELECT o.created_at, o.destination_id, d.name AS destination_name, "
            "COALESCE(l.title, s.name, '') AS title, o.last_error "
            "FROM outbox o JOIN destinations d ON d.id = o.destination_id "
            "LEFT JOIN listings l ON l.dedup_key = o.dedup_key "
            "LEFT JOIN searches s ON s.id = o.search_id "
            "WHERE o.status = 'failed' AND o.created_at >= ? "
            "ORDER BY o.created_at DESC, o.id DESC LIMIT ?",
            (since, limit),
        )
        return [
            FailedAlert(
                created_at=row["created_at"],
                destination_id=row["destination_id"],
                destination_name=row["destination_name"],
                title=row["title"],
                error=row["last_error"],
            )
            for row in rows
        ]

    # --- Status notices ---------------------------------------------------------------

    async def queue_status_notice(self, message: str) -> int:
        """Queue a status notice for every destination that asked for them.

        Returns how many were queued. At most STATUS_NOTICES_KEEP wait per destination: an
        hours-long outage must not leave a backlog of notices for when it ends.
        """
        moment = now()
        async with self._db.transaction() as conn:
            queued = await conn.execute(
                "INSERT INTO status_notices (destination_id, message, next_attempt_at, "
                "created_at) SELECT id, ?, ?, ? FROM destinations "
                "WHERE active = 1 AND notify_status = 1 AND kind != 'rss'",
                (message, moment, moment),
            )
            await conn.execute(
                "DELETE FROM status_notices WHERE id IN (SELECT id FROM (SELECT id, "
                "ROW_NUMBER() OVER (PARTITION BY destination_id ORDER BY id DESC) AS newest "
                "FROM status_notices) WHERE newest > ?)",
                (STATUS_NOTICES_KEEP,),
            )
            return max(queued.rowcount, 0)

    async def due_status_notices(self, *, at: int | None = None) -> list[StatusNotice]:
        """Notices whose next try is due, oldest first."""
        rows = await self._db.fetch_all(
            "SELECT id, destination_id, message, attempts, created_at FROM status_notices "
            "WHERE next_attempt_at <= ? ORDER BY id",
            (at if at is not None else now(),),
        )
        return [
            StatusNotice(
                id=row["id"],
                destination_id=row["destination_id"],
                message=row["message"],
                attempts=row["attempts"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    async def status_notice_done(self, notice_id: int) -> None:
        """Forget a notice: delivered, or not deliverable any more."""
        await self._db.execute("DELETE FROM status_notices WHERE id = ?", (notice_id,))

    async def status_notice_failed(self, notice_id: int, error: str, retry_in_s: int) -> None:
        await self._db.execute(
            "UPDATE status_notices SET attempts = attempts + 1, last_error = ?, "
            "next_attempt_at = ? WHERE id = ?",
            (error[:500], now() + retry_in_s, notice_id),
        )

    async def statuses(self, outbox_ids: list[int]) -> dict[int, str]:
        """The status of each of these rows, for tests and the dashboard's delivery view."""
        if not outbox_ids:
            return {}
        rows = await self._db.fetch_all(
            f"SELECT id, status FROM outbox WHERE id IN ({placeholders(outbox_ids)})",
            outbox_ids,
        )
        return {row["id"]: row["status"] for row in rows}
