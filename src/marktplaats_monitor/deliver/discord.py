"""Discord delivery, through webhooks.

A webhook is the whole integration: paste a URL, get notifications. No bot to invite, no
gateway connection to keep alive, and when someone deletes the webhook we get a clean 404
instead of a bot that silently stops working.

Listings go out as Components V2 cards laid out for a phone: an accent bar in the search's
colour (orange for a deal), the price line, the linked title, the photos, the link buttons
(open, open in the app, open the search), the facts, the AI verdict once there is one, and
the small print. Plain webhooks may carry non-interactive components, and link buttons are
non-interactive, so this needs nothing beyond the URL. Bursts become a digest of thumbnail
rows, which reads far better than a wall of cards.

Every post asks for `?wait=true`, so Discord answers with the message it made. Its id comes
back as a ref (`dc:<id>`), and the AI verdict that arrives seconds later is edited into the
same card with a PATCH instead of posted as a second message.

Two details are doing real work. Every mention is opt-in: `allowed_mentions` is always sent
empty unless the destination names a role or user to ping, so a listing titled "@everyone"
pings nobody; and by default only deals ping (`ping_tiers`), because a role pinged for every
listing is a role everyone mutes within a day. And rejected requests count against an
allowance that, once spent, gets the whole address blocked, so a webhook that answers 404 is
switched off rather than retried. Webhooks are limited per webhook and per channel, and a
global 429 stops every Discord destination: all three come from the shared registry.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from http import HTTPStatus
from typing import Any, Final, Literal

import httpx

from marktplaats_monitor.deals import Tier
from marktplaats_monitor.deliver.base import SenderConfigError, SendResult, parse_tiers, require
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.render import (
    APP_NAME,
    ICON_URL,
    INK_COLOUR,
    Alert,
    Bundling,
    ListingView,
    bundle,
    parse_bundling,
    view,
)
from marktplaats_monitor.deliver.sendloop import Message, Outcome, send_all
from marktplaats_monitor.log import get_logger

log = get_logger(__name__)

TIMEOUT_S: Final = 20.0

# Discord's limits for one message.
MAX_COMPONENTS: Final = 40
MAX_TEXT_CHARS: Final = 4000

# Past this many finds at once they become a digest (`bundle: auto`); a digest holds nine
# thumbnail rows, which with separators is 37 components.
DIGEST_AFTER: Final = 3
DIGEST_ROWS: Final = 9
GALLERY_PHOTOS: Final = 4

# Which tiers a configured mention pings for when the destination does not say.
DEFAULT_PING_TIERS: Final[tuple[Tier, ...]] = ("steal", "deal")

# Five requests every two seconds per webhook; thirty messages a minute per channel.
WEBHOOK_PER_S: Final = 2.0
CHANNEL_PER_S: Final = 0.5
GLOBAL_GATE: Final = "discord"

# Message flags.
SUPPRESS_NOTIFICATIONS: Final = 1 << 12
IS_COMPONENTS_V2: Final = 1 << 15

# Component types.
ACTION_ROW, BUTTON, SECTION, TEXT, THUMBNAIL, GALLERY, SEPARATOR, CONTAINER = (
    1,
    2,
    9,
    10,
    11,
    12,
    14,
    17,
)
LINK_STYLE: Final = 5

# Discord's JSON error code for a message that no longer exists (a webhook that no longer
# exists answers 404 too, with 10015).
UNKNOWN_MESSAGE: Final = 10008

Style = Literal["card", "compact"]
_STYLES: Final[dict[str, Style]] = {"card": "card", "compact": "compact"}

_WEBHOOK_URL = re.compile(
    r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api(?:/v\d+)?/webhooks/(\d+)/[\w-]+/?$"
)
_ROLE = re.compile(r"^<@&(\d+)>$")
_USER = re.compile(r"^<@!?(\d+)>$")

# Characters Discord markdown would act on inside a title or a name.
_MARKDOWN = re.compile(r"([\\*_~|`>#\-\[\]()<:])")
# Inside a masked link's text Discord shows backslash escapes literally, and a mention stops
# the link rendering at all, so link text swaps formatting characters for lookalikes.
_LINK_TEXT = str.maketrans(
    {
        "[": "(",
        "]": ")",
        "*": "\u2217",
        "_": "\uff3f",
        "~": "\u223c",
        "`": "\u02cb",
        "|": "\u01c0",
        "@": "\uff20",
        "<": "\u2039",
        ">": "\u203a",
    }
)


def escape(text: str) -> str:
    """User text rendered literally: no markdown, no mentions, no timestamps."""
    # A zero-width space after @ keeps "@everyone" readable and unpingable.
    return _MARKDOWN.sub(r"\\\1", text).replace("@", "@\u200b")


def link_text(text: str) -> str:
    """User text made safe as the visible part of a markdown link."""
    return text.translate(_LINK_TEXT)


def _link(url: str) -> str:
    """A URL safe inside a markdown link's parentheses."""
    return url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")


