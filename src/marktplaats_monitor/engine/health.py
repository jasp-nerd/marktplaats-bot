"""Answering "is this thing still working?"

The most common complaint about tools like this is not that they break, but that you cannot
tell whether they have. "No notifications" looks identical whether the search is quiet, the
address is blocked, or the process died an hour ago. Everything here exists to separate
those cases, and to say which one it is in words.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from marktplaats_monitor import i18n
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Search, SearchState
from marktplaats_monitor.log import get_logger

log = get_logger(__name__)

# If the heartbeat is older than this, the process is wedged rather than idle.
HEARTBEAT_STALE_S = 300
# Checks count as progressing when the newest one is at most this many intervals old (and
# never less than HEARTBEAT_STALE_S): a backoff of a few minutes is not a hang.
PROGRESS_INTERVALS = 3
# A search with nothing new for this long is called quiet, which is not a fault.
QUIET_AFTER_S = 6 * 3600

HealthState = Literal["paused", "failing", "backing_off", "starting", "quiet", "ok"]


@dataclass(frozen=True, slots=True)
class SearchHealth:
    """One search's health, from its row and the state its checks left behind."""

    search: Search
    state: SearchState
    now: int

    @property
    def status(self) -> HealthState:
        """One word, chosen so the unhappy cases are never mistaken for quiet."""
        if self.search.paused:
            return "paused"
        # Failing comes before starting: a search that failed every check since it was
        # added has never succeeded either, and "starting" would hide that forever.
        if self.state.last_error_kind is not None:
            backoff = self.state.backoff_until
            return "backing_off" if backoff is not None and backoff > self.now else "failing"
        if self.state.last_success_at is None:
            return "starting"
        newest = self.state.last_new_at or self.search.created_at
        if self.now - newest > QUIET_AFTER_S:
            return "quiet"
        return "ok"

    @property
    def interval_s(self) -> float:
        """Seconds between checks as scheduled: the search's own, or longer when the
        request budget had to stretch it."""
        return max(float(self.search.interval_s), self.state.effective_interval_s or 0.0)

    @property
    def stretched(self) -> bool:
        return self.interval_s > self.search.interval_s

    def describe(self, language: i18n.Language = "nl") -> str:
        """A sentence for the dashboard and `marktplaats-monitor status`."""
        status = self.status
        values: dict[str, Any] = {
            "interval": _seconds(self.interval_s),
            "error": self.state.last_error or "",
            "reason": self.search.paused_reason or "",
        }
        if status == "backing_off" and self.state.backoff_until is not None:
            values["wait"] = _seconds(self.state.backoff_until - self.now)
        key = f"health.{status}"
        if status == "paused" and self.search.paused_reason:
            key = "health.paused_reason"
        text = i18n.t(key, language, **values)
        if self.stretched and status in {"ok", "quiet", "starting"}:
            text += " " + i18n.t(
                "health.stretched", language, own=_seconds(self.search.interval_s), **values
            )
        return text

    def as_dict(self) -> dict[str, Any]:
        return {
            "search_id": self.search.id,
            "name": self.search.name,
            "site": self.search.site,
            "status": self.status,
            "interval_s": self.search.interval_s,
            "effective_interval_s": self.interval_s,
            "last_check_at": self.state.last_check_at,
            "last_success_at": self.state.last_success_at,
            "last_new_at": self.state.last_new_at,
            "last_error": self.state.last_error,
            "last_error_kind": self.state.last_error_kind,
            "consecutive_failures": self.state.consecutive_failures,
            "backoff_until": self.state.backoff_until,
            "checks_total": self.state.checks_total,
            "blocks": self.state.blocks,
            "rate_limits": self.state.rate_limits,
        }


