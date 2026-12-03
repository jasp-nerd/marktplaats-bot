"""Getting queued alerts out.

Nothing here talks to Marktplaats and nothing in the engine talks to a chat platform. The
two sides meet at the outbox table, which is what makes delivery survivable: an alert is
written in the same transaction that records the listing, so a crash cannot lose it, and
it is only marked sent once the far end has accepted it.

Each destination is served one batch at a time, in order: ordered, paced delivery is what
keeps us inside the platforms' limits instead of apologising to them afterwards. The
senders share one `RateLimits` registry, so two destinations in one Telegram group share
that group's allowance, and a global Discord pause holds every Discord destination.

The platform's id of every message sent is kept on its outbox row (`sent_ref`). The AI
verdict that follows seconds later is an `ai_update` row pointing at the alert's row, and
reaches the sender as that ref: Telegram and Discord edit the alert in place.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import ValidationError

from marktplaats_monitor import managed, telemetry
from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Destination, PendingNotification, StatusNotice
from marktplaats_monitor.deals import DEAL_PCT, STEAL_PCT, TIERS, Tier, tier_for
from marktplaats_monitor.deliver.base import Sender, SenderConfigError, SendResult, parse_tiers
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.render import Alert, AlertKind, plural
from marktplaats_monitor.deliver.senders import build_sender
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.models import ListingDetail

if TYPE_CHECKING:
    from marktplaats_monitor.ai.hub import AiHub

log = get_logger(__name__)

# A platform's own "try again in" is followed, but kept short: alerts for one destination
# go out in order, so a long sleep at the front of the queue holds up every fresher
# listing behind it. A long wait it asks for pauses the destination instead.
MAX_RETRY_DELAY_S = 5.0

# A transient failure (the network, a 5xx) is tried again after 2 seconds, doubling, at
# most a minute apart, until the alert is older than `outbox_expiry_minutes`: an outage of
# a minute must not cost the alerts queued during it. A row waiting for its retry does
# not hold up the others, which are claimed as they fall due.
RETRY_FIRST_S = 2.0
RETRY_MAX_S = 60.0

# A status notice is tried again on this ladder (seconds, doubling, capped) until it is a
# day old: the notices that matter most, "every search is failing", are sent while the
# network is down, and the ladder has to outlast that without spamming once it is back.
STATUS_RETRY_FIRST_S = 30
STATUS_RETRY_MAX_S = 300
STATUS_NOTICE_EXPIRY_S = 86_400

LEASE_S = 120


def retry_delay(attempts: int, retry_after_s: float | None) -> float:
    """Seconds until the next try of an alert that failed, `attempts` tries before this."""
    if retry_after_s is not None:
        return min(retry_after_s, MAX_RETRY_DELAY_S)
    return min(RETRY_FIRST_S * 2.0**attempts, RETRY_MAX_S)


def awaiting_pairing(destination: Destination) -> bool:
    """True for a Telegram destination that no chat has claimed yet."""
    return destination.kind == "telegram" and not destination.config.get("chat_id")


@dataclass(frozen=True, slots=True)
class Routing:
    """Which finds a destination takes, and which of those arrive without a sound.

    Configured with `tiers` (the tiers to deliver, default all three) and `silent_tiers`
    (delivered without a sound, default none). `min_deal_pct` is a custom threshold on
    top of the tiers.
    """

    tiers: frozenset[Tier] = frozenset(TIERS)
    silent_tiers: frozenset[Tier] = frozenset()
    min_deal_pct: int | None = None

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> Routing:
        tiers = parse_tiers(config, "tiers", TIERS)
        if not tiers:
            raise SenderConfigError("tiers must name at least one of steal, deal, normal")
        raw_pct = config.get("min_deal_pct")
        try:
            min_pct = int(raw_pct) if raw_pct is not None and raw_pct != "" else None
        except (TypeError, ValueError) as exc:
            raise SenderConfigError("min_deal_pct must be a whole percentage") from exc
        return cls(
            tiers=tiers,
            silent_tiers=parse_tiers(config, "silent_tiers", ()),
            min_deal_pct=min_pct,
        )


_TIER_NAMES: dict[Tier, str] = {"steal": "steals", "deal": "deals", "normal": "ordinary"}


def skip_reason(notification: PendingNotification, config: dict[str, Any]) -> str | None:
    """Why this destination should not get this alert, if it should not.

    Decided at delivery rather than when the listing is found: one listing goes to several
    destinations, and only some of them may be picky. The tiers are about a search's finds
    only; watch alerts were asked for one by one, so a "steals only" channel still gets
    them, unless it says `watch_alerts: false`. AI updates and summaries follow what
    they belong to.
    """
    if notification.kind in ("ai_update", "summary"):
        return None
    if notification.kind != "listing":
        if config.get("watch_alerts") is False:
            return "skipped: this destination does not take watch alerts"
        return None
    routing = Routing.from_config(config)
    pct = notification.deal_pct
    tier = tier_for(pct)
    takes_everything = "normal" in routing.tiers
    wants_threshold = routing.min_deal_pct is not None and not takes_everything
    if pct is None and (tier not in routing.tiers or wants_threshold):
        return "skipped: this destination only wants deals and there is no typical price yet"
    if tier not in routing.tiers:
        wanted = " and ".join(_TIER_NAMES[x] for x in TIERS if x in routing.tiers)
        return (
            f"skipped: {_distance(pct)} makes it {_TIER_NAMES[tier]}; this destination "
            f"takes {wanted} only (a deal is {DEAL_PCT}% or more under, a steal {STEAL_PCT}%)"
        )
    if wants_threshold and pct is not None and pct < (routing.min_deal_pct or 0):
        return f"skipped: {_distance(pct)}, this destination wants {routing.min_deal_pct}%"
    return None


def _distance(pct: int | None) -> str:
    if pct is not None and pct < 0:
        return f"{-pct}% above the typical price"
    return f"{pct}% under the typical price"


def deliver_silently(notification: PendingNotification, routing: Routing) -> bool:
    """Whether this destination wants this find's tier without a sound."""
    return notification.kind == "listing" and tier_for(notification.deal_pct) in (
        routing.silent_tiers
    )