@dataclass(frozen=True, slots=True)
class DiscordOptions:
    """What a destination's settings ask of the messages."""

    style: Style = "card"
    mention: str | None = None
    allowed_mentions: dict[str, list[str]] | None = None
    ping_tiers: frozenset[Tier] = frozenset(DEFAULT_PING_TIERS)
    silent: bool = False
    username: str = APP_NAME
    avatar_url: str = ICON_URL
    bundling: Bundling = "auto"

    def pings_for(self, listings: list[ListingView]) -> bool:
        """Whether a message carrying these listings should ping the configured mention."""
        return (
            self.mention is not None
            and not self.silent
            and any(listing.tier in self.ping_tiers and not listing.silent for listing in listings)
        )

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> DiscordOptions:
        raw_style = config.get("style") or "card"
        style = _STYLES.get(str(raw_style))
        if style is None:
            raise SenderConfigError(f"Discord style must be card or compact, not {raw_style!r}")
        mention, allowed = _parse_mention(config.get("mention"))
        return cls(
            style=style,
            mention=mention,
            allowed_mentions=allowed,
            ping_tiers=parse_tiers(config, "ping_tiers", DEFAULT_PING_TIERS),
            silent=bool(config.get("silent")),
            username=str(config.get("username") or APP_NAME)[:80],
            avatar_url=str(config.get("avatar_url") or ICON_URL),
            bundling=parse_bundling(config.get("bundle")),
        )


def _parse_mention(raw: Any) -> tuple[str | None, dict[str, list[str]] | None]:
    """The configured ping as text, and the allowance that lets exactly that through."""
    if not raw:
        return None, None
    text = str(raw).strip()
    if role := _ROLE.match(text):
        return text, {"parse": [], "roles": [role.group(1)]}
    if user := _USER.match(text):
        return text, {"parse": [], "users": [user.group(1)]}
    if text in {"@everyone", "@here"}:
        return text, {"parse": ["everyone"]}
    raise SenderConfigError(
        "Discord mention must look like <@&role id>, <@user id>, @everyone or @here"
    )


def webhook_id(url: str) -> str:
    """The webhook's id, from a URL that must be a Discord webhook address."""
    match = _WEBHOOK_URL.match(url.strip())
    if match is None:
        raise SenderConfigError(
            "Discord url must be a webhook address: https://discord.com/api/webhooks/..."
        )
    return match.group(1)


# --- Components V2 ----------------------------------------------------------------------


def _text(content: str) -> dict[str, Any]:
    return {"type": TEXT, "content": content}


def _button(label: str, url: str) -> dict[str, Any]:
    return {"type": BUTTON, "style": LINK_STYLE, "label": label[:80], "url": url}


def buttons(listing: ListingView) -> dict[str, Any]:
    """Open in the browser, open in the app, and the search the alert came from."""
    row = [
        _button(listing.text("alert.button.open"), listing.url),
        _button(listing.text("alert.button.app"), listing.app_url),
    ]
    if listing.search_link:
        row.append(_button(listing.text("alert.button.search"), listing.search_link))
    return {"type": ACTION_ROW, "components": row}


def price_line(listing: ListingView) -> str:
    line = f"**{escape(listing.price)}**"
    if listing.previous_price:
        line += f" ~~{escape(listing.previous_price)}~~"
    extras = [listing.deal_badge, listing.bids]
    return " · ".join([line, *(escape(extra) for extra in extras if extra)])


