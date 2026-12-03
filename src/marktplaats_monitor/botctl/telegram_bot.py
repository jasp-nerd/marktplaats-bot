"""Running the bot inside the app: pairing, the app behind `BotBackend`, and the token.

The conversation itself is `bot.TelegramBot`; this module connects it to the database
(`RepoBackend`), creates and claims pairing codes for the dashboard and the command line,
and keeps the bot running on whichever token is set (`keep_running`), following the
dashboard as it adds, replaces or removes the token.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
import sqlite3
import time
from collections.abc import Callable, Coroutine, Sequence
from datetime import datetime
from datetime import time as clock_time
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from marktplaats_monitor import managed
from marktplaats_monitor.ai import planner
from marktplaats_monitor.ai.budget import BudgetExceededError
from marktplaats_monitor.ai.providers import AiError
from marktplaats_monitor.botctl.backend import (
    Access,
    AddedSearch,
    AiRequest,
    AiStatus,
    ChatInfo,
    PlanProblem,
    SearchIdea,
    SearchSummary,
    StatusReport,
    WatchResult,
)
from marktplaats_monitor.botctl.backend import (
    SearchState as Health,
)
from marktplaats_monitor.botctl.bot import TelegramBot
from marktplaats_monitor.botctl.commands import postcode_site
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Destination, Market, Search
from marktplaats_monitor.db.searches import DuplicateSearchError
from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.dispatcher import move_telegram_chat
from marktplaats_monitor.deliver.telegram import TelegramApi
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.errors import MarketError
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from marktplaats_monitor.validation import MAX_WISH_LENGTH, InvalidInputError

if TYPE_CHECKING:
    from marktplaats_monitor.ai.hub import AiHub

log = get_logger(__name__)

# Long enough that a code cannot be guessed, short enough to paste into a URL.
_CODE_BYTES = 8
# A pairing code that goes unused expires, so a link left in a chat log is not a way in.
PAIRING_TTL_S = 1800
# How often to look at the token without being told it changed: only matters when the
# database was locked at the moment the dashboard announced a change.
RECHECK_TOKEN_S = 30.0
# Long polling holds a request open for 25 s; the client must wait longer than that.
BOT_HTTP_TIMEOUT_S = 40.0

_POSTCODE_KEY = "telegram.postcode.{chat_id}"


class MarketSearch(Protocol):
    """The part of the Marktplaats client the bot uses: how many a search finds now."""

    async def search(self, spec: SearchSpec, *, since_ms: int | None, offset: int = 0) -> Any: ...


# --- Pairing ------------------------------------------------------------------------------


def new_pairing_code() -> str:
    return secrets.token_urlsafe(_CODE_BYTES)


async def create_pairing(repo: Repo, name: str | None) -> tuple[int, str]:
    """Set up a Telegram destination waiting for a chat to claim it.

    Without a name it is named after the chat that claims it, so two Telegram places never
    both read "Telegram". Asking for a link twice refreshes the code on the destination
    already waiting rather than leaving a second one behind.
    """
    code = new_pairing_code()
    config: dict[str, Any] = {"pairing_code": code, "created_at": int(time.time())}
    if not name:
        config["name_from_chat"] = True
    for destination in await repo.destinations.all():
        if destination.kind == "telegram" and destination.config.get("pairing_code"):
            await repo.destinations.set_config(destination.id, config)
            if name:
                await repo.destinations.rename(destination.id, name)
            return destination.id, code
    destination_id = await repo.destinations.add(
        kind="telegram", name=name or "Telegram", config=config
    )
    return destination_id, code


async def claim_pairing(repo: Repo, code: str, chat: ChatInfo) -> int | None:
    """Bind the destination waiting with this code to `chat`. Returns its id, or None."""
    for destination in await repo.destinations.all():
        config = destination.config
        if destination.kind != "telegram" or config.get("pairing_code") != code:
            continue
        if int(time.time()) - int(config.get("created_at", 0)) > PAIRING_TTL_S:
            return None
        new_config: dict[str, Any] = {
            key: value
            for key, value in config.items()
            if key not in {"pairing_code", "created_at", "name_from_chat"}
        }
        new_config |= {"chat_id": str(chat.chat_id), "chat_type": chat.chat_type}
        if chat.title:
            new_config["chat_title"] = chat.title
        if chat.thread_id is not None:
            new_config["thread_id"] = str(chat.thread_id)
        if chat.user_id is not None:
            # Who may change things from this chat: in a group, everyone else may look.
            new_config["owner_id"] = chat.user_id
        await repo.destinations.set_config(destination.id, new_config)
        if config.get("name_from_chat") and chat.title:
            await repo.destinations.rename(destination.id, chat.title[:80])
        # What queued while no chat existed is not news to whoever just connected: it is
        # a wall of alerts about listings they never saw being found.
        dropped = await repo.outbox.discard_pending_for(
            destination.id, "queued before the chat was connected"
        )
        if dropped:
            log.info("telegram.backlog_dropped", destination_id=destination.id, count=dropped)
        return destination.id
    return None


# --- The app, as the bot sees it ----------------------------------------------------------


def _health(search: Search, failures: int, first_run: bool, at: int) -> Health:
    if search.paused:
        return "failing" if search.paused_reason else "paused"
    if search.is_muted(at):
        return "muted"
    if failures:
        return "failing"
    return "waiting" if first_run else "ok"


def _start_of_today() -> int:
    return int(datetime.combine(datetime.now().astimezone().date(), clock_time.min).timestamp())


class RepoBackend:
    """`BotBackend` over the database, with the AI and the Marktplaats client when there."""

    def __init__(
        self,
        repo: Repo,
        settings: Settings,
        *,
        ai: AiHub | None = None,
        market: MarketSearch | None = None,
        searches_changed: asyncio.Event | None = None,
        work_available: asyncio.Event | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._ai = ai
        self._market = market
        self._searches_changed = searches_changed
        self._work = work_available
        self._ai_jobs: set[asyncio.Task[None]] = set()

    async def _chat_destinations(self, chat_id: int) -> list[Destination]:
        return [
            destination
            for destination in await self._repo.destinations.all(active_only=True)
            if destination.kind == "telegram"
            and str(destination.config.get("chat_id")) == str(chat_id)
        ]

    async def chat_access(self, chat_id: int, user_id: int | None) -> Access:
        destinations = await self._chat_destinations(chat_id)
        if not destinations:
            return "none"
        owners = {d.config.get("owner_id") for d in destinations}
        if user_id is not None and user_id in owners:
            return "owner"
        # Paired before owners were recorded: a private chat is its one person.
        if None in owners and (chat_id > 0 or user_id is None):
            return "owner"
        return "member"

    async def claim_pairing(self, code: str, chat: ChatInfo) -> bool:
        return await claim_pairing(self._repo, code, chat) is not None

    async def chat_moved(self, old: int, new: int) -> None:
        await move_telegram_chat(self._repo, str(old), str(new))

    async def resolve_search(self, url: str) -> SearchSpec:
        return urls.parse_search_url(url)

    async def count_matches(self, spec: SearchSpec) -> int | None:
        if self._market is None:
            return None
        try:
            page = await self._market.search(spec, since_ms=None)
        except MarketError as exc:
            log.info("telegram_bot.count_failed", error=str(exc)[:200])
            return None
        total = getattr(page, "total", None)
        return total if isinstance(total, int) else None

    async def add_search(
        self, spec: SearchSpec, *, name: str, chat_id: int, wish: str | None = None
    ) -> AddedSearch:
        draft = SearchDraft(
            name=name,
            source_url=urls.search_url(spec),
            spec=spec,
            ai_wish=wish,
            ai_mode="annotate" if wish else "off",
        )
        try:
            search_id = await self._repo.searches.add(draft)
        except DuplicateSearchError as exc:
            return AddedSearch(exc.existing.id, exc.existing.name, duplicate=True)
        self._changed()
        log.info("telegram_bot.search_added", search_id=search_id, chat_id=chat_id)
        return AddedSearch(search_id, draft.name)

    async def list_searches(self, chat_id: int) -> list[SearchSummary]:
        del chat_id  # every paired chat sees every search: there is one owner
        at = int(time.time())
        states = await self._repo.searches.states()
        today = await self._finds_today(at)
        summaries = []
        for search in await self._repo.searches.all():
            state = states.get(search.id)
            failures = state.consecutive_failures if state else 0
            first = state.is_first_run if state else True
            summaries.append(
                SearchSummary(
                    id=search.id,
                    name=search.name,
                    site=search.site,
                    state=_health(search, failures, first, at),
                    problem=search.paused_reason or (state.last_error if state else None),
                    finds_today=today.get(search.id, 0),
                )
            )
        return summaries

    async def _finds_today(self, at: int) -> dict[int, int]:
        """How many listings each search found since midnight on the app's clock."""
        zone = ZoneInfo((await self._repo.settings.get()).timezone or self._settings.timezone)
        day = datetime.fromtimestamp(at, zone).date().isoformat()
        activity = await self._repo.stats.activity(zone, days=1, at=at)
        return {row.search_id: row.count for row in activity.daily_finds if row.day == day}

    async def set_paused(self, ids: Sequence[int] | None, *, paused: bool) -> list[SearchSummary]:
        wanted = None if ids is None else set(ids)
        changed = []
        for search in await self._repo.searches.all():
            if wanted is not None and search.id not in wanted:
                continue
            await self._repo.searches.set_paused(search.id, paused)
            changed.append(
                SearchSummary(search.id, search.name, search.site, "paused" if paused else "ok")
            )
        if changed:
            self._changed()
        return changed

    async def hide_listing(self, dedup_key: str) -> bool:
        if await self._repo.feed.get(dedup_key) is None:
            return False
        await self._repo.feed.set_mark(dedup_key, "hidden")
        return True

    async def block_seller(self, market: str, seller_id: int) -> str | None:
        place: Market = "be" if market == "be" else "nl"
        await self._repo.sellers.block(place, seller_id, reason="blocked from a Telegram alert")
        found = next(
            (
                b
                for b in await self._repo.sellers.all()
                if (b.market, b.seller_id) == (place, seller_id)
            ),
            None,
        )
        return found.name if found else None

    async def watch_listing(self, site: SiteKey, item_id: str, *, chat_id: int) -> WatchResult:
        del chat_id
        stored = await self._repo.feed.get(f"{'nl' if site == 'nl' else 'be'}:{item_id}")
        label = stored.listing.title if stored else item_id
        try:
            await self._repo.watches.add(kind="listing", site=site, target_id=item_id, label=label)
        except InvalidInputError:
            return "exists"
        return "added"

    async def mute_search(self, search_id: int, until: int) -> str | None:
        search = await self._repo.searches.get(search_id)
        if search is None:
            return None
        await self._repo.searches.mute(search_id, until)
        return search.name

    async def mute_chat(self, chat_id: int, until: int | None) -> None:
        for destination in await self._chat_destinations(chat_id):
            await self._repo.destinations.merge_config(destination.id, {"muted_until": until})

    async def request_ai_verdict(
        self, dedup_key: str, *, search_id: int | None, chat_id: int
    ) -> AiRequest:
        del chat_id
        hub = self._ai
        if hub is None or hub.service is None:
            return "not_configured"
        found = await self._repo.feed.get(dedup_key)
        search_id = search_id if search_id is not None else (found.search_id if found else None)
        search = await self._repo.searches.get(search_id) if search_id is not None else None
        if found is None or search is None:
            return "unknown_listing"
        wish = search.ai_wish or search.name
        wish_hash = search.wish_hash or hashlib.sha256(f"{wish}\ntext".encode()).hexdigest()
        if await self._repo.ai.cached(dedup_key, wish_hash) is not None:
            return "done"
        job = asyncio.create_task(self._judge(hub, found.listing, search, wish, wish_hash))
        self._ai_jobs.add(job)
        job.add_done_callback(self._ai_jobs.discard)
        return "queued"

    async def _judge(self, hub: AiHub, listing: Any, search: Search, wish: str, key: str) -> None:
        """Ask, and store the verdict: that queues the edit of the alert already sent."""
        try:
            verdict = await hub.judge(listing, None, wish, photos=search.ai_photos)
        except Exception as exc:  # noqa: BLE001 - the model is someone else's code and server
            log.warning("telegram_bot.ai_failed", error=repr(exc)[:200])
            return
        if verdict is None:
            return
        await self._repo.ai.record(
            search.id,
            listing.dedup_key,
            wish_hash=key,
            model=verdict.model,
            decision=verdict.decision,
            verdict=verdict.model_dump(mode="json"),
            cost_usd=verdict.cost_usd,
        )
        if self._work is not None:
            self._work.set()

    async def plan_search(
        self, description: str, *, chat_id: int, language: str
    ) -> SearchIdea | PlanProblem:
        hub = self._ai
        if hub is None or hub.service is None:
            return "not_configured"
        site: SiteKey = "nl"
        postcode = await self.postcode(chat_id)
        if postcode is not None and postcode_site(postcode) == "be-nl":
            site = "be-fr" if language == "fr" else "be-nl"
        try:
            planned = await planner.suggest(
                hub.service, description[:MAX_WISH_LENGTH], site=site, language=language
            )
        except BudgetExceededError:
            return "budget_reached"
        except AiError as exc:
            log.info("telegram_bot.plan_failed", code=exc.code)
            return "failed"
        if planned.spec.query is None and planned.spec.l1_category_id is None:
            return "nothing"
        return SearchIdea(planned.with_price(), planned.wish)

    async def ai_status(self) -> AiStatus:
        hub = self._ai
        if hub is None or hub.service is None:
            return AiStatus(configured=False)
        config = await hub.config()
        searches = await self._repo.searches.all()
        every = any(search.ai_mode != "off" for search in searches)
        _, spent = await self._repo.ai.spent_since(_start_of_today())
        return AiStatus(
            configured=True,
            mode="every_match" if every else "on_request",
            model=config.model if config else None,
            spent_today_usd=spent,
            daily_cap_usd=config.daily_budget_usd if config else None,
        )

    async def status(self, chat_id: int) -> StatusReport:
        searches = await self.list_searches(chat_id)
        states = await self._repo.searches.states()
        checks = [s.last_check_at for s in states.values() if s.last_check_at is not None]
        muted = [
            d.config.get("muted_until")
            for d in await self._chat_destinations(chat_id)
            if isinstance(d.config.get("muted_until"), int)
        ]
        return StatusReport(
            running=True,
            searches=tuple(searches),
            last_check_at=max(checks) if checks else None,
            queued_alerts=await self._repo.outbox.depth(),
            muted_until=max(muted) if muted else None,  # type: ignore[type-var]
        )

    async def postcode(self, chat_id: int) -> str | None:
        return await self._repo.state.get(_POSTCODE_KEY.format(chat_id=chat_id))

    async def set_postcode(self, chat_id: int, postcode: str) -> None:
        await self._repo.state.set(_POSTCODE_KEY.format(chat_id=chat_id), postcode)

    async def dashboard_url(self) -> str | None:
        url = await managed.dashboard_url(self._settings, self._repo)
        host = urlsplit(url).hostname if url else None
        # Only an address a phone could open is worth sending to a phone.
        return None if host in (None, "localhost", "127.0.0.1", "::1") else url

    def _changed(self) -> None:
        if self._searches_changed is not None:
            self._searches_changed.set()