@dataclass(frozen=True, slots=True)
class Snapshot:
    generated_at: int
    heartbeat_at: int | None
    searches: list[SearchHealth]
    queued_notifications: int
    active_destinations: int

    @property
    def progressing(self) -> bool:
        return checks_progressing(self.searches, self.generated_at)

    @property
    def alive(self) -> bool:
        if self.heartbeat_at is None:
            return False
        return self.generated_at - self.heartbeat_at < HEARTBEAT_STALE_S and self.progressing

    def as_dict(self) -> dict[str, Any]:
        return {
            "alive": self.alive,
            "progressing": self.progressing,
            "generated_at": self.generated_at,
            "heartbeat_at": self.heartbeat_at,
            "queued_notifications": self.queued_notifications,
            "active_destinations": self.active_destinations,
            "searches": [search.as_dict() for search in self.searches],
        }


def checks_progressing(searches: Sequence[SearchHealth], now: int) -> bool:
    """Whether the active searches are still being checked, whatever the outcome.

    A failed check is progress too (the app is trying, and says why); what this catches is
    the scheduler itself having stopped while the process lives on.
    """
    active = [health for health in searches if not health.search.paused]
    if not active:
        return True
    newest = max((health.state.last_check_at or 0) for health in active)
    if newest == 0:
        # Nothing checked yet: just started. The heartbeat's own age covers a hang here.
        return True
    slowest = max(health.interval_s for health in active)
    grace = max(PROGRESS_INTERVALS * slowest, HEARTBEAT_STALE_S)
    # A search backing off is not due until its backoff ends: count from then.
    backoff_ends = max((health.state.backoff_until or 0) for health in active)
    return now <= max(newest, backoff_ends) + grace


async def snapshot(repo: Repo, *, now: int | None = None) -> Snapshot:
    """Gather the current state of every search in one pass."""
    at = now or int(time.time())
    states = await repo.searches.states()
    searches = [
        SearchHealth(search, states.get(search.id, SearchState(search.id)), at)
        for search in await repo.searches.all()
    ]
    return Snapshot(
        generated_at=at,
        heartbeat_at=await repo.state.heartbeat_at(),
        searches=searches,
        queued_notifications=await repo.outbox.depth(),
        active_destinations=len(await repo.destinations.all(active_only=True)),
    )


class Heartbeat:
    """Writes a timestamp the container health check reads, and pings an outside monitor.

    Checking that the process exists proves very little; a scheduler can be stuck while
    the process lives. So the outside monitor (healthchecks.io, Uptime Kuma and the like)
    is only pinged while checks are actually being made, and `is_alive` asks the same.
    """

    def __init__(
        self,
        repo: Repo,
        *,
        interval_s: float = 30.0,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._repo = repo
        self._interval_s = interval_s
        self._http = http
        self._clock = clock

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self.beat()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._interval_s)

    async def beat(self) -> bool:
        """One heartbeat; True when the searches are progressing. Never raises: a missed
        beat is what the health check is for, and a database locked by a backup must not
        take the process down with it."""
        now = int(self._clock())
        try:
            await self._repo.state.heartbeat(at=now)
            current = await snapshot(self._repo, now=now)
            url = (await self._repo.settings.get()).healthcheck_url
        except sqlite3.OperationalError as exc:
            log.warning("heartbeat.db_unavailable", error=str(exc))
            return False
        if not current.progressing:
            log.warning("heartbeat.no_progress")
            return False
        if url and self._http is not None:
            await _ping(self._http, url)
        return True


async def _ping(http: httpx.AsyncClient, url: str) -> None:
    """GET a monitor's URL. The URL itself stays out of the logs: it is the monitor's secret."""
    try:
        response = await http.get(url, timeout=10.0)
    except httpx.HTTPError as exc:
        # The monitor will notice the missing ping, which is its job; ours is to keep going.
        log.warning("heartbeat.ping_failed", error=type(exc).__name__)
        return
    if response.is_error:
        log.warning("heartbeat.ping_rejected", status=response.status_code)


async def is_alive(repo: Repo, *, now: int | None = None) -> bool:
    """Used by `marktplaats-monitor heartbeat`, which is what Docker's health check runs."""
    return (await snapshot(repo, now=now)).alive


def _seconds(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0")