def headline_text(listing: ListingView) -> str:
    """Headline, price and the linked title: what the phone's notification shows."""
    title = f"[{link_text(listing.title)}]({_link(listing.url)})"
    if not listing.available:
        title = f"~~{title}~~"
    lines = [
        f"**{escape(listing.headline)}**" if listing.headline else None,
        price_line(listing),
        f"### {title}",
    ]
    return "\n".join(line for line in lines if line)


def ai_text(listing: ListingView) -> str | None:
    if listing.ai_pending:
        return f"-# {escape(listing.ai_pending)}"
    ai = listing.ai
    if ai is None:
        return None
    first = f"**{escape(ai.headline)}**" + (f" {escape(ai.summary)}" if ai.summary else "")
    lines = [first, *(escape(line) for line in (ai.price, *ai.red_flags, ai.ask) if line)]
    return "\n".join(f"> {line}" for line in lines) + f"\n-# {escape(ai.disclaimer)}"


def small_print(listing: ListingView) -> str | None:
    parts = []
    if listing.search_name:
        name = link_text(listing.search_name)
        parts.append(f"[{name}]({_link(listing.search_link)})" if listing.search_link else name)
    if listing.speed:
        parts.append(escape(listing.speed))
    return f"-# {' · '.join(parts)}" if parts else None


def card(listing: ListingView) -> dict[str, Any]:
    """The full listing card: one container, built from top to bottom."""
    children: list[dict[str, Any]] = [_text(headline_text(listing))]
    if listing.photos:
        shown = listing.photos[:GALLERY_PHOTOS]
        children.append(
            {
                "type": GALLERY,
                "items": [{"media": {"url": url}, "description": listing.title} for url in shown],
            }
        )
    children.append(buttons(listing))
    if listing.details:
        children.append(_text("\n".join(escape(line) for line in listing.details)))
    if ai := ai_text(listing):
        children.append(_text(ai))
    if footer := small_print(listing):
        children.append(_text(footer))
    return {"type": CONTAINER, "accent_color": listing.accent, "components": children}


def _row(listing: ListingView) -> dict[str, Any]:
    """One listing as a thumbnail row: price, linked title, place."""
    lines = [
        price_line(listing),
        f"[{link_text(listing.title)}]({_link(listing.url)})",
        f"-# {escape(listing.place)}" if listing.place else None,
    ]
    text = _text("\n".join(line for line in lines if line))
    if not listing.photos:
        return text
    return {
        "type": SECTION,
        "components": [text],
        "accessory": {
            "type": THUMBNAIL,
            "media": {"url": listing.photos[0]},
            "description": listing.title,
        },
    }


def compact(listing: ListingView) -> dict[str, Any]:
    """One listing as a thumbnail row with its buttons: a third of a phone screen."""
    children = [_row(listing), buttons(listing)]
    if ai := ai_text(listing):
        children.append(_text(ai))
    return {"type": CONTAINER, "accent_color": listing.accent, "components": children}


def digest(listings: list[ListingView]) -> dict[str, Any]:
    """Several finds as thumbnail rows in one container."""
    first = listings[0]
    heading = f"**{escape(first.text('alert.digest.heading', n=len(listings)))}**"
    if len({listing.search_name for listing in listings}) == 1 and first.search_name:
        heading += f" · {escape(first.search_name)}"
    children: list[dict[str, Any]] = [_text(heading)]
    for listing in listings:
        children += [{"type": SEPARATOR, "divider": True, "spacing": 1}, _row(listing)]
    accent = next((listing.accent for listing in listings if listing.deal_badge), first.accent)
    return {"type": CONTAINER, "accent_color": accent, "components": children}


def count_components(components: list[dict[str, Any]]) -> int:
    """Every component, nested ones and section accessories included, as Discord counts."""
    total = 0
    for component in components:
        total += 1 + count_components(component.get("components", []))
        total += "accessory" in component
    return total


def _prefix_first_text(component: dict[str, Any], prefix: str) -> dict[str, Any]:
    """A copy of a container with `prefix` in front of its first text display."""
    children = list(component["components"])
    first = children[0]
    if first.get("type") == TEXT:
        children[0] = {**first, "content": f"{prefix} {first['content']}"}
    return {**component, "components": children}


