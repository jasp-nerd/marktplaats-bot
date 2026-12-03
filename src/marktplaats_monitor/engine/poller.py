"""One check: fetch what is new on Marktplaats, judge it, record it.

A check serves every search with the same request (`rules.spec_key`): identical searches
are fetched once and each judges the rows with its own filters and its own seen-set.

What counts as new rests on two things Marktplaats gives us:

1. **The `offeredSince` window.** Every request asks only for listings placed after
   `now - max(10 min, 3 x interval, time since the last good check)`, capped at a day (or
   at three intervals, for a search checked less often than every eight hours). The
   window drops the paid DAGTOPPER rows that otherwise fill the first pages of a broad
   date-sorted search for days, keeps each response tiny, and still covers whatever a
   backoff or a restart made us miss.
2. **A seen-set per search.** Listing ids are nearly but not strictly increasing, and a
   DAGTOPPER bought at placement sits at the top for days, so "newer than the highest id"
   would both miss and repeat listings. A listing a search has decided about, it never
   judges again.

A search's first check is silent: it records what is there and announces nothing (unless
the search asks for one sample). So is a check after a long gap, such as a laptop that
slept through the night: listings from hours ago are not news, and a morning flood is how
people learn to ignore a tool; one message then says how many matches came in meanwhile,
with a link to the search. A long gap is an hour, or three intervals for a search
checked less often than every twenty minutes: an hourly search's ordinary check is not a
gap. Every check that is not silent asks for everything since the last good one, so
nothing between two announced checks goes unjudged.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from marktplaats_monitor import telemetry
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.listings import SearchChangedError
from marktplaats_monitor.db.models import Decision, Search, SearchState
from marktplaats_monitor.engine import quiet
from marktplaats_monitor.engine.ai import GATE_WAIT_S, AiRunner
from marktplaats_monitor.engine.filters import TextRules
from marktplaats_monitor.engine.judge import Context, Verdict, judge
from marktplaats_monitor.engine.market import MarketClient
from marktplaats_monitor.engine.pacing import Pacer
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.client import PAGE_SIZE
from marktplaats_monitor.marktplaats.errors import BlockedError, RateLimitedError
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail

log = get_logger(__name__)

WINDOW_MIN_S = 600
WINDOW_MAX_S = 86_400
# A check this long after the last good one (or three intervals, if longer) records what
# it finds without announcing it.
CATCH_UP_SILENT_AFTER_S = 3600
# Pages per check at most (300 rows). Only a very broad search after downtime gets near;
# past it the oldest of the backlog is let go rather than spending a minute of requests.
MAX_PAGES = 10
# The typical price is a two-week median; re-reading it every few seconds tells nothing new.
TYPICAL_PRICE_TTL_S = 600


class Refused(Exception):  # noqa: N818 - a refusal, not an error in our code
    """Marktplaats refused a request (403 or 429): every request waits `wait_s`."""

    def __init__(self, wait_s: float, *, kind: str, cause: Exception) -> None:
        super().__init__(f"{kind}, waiting {wait_s:.0f}s: {cause}")
        self.wait_s = wait_s
        self.kind = kind


def silent_after(interval_s: float) -> float:
    """How long after the last good check a check only records what it finds."""
    return max(CATCH_UP_SILENT_AFTER_S, 3 * interval_s)


def window_start(now: float, *, interval_s: float, last_success_at: int | None) -> float:
    """The earliest placement time a check asks for, in epoch seconds.

    Capped at a day, but never below `silent_after`: a check that announces covers the
    whole gap since the last good one.
    """
    span: float = max(WINDOW_MIN_S, 3 * interval_s)
    if last_success_at is not None:
        span = max(span, now - last_success_at)
    return now - min(span, max(WINDOW_MAX_S, silent_after(interval_s)))


def is_silent(state: SearchState, now: float, *, interval_s: float) -> bool:
    """Whether this check only records: a first check, or one after a long gap."""
    if state.last_success_at is None:
        return True
    return now - state.last_success_at > silent_after(interval_s)


def interval_of(search: Search, state: SearchState) -> float:
    """Seconds between this search's checks as scheduled (scheduler.py): longer than its
    own when the budget stretched it, shorter when it shares a faster search's request."""
    if state.effective_interval_s:
        return state.effective_interval_s
    return float(search.interval_s)


@dataclass(slots=True)
class Outcome:
    """What one check did, for the scheduler's log line and the tests."""

    pages: int = 0
    rows: int = 0
    new: dict[int, int] = field(default_factory=dict)
    queued: int = 0