def chat_muted(config: dict[str, Any], at: int) -> bool:
    """`/stil` in the Telegram chat: alerts still arrive, without a sound, until then."""
    until = config.get("muted_until")
    return isinstance(until, int) and at < until


async def move_telegram_chat(repo: Repo, old: str, new: str) -> None:
    """Point every destination in Telegram chat `old` at `new`, the supergroup it became."""
    for destination in await repo.destinations.all():
        if destination.kind == "telegram" and str(destination.config.get("chat_id")) == old:
            await repo.destinations.merge_config(
                destination.id, {"chat_id": new, "chat_type": "supergroup"}
            )
            log.info("telegram.destination_moved", destination_id=destination.id)


# --- From an outbox row to an alert -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlertContext:
    """What every alert of one pass shares."""

    language: Language
    deal_badges: bool
    # AI is connected, so an alert without a verdict offers the "AI-oordeel" button.
    ai_available: bool
    # The site's own page for each search, for "open the search".
    search_links: dict[int, str]


def verdict_of(raw: Any) -> Verdict | None:
    """The stored verdict, or None when there is none or it no longer reads."""
    if not raw:
        return None
    try:
        return Verdict.model_validate(raw)
    except ValidationError:
        log.warning("alert.verdict_unreadable")
        return None


def _detail(notification: PendingNotification) -> ListingDetail | None:
    """What the listing's own page added, when it was read: bids, the seller's age."""
    listing = notification.listing
    if listing is None or not (
        notification.bid_count or notification.highest_bid_cents or notification.seller_since
    ):
        return None
    return ListingDetail(
        item_id=listing.item_id,
        site=listing.site,
        bid_count=notification.bid_count or 0,
        highest_bid_cents=notification.highest_bid_cents,
        seller_since=(
            datetime.fromtimestamp(notification.seller_since, tz=UTC)
            if notification.seller_since
            else None
        ),
    )