# --- Sending ----------------------------------------------------------------------------


def make_ref(message_id: str, *, digest: bool = False) -> str:
    return f"dc:{message_id}{':d' if digest else ''}"


def parse_ref(ref: str) -> tuple[str, bool] | None:
    """The message id in a ref and whether it was a digest, or None if it is not Discord's."""
    match = re.fullmatch(r"dc:(\d+)(:d)?", ref)
    return (match.group(1), match.group(2) is not None) if match else None


class DiscordSender:
    """Posts alerts to one Discord webhook."""

    kind = "discord"

    def __init__(
        self,
        config: dict[str, Any],
        *,
        client: httpx.AsyncClient,
        limits: RateLimits | None = None,
    ) -> None:
        self._url = require(config, "url", self.kind).rstrip("/")
        self._webhook_id = webhook_id(self._url)
        self._params: dict[str, str] = {"wait": "true", "with_components": "true"}
        if thread_id := config.get("thread_id"):
            self._params["thread_id"] = str(thread_id)
        self._options = DiscordOptions.from_config(config)
        self._client = client
        self._limits = limits or RateLimits()
        # Learnt from the first message Discord makes: its channel's own limit applies.
        self._channel_id: str | None = (
            str(config["channel_id"]) if config.get("channel_id") else None
        )

    @property
    def max_batch(self) -> int:
        return DIGEST_ROWS

    def messages(self, alerts: list[Alert]) -> list[Message]:
        """The requests `send` would make, in order: also what the dashboard previews."""
        views = [view(alert) for alert in alerts]
        groups = bundle(views, self._options.bundling, digest_after=DIGEST_AFTER)
        return [
            self._message(group[start : start + DIGEST_ROWS])
            for group in groups
            for start in range(0, len(group), DIGEST_ROWS)
        ]

    async def send(self, alerts: list[Alert]) -> SendResult:
        return await send_all(self.messages(alerts), self._post)

    async def send_status(self, message: str) -> SendResult:
        container = {
            "type": CONTAINER,
            "accent_color": INK_COLOUR,
            "components": [_text(f"-# {APP_NAME}"), _text(escape(message)[: MAX_TEXT_CHARS - 50])],
        }
        payload = self._envelope(ping=False) | {
            "flags": IS_COMPONENTS_V2,
            "components": [container],
        }
        return await send_all([Message(payload, ())], self._post)

    async def aclose(self) -> None:
        """Nothing to close: the HTTP client belongs to the caller."""

    # --- Building messages ---

    def _envelope(self, *, ping: bool) -> dict[str, Any]:
        options = self._options
        return {
            "username": options.username,
            "avatar_url": options.avatar_url,
            "allowed_mentions": (options.allowed_mentions if ping else None) or {"parse": []},
        }

    def _message(self, group: list[ListingView]) -> Message:
        ids = tuple(listing.outbox_id for listing in group)
        build: Callable[[ListingView], dict[str, Any]] = (
            compact if self._options.style == "compact" else card
        )
        container = digest(group) if len(group) > 1 else build(group[0])
        listing = group[0]
        if len(group) == 1 and listing.edit_ref is not None:
            target = parse_ref(listing.edit_ref)
            fresh = self._new(container, [replace(listing, silent=True)], ids)
            if target is not None and not target[1]:
                payload = {
                    "flags": IS_COMPONENTS_V2,
                    "components": [container],
                    "allowed_mentions": {"parse": []},
                }
                return Message(
                    payload,
                    ids,
                    {"edit": target[0], "ref": listing.edit_ref, "fallback": fresh},
                )
            return fresh
        return self._new(container, group, ids, digest=len(group) > 1)

    def _new(
        self,
        container: dict[str, Any],
        group: list[ListingView],
        ids: tuple[int, ...],
        *,
        digest: bool = False,
    ) -> Message:
        options = self._options
        silent = options.silent or all(listing.silent for listing in group)
        ping = options.pings_for(group) and not any(listing.edit_ref for listing in group)
        if ping and options.mention:
            # In front of the first line, so the notification reads "@deals € 275 ..."
            container = _prefix_first_text(container, options.mention)
        flags = IS_COMPONENTS_V2 | (SUPPRESS_NOTIFICATIONS if silent else 0)
        payload = self._envelope(ping=ping) | {"flags": flags, "components": [container]}
        return Message(payload, ids, {"digest": digest})

    # --- Posting ---

    async def _post(self, message: Message) -> Outcome:
        gate = self._limits.gate(GLOBAL_GATE)
        if gate.is_closed:
            return Outcome.slow_down("Discord asked every webhook to wait", gate.wait_s)
        await self._limits.bucket(
            f"discord:webhook:{self._webhook_id}", WEBHOOK_PER_S, 3.0
        ).acquire()
        if self._channel_id:
            await self._limits.bucket(
                f"discord:channel:{self._channel_id}", CHANNEL_PER_S, 5.0
            ).acquire()
        edit = message.extra.get("edit")
        try:
            if edit:
                response = await self._client.patch(
                    f"{self._url}/messages/{edit}",
                    params={k: v for k, v in self._params.items() if k != "wait"},
                    json=message.payload,
                    timeout=TIMEOUT_S,
                )
            else:
                response = await self._client.post(
                    self._url, params=self._params, json=message.payload, timeout=TIMEOUT_S
                )
        except httpx.HTTPError as exc:
            return Outcome.transient(f"could not reach Discord ({type(exc).__name__})")

        if response.is_success:
            return Outcome.sent(self._ref(response, message))
        fallback = message.extra.get("fallback")
        if (
            isinstance(fallback, Message)
            and response.status_code == HTTPStatus.NOT_FOUND
            and _error_code(response) == UNKNOWN_MESSAGE
        ):
            # The card to edit was deleted: the update goes out as a card of its own.
            return await self._post(fallback)
        return self._failed(response)

    def _ref(self, response: httpx.Response, message: Message) -> str | None:
        if "ref" in message.extra:
            return str(message.extra["ref"])
        try:
            body = response.json()
        except ValueError:
            return None
        if not isinstance(body, dict) or not body.get("id"):
            return None
        if body.get("channel_id"):
            self._channel_id = str(body["channel_id"])
        return make_ref(str(body["id"]), digest=bool(message.extra.get("digest")))

    def _failed(self, response: httpx.Response) -> Outcome:
        status = response.status_code
        text = f"Discord answered {status}"
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            retry_after = _retry_after(response)
            is_global = response.headers.get("x-ratelimit-scope") == "global" or _body_flag(
                response, "global"
            )
            if is_global:
                self._limits.gate(GLOBAL_GATE).close_for(retry_after)
            log.warning("discord.rate_limited", retry_after_s=retry_after, is_global=is_global)
            return Outcome.slow_down(
                text, retry_after, pause_all_for_s=retry_after if is_global else None
            )
        if status == HTTPStatus.UNAUTHORIZED:
            return Outcome.gone(text, "alert.problem.discord_webhook_invalid")
        if status == HTTPStatus.NOT_FOUND:
            return Outcome.gone(text, "alert.problem.discord_webhook_gone")
        if status == HTTPStatus.FORBIDDEN:
            return Outcome.gone(text, "alert.problem.discord_forbidden")
        if status == HTTPStatus.BAD_REQUEST:
            # Our payload is wrong. Sending it again fails the same way and spends the
            # allowance that protects everything else.
            body = response.text[:400]
            log.error("discord.rejected_payload", error=body)
            return Outcome.refused(f"{text}: {body[:200]}")
        return Outcome.transient(text, "alert.problem.service_down")


def _retry_after(response: httpx.Response) -> float:
    for header in ("retry-after", "x-ratelimit-reset-after"):
        if raw := response.headers.get(header):
            try:
                return float(raw)
            except ValueError:
                continue
    try:
        body = response.json()
        return float(body["retry_after"])
    except (ValueError, KeyError, TypeError):
        return 2.0


def _json_body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _body_flag(response: httpx.Response, key: str) -> bool:
    return bool(_json_body(response).get(key))


def _error_code(response: httpx.Response) -> int | None:
    code = _json_body(response).get("code")
    return code if isinstance(code, int) else None
