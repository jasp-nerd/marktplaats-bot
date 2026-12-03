"""When each search is checked, and what a failed check means for the next one.

vinted-bot ran one loop per search, each sleeping its own interval. That made three
things hard which matter more on Marktplaats: a shared request budget (one firewall sees
all of a computer's requests together), fetching two identical searches once, and
stopping every search at once when Marktplaats refuses. So here one scheduler keeps a heap
of when each *request* is next due, and a few workers run whatever is due.

- **Identical searches are one request.** Searches are grouped by what they ask
  Marktplaats (`rules.spec_key`); a group is checked at its shortest member's interval and
  every member judges the same rows with its own filters (engine/poller.py).
- **The budget stretches intervals instead of being exceeded.** Marktplaats counts requests
  per address across all three sites, so all groups share one budget. When their intervals
  ask for more than it carries, the most frequent ones are slowed to a common interval
  just long enough to fit (`stretch`), and slow searches keep theirs: thirty searches
  every 5 seconds at 4 a second are each checked about every 9 seconds rather than every 5
  with a block to follow. The interval actually used is stored for the dashboard.
- **A refusal stops everything.** A 403 or 429 pauses every request to every site
  (engine/pacing.py), and searches due meanwhile are pushed back to its end without taking
  a worker or sending a request.
- **A search Marktplaats cannot run is paused**, with Marktplaats' reason as the message,
  instead of being retried every few seconds forever. Other failures back off on a ladder
  that resets on the first good check.
"""

from __future__ import annotations

import asyncio
import heapq
import random
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from marktplaats_monitor import telemetry
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Search, SearchState
from marktplaats_monitor.engine.pacing import Pacer
from marktplaats_monitor.engine.poller import Poller, Refused
from marktplaats_monitor.engine.wakeups import wait_for_any
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.errors import (
    ApiChangedError,
    InvalidSearchError,
    MalformedResponseError,
    MarketError,
)

log = get_logger(__name__)

# Checks running at once at most. Requests are paced anyway; more workers only let a slow
# response, or a listing-page read on one search, not hold up the others.
WORKERS = 8
# The share of the search budget planned for first pages; the rest is left for further
# pages after a busy minute and for followed sellers.
HEADROOM = 0.85
# The searches are re-read this often, so an edit in the dashboard or the CLI (another
# process) takes effect within seconds even without a nudge.
RELOAD_EVERY_S = 3.0
# Spread of the next check around its interval, so groups that started together drift
# apart instead of reaching the pacer as a crowd every round.
JITTER = 0.05
# Searches found at startup (or after waking) start within this many seconds, spread.
STAGGER_S = 3.0
# Failure ladders: first wait, and the most it grows to.
_NETWORK_LADDER = (5.0, 120.0)
_BROKEN_LADDER = (15.0, 600.0)


def stretch(intervals: Sequence[float], requests_per_s: float) -> float:
    """The shortest interval the budget allows, when the groups' own intervals ask for
    more than `requests_per_s`; 0 when they fit.

    Groups faster than the returned interval are slowed to it and slower ones keep their
    own, so that together they make exactly `requests_per_s` requests a second. Slowing
    every group by the same factor would also fit, but would make an hourly search wait
    longer for no gain.
    """
    if sum(1.0 / interval for interval in intervals) <= requests_per_s:
        return 0.0
    ordered = sorted(intervals)
    slower = sum(1.0 / interval for interval in ordered)
    for capped, interval in enumerate(ordered, start=1):
        slower -= 1.0 / interval
        room = requests_per_s - slower
        if room <= 0:
            continue
        floor = capped / room
        following = ordered[capped] if capped < len(ordered) else float("inf")
        if interval <= floor <= following:
            return floor
    return len(ordered) / requests_per_s


def ladder(failures: int, first: float, cap: float) -> float:
    """The wait after `failures` failures in a row (1 or more): first, doubling, capped."""
    return min(first * 2.0 ** max(failures - 1, 0), cap)


@dataclass(slots=True)
class Group:
    """Searches asking Marktplaats exactly the same thing, checked as one request."""

    key: str
    searches: list[Search]
    interval_s: float
    effective_s: float = 0.0
    failures: int = 0
    # Bumped when the group is rescheduled, so older heap entries for it are ignored.
    generation: int = 0
    running: bool = False

    @property
    def ids(self) -> list[int]:
        return [search.id for search in self.searches]


@dataclass(order=True, slots=True)
class _Entry:
    due: float
    generation: int
    key: str = field(compare=False)