def to_alert(notification: PendingNotification, context: AlertContext) -> Alert | None:
    """The alert for one outbox row, or None for one that is not about a listing."""
    listing = notification.listing
    if listing is None or notification.kind == "summary":
        return None
    kind: AlertKind = notification.kind
    verdict = verdict_of(notification.ai_verdict)
    previous = notification.payload.get("previous_price_cents")
    return Alert(
        outbox_id=notification.outbox_id,
        listing=listing,
        kind=kind,
        language=context.language,
        detail=_detail(notification),
        verdict=verdict,
        ai_pending=kind == "listing" and notification.ai_state == "pending" and verdict is None,
        ai_offered=(
            context.ai_available
            and kind == "listing"
            and verdict is None
            and notification.ai_state is None
            and notification.search_id is not None
        ),
        search_id=notification.search_id,
        search_name=notification.source_name or None,
        search_color=notification.search_color,
        search_link=(
            context.search_links.get(notification.search_id)
            if notification.search_id is not None
            else None
        ),
        watch_id=notification.watch_id,
        typical_price_cents=notification.typical_price_cents,
        deal_pct=notification.deal_pct if context.deal_badges else None,
        previous_price_cents=previous if isinstance(previous, int) else None,
        posted_at=notification.posted_at,
        detected_at=notification.detected_at,
        silent=notification.silent,
        edit_ref=notification.reply_ref if kind == "ai_update" else None,
    )


def summary_text(notification: PendingNotification, context: AlertContext) -> str:
    """The message about what matched during quiet hours, or while checks could not run
    (a catch-up after a long gap records its finds without announcing each)."""
    count = notification.payload.get("count")
    n = count if isinstance(count, int) else 0
    key = "alert.catch_up" if notification.payload.get("reason") == "catch_up" else "alert.summary"
    lines = [plural(key, context.language, n, name=notification.source_name)]
    link = (
        context.search_links.get(notification.search_id)
        if notification.search_id is not None
        else None
    )
    if link:
        lines.append(t("alert.summary.open", context.language, url=link))
    return "\n".join(lines)


# --- The dispatcher -----------------------------------------------------------------------