# --- Keeping it running -------------------------------------------------------------------

# Runs the bot on one token until the event is set.
BotRunner = Callable[[str, asyncio.Event], Coroutine[Any, Any, None]]


async def run_bot(
    token: str,
    stop: asyncio.Event,
    *,
    backend: RepoBackend,
    settings: Settings,
    repo: Repo,
) -> None:
    """Poll one token until `stop` is set or Telegram refuses the token."""
    prefs = await repo.settings.get()
    async with httpx.AsyncClient(timeout=BOT_HTTP_TIMEOUT_S) as client:
        bot = TelegramBot(
            TelegramApi(token, client),
            backend,
            callback_key=actions.callback_key(token),
            language=prefs.language or "nl",
            tz=ZoneInfo(prefs.timezone or settings.timezone),
        )
        await bot.run(stop)


async def keep_running(
    settings: Settings,
    repo: Repo,
    *,
    stop: asyncio.Event,
    token_changed: asyncio.Event,
    ai: AiHub | None = None,
    market: MarketSearch | None = None,
    searches_changed: asyncio.Event | None = None,
    work_available: asyncio.Event | None = None,
    run: BotRunner | None = None,
) -> None:
    """Run the bot on whichever token is set, following it as it changes.

    The dashboard sets `token_changed`; this then stops the bot on the old token and
    starts it on the new one, so pairing works straight after the token is pasted. With
    no token there is no bot. A bot that stopped by itself (a token Telegram has since
    revoked) is not restarted on the same token: only a different one would help.
    """
    backend = RepoBackend(
        repo,
        settings,
        ai=ai,
        market=market,
        searches_changed=searches_changed,
        work_available=work_available,
    )

    async def run_logged(token: str, bot_stop: asyncio.Event) -> None:
        try:
            await run_bot(token, bot_stop, backend=backend, settings=settings, repo=repo)
        except Exception as exc:  # noqa: BLE001 - a bot that crashed must not stop the app
            # The message never holds the token: TelegramError names only the method.
            log.error("telegram_bot.failed", error=str(exc)[:300])

    start = run or run_logged
    current: str | None = None
    bot: asyncio.Task[None] | None = None
    bot_stop = asyncio.Event()
    try:
        while not stop.is_set():
            token_changed.clear()
            try:
                token = await managed.telegram_token(settings, repo)
            except sqlite3.OperationalError as exc:
                log.warning("telegram_bot.token_unreadable", error=str(exc))
                token = current
            if token != current:
                if bot is not None:
                    bot_stop.set()
                    await bot
                    bot = None
                    log.info("telegram_bot.stopped")
                if token is not None:
                    bot_stop = asyncio.Event()
                    bot = asyncio.create_task(start(token, bot_stop), name="telegram-bot")
                    log.info("telegram_bot.started")
                current = token
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(RECHECK_TOKEN_S):
                    await _either(stop, token_changed)
    finally:
        if bot is not None:
            bot_stop.set()
            await bot


async def _either(first: asyncio.Event, second: asyncio.Event) -> None:
    """Return when either event is set."""
    waits = [asyncio.create_task(first.wait()), asyncio.create_task(second.wait())]
    try:
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for wait in waits:
            wait.cancel()
        await asyncio.gather(*waits, return_exceptions=True)
