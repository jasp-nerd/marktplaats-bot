"""The editor's live "what would this find": a real search, judged by the search's filters.

Typing in the editor would otherwise mean a request to Marktplaats per keystroke. The page
script waits until typing stops, and this spaces what is left out (at most one look every
MIN_GAP_S, for every browser together) and remembers answers for a minute, so the same
search asked twice costs one look.

A preview costs two requests: the newest results (what is for sale now, and how many),
and everything placed in the last 24 hours, judged as a live check would judge it, which
answers "how many alerts would this have sent me yesterday".
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter, OrderedDict
from datetime import UTC, datetime
from typing import Any, Final

from marktplaats_monitor.engine.filters import TextRules
from marktplaats_monitor.engine.judge import Context, judge
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats.errors import (
    BlockedError,
    InvalidSearchError,
    MarketError,
    RateLimitedError,
)
from marktplaats_monitor.marktplaats.models import Listing
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchFilters, spec_key
from marktplaats_monitor.web import i18n

CACHE_TTL_S: Final = 60.0
CACHE_SIZE: Final = 32
# The least time between two looks at Marktplaats for previews, whoever asks.
MIN_GAP_S: Final = 2.0
# How many of the newest listings the panel shows.
SHOWN: Final = 3
_DAY_MS: Final = 86_400_000


class PreviewService:
    """Previews for the editor and the setup wizard, paced and cached."""

    def __init__(self, client: Any, *, clock: Any = time.monotonic) -> None:
        self.client = client
        self._clock = clock
        self._lock = asyncio.Lock()
        self._last = -MIN_GAP_S
        self._cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

    async def preview(
        self, spec: SearchSpec, filters: SearchFilters, language: Language
    ) -> dict[str, Any]:
        """The panel's contents (partials/preview.html). Never raises for Marktplaats'
        sake: a refusal or a broken link comes back as `error`, in words."""
        key = f"{language}|{spec_key(spec)}|{filters.model_dump_json()}"
        cached = self._cache.get(key)
        if cached is not None and self._clock() - cached[0] < CACHE_TTL_S:
            return cached[1]
        async with self._lock:
            wait = self._last + MIN_GAP_S - self._clock()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last = self._clock()
            try:
                answer = await self._look(spec, filters, language)
            except InvalidSearchError as exc:
                return _failed(t(f"web.link.{exc.reason}", language))
            except (BlockedError, RateLimitedError):
                return _failed(t("web.preview.refused", language))
            except MarketError:
                return _failed(t("web.js.preview_failed", language))
        self._cache[key] = (self._clock(), answer)
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        return answer

    async def _look(
        self, spec: SearchSpec, filters: SearchFilters, language: Language
    ) -> dict[str, Any]:
        now = datetime.now(UTC)
        page = await self.client.search(spec, since_ms=None)
        day = await self.client.search(spec, since_ms=int(now.timestamp() * 1000) - _DAY_MS)
        rules = TextRules(filters)
        context = Context(now=now)
        removed: Counter[str] = Counter()
        sent = 0
        for listing in day.listings:
            verdict = judge(listing, filters, context, words=rules)
            # One that needs its own page to decide is counted in: a live check reads it.
            if verdict.send or verdict.needs_detail:
                sent += 1
            elif verdict.reason:
                removed[verdict.reason] += 1
        # One page holds 30; a busy search had more in a day, so the rest is estimated from
        # the share of this page that would have been sent.
        judged = len(day.listings)
        about = day.total > judged > 0
        if about:
            sent = round(sent * day.total / judged)
        newest = page.listings[0] if page.listings else None
        # "What this finds": the examples pass the search's own filters, so a price typed in
        # the editor (checked here, not sent to Marktplaats) never shows a dearer listing.
        passing = [
            listing
            for listing in page.listings
            if (verdict := judge(listing, filters, context, words=rules)).send
            or verdict.needs_detail
        ]
        return {
            "count_text": i18n.tn("web.preview.count", page.total, language),
            "line": t("web.preview.newest", language, when=newest.date_label)
            if newest is not None and newest.date_label
            else "",
            "items": [_shown(listing, language) for listing in passing[:SHOWN]],
            "removed": [
                t("web.preview.removed", language, reason=t(f"web.reason.{reason}", language), n=n)
                for reason, n in removed.most_common()
            ],
            "backtest": sent,
            "backtest_about": about,
            "error": None,
        }


def _shown(listing: Listing, language: Language) -> dict[str, Any]:
    return {
        "title": listing.title,
        "price": i18n.price(listing.price_type, listing.price_cents, language),
        "photo": listing.photo_url,
        "when": listing.date_label or "",
    }


def _failed(message: str) -> dict[str, Any]:
    return {
        "count_text": "",
        "line": "",
        "items": [],
        "removed": [],
        "backtest": None,
        "backtest_about": False,
        "error": message,
    }