class Poller:
    """Runs checks. Holds only caches; every decision is written before it returns."""

    def __init__(
        self,
        *,
        repo: Repo,
        client: MarketClient,
        pacer: Pacer,
        default_timezone: str,
        ai: AiRunner | None = None,
        sample_first_run: bool = False,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._repo = repo
        self._client = client
        self._pacer = pacer
        self._default_timezone = default_timezone
        self._ai = ai
        # FIRST_RUN_MODE=newest: every new search sends one listing, to prove alerts arrive.
        self._sample_first_run = sample_first_run
        self._clock = clock
        self._typical: dict[int, tuple[float, int | None]] = {}

    async def check(self, searches: Sequence[Search], states: dict[int, SearchState]) -> Outcome:
        """Check searches that share one request. Raises `Refused` or a `MarketError`
        when Marktplaats did not answer; then nothing was recorded for any of them."""
        now = self._clock()
        outcome = Outcome()
        lead = searches[0]
        own = {search.id: states.get(search.id, SearchState(search.id)) for search in searches}
        since = min(
            window_start(
                now,
                interval_s=interval_of(search, own[search.id]),
                last_success_at=own[search.id].last_success_at,
            )
            for search in searches
        )
        since_ms = int(since * 1000)
        rows = await self._fetch(searches, since_ms, outcome)
        outcome.rows = len(rows)
        blocked = await self._repo.sellers.blocked()
        prefs = await self._repo.settings.get()
        tz = ZoneInfo(prefs.timezone or self._default_timezone)
        # A listing's page, read once per check however many searches need it.
        details: dict[str, ListingDetail] = {}
        for search in searches:
            queued, new = await self._check_one(
                search,
                own[search.id],
                rows,
                now=now,
                since_ms=since_ms,
                context=Context(now=datetime.fromtimestamp(now, UTC), blocked=blocked),
                tz=tz,
                details=details,
            )
            outcome.queued += queued
            outcome.new[search.id] = new
        telemetry.count("checks_ok", len(searches))
        log.debug(
            "poller.checked",
            search_id=lead.id,
            shared_with=len(searches) - 1,
            pages=outcome.pages,
            rows=outcome.rows,
            queued=outcome.queued,
        )
        return outcome

    async def _fetch(
        self, searches: Sequence[Search], since_ms: int, outcome: Outcome
    ) -> list[Listing]:
        """Every row in the window, newest first, paging while pages still hold news."""
        spec = searches[0].spec
        rows: dict[str, Listing] = {}
        offset = 0
        while outcome.pages < MAX_PAGES:
            await self._pacer.acquire("search")
            try:
                page = await self._client.search(spec, since_ms=since_ms, offset=offset)
            except (BlockedError, RateLimitedError) as exc:
                raise _refused(self._pacer, exc) from exc
            self._pacer.answered()
            outcome.pages += 1
            fresh = [listing for listing in page.listings if listing.dedup_key not in rows]
            for listing in fresh:
                rows[listing.dedup_key] = listing
            offset += PAGE_SIZE
            if not fresh or page.total <= offset:
                break
            if not await self._anyone_unseen(searches, [listing.dedup_key for listing in fresh]):
                break
        return list(rows.values())

    async def _anyone_unseen(self, searches: Sequence[Search], keys: list[str]) -> bool:
        for search in searches:
            if len(await self._repo.listings.seen(search.id, keys)) < len(keys):
                return True
        return False

    async def _check_one(
        self,
        search: Search,
        state: SearchState,
        rows: list[Listing],
        *,
        now: float,
        since_ms: int,
        context: Context,
        tz: ZoneInfo,
        details: dict[str, ListingDetail],
    ) -> tuple[int, int]:
        seen = await self._repo.listings.seen(search.id, [row.dedup_key for row in rows])
        # Oldest first, so alerts arrive in the order the listings were placed.
        new = [row for row in reversed(rows) if row.dedup_key not in seen]
        context = replace(context, typical_price_cents=await self._typical_price(search.id, now))
        silent = is_silent(state, now, interval_s=interval_of(search, state))
        if silent:
            decisions = self._seed(search, new, context, sample=state.last_success_at is None)
        else:
            decisions = await self._judge(search, new, context, now=now, tz=tz, details=details)
        try:
            queued = await self._repo.listings.record_check(
                search,
                decisions,
                at=int(now),
                window_from_ms=since_ms,
                catch_up_at=(
                    self._catch_up_at(search, now, tz)
                    if silent and state.last_success_at is not None
                    else None
                ),
            )
        except SearchChangedError:
            # Edited mid-check: the next check, of the version stored, finds these again.
            log.info("poller.search_changed", search_id=search.id)
            return 0, 0
        if search.filters.quiet_mode == "summary" and search.filters.quiet_start is not None:
            local = datetime.fromtimestamp(now, tz)
            if (
                quiet.window_end(search.filters.quiet_start, search.filters.quiet_end, local)
                is None
            ):
                await self._repo.listings.queue_summary(search, at=int(now))
        if self._ai is not None:
            for decision in decisions:
                if decision.ai_pending:
                    await self._ai.submit(search, decision.listing, decision.detail)
        if decisions and silent:
            log.info("poller.seeded", search_id=search.id, listings=len(decisions))
        return queued, len(new)

    def _catch_up_at(self, search: Search, now: float, tz: ZoneInfo) -> int | None:
        """When to say what a catch-up only recorded: now, after quiet hours, or never
        (muted, or quiet hours that drop alerts)."""
        if search.is_muted(int(now)):
            return None
        quiet_end = _quiet_end(search, now, tz)
        if quiet_end is None:
            return int(now)
        return None if search.filters.quiet_mode == "drop" else quiet_end

    def _seed(
        self, search: Search, new: list[Listing], context: Context, *, sample: bool
    ) -> list[Decision]:
        """Record without announcing; with `first_run_sample`, send the newest match.

        Judged anyway (without page reads), so the typical price learns only from listings
        the search would have wanted.
        """
        words = TextRules(search.filters)
        decisions = []
        for listing in new:
            verdict = judge(listing, search.filters, context, words=words)
            decisions.append(
                Decision(listing=listing, verdict="seeded", reason=_seed_reason(verdict))
            )
        if sample and (search.first_run_sample or self._sample_first_run):
            # `new` is oldest first: the newest match is the last one that passed.
            for index in range(len(decisions) - 1, -1, -1):
                if decisions[index].reason is None:
                    decisions[index] = Decision(listing=decisions[index].listing, verdict="sent")
                    break
        return decisions

    async def _judge(
        self,
        search: Search,
        new: list[Listing],
        context: Context,
        *,
        now: float,
        tz: ZoneInfo,
        details: dict[str, ListingDetail],
    ) -> list[Decision]:
        words = TextRules(search.filters)
        decisions = []
        quiet_end = _quiet_end(search, now, tz)
        for listing in new:
            detail = details.get(listing.dedup_key)
            verdict = judge(listing, search.filters, context, words=words)
            if verdict.needs_detail:
                if detail is None:
                    detail = details[listing.dedup_key] = await self._detail(listing)
                verdict = judge(listing, search.filters, context, detail=detail, words=words)
            decisions.append(
                self._decide(
                    search, listing, verdict, detail, context, now=now, quiet_end=quiet_end
                )
            )
        return decisions

    def _decide(
        self,
        search: Search,
        listing: Listing,
        verdict: Verdict,
        detail: ListingDetail | None,
        context: Context,
        *,
        now: float,
        quiet_end: int | None,
    ) -> Decision:
        """Turn a verdict into what to record: sent, skipped, or kept for later."""
        typical = context.typical_price_cents
        if not verdict.send:
            return Decision(
                listing=listing,
                verdict="skipped",
                reason=verdict.reason,
                params=verdict.params,
                detail=detail,
                typical_price_cents=typical,
            )
        if search.is_muted(int(now)):
            return Decision(listing=listing, verdict="skipped", reason="muted", detail=detail)
        ai = self._ai is not None and self._ai.wanted(search)
        send_at = int(now) + GATE_WAIT_S if ai and search.ai_mode == "gate" else None
        mode = search.filters.quiet_mode
        if quiet_end is not None:
            if mode == "drop":
                return Decision(listing=listing, verdict="skipped", reason="quiet_hours")
            if mode == "summary":
                return Decision(
                    listing=listing, verdict="quiet", detail=detail, typical_price_cents=typical
                )
            if mode == "hold":
                return Decision(
                    listing=listing,
                    verdict="sent",
                    detail=detail,
                    typical_price_cents=typical,
                    send_at=quiet_end,
                    held_until=quiet_end,
                    ai_pending=ai,
                )
        return Decision(
            listing=listing,
            verdict="sent",
            detail=detail,
            typical_price_cents=typical,
            send_at=send_at,
            silent=quiet_end is not None and mode == "silent",
            ai_pending=ai,
        )

    async def _detail(self, listing: Listing) -> ListingDetail:
        await self._pacer.acquire("detail")
        try:
            detail = await self._client.listing(listing.site, listing.item_id)
        except (BlockedError, RateLimitedError) as exc:
            raise _refused(self._pacer, exc) from exc
        self._pacer.answered()
        telemetry.count("listing_pages_read")
        return detail

    async def _typical_price(self, search_id: int, now: float) -> int | None:
        cached = self._typical.get(search_id)
        if cached is not None and now - cached[0] < TYPICAL_PRICE_TTL_S:
            return cached[1]
        value = await self._repo.listings.typical_price(search_id, at=int(now))
        self._typical[search_id] = (now, value)
        return value

    def forget(self, search_id: int) -> None:
        """Drop what is cached for a search, after it was edited or removed."""
        self._typical.pop(search_id, None)


def _seed_reason(verdict: Verdict) -> str | None:
    """A seeded listing's reason is only kept to say it would not have been sent."""
    if verdict.send or verdict.needs_detail:
        return None
    return verdict.reason


def _quiet_end(search: Search, now: float, tz: ZoneInfo) -> int | None:
    filters = search.filters
    end = quiet.window_end(filters.quiet_start, filters.quiet_end, datetime.fromtimestamp(now, tz))
    return int(end.timestamp()) if end is not None else None


def _refused(pacer: Pacer, exc: BlockedError | RateLimitedError) -> Refused:
    kind = "blocked" if isinstance(exc, BlockedError) else "rate_limited"
    wait = pacer.refused(retry_after=exc.retry_after)
    telemetry.count(f"checks_{kind}")
    log.warning(f"poll.{kind}", wait_s=round(wait), error=str(exc))
    return Refused(wait, kind=kind, cause=exc)
