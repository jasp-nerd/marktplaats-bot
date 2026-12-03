"""Noticing when a search or a whole site stops working, and saying so.

Two failure modes look like a quiet market from the inside, and both get a status notice
(to the destinations that asked for them), because "no alerts" must never be the only sign
that something broke:

- **A search that stopped finding anything while its neighbours have not.** A search
  whose last new listing is hours old might be a quiet corner of the market; but if
  another search on the same site found something in the last quarter of an hour, the
  quiet one is more likely stuck (a filter that excludes everything, a category that was
  renamed) than slow. The comparison is the whole trick, which is why this runs across
  searches instead of inside the poller.
- **A whole site failing.** Each search backs off on its own and nothing would tell you
  that marktplaats.nl as a whole is unreachable, so that gets one notice once it has lasted
  a while and another when the site answers again. The causes are worded apart: blaming
  Marktplaats for a laptop that lost its Wi-Fi sends people looking in the wrong place.

How long "a while" is counts only time the app was awake to see. A laptop that slept for
three hours and finds no network for its first minute awake has not been failing for
three hours.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from marktplaats_monitor import i18n
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Search, SearchState
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.models import SiteKey

log = get_logger(__name__)

SITE_NAMES: dict[SiteKey, str] = {
    "nl": "marktplaats.nl",
    "be-nl": "2dehands.be",
    "be-fr": "2ememain.be",
}

# A neighbour found something this recently: the site is moving, so silence is suspect.
_RECENT_MOVEMENT_S = 900
# However often a search checks, it is only called stuck after this long with nothing
# new: a narrow search goes ten minutes without a listing all the time.
STALE_AFTER_S = 3600
# How long every search on a site must have been failing before it counts as down. Shorter
# than this is the backoff doing its job after a blip.
SITE_DOWN_AFTER_S = 900
# A gap this long between two passes (they run every two minutes) means the computer
# slept, or the app was stopped in its tracks: failures from before it are not counted.
_ASLEEP_AFTER_S = 600
# Status kinds that mean Marktplaats answered and said no.
_REFUSALS = frozenset({"blocked", "rate_limited"})

TROUBLESHOOTING = (
    "https://github.com/jasp-nerd/marktplaats-monitor/blob/main/docs/troubleshooting.md"
)


@dataclass(frozen=True, slots=True)
class StaleSearch:
    search_id: int
    name: str
    site: SiteKey
    quiet_for_s: int


Announce = Callable[[str], Awaitable[None]]


class Watchdog:
    """Watches the searches as a whole, from the state each check leaves behind."""

    def __init__(
        self,
        *,
        repo: Repo,
        stale_cycles: int,
        announce: Announce | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._repo = repo
        self._stale_cycles = stale_cycles
        self._announce = announce
        self._clock = clock
        self._already_warned: set[int] = set()
        # Site -> when every search on it was first seen failing; and the sites announced
        # as down, so each incident gets one notice and one all-clear.
        self._failing_since: dict[SiteKey, int] = {}
        self._announced_down: set[SiteKey] = set()
        # The last pass, and the moment after the most recent gap; see _ASLEEP_AFTER_S.
        self._last_check_at: int | None = None
        self._awake_since = 0

    async def run(self, stop: asyncio.Event, interval_s: float = 120.0) -> None:
        while not stop.is_set():
            try:
                await self.check()
            except Exception:
                # One bad pass (a locked database, usually) must not end the watching.
                log.exception("watchdog.failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=interval_s)

    async def check(self) -> list[StaleSearch]:
        """Find searches that went quiet while their neighbours did not; note sites down."""
        searches = {s.id: s for s in await self._repo.searches.all(include_paused=False)}
        states = await self._repo.searches.states()
        now = int(self._clock())
        self._note_gap(now)
        language = i18n.normalise((await self._repo.settings.get()).language)
        await self._check_sites(searches, states, now, language)

        moving = {
            searches[search_id].site
            for search_id, state in states.items()
            if search_id in searches
            and state.last_new_at is not None
            and now - state.last_new_at < _RECENT_MOVEMENT_S
        }
        stale: list[StaleSearch] = []
        for search_id, search in searches.items():
            state = states.get(search_id)
            if state is None or state.last_success_at is None or state.last_error_kind:
                continue
            quiet_for = now - (state.last_new_at or search.created_at)
            interval = state.effective_interval_s or search.interval_s
            if quiet_for < max(STALE_AFTER_S, self._stale_cycles * interval):
                self._already_warned.discard(search_id)
                continue
            if search.site not in moving:
                continue  # the whole site is quiet: a slow night, not a stuck search
            stale.append(StaleSearch(search_id, search.name, search.site, quiet_for))
        for found in stale:
            await self._react(found, language)
        return stale

    def _note_gap(self, now: int) -> None:
        """Start counting failures afresh after the computer slept.

        A site already announced as down keeps its start, so its all-clear still says how
        long the whole incident lasted.
        """
        if self._last_check_at is not None and now - self._last_check_at > _ASLEEP_AFTER_S:
            log.info("watchdog.gap", asleep_s=now - self._last_check_at)
            self._awake_since = now
            self._failing_since = {
                site: since
                for site, since in self._failing_since.items()
                if site in self._announced_down
            }
        self._last_check_at = now

    async def _check_sites(
        self,
        searches: dict[int, Search],
        states: dict[int, SearchState],
        now: int,
        language: i18n.Language,
    ) -> None:
        """Announce a site where every search has been failing a while, and its recovery."""
        by_site: dict[SiteKey, list[SearchState]] = defaultdict(list)
        for search_id, search in searches.items():
            state = states.get(search_id)
            if state is not None and state.last_check_at is not None:
                by_site[search.site].append(state)

        for site in set(self._failing_since) | set(by_site):
            site_states = by_site.get(site, [])
            if not site_states:
                # Its searches were paused or removed: nothing to announce either way.
                self._failing_since.pop(site, None)
                self._announced_down.discard(site)
                continue
            if any(state.last_error_kind is None for state in site_states):
                await self._site_recovered(site, now, language)
                continue
            newest_success = max((s.last_success_at or 0 for s in site_states), default=0)
            since = self._failing_since.setdefault(
                site, max(newest_success or now, self._awake_since)
            )
            if now - since >= SITE_DOWN_AFTER_S and site not in self._announced_down:
                # Marked only once the notice is queued: a pass that fails before that
                # tries again next time instead of never.
                log.warning(
                    "watchdog.site_down",
                    site=site,
                    searches=len(site_states),
                    failing_min=round((now - since) / 60),
                )
                if self._announce is not None:
                    await self._announce(
                        site_down_message(site, now - since, site_states, language)
                    )
                self._announced_down.add(site)

    async def _site_recovered(self, site: SiteKey, now: int, language: i18n.Language) -> None:
        since = self._failing_since.pop(site, None)
        if site not in self._announced_down:
            return
        self._announced_down.discard(site)
        down_s = now - since if since is not None else None
        log.info(
            "watchdog.site_recovered",
            site=site,
            down_min=round(down_s / 60) if down_s is not None else None,
        )
        if self._announce is not None:
            name = SITE_NAMES[site]
            if down_s is None:
                text = i18n.t("notice.site_recovered", language, site=name)
            else:
                text = i18n.t(
                    "notice.site_recovered_after",
                    language,
                    site=name,
                    duration=duration(down_s, language),
                )
            await self._announce(text)

    async def _react(self, found: StaleSearch, language: i18n.Language) -> None:
        if found.search_id in self._already_warned:
            return
        log.warning(
            "watchdog.stale_search",
            search_id=found.search_id,
            site=found.site,
            quiet_min=found.quiet_for_s // 60,
        )
        # Once per quiet spell, whatever happens next.
        self._already_warned.add(found.search_id)
        if self._announce is not None:
            await self._announce(
                i18n.t(
                    "notice.stale_search",
                    language,
                    name=found.name,
                    duration=duration(found.quiet_for_s, language),
                    site=SITE_NAMES[found.site],
                    url=TROUBLESHOOTING,
                )
            )


def site_down_message(
    site: SiteKey, failing_s: int, site_states: list[SearchState], language: i18n.Language
) -> str:
    """The notice for a site where every search has been failing, worded for the cause.

    Only network errors means this computer could not reach the site at all; a refusal
    means Marktplaats answered and said no. Anything else is said as it is.
    """
    name = SITE_NAMES[site]
    kinds = {state.last_error_kind for state in site_states}
    last_error = next((state.last_error for state in site_states if state.last_error), None)
    parts = [
        i18n.t("notice.site_down", language, site=name, duration=duration(failing_s, language))
    ]
    if kinds == {"network"}:
        parts.append(i18n.t("notice.site_down.offline", language, site=name))
    elif kinds & _REFUSALS:
        parts.append(i18n.t("notice.site_down.refused", language, site=name))
    if last_error:
        parts.append(i18n.t("notice.site_down.last_error", language, error=last_error))
    parts.append(i18n.t("notice.site_down.closing", language, url=TROUBLESHOOTING))
    return " ".join(parts)


def duration(seconds: int, language: i18n.Language) -> str:
    """'25 minuten', 'ongeveer 3 uur': as precise as anyone reading it needs."""
    minutes = max(1, round(seconds / 60))
    if minutes < 90:  # noqa: PLR2004
        key = "duration.minute" if minutes == 1 else "duration.minutes"
        return i18n.t(key, language, n=minutes)
    return i18n.t("duration.hours", language, n=round(minutes / 60))
