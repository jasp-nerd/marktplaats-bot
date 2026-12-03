"""How fast the engine may ask Marktplaats for anything, and when it must stop asking.

Measured from one home address (see the API research notes): the search API allows about
1,500 requests per rolling minute per IP address, shared by marktplaats.nl, 2dehands and
2ememain; 20 a second for five minutes was answered without complaint. The listing page
endpoint (`client.listing`) is far stricter: about 60 a minute, refused at the 61st at one
a second, clean at one every two seconds. A refusal is a CloudFront 403 without
Retry-After that lasted 15 to 62 seconds and did not grow when probed.

So there are two budgets, both spaced evenly rather than in bursts: searches (every page of
a search, followed sellers) at `search_per_s`, default 4, and listing pages (filters that
need one, watched listings, AI enrichment) at `detail_per_s`, 0.5. And there is one
cooldown for the whole address: a refusal on any site stops every request to all three.
While refused, one probe goes out every PROBE_EVERY_S; the first that gets through
resumes at half speed, ramping back to full over RAMP_S.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

Kind = Literal["search", "detail"]

DETAIL_PER_S = 0.5
PROBE_EVERY_S = 10.0
RAMP_S = 120.0
RESUME_FRACTION = 0.5


@dataclass(slots=True)
class _Lane:
    """One budget: the next free moment, reserved in the order callers asked."""

    per_s: float
    next_at: float = 0.0


class Pacer:
    """Spaces requests per budget and holds them all back after a refusal."""

    def __init__(
        self,
        search_per_s: float,
        detail_per_s: float = DETAIL_PER_S,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if search_per_s <= 0 or detail_per_s <= 0:
            raise ValueError("budgets must be positive")
        self._lanes: dict[Kind, _Lane] = {
            "search": _Lane(search_per_s),
            "detail": _Lane(detail_per_s),
        }
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._blocked_until = 0.0
        # Refused and not answered since: the next request is a probe, and only one.
        self._probing = False
        self._resumed_at: float | None = None
        self.refusals = 0

    @property
    def search_per_s(self) -> float:
        return self._lanes["search"].per_s

    def speed(self) -> float:
        """The fraction of the budgets in use: below 1 while ramping up after a refusal."""
        if self._probing:
            return 0.0
        if self._resumed_at is None:
            return 1.0
        ramp = (self._clock() - self._resumed_at) / RAMP_S
        if ramp >= 1:
            self._resumed_at = None
            return 1.0
        return RESUME_FRACTION + (1 - RESUME_FRACTION) * ramp

    async def acquire(self, kind: Kind = "search") -> None:
        """Wait for this budget's next turn, after any cooldown.

        Each caller reserves a moment under the lock and sleeps outside it, so searches
        that come due on the same tick leave one after another, in the order they asked.
        """
        lane = self._lanes[kind]
        while True:
            reserved = False
            async with self._lock:
                now = self._clock()
                if now < self._blocked_until:
                    wait = self._blocked_until - now
                elif self._probing:
                    # This one is the probe; the rest wait for its answer or the next probe.
                    self._blocked_until = now + PROBE_EVERY_S
                    return
                else:
                    start = max(now, lane.next_at)
                    lane.next_at = start + 1.0 / (lane.per_s * self.speed())
                    wait = start - now
                    reserved = True
            if wait > 0:
                await self._sleep(wait)
            # A turn is kept unless a refusal came in while waiting for it.
            if reserved and not self._probing and self._clock() >= self._blocked_until:
                return

    def blocked_for(self) -> float:
        """Seconds until anything may be sent again; 0 when it may be sent now."""
        return max(0.0, self._blocked_until - self._clock())

    def refused(self, *, retry_after: float | None = None) -> float:
        """Marktplaats refused (403) or throttled (429) a request: stop asking, every site.

        Returns how long until the next probe. A Retry-After longer than that wins.
        """
        wait = max(PROBE_EVERY_S, retry_after or 0.0)
        self.refusals += 1
        self._probing = True
        self._resumed_at = None
        self._blocked_until = max(self._blocked_until, self._clock() + wait)
        for lane in self._lanes.values():
            lane.next_at = 0.0
        return wait

    def answered(self) -> None:
        """A request got through: after a refusal, resume at half speed and ramp up."""
        if self._probing:
            self._probing = False
            self._blocked_until = 0.0
            self._resumed_at = self._clock()
            self.refusals = 0
