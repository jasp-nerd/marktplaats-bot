"""Asking the AI about a listing a search accepted, without ever holding up the alert.

The alert is queued first, in the same transaction that records the find; the AI is asked
afterwards, here, and its verdict either rides along with the alert (if it is still waiting
in the outbox) or becomes an `ai_update` that edits the alert already sent. In gate mode the
alert waits a few seconds for the verdict and is dropped on "skip"; a model that is slow or
broken never costs an alert, because the hold simply runs out (db/ai.py).

The model itself is the AI workstream's (`ai/`): anything with an `AiJudge`'s `judge`
method. A protocol rather than an import, so the engine runs, and is tested, without it.
"""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import dataclass
from typing import Any, Protocol

from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Search
from marktplaats_monitor.engine.market import MarketClient
from marktplaats_monitor.engine.pacing import Pacer
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.errors import BlockedError, MarketError, RateLimitedError
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail

log = get_logger(__name__)

# How long a gated alert waits for the verdict before it goes out anyway.
GATE_WAIT_S = 8
# A verdict later than this is not worth having: the alert has long gone out.
JUDGE_TIMEOUT_S = 90.0
# Jobs waiting at most; past this a burst of finds goes out without verdicts rather than
# piling up behind a slow model.
QUEUE_LIMIT = 100
WORKERS = 2


class AiVerdictLike(Protocol):
    """What the engine reads of a verdict (the AI workstream's `ai.Verdict` has more)."""

    @property
    def decision(self) -> str: ...  # "alert", "maybe" or "skip"

    @property
    def model(self) -> str: ...

    @property
    def cost_usd(self) -> float | None: ...

    def model_dump(self, *, mode: str = ...) -> dict[str, Any]: ...


class AiJudge(Protocol):
    """One verdict on one listing for one wish (`ai.service.AiService`), or None when there
    is none to be had: the model failed, timed out, or today's budget is spent."""

    async def judge(
        self, listing: Listing, detail: ListingDetail | None, wish: str, *, photos: bool
    ) -> AiVerdictLike | None: ...


@dataclass(frozen=True, slots=True)
class _Job:
    search: Search
    listing: Listing
    detail: ListingDetail | None


class AiRunner:
    """A small pool asking for verdicts, fed by the poller through a bounded queue."""

    def __init__(
        self,
        *,
        repo: Repo,
        judge: AiJudge,
        client: MarketClient,
        pacer: Pacer,
        work_available: asyncio.Event | None = None,
    ) -> None:
        self._repo = repo
        self._judge = judge
        self._client = client
        self._pacer = pacer
        self._work_available = work_available
        self._queue: asyncio.Queue[_Job] = asyncio.Queue(maxsize=QUEUE_LIMIT)

    def wanted(self, search: Search) -> bool:
        return search.ai_mode != "off" and search.wish_hash is not None

    async def submit(self, search: Search, listing: Listing, detail: ListingDetail | None) -> None:
        """Queue a verdict for an accepted listing; a full queue means none (and no wait)."""
        try:
            self._queue.put_nowait(_Job(search, listing, detail))
        except asyncio.QueueFull:
            log.warning("ai.queue_full", search_id=search.id, dedup_key=listing.dedup_key)
            await self._repo.ai.failed(search.id, listing.dedup_key, gate=search.ai_mode == "gate")

    async def run(self, stop: asyncio.Event) -> None:
        async with asyncio.TaskGroup() as tg:
            workers = [tg.create_task(self._work(stop)) for _ in range(WORKERS)]
            await stop.wait()
            for worker in workers:
                worker.cancel()

    async def _work(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            job = await self._queue.get()
            try:
                await self.handle(job.search, job.listing, job.detail)
            except sqlite3.Error as exc:
                # A locked or failing database costs this verdict, not the app: the alert
                # is already queued, and a gated one goes out when its hold runs out.
                log.warning(
                    "ai.db_error",
                    search_id=job.search.id,
                    dedup_key=job.listing.dedup_key,
                    error=str(exc),
                )
            finally:
                self._queue.task_done()

    async def handle(self, search: Search, listing: Listing, detail: ListingDetail | None) -> None:
        """One verdict: from the cache if this question was asked before, else the model."""
        wish, wish_hash = search.ai_wish, search.wish_hash
        if wish is None or wish_hash is None:
            return
        gate = search.ai_mode == "gate"
        key = listing.dedup_key
        cached = await self._repo.ai.cached(key, wish_hash)
        if cached is not None:
            await self._repo.ai.record(
                search.id,
                key,
                wish_hash=wish_hash,
                model=cached.model,
                decision=cached.decision,
                verdict=cached.verdict,
                cost_usd=None,
                gate=gate,
            )
            self._wake()
            return
        try:
            if detail is None and search.ai_photos:
                detail = await self._detail(listing)
            verdict = await asyncio.wait_for(
                self._judge.judge(listing, detail, wish, photos=search.ai_photos),
                timeout=JUDGE_TIMEOUT_S,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure of the model or its network
            # The model is someone else's code talking to someone else's server: whatever it
            # raises, the alert must not wait on it. Logged for the person to see.
            log.warning("ai.failed", search_id=search.id, dedup_key=key, error=repr(exc)[:300])
            await self._repo.ai.failed(search.id, key, gate=gate)
            self._wake()
            return
        if verdict is None:
            # The service already said why in its own log line.
            await self._repo.ai.failed(search.id, key, gate=gate)
            self._wake()
            return
        await self._repo.ai.record(
            search.id,
            key,
            wish_hash=wish_hash,
            model=verdict.model,
            decision=verdict.decision,
            verdict=verdict.model_dump(mode="json"),
            cost_usd=verdict.cost_usd,
            gate=gate,
        )
        log.info("ai.judged", search_id=search.id, dedup_key=key, decision=verdict.decision)
        self._wake()

    async def _detail(self, listing: Listing) -> ListingDetail | None:
        """The listing's page, for its photos and full text; without it, the row will do."""
        await self._pacer.acquire("detail")
        try:
            detail = await self._client.listing(listing.site, listing.item_id)
        except (BlockedError, RateLimitedError) as exc:
            self._pacer.refused(retry_after=exc.retry_after)
            log.info("ai.detail_refused", dedup_key=listing.dedup_key, error=str(exc))
            return None
        except MarketError as exc:
            log.info("ai.detail_unavailable", dedup_key=listing.dedup_key, error=str(exc))
            return None
        self._pacer.answered()
        return detail

    def _wake(self) -> None:
        if self._work_available is not None:
            self._work_available.set()

    async def drain(self) -> None:
        """Wait until every queued job is handled (tests and an orderly shutdown)."""
        await self._queue.join()
