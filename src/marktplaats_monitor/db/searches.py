"""Searches and what happened when they were last checked."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import aiosqlite

from marktplaats_monitor import validation
from marktplaats_monitor.db.ai import WANTED_BY
from marktplaats_monitor.db.codec import dumps, loads_dict, loads_list, now, utc_day
from marktplaats_monitor.db.connection import Database
from marktplaats_monitor.db.models import Search, SearchState
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft, SearchFilters, spec_key

# New searches take the next colour from this, so a dashboard with several searches can
# tell them apart at a glance without anyone choosing. Marktplaats-adjacent: their blue
# first, then colours that stay readable on white and on the dark theme.
PALETTE = (
    "#116DB4",
    "#EDA566",
    "#2E8B57",
    "#C2410C",
    "#6C5DD3",
    "#B5487F",
    "#0E7C86",
    "#8A6D1F",
)


class DuplicateSearchError(validation.InvalidInputError):
    """The same search already exists, and this names it.

    One rule for the dashboard, the command line and the Telegram bot. Watching the same
    results with different filters is what Duplicate is for.
    """

    def __init__(self, existing: Search) -> None:
        super().__init__(
            "source_url",
            f"You already watch this search: “{existing.name}”. Change that one, or "
            "use Duplicate on it to watch the same results with different filters.",
        )
        self.existing = existing


def _columns(draft: SearchDraft) -> dict[str, Any]:
    """The editable columns of a search, in storage form."""
    return {
        "name": draft.name,
        "site": draft.spec.site,
        "source_url": draft.source_url,
        "spec_json": draft.spec.model_dump_json(),
        "spec_key": draft.spec_key,
        "interval_s": draft.interval_s,
        "filters_json": draft.filters.model_dump_json(exclude_defaults=True),
        "color": draft.color,
        "notes": draft.notes,
        "tags_json": dumps(list(draft.tags)),
        "ai_wish": draft.ai_wish,
        "ai_mode": draft.ai_mode,
        "ai_photos": int(draft.ai_photos),
        "first_run_sample": int(draft.first_run_sample),
    }


def search_from_row(row: aiosqlite.Row) -> Search:
    return Search(
        id=row["id"],
        name=row["name"],
        source_url=row["source_url"],
        spec=SearchSpec.model_validate_json(row["spec_json"]),
        interval_s=row["interval_s"],
        filters=SearchFilters.model_validate(loads_dict(row["filters_json"])),
        color=row["color"],
        notes=row["notes"],
        tags=tuple(loads_list(row["tags_json"])),
        ai_wish=row["ai_wish"],
        ai_mode=row["ai_mode"],
        ai_photos=bool(row["ai_photos"]),
        first_run_sample=bool(row["first_run_sample"]),
        paused=bool(row["paused"]),
        paused_reason=row["paused_reason"],
        route_all=bool(row["route_all"]),
        muted_until=row["muted_until"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def state_from_row(row: aiosqlite.Row) -> SearchState:
    return SearchState(
        search_id=row["search_id"],
        last_check_at=row["last_check_at"],
        last_success_at=row["last_success_at"],
        last_error=row["last_error"],
        last_error_kind=row["last_error_kind"],
        consecutive_failures=row["consecutive_failures"],
        backoff_until=row["backoff_until"],
        last_window_from_ms=row["last_window_from_ms"],
        last_new_at=row["last_new_at"],
        checks_total=row["checks_total"],
        listings_seen_total=row["listings_seen_total"],
        blocks=row["blocks"],
        rate_limits=row["rate_limits"],
        effective_interval_s=row["effective_interval_s"],
    )


async def _existing(conn: aiosqlite.Connection, key: str) -> Search | None:
    async with conn.execute(
        "SELECT * FROM searches WHERE spec_key = ? ORDER BY id LIMIT 1", (key,)
    ) as cursor:
        row = await cursor.fetchone()
    return search_from_row(row) if row else None


class Searches:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def add(self, draft: SearchDraft, *, paused: bool = False) -> int:
        """Store a new search. Raises `DuplicateSearchError` if one fetches the same results.

        The check and the insert share a transaction, so the dashboard and the CLI adding
        the same link at the same moment cannot both get in.
        """
        async with self._db.transaction() as conn:
            if (existing := await _existing(conn, draft.spec_key)) is not None:
                raise DuplicateSearchError(existing)
            return await self._insert(conn, draft, paused=paused)

    async def _insert(
        self,
        conn: aiosqlite.Connection,
        draft: SearchDraft,
        *,
        paused: bool,
        route_all: bool = True,
    ) -> int:
        async with conn.execute("SELECT COUNT(*) FROM searches") as cursor:
            row = await cursor.fetchone()
        count = int(row[0]) if row else 0
        if draft.color is None:
            draft = draft.model_copy(update={"color": PALETTE[count % len(PALETTE)]})
        columns = _columns(draft)
        at = now()
        names = [*columns, "paused", "route_all", "created_at", "updated_at"]
        cursor = await conn.execute(
            f"INSERT INTO searches ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
            (*columns.values(), int(paused), int(route_all), at, at),
        )
        search_id = cursor.lastrowid or 0
        await conn.execute(
            "INSERT INTO search_state (search_id, history_from) VALUES (?, ?)", (search_id, at)
        )
        return search_id

    async def update(self, search_id: int, draft: SearchDraft) -> Search | None:
        """Save every editable field of a search. Returns it as stored, or None if gone.

        Takes a whole draft (usually `search.draft().model_copy(update=...)`), so an edit
        form cannot forget a field and blank it.

        Changing what the search fetches makes it a different search as far as "new" goes:
        the next check records the results without announcing them, and its typical price
        starts again from the new results. Changing only its filters keeps its history.
        """
        columns = _columns(draft)
        assignments = ", ".join(f"{name} = ?" for name in columns)
        at = now()
        async with self._db.transaction() as conn:
            async with conn.execute(
                "SELECT spec_key FROM searches WHERE id = ?", (search_id,)
            ) as cursor:
                before = await cursor.fetchone()
            if before is None:
                return None
            if before["spec_key"] != draft.spec_key:
                other = await _existing(conn, draft.spec_key)
                if other is not None and other.id != search_id:
                    raise DuplicateSearchError(other)
            await conn.execute(
                f"UPDATE searches SET {assignments}, updated_at = ? WHERE id = ?",
                (*columns.values(), at, search_id),
            )
            if before["spec_key"] != draft.spec_key:
                await conn.execute(
                    "UPDATE search_state SET last_success_at = NULL, last_window_from_ms = NULL, "
                    "last_new_at = NULL, consecutive_failures = 0, backoff_until = NULL, "
                    "history_from = ? WHERE search_id = ?",
                    (at, search_id),
                )
                await conn.execute(
                    "UPDATE searches SET paused_reason = NULL WHERE id = ?", (search_id,)
                )
        return await self.get(search_id)

    async def duplicate(self, search_id: int, *, name: str | None = None) -> int | None:
        """Copy a search with its routes, paused, so it can be changed before it runs.

        One transaction: vinted-bot did this in three, and a crash between them left an
        unpaused, unrouted copy sending to every destination. The copy starts from scratch:
        its first check is silent, like any new search's.
        """
        original = await self.get(search_id)
        if original is None:
            return None
        copy_name = name or f"{original.name} (copy)"[: validation.MAX_NAME_LENGTH]
        draft = original.draft().model_copy(update={"name": copy_name})
        async with self._db.transaction() as conn:
            copy_id = await self._insert(conn, draft, paused=True, route_all=original.route_all)
            await conn.execute(
                "INSERT INTO search_destinations (search_id, destination_id) "
                "SELECT ?, destination_id FROM search_destinations WHERE search_id = ?",
                (copy_id, search_id),
            )
        return copy_id

    async def all(self, *, include_paused: bool = True) -> list[Search]:
        sql = "SELECT * FROM searches"
        if not include_paused:
            sql += " WHERE paused = 0"
        return [search_from_row(row) for row in await self._db.fetch_all(sql + " ORDER BY id")]

    async def get(self, search_id: int) -> Search | None:
        row = await self._db.fetch_one("SELECT * FROM searches WHERE id = ?", (search_id,))
        return search_from_row(row) if row else None

    async def find_by_spec(self, spec: SearchSpec) -> Search | None:
        """The first search that fetches exactly this, if any."""
        row = await self._db.fetch_one(
            "SELECT * FROM searches WHERE spec_key = ? ORDER BY id LIMIT 1", (spec_key(spec),)
        )
        return search_from_row(row) if row else None

    async def set_paused(self, search_id: int, paused: bool, *, reason: str | None = None) -> None:
        """Pause or resume. `reason` is for the app pausing a search by itself."""
        await self._db.execute(
            "UPDATE searches SET paused = ?, paused_reason = ?, updated_at = ? WHERE id = ?",
            (int(paused), reason if paused else None, now(), search_id),
        )
        if not paused:
            # Resumed by hand: whatever backoff it was in is someone's to override.
            await self._db.execute(
                "UPDATE search_state SET backoff_until = NULL, consecutive_failures = 0 "
                "WHERE search_id = ?",
                (search_id,),
            )

    async def mute(self, search_id: int, until: int | None) -> None:
        """Announce nothing from this search until `until`, starting with what is queued.

        Someone who mutes a search from an alert wants the next hour quiet, not the backlog
        delivered first. None ends a mute. Two searches sending one listing to one
        destination share an outbox row, so a queued alert that another, unmuted search
        also wants is handed to that search instead of cancelled.
        """
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE searches SET muted_until = ? WHERE id = ?", (until, search_id)
            )
            if until is None:
                return
            names = {"search": search_id, "at": now()}
            others = (
                f"{WANTED_BY} AND sl.search_id != :search "
                "AND (s.muted_until IS NULL OR s.muted_until <= :at)"
            )
            mine = "search_id = :search AND status = 'pending' AND kind = 'listing'"
            await conn.execute(
                f"UPDATE outbox SET search_id = ({others} ORDER BY sl.search_id LIMIT 1) "
                f"WHERE {mine} AND EXISTS ({others})",
                names,
            )
            await conn.execute(
                f"UPDATE outbox SET status = 'cancelled', last_error = 'search muted' WHERE {mine}",
                names,
            )

    async def delete(self, search_id: int) -> None:
        await self._db.execute("DELETE FROM searches WHERE id = ?", (search_id,))

    # --- State --------------------------------------------------------------------

    async def state(self, search_id: int) -> SearchState:
        row = await self._db.fetch_one(
            "SELECT * FROM search_state WHERE search_id = ?", (search_id,)
        )
        return state_from_row(row) if row else SearchState(search_id=search_id)

    async def states(self) -> dict[int, SearchState]:
        rows = await self._db.fetch_all("SELECT * FROM search_state")
        return {row["search_id"]: state_from_row(row) for row in rows}

    async def set_effective_intervals(self, intervals: Mapping[int, float]) -> None:
        """Store how often each search is really checked, for the dashboard and `status`."""
        await self._db.execute_many(
            "UPDATE search_state SET effective_interval_s = ? WHERE search_id = ?",
            [(round(seconds, 1), search_id) for search_id, seconds in intervals.items()],
        )

    async def record_failure(
        self, search_id: int, *, kind: str, error: str, backoff_until: int | None, at: int
    ) -> None:
        """Note a failed check: what went wrong, and when the next try is due."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE search_state SET last_check_at = ?, last_error = ?, last_error_kind = ?, "
                "consecutive_failures = consecutive_failures + 1, backoff_until = ?, "
                "checks_total = checks_total + 1, blocks = blocks + (? = 'blocked'), "
                "rate_limits = rate_limits + (? = 'rate_limited') WHERE search_id = ?",
                (at, error[:500], kind, backoff_until, kind, kind, search_id),
            )
            await conn.execute(
                "INSERT INTO search_daily (day, search_id, checks, failures) "
                "SELECT ?, id, 1, 1 FROM searches WHERE id = ? "
                "ON CONFLICT(day, search_id) DO UPDATE SET checks = checks + 1, "
                "failures = failures + 1",
                (utc_day(at), search_id),
            )