class Scheduler:
    """Runs every active search's checks, sharing requests and the request budget."""

    def __init__(
        self,
        *,
        repo: Repo,
        poller: Poller,
        pacer: Pacer,
        requests_per_s: float,
        workers: int = WORKERS,
        changed: asyncio.Event | None = None,
        woke: asyncio.Event | None = None,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ) -> None:
        self._repo = repo
        self._poller = poller
        self._pacer = pacer
        self._budget = requests_per_s
        self._slots = asyncio.Semaphore(workers)
        self._changed = changed or asyncio.Event()
        self._woke = woke or asyncio.Event()
        self._clock = clock
        self._rng = rng or random.Random()
        self._groups: dict[str, Group] = {}
        self._heap: list[_Entry] = []
        self._versions: dict[int, int] = {}
        self._wake = asyncio.Event()

    # --- What the dashboard and the tests read -------------------------------------

    @property
    def groups(self) -> dict[str, Group]:
        return self._groups

    def effective_intervals(self) -> dict[int, float]:
        """Seconds between checks as scheduled, per search id."""
        return {
            search.id: group.effective_s
            for group in self._groups.values()
            for search in group.searches
        }

    # --- Loop ----------------------------------------------------------------------

    async def run(self, stop: asyncio.Event) -> None:
        log.info("scheduler.started", requests_per_s=self._budget)
        async with asyncio.TaskGroup() as tg:
            next_reload = 0.0
            while not stop.is_set():
                now = self._clock()
                if now >= next_reload or self._changed.is_set():
                    self._changed.clear()
                    await self._reload_safely()
                    next_reload = now + RELOAD_EVERY_S
                for group in self._take_due(self._clock()):
                    await self._slots.acquire()
                    group.running = True
                    tg.create_task(self._run(group))
                wait = min(next_reload, self._next_due()) - self._clock()
                woke = await wait_for_any(
                    max(wait, 0.05), stop, self._changed, self._woke, self._wake
                )
                if woke is self._woke:
                    self._restart_all()
                self._wake.clear()
        log.info("scheduler.stopped")

    async def _reload_safely(self) -> None:
        try:
            await self.reload()
        except sqlite3.OperationalError as exc:
            # A locked database (a backup, a long migration in another process) only
            # delays the reload; the searches already known carry on.
            log.warning("scheduler.reload_failed", error=str(exc))

    async def reload(self) -> None:
        """Re-read the searches: start new ones, drop removed or paused ones, regroup."""
        searches = await self._repo.searches.all(include_paused=False)
        states = await self._repo.searches.states()
        self._note_edits(searches)
        grouped: dict[str, list[Search]] = {}
        for search in searches:
            grouped.setdefault(search.spec_key, []).append(search)
        floor = stretch(
            [float(min(s.interval_s for s in members)) for members in grouped.values()],
            self._budget * HEADROOM,
        )

        before = self.effective_intervals()
        fresh = {key: self._place(key, members, floor, states) for key, members in grouped.items()}
        for key in self._groups.keys() - fresh.keys():
            self._groups[key].generation += 1  # its heap entries are now ignored
        self._groups = fresh

        after = self.effective_intervals()
        if after != before:
            await self._repo.searches.set_effective_intervals(after)
            stretched = {i: s for i, s in after.items() if s > _own_interval(searches, i)}
            if stretched:
                log.info("scheduler.stretched", budget=self._budget, intervals=stretched)

    def _note_edits(self, searches: Sequence[Search]) -> None:
        """Forget the poller's caches for searches edited or removed since the last look."""
        for search in searches:
            if self._versions.get(search.id) != search.updated_at:
                self._versions[search.id] = search.updated_at
                self._poller.forget(search.id)
        for search_id in self._versions.keys() - {s.id for s in searches}:
            del self._versions[search_id]
            self._poller.forget(search_id)

    def _place(
        self,
        key: str,
        members: list[Search],
        floor: float,
        states: dict[int, SearchState],
    ) -> Group:
        """The group for these searches, new or updated, with its next check scheduled."""
        now = self._clock()
        interval = float(min(search.interval_s for search in members))
        effective = round(max(interval, floor), 1)
        group = self._groups.get(key)
        if group is None:
            group = Group(key=key, searches=members, interval_s=interval)
            group.effective_s = effective
            # A backoff from before a restart still holds: a block does not end because
            # the app did.
            backoff = max(
                (states[s.id].backoff_until or 0 for s in members if s.id in states), default=0
            )
            self._schedule(group, max(now + self._rng.uniform(0, STAGGER_S), backoff))
            return group
        previous = group.effective_s
        group.searches, group.interval_s, group.effective_s = members, interval, effective
        if effective < previous and not group.running:
            # Made faster: do not wait out the old, longer interval.
            self._schedule(group, min(self._due_of(group), now + effective))
        return group

    def _schedule(self, group: Group, due: float) -> None:
        group.generation += 1
        heapq.heappush(self._heap, _Entry(due, group.generation, group.key))
        self._wake.set()

    def _due_of(self, group: Group) -> float:
        for entry in self._heap:
            if entry.key == group.key and entry.generation == group.generation:
                return entry.due
        return self._clock()

    def _next_due(self) -> float:
        while self._heap and not self._live(self._heap[0]):
            heapq.heappop(self._heap)
        return self._heap[0].due if self._heap else self._clock() + RELOAD_EVERY_S

    def _live(self, entry: _Entry) -> bool:
        group = self._groups.get(entry.key)
        return group is not None and group.generation == entry.generation and not group.running

    def _take_due(self, now: float) -> list[Group]:
        """Groups whose time has come, unless Marktplaats is cooling down."""
        due: list[Group] = []
        while self._heap and self._heap[0].due <= now:
            entry = heapq.heappop(self._heap)
            if not self._live(entry):
                continue
            group = self._groups[entry.key]
            cooling = self._pacer.blocked_for()
            if cooling > 0:
                # Asking now would only extend the block: wait for it without a worker.
                self._schedule(group, now + cooling + self._rng.uniform(0, STAGGER_S))
                continue
            due.append(group)
        return due

    def _restart_all(self) -> None:
        """After sleep or a network change, earlier failures say nothing: check soon."""
        now = self._clock()
        for group in self._groups.values():
            group.failures = 0
            if not group.running:
                self._schedule(group, now + self._rng.uniform(0, STAGGER_S))

    # --- One check -----------------------------------------------------------------

    async def _run(self, group: Group) -> None:
        try:
            delay = await self.check(group)
        finally:
            group.running = False
            self._slots.release()
        if self._groups.get(group.key) is group:
            self._schedule(group, self._clock() + delay)

    async def check(self, group: Group) -> float:
        """Check one group now; returns the seconds until its next check."""
        searches = list(group.searches)
        try:
            states = {s.id: await self._repo.searches.state(s.id) for s in searches}
            outcome = await self._poller.check(searches, states)
        except (MarketError, Refused) as exc:
            return await self._market_failure(group, searches, exc)
        except sqlite3.IntegrityError:
            # A search deleted while it was being checked: its rows have nowhere to go.
            log.info("scheduler.search_gone", search_ids=group.ids)
            self._changed.set()
            return group.effective_s
        except sqlite3.OperationalError as exc:
            log.warning("scheduler.database_busy", search_ids=group.ids, error=str(exc))
            return group.effective_s
        except Exception as exc:  # one search's bug must not stop the others
            group.failures += 1
            wait = ladder(group.failures, *_BROKEN_LADDER)
            log.exception("scheduler.crashed", search_ids=group.ids, wait_s=wait)
            telemetry.count("checks_crashed")
            await self._failed(searches, "crashed", repr(exc)[:500], self._clock() + wait)
            return wait
        group.failures = 0
        if outcome.queued:
            log.info("scheduler.found", search_ids=group.ids, queued=outcome.queued)
        return group.effective_s * self._rng.uniform(1 - JITTER, 1 + JITTER)

    async def _market_failure(
        self, group: Group, searches: Sequence[Search], exc: MarketError | Refused
    ) -> float:
        """What Marktplaats (or the way there) did wrong decides how long to wait."""
        now = self._clock()
        if isinstance(exc, Refused):
            group.failures += 1
            await self._failed(searches, exc.kind, str(exc), now + exc.wait_s)
            return exc.wait_s + self._rng.uniform(0, STAGGER_S)
        if isinstance(exc, InvalidSearchError):
            await self._invalid(group, exc)
            return group.effective_s
        if isinstance(exc, ApiChangedError | MalformedResponseError):
            return await self._broken(group, searches, exc, now)
        group.failures += 1
        wait = ladder(group.failures, *_NETWORK_LADDER)
        log.warning("scheduler.network", search_ids=group.ids, error=str(exc), wait_s=wait)
        await self._failed(searches, "network", str(exc) or type(exc).__name__, now + wait)
        return max(wait, group.effective_s)

    async def _failed(
        self, searches: Sequence[Search], kind: str, error: str, until: float
    ) -> None:
        at = int(self._clock())
        for search in searches:
            await self._repo.searches.record_failure(
                search.id, kind=kind, error=error, backoff_until=int(until), at=at
            )

    async def _invalid(self, group: Group, exc: InvalidSearchError) -> None:
        """Marktplaats will never run this search as it stands: pause it and say why."""
        message = str(exc) or "Marktplaats does not accept this search."
        log.warning(
            "scheduler.invalid_search", search_ids=group.ids, reason=exc.reason, error=message
        )
        await self._failed(group.searches, "invalid", f"{exc.reason}: {message}", self._clock())
        for search in group.searches:
            await self._repo.searches.set_paused(search.id, True, reason=message)
        group.generation += 1
        self._groups.pop(group.key, None)

    async def _broken(
        self, group: Group, searches: Sequence[Search], exc: MarketError, now: float
    ) -> float:
        """A response we cannot read: retrying soon will not help, a new version will."""
        group.failures += 1
        kind = "api_changed" if isinstance(exc, ApiChangedError) else "malformed"
        wait = ladder(group.failures, *_BROKEN_LADDER)
        log.error(f"scheduler.{kind}", search_ids=group.ids, error=str(exc), wait_s=wait)
        telemetry.count(f"checks_{kind}")
        await self._failed(searches, kind, str(exc), now + wait)
        return max(wait, group.effective_s)


def _own_interval(searches: Sequence[Search], search_id: int) -> float:
    return next((float(s.interval_s) for s in searches if s.id == search_id), 0.0)
