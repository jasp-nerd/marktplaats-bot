"""AI verdicts: the cache, and what a verdict does to the alerts it is about.

A verdict arrives after the alert was queued (the alert never waits for the AI, except in
gate mode, and then only a few seconds). What it changes depends on how far the alert got,
decided in one transaction with the claim it races:

* still waiting in the outbox: nothing to do, the alert is rendered with the verdict;
* already sent (or being sent): an `ai_update` row asks the destination to edit it;
* held by gate mode: released now, or cancelled when the verdict is "skip".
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
                "cost_usd = excluded.cost_usd, created_at = excluded.created_at",
                (dedup_key, wish_hash, model, decision, dumps(verdict), cost_usd, at),
            )
            async with conn.execute(
                "SELECT id FROM ai_verdicts WHERE dedup_key = ? AND wish_hash = ? AND model = ?",
                (dedup_key, wish_hash, model),
            ) as cursor:
                row = await cursor.fetchone()
            verdict_id = row["id"] if row else None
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

    async def spent_since(self, since: int) -> tuple[int, float]:
        """How many verdicts were asked for since a moment, and what they cost in dollars."""
        row = await self._db.fetch_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(cost_usd), 0) AS cost FROM ai_verdicts "
            "WHERE created_at >= ?",
            (since,),
        )
        return (int(row["n"]), float(row["cost"])) if row else (0, 0.0)


async def _settle_gate(
    conn: aiosqlite.Connection, search_id: int, dedup_key: str, *, skip: bool, at: int
) -> None:
    """Release a gated alert that is still waiting, or turn it down.

    Released, never earlier than the end of quiet hours: an alert held through the night
    was held for the person, not for the AI.
    """
    if not skip:
        await conn.execute(
            "UPDATE outbox SET next_attempt_at = MAX(:at, COALESCE(held_until, 0)) "
            "WHERE kind = 'listing' AND search_id = :search AND dedup_key = :key "
            "AND status = 'pending' AND next_attempt_at > MAX(:at, COALESCE(held_until, 0))",
            {"at": at, "search": search_id, "key": dedup_key},
        )
        return
    cursor = await conn.execute(
        "UPDATE outbox SET status = 'cancelled', last_error = 'the AI said skip' "
        "WHERE kind = 'listing' AND search_id = ? AND dedup_key = ? AND status = 'pending'",
        (search_id, dedup_key),
    )
    if cursor.rowcount <= 0:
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
