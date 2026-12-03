"""Watching single listings and single sellers.

Two kinds of watch, both slow on purpose. A listing watch re-reads one listing's page every
half hour or so and speaks up when the price drops, when it is reserved or free again, and
when it is gone. A seller watch reads a seller's listings and announces new ones. Neither
is a race: they exist for the thing you were already thinking about, so a few requests a
minute across all of them is plenty, and they share the searches' request budget
(engine/pacing.py), so watching never becomes a second source of blocks.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import re
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import OutboxKind, Watch
from marktplaats_monitor.engine.market import MarketClient
from marktplaats_monitor.engine.pacing import Pacer
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.errors import BlockedError, MarketError, RateLimitedError
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail

log = get_logger(__name__)

LISTING_INTERVAL_S = 30 * 60
SELLER_INTERVAL_S = 15 * 60
# Each watch's next check lands somewhere in [interval, interval * (1 + this)], so watches
# added together drift apart instead of firing in step forever.
_JITTER_FRACTION = 0.2
# At most this many watches per pass, a pass at most this often: four requests a minute
# (a seller watch can take up to three) next to the searches' many.
CHECKS_PER_PASS = 4
PASS_INTERVAL_S = 60.0
# A seller who lists twenty things at once gets one alert per listing up to this many;
# past it, the rest are recorded quietly. Nobody wants forty pings.
MAX_UPLOADS_ANNOUNCED = 10
# Only priced listings can drop in price: "Bieden" without an amount has none to compare.
_COMPARABLE = frozenset({"FIXED", "MIN_BID"})

# The labels a watch gets when nothing better is known ("Listing m123", "seller 42").
_PLACEHOLDER = re.compile(r"(?i)(listing|advertentie|annonce|seller|verkoper|vendeur) \w+")


def listing_event(watch: Watch, detail: ListingDetail) -> tuple[OutboxKind, dict[str, Any]] | None:
    """What, if anything, changed about a watched listing that is worth a message."""
    status = detail.status
    if status != watch.last_status and watch.last_status is not None:
        if status == "gone":
            return "gone", {}
        if status == "reserved":
            return "reserved", {}
        if watch.last_status == "reserved":
            return "unreserved", {}
    old, new = watch.last_price_cents, detail.price_cents
    if (
        status == "active"
        and old is not None
        and new is not None
        and new < old
        and detail.price_type in _COMPARABLE
        and watch.last_price_type in _COMPARABLE
    ):
        drop_pct = round((old - new) * 100 / old) if old else 0
        return "price_drop", {"previous_price_cents": old, "drop_pct": drop_pct}
    return None


class Watcher:
    """Runs every listing and seller watch on a slow budget shared with the searches."""

    def __init__(
        self,
        *,
        repo: Repo,
        client: MarketClient,
        pacer: Pacer,
        work_available: asyncio.Event | None = None,
        clock: Callable[[], float] = time.time,
        rng: random.Random | None = None,
    ) -> None:
        self._repo = repo
        self._client = client
        self._pacer = pacer
        self._work_available = work_available
        self._clock = clock
        self._rng = rng or random.Random()

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.run_pass(stop)
            except sqlite3.OperationalError as exc:
                log.warning("watcher.db_unavailable", error=str(exc))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=PASS_INTERVAL_S)

    async def run_pass(self, stop: asyncio.Event | None = None) -> int:
        """Check the watches that are due, up to the budget. Returns how many were checked."""
        due = await self._repo.watches.due(at=int(self._clock()), limit=CHECKS_PER_PASS)
        checked = 0
        for watch in due:
            if stop is not None and stop.is_set():
                break
            if not await self.check(watch):
                break  # refused: the rest wait for the next pass
            checked += 1
        return checked

    async def check(self, watch: Watch) -> bool:
        """Check one watch now and schedule its next check. False when Marktplaats refused."""
        try:
            if watch.kind == "listing":
                await self._check_listing(watch)
            else:
                await self._check_seller(watch)
        except (BlockedError, RateLimitedError) as exc:
            wait = self._pacer.refused(retry_after=exc.retry_after)
            log.warning("watcher.refused", watch_id=watch.id, wait_s=round(wait))
            await self._repo.watches.record_check(
                watch.id, next_check_at=int(self._clock() + wait), error=str(exc)
            )
            return False
        except MarketError as exc:
            # Transient by nature (the network, a page that did not parse): keep the last
            # good state, note the error for the dashboard, and try again next interval.
            log.info("watcher.check_failed", watch_id=watch.id, error=str(exc))
            await self._repo.watches.record_check(
                watch.id, next_check_at=self._next_check(watch), error=str(exc) or repr(exc)
            )
        return True

    async def _check_listing(self, watch: Watch) -> None:
        await self._pacer.acquire("detail")
        detail = await self._client.listing(watch.site, watch.target_id)
        self._pacer.answered()
        await self._name(watch, detail.title)
        event = listing_event(watch, detail)
        if event is not None:
            kind, payload = event
            listing = await self._listing_for(watch, detail)
            queued = await self._repo.watches.queue_event(
                watch, listing, kind=kind, payload=payload
            )
            if queued:
                self._announce()
            log.info("watcher.listing_event", watch_id=watch.id, change=kind, queued=queued)
        await self._repo.watches.record_check(
            watch.id,
            next_check_at=self._next_check(watch),
            price_cents=detail.price_cents,
            price_type=detail.price_type,
            status=detail.status,
            active=detail.status != "gone",
        )

    async def _listing_for(self, watch: Watch, detail: ListingDetail) -> Listing:
        """The listing as an alert shows it: the stored row brought up to date, or one
        made from the page when it was never stored (a watch added from a link)."""
        key = f"{'nl' if watch.site == 'nl' else 'be'}:{watch.target_id}"
        stored = await self._repo.feed.get(key)
        changes: dict[str, Any] = {
            "price_cents": detail.price_cents,
            "price_type": detail.price_type,
            "reserved": detail.status == "reserved",
        }
        if stored is not None:
            return stored.listing.model_copy(update=changes)
        return Listing(
            item_id=watch.target_id,
            site=watch.site,
            title=detail.title or watch.label,
            url=urls.listing_url(watch.site, watch.target_id),
            description=detail.description,
            photo_urls=detail.photo_urls,
            seller_id=detail.seller_id,
            seller_name=detail.seller_name,
            seller_business=bool(detail.seller_business),
            **changes,
        )

    async def _check_seller(self, watch: Watch) -> None:
        await self._pacer.acquire("search")
        listings = await self._client.seller_listings(watch.site, int(watch.target_id))
        self._pacer.answered()
        await self._name(watch, next((x.seller_name for x in listings if x.seller_name), None))
        seen = await self._repo.watches.seen_items(watch.id, [x.item_id for x in listings])
        # Oldest first (the client gives newest first), so alerts arrive in placement order.
        new = [x for x in reversed(listings) if x.item_id not in seen]
        # The first look records what the seller already has, like a search's first check.
        announce = [] if watch.is_first_check else new[-MAX_UPLOADS_ANNOUNCED:]
        queued = await self._repo.watches.record_seller_uploads(watch, new, announce=announce)
        if queued:
            self._announce()
            log.info("watcher.seller_uploads", watch_id=watch.id, count=len(announce))
        await self._repo.watches.record_check(watch.id, next_check_at=self._next_check(watch))

    async def _name(self, watch: Watch, name: str | None) -> None:
        """Replace a stand-in label ("Listing m123") with the real title or seller name.

        A watch added from a bare link only knows the id, and its alerts would otherwise
        be titled with it for as long as it runs.
        """
        if name and _PLACEHOLDER.fullmatch(watch.label.strip()) and watch.target_id in watch.label:
            await self._repo.watches.update(watch.id, label=name, active=watch.active)

    def _announce(self) -> None:
        if self._work_available is not None:
            self._work_available.set()

    def _next_check(self, watch: Watch) -> int:
        interval = LISTING_INTERVAL_S if watch.kind == "listing" else SELLER_INTERVAL_S
        jitter = self._rng.uniform(0, interval * _JITTER_FRACTION)
        return int(self._clock() + interval + jitter)