class Dispatcher:
    """Sends what the outbox holds, destination by destination."""

    def __init__(
        self,
        *,
        repo: Repo,
        settings: Settings,
        stop: asyncio.Event,
        work_available: asyncio.Event,
        client: httpx.AsyncClient | None = None,
        ai: AiHub | None = None,
        limits: RateLimits | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._stop = stop
        self._work = work_available
        self._client = client or httpx.AsyncClient(timeout=20.0)
        self._owns_client = client is None
        self._ai = ai
        self._limits = limits or RateLimits()
        self._senders: dict[int, Sender] = {}
        self._signatures: dict[int, str] = {}

    async def run(self, idle_interval_s: float = 2.0) -> None:
        """Deliver whatever is queued, then wait to be told there is more."""
        try:
            while not self._stop.is_set():
                # Cleared before the pass, not after: an alert queued while this pass is
                # sending sets it again, and the wait below then ends at once.
                self._work.clear()
                try:
                    await self.drain()
                except Exception as exc:  # one bad pass must not stop delivery for good
                    log.exception("dispatcher.cycle_failed", error=str(exc))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._work.wait(), timeout=idle_interval_s)
        finally:
            await self.aclose()

    async def drain(self) -> int:
        """Send everything due now. Returns how many alerts went out."""
        expired = await self._repo.outbox.expire_stale(self._settings.outbox_expiry_minutes)
        if expired:
            log.info("outbox.expired", count=expired)
            telemetry.count("alerts_expired", expired)
        await self._send_status_notices()
        destination_ids = await self._repo.outbox.destinations_with_work()
        if not destination_ids:
            return 0
        context = await self._context()
        results = await asyncio.gather(
            *(self._serve(destination_id, context) for destination_id in destination_ids),
            return_exceptions=True,
        )
        sent = 0
        for destination_id, result in zip(destination_ids, results, strict=True):
            if isinstance(result, BaseException):
                log.error(
                    "dispatcher.destination_failed",
                    destination_id=destination_id,
                    error=repr(result)[:300],
                )
                continue
            sent += result
        return sent

    async def notify_status(self, message: str) -> None:
        """Queue a notice about the app for the destinations that asked for them.

        Queued in the database rather than sent here, so a notice written while the
        network is down still arrives once it is back.
        """
        if await self._repo.outbox.queue_status_notice(message):
            self._work.set()

    async def aclose(self) -> None:
        for destination_id in list(self._senders):
            await self._drop_sender(destination_id)
        if self._owns_client:
            await self._client.aclose()

    # --- One destination ---

    async def _context(self) -> AlertContext:
        prefs = await self._repo.settings.get()
        links = {
            search.id: urls.search_url(search.spec) for search in await self._repo.searches.all()
        }
        return AlertContext(
            language=prefs.language or "nl",
            deal_badges=prefs.deal_badges,
            ai_available=self._ai is not None and self._ai.service is not None,
            search_links=links,
        )

    async def _serve(self, destination_id: int, context: AlertContext) -> int:
        destination = await self._repo.destinations.get(destination_id)
        if destination is None or not destination.active:
            return 0
        at = int(time.time())
        if destination.is_paused(at) or awaiting_pairing(destination):
            # Its server asked for a break, or nobody has tapped the pairing link yet.
            # Neither is a fault: alerts wait (and expire on their own).
            return 0
        try:
            sender = await self._sender_for(destination)
            routing = Routing.from_config(destination.config)
        except SenderConfigError as exc:
            await self._repo.destinations.deactivate(destination_id, str(exc))
            log.error("destination.misconfigured", destination_id=destination_id, error=str(exc))
            return 0

        claimed = await self._repo.outbox.claim(destination_id, sender.max_batch, lease_s=LEASE_S)
        muted = chat_muted(destination.config, at)
        alerts: list[Alert] = []
        sent = 0
        for notification in claimed:
            reason = skip_reason(notification, destination.config)
            if reason is not None:
                # The destination's own choice: cancelled, so it does not count as failing.
                await self._repo.outbox.mark_cancelled([notification.outbox_id], reason)
                continue
            if notification.kind == "summary":
                sent += await self._send_summary(destination, sender, notification, context)
                continue
            alert = to_alert(notification, context)
            if alert is None:
                await self._repo.outbox.mark_failed(
                    [notification.outbox_id], "the listing is no longer stored"
                )
                continue
            if muted or deliver_silently(notification, routing):
                alert = replace(alert, silent=True)
            alerts.append(alert)
        if not alerts:
            return sent
        result = await sender.send(alerts)
        await self._settle(
            destination,
            kind=sender.kind,
            claimed=claimed,
            alerts=alerts,
            result=result,
            context=context,
        )
        return sent + len(result.delivered)

    async def _send_summary(
        self,
        destination: Destination,
        sender: Sender,
        notification: PendingNotification,
        context: AlertContext,
    ) -> int:
        result = await sender.send_status(summary_text(notification, context))
        if result.failure is None:
            await self._repo.outbox.mark_sent([notification.outbox_id])
            return 1
        await self._repo.outbox.mark_retry(
            [notification.outbox_id],
            delay_s=retry_delay(notification.attempts, result.retry_after_s),
            error=result.failure,
        )
        log.warning("summary.failed", destination_id=destination.id, error=result.failure)
        return 0

    async def _settle(
        self,
        destination: Destination,
        *,
        kind: str,
        claimed: list[PendingNotification],
        alerts: list[Alert],
        result: SendResult,
        context: AlertContext,
    ) -> None:
        """Record what happened to every alert of the batch, and to the destination."""
        outbox = self._repo.outbox
        await outbox.mark_sent(result.delivered, refs=result.refs)
        if result.delivered:
            await self._repo.destinations.note_success(destination.id)
            _count_delivered(kind, claimed, set(result.delivered))
        reason = result.error or "the destination refused it"
        if result.problem:
            reason = f"{t(result.problem, context.language)} ({reason})"
        if result.permanent_error:
            telemetry.count(f"disabled_{kind}")
            await self._repo.destinations.deactivate(destination.id, reason)
            await self._drop_sender(destination.id)
            log.warning("destination.disabled", destination_id=destination.id, reason=reason)
            return
        delay = min(result.retry_after_s or 1.0, MAX_RETRY_DELAY_S)
        handled = set(result.delivered)
        if result.pause_until is not None:
            await self._repo.destinations.pause(
                destination.id, until=result.pause_until, reason=reason
            )
            log.warning("destination.paused", destination_id=destination.id, reason=reason)
        if held := [i for i in result.held if i not in handled]:
            await outbox.mark_retry(held, delay_s=delay, error=reason, attempted=False)
            handled.update(held)
        if retry := [i for i in result.retry if i not in handled]:
            await self._repo.destinations.note_failure(destination.id)
            attempts = {n.outbox_id: n.attempts for n in claimed}
            by_delay: dict[float, list[int]] = {}
            for outbox_id in retry:
                wait = retry_delay(attempts.get(outbox_id, 0), result.retry_after_s)
                by_delay.setdefault(wait, []).append(outbox_id)
            for wait, ids in by_delay.items():
                await outbox.mark_retry(ids, delay_s=wait, error=reason)
            handled.update(retry)
            telemetry.count(f"retried_{kind}", len(retry))
        # Neither delivered nor worth another go: the platform refused that message.
        if refused := [a.outbox_id for a in alerts if a.outbox_id not in handled]:
            await outbox.mark_failed(refused, reason)
            telemetry.count(f"rejected_{kind}", len(refused))

    # --- Status notices ---

    async def _send_status_notices(self) -> None:
        """Try each due status notice, keeping each destination's in order."""
        at = int(time.time())
        held: set[int] = set()
        for notice in await self._repo.outbox.due_status_notices(at=at):
            if notice.destination_id in held:
                continue
            if at - notice.created_at > STATUS_NOTICE_EXPIRY_S:
                log.warning("status_notice.expired", destination_id=notice.destination_id)
                await self._repo.outbox.status_notice_done(notice.id)
                continue
            if not await self._send_status_notice(notice, at):
                held.add(notice.destination_id)

    async def _send_status_notice(self, notice: StatusNotice, at: int) -> bool:
        """One try. True when the notice is settled: sent, or nowhere left to send it."""
        destination = await self._repo.destinations.get(notice.destination_id)
        if destination is None or not destination.active:
            await self._repo.outbox.status_notice_done(notice.id)
            return True
        if destination.is_paused(at) or awaiting_pairing(destination):
            return False
        try:
            sender = await self._sender_for(destination)
        except SenderConfigError as exc:
            log.warning("status_notice.unsendable", destination_id=destination.id, error=str(exc))
            await self._repo.outbox.status_notice_done(notice.id)
            return True
        try:
            failure = (await sender.send_status(notice.message)).failure
        except Exception as exc:  # a sender raising (Apprise's plugins can) is a failed try
            log.exception("status_notice.sender_crashed", destination_id=destination.id)
            failure = f"{type(exc).__name__}: {exc}"
        if failure is None:
            await self._repo.outbox.status_notice_done(notice.id)
            return True
        retry_in = min(STATUS_RETRY_FIRST_S * 2**notice.attempts, STATUS_RETRY_MAX_S)
        await self._repo.outbox.status_notice_failed(notice.id, failure, retry_in)
        log.warning("status_notice.retrying", destination_id=destination.id, error=failure)
        return False

    # --- Senders ---

    async def _sender_for(self, destination: Destination) -> Sender:
        # Keyed on the settings too: pairing a Telegram chat rewrites them, and a sender
        # built from the old ones would keep sending nowhere. And on the bot's token,
        # which the dashboard can replace while this runs.
        token = None
        if destination.kind == "telegram":
            token = await managed.telegram_token(self._settings, self._repo)
        signature = json.dumps([destination.config, token], sort_keys=True, default=str)
        cached = self._senders.get(destination.id)
        if cached is not None and self._signatures.get(destination.id) == signature:
            return cached
        if cached is not None:
            await self._drop_sender(destination.id)
        sender = build_sender(
            destination.kind,
            destination.config,
            client=self._client,
            limits=self._limits,
            telegram_token=token,
            on_chat_moved=self._chat_moved,
        )
        self._senders[destination.id] = sender
        self._signatures[destination.id] = signature
        return sender

    async def _chat_moved(self, old: str, new: str) -> None:
        await move_telegram_chat(self._repo, old, new)

    async def _drop_sender(self, destination_id: int) -> None:
        self._signatures.pop(destination_id, None)
        sender = self._senders.pop(destination_id, None)
        if sender is not None:
            with contextlib.suppress(Exception):
                await sender.aclose()


def _count_delivered(kind: str, batch: list[PendingNotification], delivered: set[int]) -> None:
    """Usage statistics: how many alerts each channel delivered, and how late."""
    now = time.time()
    sent = [n for n in batch if n.outbox_id in delivered]
    telemetry.count(f"sent_{kind}", len(sent))
    for notification in sent:
        if notification.kind != "listing":
            continue
        if notification.detected_at:
            telemetry.sample("found_to_sent_s", now - notification.detected_at)
        if notification.posted_at:
            telemetry.sample("posted_to_sent_s", now - notification.posted_at)
    if sent:
        telemetry.milestone("first_alert", channel=kind)
