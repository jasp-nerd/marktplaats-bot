"""Showing an alert before there is a real one, and saying plainly why a test failed.

Two jobs for the dashboard and the setup wizard. `send_test` pushes a made-up listing
through a destination's real sender, so "is my Telegram right?" is answered in a second
instead of after the next find, and a failure comes back as a sentence a person can act on
("open the bot and tap Start") rather than Telegram's "Bad Request: chat not found".
`preview_payload` returns exactly what would be sent, without sending it, so the page can
draw "this is what your alerts will look like".

The sample is an invented racefiets in Utrecht, worded in the person's language. Its link
opens a real Marktplaats search for racing bikes, so nothing in a test alert leads to a page
that does not exist, and its seller has no id, so "block seller" on it cannot block anyone.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Final

import httpx

from marktplaats_monitor.ai.judge import Requirement, Verdict
from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.apprise import digest_message, listing_message
from marktplaats_monitor.deliver.base import SenderConfigError
from marktplaats_monitor.deliver.discord import DiscordSender
from marktplaats_monitor.deliver.ntfy import NtfySender
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.render import Alert, AlertKind, view
from marktplaats_monitor.deliver.senders import build_sender
from marktplaats_monitor.deliver.telegram import TelegramApi, TelegramSender
from marktplaats_monitor.deliver.webhook import WebhookSender
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail
from marktplaats_monitor.marktplaats.urls import SearchSpec, search_url

# Inside the dashboard the sample's photo is the dashboard's own copy; anything that leaves
# the computer (a test to Telegram or Discord) needs an address the platform can fetch.
SAMPLE_PHOTO_PATH: Final = "/static/img/demo/racefiets.webp"
SAMPLE_PHOTO_URL: Final = (
    "https://raw.githubusercontent.com/jasp-nerd/marktplaats-monitor/main/"
    "src/marktplaats_monitor/web/static/img/demo/racefiets.webp"
)
SAMPLE_ITEM_ID: Final = "m1000000001"
SAMPLE_SEARCH: Final = SearchSpec(site="nl", query="racefiets", ranges=("PriceCents:null:30000",))
SAMPLE_PRICE_CENTS: Final = 27500
SAMPLE_TYPICAL_CENTS: Final = 40000
SAMPLE_PREVIOUS_CENTS: Final = 30000
# Seconds between placing and finding: honest, within the 4 to 8 s index delay plus a check.
SAMPLE_SPEED_S: Final = 9
# The most alerts a preview lays out: one full digest.
MAX_PREVIEW: Final = 9


@dataclass(frozen=True, slots=True)
class TestResult:
    """How a test send went, worded for the person who pressed the button."""

    # Not a test case, whatever pytest's name-based collection thinks.
    __test__: ClassVar[bool] = False

    ok: bool
    message: str
    # The platform's own words, for the "details" disclosure and bug reports.
    detail: str | None = None
    # The i18n key behind `message`, for a page that wants its own wording.
    problem: str | None = None


def sample_verdict(language: Language) -> Verdict:
    return Verdict(
        decision="alert",
        summary=t("alert.sample.ai_summary", language),
        reasons=(t("alert.sample.ai_reason", language),),
        requirements=(
            Requirement(text=t("alert.sample.ai_req_size", language), status="met"),
            Requirement(text=t("alert.sample.ai_req_price", language), status="met"),
            Requirement(text=t("alert.sample.ai_req_ladies", language), status="met"),
        ),
        fair_price_low_cents=22000,
        fair_price_high_cents=32000,
        price_label="good",
        red_flags=(t("alert.sample.ai_flag", language),),
        ask_seller=t("alert.sample.ai_ask", language),
        model="sample",
        cost_usd=None,
        ms=0,
    )


def sample_alert(
    language: Language = "nl",
    *,
    kind: AlertKind = "listing",
    index: int = 0,
    photo: str = SAMPLE_PHOTO_URL,
    with_ai: bool = False,
    now: int | None = None,
) -> Alert:
    """A realistic, clearly invented listing whose links open a real search."""
    moment = now if now is not None else int(time.time())
    link = search_url(SAMPLE_SEARCH)
    listing = Listing(
        item_id=f"m{1_000_000_001 + index}",
        site="nl",
        title=t("alert.sample.title", language),
        url=link,
        description=t("alert.sample.description", language),
        price_cents=SAMPLE_PRICE_CENTS,
        price_type="FIXED",
        city="Utrecht",
        distance_m=4200,
        seller_name="Sanne",
        seller_verified=True,
        photo_urls=(photo,),
        condition=t("alert.sample.condition", language),
        delivery=t("alert.sample.delivery", language),
    )
    detail = ListingDetail(
        item_id=listing.item_id,
        site="nl",
        price_cents=SAMPLE_PRICE_CENTS,
        price_type="FIXED",
        posted_at=datetime.fromtimestamp(moment - SAMPLE_SPEED_S, tz=UTC),
        seller_since=datetime.fromtimestamp(moment, tz=UTC) - timedelta(days=3 * 365 + 40),
    )
    return Alert(
        outbox_id=index,
        listing=listing,
        kind=kind,
        language=language,
        detail=detail,
        verdict=sample_verdict(language) if with_ai or kind == "ai_update" else None,
        search_name=t("alert.sample.search", language),
        search_link=link,
        typical_price_cents=SAMPLE_TYPICAL_CENTS,
        deal_pct=round((SAMPLE_TYPICAL_CENTS - SAMPLE_PRICE_CENTS) * 100 / SAMPLE_TYPICAL_CENTS),
        previous_price_cents=SAMPLE_PREVIOUS_CENTS if kind == "price_drop" else None,
        detected_at=moment,
    )


# Placeholders for what a preview needs to build a sender but never sends to.
_PREVIEW_CONFIG: Final[dict[str, dict[str, Any]]] = {
    "telegram": {"chat_id": "CHAT_ID"},
    "discord": {"url": "https://discord.com/api/webhooks/0/preview"},
    "ntfy": {"topic": "your-topic"},
    "webhook": {"url": "https://example.invalid/hook"},
}
_PREVIEW_TOKEN: Final = "0:preview"
# Where a destination sends to and how it signs in: never read for a preview.
_ADDRESS_KEYS: Final = frozenset(
    {"url", "urls", "topic", "server", "token", "secret", "headers", "chat_id"}
)


def preview_payload(
    destination_kind: str,
    *,
    config: dict[str, Any] | None = None,
    language: Language = "nl",
    kind: AlertKind = "listing",
    count: int = 1,
    photo: str = SAMPLE_PHOTO_PATH,
    with_ai: bool = False,
) -> list[dict[str, Any]]:
    """The requests a destination of this kind and config would make for sample alerts.

    `count` above one shows the batch layout (cards or a digest). Only display settings are
    read from `config`; addresses and secrets are never needed or echoed. Each entry is the
    JSON body, with Telegram's under `params` next to its `method`.
    """
    alerts = [
        sample_alert(language, kind=kind, index=i, photo=photo, with_ai=with_ai)
        for i in range(max(1, min(count, MAX_PREVIEW)))
    ]
    settings = {k: v for k, v in (config or {}).items() if k not in _ADDRESS_KEYS}
    display = {**settings, **_PREVIEW_CONFIG.get(destination_kind, {})}
    match destination_kind:
        case "telegram":
            sender = TelegramSender(
                display,
                api=TelegramApi(_PREVIEW_TOKEN, httpx.AsyncClient()),
                callback_key=actions.callback_key(_PREVIEW_TOKEN),
            )
            return [
                {"method": m.extra["method"], "params": m.payload} for m in sender.messages(alerts)
            ]
        case "discord":
            return [
                m.payload
                for m in DiscordSender(display, client=httpx.AsyncClient()).messages(alerts)
            ]
        case "ntfy":
            return [
                m.payload for m in NtfySender(display, client=httpx.AsyncClient()).messages(alerts)
            ]
        case "webhook":
            return [
                m.payload
                for m in WebhookSender(display, client=httpx.AsyncClient()).messages(alerts)
            ]
        case "apprise":
            views = [view(alert) for alert in alerts]
            title, body = listing_message(views[0]) if len(views) == 1 else digest_message(views)
            return [{"title": title, "body": body, "body_format": "markdown"}]
        case unknown:
            raise ValueError(f"unknown destination type {unknown!r}")


async def send_test(
    destination_kind: str,
    config: dict[str, Any],
    *,
    name: str,
    client: httpx.AsyncClient,
    telegram_token: str | None,
    language: Language = "nl",
    with_ai: bool = False,
    limits: RateLimits | None = None,
) -> TestResult:
    """Send one sample alert through a destination and say plainly how it went."""
    if destination_kind == "telegram" and not config.get("chat_id"):
        return TestResult(
            ok=False,
            message=t("alert.problem.telegram_not_paired", language),
            problem="alert.problem.telegram_not_paired",
        )
    try:
        sender = build_sender(
            destination_kind,
            config,
            client=client,
            limits=limits or RateLimits(),
            telegram_token=telegram_token,
        )
    except SenderConfigError as exc:
        return TestResult(
            ok=False,
            message=t("alert.problem.misconfigured", language),
            detail=str(exc),
            problem="alert.problem.misconfigured",
        )
    try:
        result = await sender.send([sample_alert(language, with_ai=with_ai)])
    finally:
        await sender.aclose()
    if result.delivered:
        return TestResult(ok=True, message=t("alert.test.sent", language, name=name))
    problem = result.problem or "alert.problem.refused"
    return TestResult(
        ok=False, message=t(problem, language), detail=result.failure, problem=problem
    )
