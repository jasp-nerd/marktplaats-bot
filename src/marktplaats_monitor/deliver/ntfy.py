"""Push notifications through ntfy.

Worth having because it needs no account and no bot: install the app, pick a topic name,
done. The public server allows a few hundred messages a day, which suits one person
watching a handful of searches; anyone busier should self-host ntfy or use Telegram.

Published as JSON rather than with headers: headers have to be ASCII, and Dutch and French
titles are full of accents and euro signs.

Each push carries the price and title, a plain-text body with the facts, the photo, the
project icon and three buttons (ntfy's maximum): open, open in the app, open the search.
Plain text because the iOS app shows markdown as raw asterisks. Deals go out at a higher
priority, so a phone set to let only urgent pushes through still hears about them. Tags
are plain words: ntfy turns tags that are emoji names into emoji.

ntfy cannot edit a push, so an AI verdict that arrives after the alert is a short, quiet
second push. When the public server's daily allowance is used up, the destination pauses
until it resets at midnight UTC instead of asking again every minute all day.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx

from marktplaats_monitor.deliver.base import SenderConfigError, SendResult
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.render import (
    APP_NAME,
    ICON_URL,
    Alert,
    Bundling,
    ListingView,
    bundle,
    parse_bundling,
    view,
)
from marktplaats_monitor.deliver.sendloop import Message, Outcome, send_all

DEFAULT_SERVER: Final = "https://ntfy.sh"
TIMEOUT_S: Final = 20.0

# ntfy's priorities run 1 (min) to 5 (max); 3 is the default.
STEAL_PRIORITY: Final = 5
DEAL_PRIORITY: Final = 4
DEFAULT_PRIORITY: Final = 3
QUIET_PRIORITY: Final = 2

MAX_ACTIONS: Final = 3
# Past two finds at once the rest share one push: the public server's allowance is small.
DIGEST_AFTER: Final = 2
MAX_BATCH: Final = 10
# ntfy's answer when the day's message allowance is used up; see server/errors.go.
DAILY_QUOTA_CODE: Final = 42908


def server_and_topic(config: dict[str, Any]) -> tuple[str, str]:
    """Accept either a topic (plus optional server) or the full topic URL."""
    if url := str(config.get("url") or "").strip():
        server, _, topic = url.rstrip("/").rpartition("/")
        if server.startswith(("https://", "http://")) and topic:
            return server, topic
        raise SenderConfigError("ntfy url must look like https://ntfy.sh/your-topic")
    topic = str(config.get("topic") or "").strip()
    if not topic:
        raise SenderConfigError("ntfy destination needs a 'topic'")
    return str(config.get("server") or DEFAULT_SERVER).rstrip("/"), topic


def priority(listing: ListingView, default: int) -> int:
    """Deals louder, quiet hours quieter, the destination's choice otherwise.

    Silence wins over a deal: a destination that asked for quiet should not get a
    top-priority buzz for one. A verdict for an alert already sent is always quiet.
    """
    if listing.silent or listing.kind == "ai_update":
        return QUIET_PRIORITY
    if listing.tier == "steal":
        return STEAL_PRIORITY
    if listing.tier == "deal":
        return DEAL_PRIORITY
    return default


def _actions(listing: ListingView) -> list[dict[str, Any]]:
    actions = [
        {"action": "view", "label": listing.text("alert.button.open"), "url": listing.url},
        {"action": "view", "label": listing.text("alert.button.app"), "url": listing.app_url},
    ]
    if listing.search_link:
        actions.append(
            {
                "action": "view",
                "label": listing.text("alert.button.search"),
                "url": listing.search_link,
            }
        )
    return actions[:MAX_ACTIONS]


def _ai_lines(listing: ListingView) -> list[str]:
    ai = listing.ai
    if ai is None:
        return [listing.ai_pending] if listing.ai_pending else []
    # The headline is a sentence of its own ("AI: past bij je wens."); the summary follows it.
    first = f"{ai.headline} {ai.summary}" if ai.summary else ai.headline
    return [first, *(line for line in (ai.price, *ai.red_flags, ai.ask) if line)]


def push(
    listing: ListingView, *, topic: str, default_priority: int = DEFAULT_PRIORITY
) -> dict[str, Any]:
    """The JSON body for one alert."""
    if listing.kind == "ai_update" and listing.ai is not None:
        title = listing.text("alert.ai.follow_up", title=listing.title)
        lines = _ai_lines(listing)
    else:
        title = listing.first_line
        price = f"{listing.previous_price} > {listing.price}" if listing.previous_price else None
        footer = " · ".join(part for part in (listing.search_name, listing.speed) if part)
        lines = [
            line
            for line in (price, listing.bids, *listing.details, *_ai_lines(listing), footer)
            if line
        ]
    body: dict[str, Any] = {
        "topic": topic,
        "title": title[:250],
        "message": "\n".join(lines) or listing.title,
        "priority": priority(listing, default_priority),
        "tags": [listing.site_name.lower()],
        "click": listing.url,
        "icon": ICON_URL,
        "actions": _actions(listing),
    }
    if listing.photos and listing.kind != "ai_update":
        body["attach"] = listing.photos[0]
    return body


def digest(
    listings: list[ListingView], *, topic: str, default_priority: int = DEFAULT_PRIORITY
) -> dict[str, Any]:
    """One push for several finds: a line each, the loudest priority among them."""
    first = listings[0]
    searches = sorted({listing.search_name for listing in listings if listing.search_name})
    heading = first.text("alert.digest.heading", n=len(listings))
    return {
        "topic": topic,
        "title": " · ".join([heading, *searches])[:250],
        "message": "\n".join(
            " · ".join(part for part in (listing.price, listing.title, listing.place) if part)
            for listing in listings
        ),
        "priority": max(priority(listing, default_priority) for listing in listings),
        "tags": [first.site_name.lower()],
        "click": first.search_link or first.url,
        "icon": ICON_URL,
        "actions": [
            {"action": "view", "label": f"{n}. {listing.price}", "url": listing.url}
            for n, listing in enumerate(listings[:MAX_ACTIONS], start=1)
        ],
    }


def _next_midnight_utc(now: datetime) -> int:
    tomorrow = (now + timedelta(days=1)).date()
    return int(datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=UTC).timestamp())


def _is_daily_quota(response: httpx.Response) -> bool:
    try:
        answer = response.json()
    except ValueError:
        return False
    return isinstance(answer, dict) and answer.get("code") == DAILY_QUOTA_CODE


class NtfySender:
    """Sends alerts to one ntfy topic."""

    kind = "ntfy"

    def __init__(
        self, config: dict[str, Any], *, client: httpx.AsyncClient, limits: RateLimits | None = None
    ) -> None:
        self._server, self._topic = server_and_topic(config)
        self._token = str(config.get("token") or "") or None
        try:
            self._priority = int(config.get("priority") or DEFAULT_PRIORITY)
        except (TypeError, ValueError) as exc:
            raise SenderConfigError("ntfy priority must be a number from 1 to 5") from exc
        if not 1 <= self._priority <= STEAL_PRIORITY:
            raise SenderConfigError("ntfy priority must be a number from 1 to 5")
        self._bundling: Bundling = parse_bundling(config.get("bundle"))
        self._client = client
        self._limits = limits or RateLimits()

    @property
    def max_batch(self) -> int:
        return MAX_BATCH

    def messages(self, alerts: list[Alert]) -> list[Message]:
        """The pushes `send` would make, in order: also what the dashboard previews."""
        views = [view(alert) for alert in alerts]
        messages = []
        for group in bundle(views, self._bundling, digest_after=DIGEST_AFTER):
            ids = tuple(listing.outbox_id for listing in group)
            body = (
                digest(group, topic=self._topic, default_priority=self._priority)
                if len(group) > 1
                else push(group[0], topic=self._topic, default_priority=self._priority)
            )
            messages.append(Message(body, ids))
        return messages

    async def send(self, alerts: list[Alert]) -> SendResult:
        return await send_all(self.messages(alerts), self._post)

    async def send_status(self, message: str) -> SendResult:
        body = {
            "topic": self._topic,
            "title": APP_NAME,
            "message": message,
            "priority": DEFAULT_PRIORITY,
        }
        return await send_all([Message(body, ())], self._post)

    async def aclose(self) -> None:
        """Nothing to close: the HTTP client belongs to the caller."""

    async def _post(self, message: Message) -> Outcome:  # noqa: PLR0911 - one exit per answer
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        await self._limits.bucket(f"ntfy:{self._server}/{self._topic}", 1.0, 3.0).acquire()
        try:
            response = await self._client.post(
                self._server, json=message.payload, headers=headers, timeout=TIMEOUT_S
            )
        except httpx.HTTPError as exc:
            return Outcome.transient(f"could not reach ntfy ({type(exc).__name__})")
        if response.is_success:
            return Outcome.sent()
        text = f"ntfy answered {response.status_code}"
        if response.status_code == httpx.codes.UNAUTHORIZED:
            return Outcome.gone(text, "alert.problem.ntfy_token")
        if response.status_code == httpx.codes.FORBIDDEN:
            # Somebody else reserved the topic, or the token may not write to it.
            return Outcome.gone(text, "alert.problem.ntfy_topic_reserved")
        if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            if _is_daily_quota(response):
                return Outcome.paused(
                    text, "alert.problem.ntfy_daily_limit", _next_midnight_utc(datetime.now(UTC))
                )
            return Outcome.slow_down(text, 60.0)
        if response.status_code in (httpx.codes.BAD_REQUEST, httpx.codes.REQUEST_ENTITY_TOO_LARGE):
            return Outcome.refused(f"{text}: {response.text[:200]}")
        if response.status_code == httpx.codes.NOT_FOUND:
            return Outcome.gone(text, "alert.problem.ntfy_server")
        return Outcome.transient(text, "alert.problem.service_down")
