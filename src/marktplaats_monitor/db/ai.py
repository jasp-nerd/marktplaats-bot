"""AI verdicts: the cache, and what a verdict does to the alerts it is about.

A verdict arrives after the alert was queued (the alert never waits for the AI, except in
gate mode, and then only a few seconds). What it changes depends on how far the alert got,
decided in one transaction with the claim it races:

* still waiting in the outbox: nothing to do, the alert is rendered with the verdict;
* already sent (or being sent): an `ai_update` row asks the destination to edit it;
* held by gate mode: released now, or cancelled when the verdict is "skip" and no other
  search sending it to that destination still wants it.
"""

from __future__ import annotations

from typing import Any

import aiosqlite

from marktplaats_monitor.db.codec import dumps, loads_dict, now
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import AiVerdictRecord


def _record(row: aiosqlite.Row) -> AiVerdictRecord:
    return AiVerdictRecord(
        id=row["id"],
        dedup_key=row["dedup_key"],
        wish_hash=row["wish_hash"],
        model=row["model"],
        decision=row["decision"],
        verdict=loads_dict(row["verdict_json"]),
        cost_usd=row["cost_usd"],
        created_at=row["created_at"],
    )


class AiVerdicts:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def cached(self, dedup_key: str, wish_hash: str) -> AiVerdictRecord | None:
        """The newest verdict for this listing and question, whichever model gave it.

        Two searches with the same wish ask the same question: the second gets the answer
        for free.
        """
        row = await self._db.fetch_one(
            "SELECT * FROM ai_verdicts WHERE dedup_key = ? AND wish_hash = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (dedup_key, wish_hash),
        )
        return _record(row) if row else None

    async def record(
        self,
        search_id: int,
        dedup_key: str,
        *,
        wish_hash: str,
        model: str,
        decision: str,
        verdict: dict[str, Any],
        cost_usd: float | None,
        gate: bool = False,
    ) -> int:
        """Store a verdict for one search's listing and act on it. Returns how many
        `ai_update` rows were queued (alerts that had already gone out)."""
        at = now()
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO ai_verdicts (dedup_key, wish_hash, model, decision, verdict_json, "
                "cost_usd, created_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(dedup_key, wish_hash, model) DO UPDATE SET "
                "decision = excluded.decision, verdict_json = excluded.verdict_json, "
                "cost_usd = COALESCE(excluded.cost_usd, cost_usd), "
                "created_at = excluded.created_at",
                (dedup_key, wish_hash, model, decision, dumps(verdict), cost_usd, at),
            )
            async with conn.execute(
                "SELECT id FROM ai_verdicts WHERE dedup_key = ? AND wish_hash = ? AND model = ?",
                (dedup_key, wish_hash, model),
            ) as cursor:
                row = await cursor.fetchone()
            verdict_id = row["id"] if row else None
            return await _apply(
                conn,
                search_id,
                dedup_key,
                verdict_id=verdict_id,
                decision=decision,
                gate=gate,
                at=at,
            )

    async def reuse(self, search_id: int, cached: AiVerdictRecord, *, gate: bool = False) -> int:
        """Act on a verdict from the cache for another search's listing, like `record`.

        The cached row is left as it is: its cost was paid once, by the search that asked.
        """
        async with self._db.transaction() as conn:
            return await _apply(
                conn,
                search_id,
                cached.dedup_key,
                verdict_id=cached.id,
                decision=cached.decision,
                gate=gate,
                at=now(),
            )

    async def failed(self, search_id: int, dedup_key: str, *, gate: bool = False) -> None:
        """No verdict (the model failed or timed out): a gated alert goes out anyway."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE search_listings SET ai_state = 'failed' "
                "WHERE search_id = ? AND dedup_key = ?",
                (search_id, dedup_key),
            )
            if gate:
                await _settle_gate(conn, search_id, dedup_key, skip=False, at=now())

    async def add_spend(self, cost_usd: float, *, at: int | None = None) -> None:
        """Book what one answer from the model cost, when it arrives."""
        await self._db.execute(
            "INSERT INTO ai_spend (cost_usd, created_at) VALUES (?, ?)",
            (cost_usd, at if at is not None else now()),
        )

    async def spent_since(self, since: int) -> tuple[int, float]:
        """How many paid answers came since a moment, and what they cost in dollars."""
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(cost_usd), 0) AS cost FROM ai_spend "
            "WHERE created_at >= ?",
            (since,),
        )
        return (int(row["n"]), float(row["cost"])) if row else (0, 0.0)


# The pending alerts for one listing that a gate verdict of `:search` is about: its own,
# and any at a destination it routes to (one alert per listing and destination, so a
# search that queued second shares the first one's row).
_GATED = (
    "kind = 'listing' AND dedup_key = :key AND status = 'pending' AND (search_id = :search "
    "  OR (SELECT route_all FROM searches WHERE id = :search) = 1 "
    "  OR destination_id IN (SELECT destination_id FROM search_destinations "
    "    WHERE search_id = :search))"
)

# The searches that still want the alert in the outbox row being updated: they sent this
# listing on, route to the row's destination, and are not gated by an AI that said skip.
# Muting a search (db/searches.py) asks the same question.
WANTED_BY = (
    "SELECT sl.search_id FROM search_listings sl JOIN searches s ON s.id = sl.search_id "
    "LEFT JOIN ai_verdicts av ON av.id = sl.ai_verdict_id "
    "WHERE sl.dedup_key = outbox.dedup_key AND sl.verdict = 'sent' "
    "AND (s.route_all = 1 OR EXISTS (SELECT 1 FROM search_destinations sd "
    "  WHERE sd.search_id = s.id AND sd.destination_id = outbox.destination_id)) "
    "AND NOT (s.ai_mode = 'gate' AND sl.ai_state = 'done' "
    "  AND COALESCE(av.decision, '') = 'skip')"
)


async def _apply(
    conn: aiosqlite.Connection,
    search_id: int,
    dedup_key: str,
    *,
    verdict_id: int | None,
    decision: str,
    gate: bool,
    at: int,
) -> int:
    """Tie a verdict to a search's listing and act on its alerts; returns how many
    `ai_update` rows were queued."""
    await conn.execute(
        "UPDATE search_listings SET ai_state = 'done', ai_verdict_id = ? "
        "WHERE search_id = ? AND dedup_key = ?",
        (verdict_id, search_id, dedup_key),
    )
    if gate:
        await _settle_gate(conn, search_id, dedup_key, skip=decision == "skip", at=at)
    cursor = await conn.execute(
        "INSERT OR IGNORE INTO outbox (kind, dedup_key, search_id, destination_id, "
        "reply_to, silent, next_attempt_at, created_at) "
        "SELECT 'ai_update', dedup_key, search_id, destination_id, id, 1, ?, ? "
        "FROM outbox WHERE kind = 'listing' AND search_id = ? AND dedup_key = ? "
        "AND status IN ('sending', 'sent')",
        (at, at, search_id, dedup_key),
    )
    return max(cursor.rowcount, 0)


async def _settle_gate(
    conn: aiosqlite.Connection, search_id: int, dedup_key: str, *, skip: bool, at: int
) -> None:
    """Release a gated alert that is still waiting, or turn it down.

    Released, never earlier than the end of quiet hours: an alert held through the night
    was held for the person, not for the AI. Turned down only where no other search wants
    it: two searches sending one listing to one destination share a row, and one search's
    AI saying skip must not cost the other its alert. Such a row is handed to a search
    that still wants it, so the alert shows that search.
    """
    names = {"at": at, "search": search_id, "key": dedup_key}
    if not skip:
        await conn.execute(
            "UPDATE outbox SET next_attempt_at = MAX(:at, COALESCE(held_until, 0)) "
            f"WHERE {_GATED} AND next_attempt_at > MAX(:at, COALESCE(held_until, 0))",
            names,
        )
        return
    await conn.execute(
        f"UPDATE outbox SET search_id = ({WANTED_BY} ORDER BY sl.search_id LIMIT 1) "
        f"WHERE {_GATED} AND COALESCE(search_id, 0) NOT IN ({WANTED_BY}) "
        f"AND EXISTS ({WANTED_BY})",
        names,
    )
    await conn.execute(
        "UPDATE outbox SET status = 'cancelled', last_error = 'the AI said skip' "
        f"WHERE {_GATED} AND NOT EXISTS ({WANTED_BY})",
        names,
    )
    async with conn.execute(
        "SELECT 1 FROM outbox WHERE kind = 'listing' AND search_id = :search "
        "AND dedup_key = :key AND status IN ('sending', 'sent')",
        names,
    ) as cursor:
        if await cursor.fetchone() is not None:
            # Too late: it went out on the timeout. The ai_update says what the AI thought.
            return
    await conn.execute(
        "UPDATE search_listings SET verdict = 'skipped', reason = 'ai_skip' "
        "WHERE search_id = ? AND dedup_key = ?",
        (search_id, dedup_key),
    )
    await conn.execute(
        "INSERT INTO rejections (search_id, dedup_key, reason, params_json, title, price_cents, "
        "price_type, photo_url, url, created_at) "
        "SELECT ?, dedup_key, 'ai_skip', '{}', title, price_cents, price_type, "
        "json_extract(photo_urls_json, '$[0]'), url, ? FROM listings WHERE dedup_key = ? "
        "ON CONFLICT(search_id, dedup_key) DO UPDATE SET reason = excluded.reason, "
        "params_json = excluded.params_json, created_at = excluded.created_at",
        (search_id, at, dedup_key),
    )
