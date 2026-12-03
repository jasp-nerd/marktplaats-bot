"""Telegram delivery, and the small Bot API client the bot shares with it.

Raw httpx, no framework: alerts need four methods and the bot about ten, and one HTTP stack
for both means one place that handles timeouts, rate limits and a token Telegram refuses.

Sent as HTML rather than MarkdownV2 on purpose. MarkdownV2 requires eighteen characters to
be escaped anywhere they appear, and listing titles are full of them; HTML needs three.

Three ways to show one listing, picked per destination with `style`:

- `photo` (default): `sendPhoto` with an HTML caption and the buttons. One message per
  listing, the photo tap-to-zoom.
- `gallery`: `sendMediaGroup` with up to ten photos and the caption on the first. Telegram
  allows no buttons on an album, so the caption carries the links instead and the action
  buttons (hide, block, mute) are not available in this style.
- `text`: the caption as a message with the photo as a large link preview. Also what a
  photo alert becomes when Telegram cannot fetch the image: an alert without its photo is
  still worth more than no alert.

Each sent message's id comes back as a ref (`tg:<chat>:<message>:<mode>`), so the AI verdict
that arrives seconds later, or the news that it sold, edits the alert in place instead of
sending another. Telegram limits a chat to one message a second (twenty a minute in a group)
and a bot to about thirty a second; the buckets for both come from the shared registry.

A group Telegram turns into a supergroup gets a new id, and the old one refuses everything.
The refusal names the new id, so the alert is sent there and the destination told to move.
"""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Final, Literal, cast

import httpx

from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.base import SenderConfigError, SendResult
from marktplaats_monitor.deliver.ratelimit import RateLimits
from marktplaats_monitor.deliver.render import (
    APP_NAME,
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

API_ROOT: Final = "https://api.telegram.org"
TIMEOUT_S: Final = 20.0

# Telegram's limits: one message a second in a chat, twenty a minute in a group, about
# thirty a second for the whole bot.
PRIVATE_PER_S: Final = 1.0
GROUP_PER_S: Final = 20 / 60
BOT_PER_S: Final = 25.0

MAX_MESSAGE_CHARS: Final = 4096
MAX_CAPTION_CHARS: Final = 1024
MAX_ALBUM: Final = 10

# Past this many finds at once the rest are folded into one digest (`bundle: auto`).
DIGEST_AFTER_PRIVATE: Final = 5
DIGEST_AFTER_GROUP: Final = 3
MAX_DIGEST: Final = 10

Style = Literal["photo", "gallery", "text"]
_STYLES: Final[dict[str, Style]] = {"photo": "photo", "gallery": "gallery", "text": "text"}

# A ref's mode says how the message can be edited later: a photo's or an album's caption,
# a text message, or not at all (a digest: one listing's verdict gets its own message).
Mode = Literal["p", "g", "t", "d"]

# What Telegram says, mapped to what a person can do about it.
_GONE_MARKERS: Final = (
    ("bot was blocked by the user", "alert.problem.telegram_blocked"),
    ("user is deactivated", "alert.problem.telegram_chat_gone"),
    ("chat not found", "alert.problem.telegram_chat_not_found"),
    ("bot was kicked", "alert.problem.telegram_kicked"),
    ("bot is not a member", "alert.problem.telegram_kicked"),
    ("group chat was deleted", "alert.problem.telegram_chat_gone"),
    ("have no rights to send", "alert.problem.telegram_no_rights"),
    ("not enough rights", "alert.problem.telegram_no_rights"),
    ("message thread not found", "alert.problem.telegram_topic_gone"),
)
# Telegram could not fetch or use the photo URL we gave it.
_PHOTO_MARKERS: Final = (
    "wrong file identifier",
    "failed to get http url content",
    "wrong type of the web page content",
    "photo_invalid_dimensions",
    "image_process_failed",
    "wrong remote file",
    "group send failed",
)
# The message to edit is gone or too old: send the update as a new message instead.
_EDIT_MARKERS: Final = (
    "message to edit not found",
    "message can't be edited",
    "message_id_invalid",
    "there is no caption in the message to edit",
    "there is no text in the message to edit",
)
_NOT_MODIFIED: Final = "message is not modified"

_TAG = re.compile(r"<[^>]+>")

# Told the old and the new chat id when a group turns out to have become a supergroup.
ChatMoved = Callable[[str, str], Awaitable[None]]


# --- The Bot API ------------------------------------------------------------------------


class TelegramError(Exception):
    """Telegram answered, and said no. Never carries the token."""

    def __init__(
        self,
        method: str,
        status_code: int,
        description: str,
        *,
        retry_after: float | None = None,
        migrate_to: str | None = None,
    ) -> None:
        super().__init__(f"{method}: {description}")
        self.method = method
        self.status_code = status_code
        self.description = description
        self.retry_after = retry_after
        self.migrate_to = migrate_to


class TelegramApi:
    """Calls Bot API methods. Network trouble raises `httpx.HTTPError`, refusals
    `TelegramError`; neither message holds the token, which sits in the URL."""

    def __init__(self, token: str, client: httpx.AsyncClient, *, root: str = API_ROOT) -> None:
        self._token = token
        self._client = client
        self._root = root

    @property
    def bot_key(self) -> str:
        """Names this bot in rate-limit keys without the secret part of the token."""
        return self._token.split(":", 1)[0] or hashlib.sha256(self._token.encode()).hexdigest()[:12]

    async def call(
        self, method: str, params: Mapping[str, Any] | None = None, *, timeout_s: float = TIMEOUT_S
    ) -> Any:
        response = await self._client.post(
            f"{self._root}/bot{self._token}/{method}", json=dict(params or {}), timeout=timeout_s
        )
        try:
            body = response.json()
        except ValueError:
            raise TelegramError(method, response.status_code, "unreadable reply") from None
        if not isinstance(body, dict):
            raise TelegramError(method, response.status_code, "unreadable reply")
        if body.get("ok"):
            return body.get("result")
        parameters = body.get("parameters") or {}
        retry_after = parameters.get("retry_after")
        migrate_to = parameters.get("migrate_to_chat_id")
        raise TelegramError(
            method,
            response.status_code,
            str(body.get("description") or response.status_code)[:300],
            retry_after=float(retry_after) if retry_after is not None else None,
            migrate_to=str(migrate_to) if migrate_to else None,
        )


# --- Options ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TelegramOptions:
    chat_id: str
    thread_id: str | None = None
    style: Style = "photo"
    silent: bool = False
    bundling: Bundling = "auto"

    @property
    def is_group(self) -> bool:
        """Group and channel ids are negative; private chats are positive."""
        return self.chat_id.startswith("-")

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> TelegramOptions:
        chat_id = str(config.get("chat_id") or "").strip()
        if not chat_id:
            raise SenderConfigError("telegram destination needs a 'chat_id'")
        raw_style = config.get("style") or "photo"
        style = _STYLES.get(str(raw_style))
        if style is None:
            raise SenderConfigError(
                f"Telegram style must be photo, gallery or text, not {raw_style!r}"
            )
        thread_id = config.get("thread_id")
        return cls(
            chat_id=chat_id,
            thread_id=str(thread_id) if thread_id else None,
            style=style,
            silent=bool(config.get("silent")),
            bundling=parse_bundling(config.get("bundle")),
        )


# --- Layout -----------------------------------------------------------------------------


def visible_length(markup: str) -> int:
    """Characters Telegram counts once the HTML is parsed: UTF-16 units of the text."""
    text = html.unescape(_TAG.sub("", markup))
    return len(text.encode("utf-16-le")) // 2


def _e(text: str) -> str:
    return html.escape(text, quote=False)


def _a(url: str, text: str) -> str:
    return f'<a href="{html.escape(url, quote=True)}">{_e(text)}</a>'


def _price_line(listing: ListingView) -> str:
    line = f"<b>{_e(listing.price)}</b>"
    if listing.previous_price:
        line += f" <s>{_e(listing.previous_price)}</s>"
    if listing.deal_badge:
        line += f" · <i>{_e(listing.deal_badge)}</i>"
    if listing.bids:
        line += f" · {_e(listing.bids)}"
    return line


def _ai_block(listing: ListingView, level: int) -> str | None:
    """The verdict in a quote under the facts. Shorter at higher `level`, to fit."""
    if listing.ai_pending:
        return f"<i>{_e(listing.ai_pending)}</i>"
    ai = listing.ai
    if ai is None or level >= 3:  # noqa: PLR2004 - the last level drops it
        return None
    lines = [f"<b>{_e(ai.headline)}</b>" + (f" {_e(ai.summary)}" if ai.summary else "")]
    if level < 2:  # noqa: PLR2004
        lines += [_e(line) for line in (ai.price, *ai.red_flags) if line]
    if level < 1:
        lines += [_e(line) for line in (ai.ask, ai.disclaimer) if line]
    return "<blockquote expandable>" + "\n".join(lines) + "</blockquote>"


def _caption_at(listing: ListingView, level: int, *, links: bool) -> str:
    title = _a(listing.url, listing.title)
    if not listing.available:
        title = f"<s>{title}</s>"
    details = listing.details if level < 2 else listing.details[:1]  # noqa: PLR2004
    footer_parts = []
    if listing.search_name:
        name = listing.search_name
        footer_parts.append(_a(listing.search_link, name) if listing.search_link else _e(name))
    if listing.speed:
        footer_parts.append(_e(listing.speed))
    lines = [
        f"<b>{_e(listing.headline)}</b>" if listing.headline else None,
        _price_line(listing),
        title,
        *(_e(line) for line in details),
        _ai_block(listing, level),
        (
            " · ".join(
                (
                    _a(listing.url, listing.text("alert.button.open")),
                    _a(listing.app_url, listing.text("alert.button.app")),
                )
            )
            if links
            else None
        ),
        f"<i>{' · '.join(footer_parts)}</i>" if footer_parts else None,
    ]
    return "\n".join(line for line in lines if line)


def caption(listing: ListingView, *, limit: int = MAX_CAPTION_CHARS, links: bool = False) -> str:
    """The HTML for one listing, inside `limit` visible characters.

    The AI verdict shrinks first, then the seller and tags; the price, the title and the
    first fact line always stay. Everything is length-capped upstream, so the last level
    always fits a caption.
    """
    text = ""
    for level in range(4):
        text = _caption_at(listing, level, links=links)
        if visible_length(text) <= limit:
            break
    return text


def _button(key: bytes, text: str, verb: str, *fields: str | int) -> dict[str, Any] | None:
    try:
        return {"text": text, "callback_data": actions.encode(key, verb, *fields)}
    except ValueError:
        # An id too long for Telegram's 64 bytes: that one button is left out.
        return None


def keyboard(listing: ListingView, key: bytes) -> dict[str, Any]:
    """Open and open-in-app; then AI verdict and price watch; then hide, block, mute.

    Only the open buttons are left on a listing that is reserved or gone: hiding or
    watching it is no longer what anyone wants to do with it.
    """
    rows: list[list[dict[str, Any] | None]] = [
        [
            {"text": listing.text("alert.button.open"), "url": listing.url},
            {"text": listing.text("alert.button.app"), "url": listing.app_url},
        ]
    ]
    if listing.available:
        rows.append(
            [
                _button(
                    key,
                    listing.text("alert.button.ai"),
                    actions.AI,
                    listing.market,
                    listing.item_id,
                    listing.search_id if listing.search_id is not None else "-",
                )
                if listing.ai_offered
                else None,
                _button(
                    key,
                    listing.text("alert.button.watch"),
                    actions.WATCH,
                    listing.site,
                    listing.item_id,
                )
                if listing.watch_id is None
                else None,
            ]
        )
        rows.append(
            [
                _button(
                    key,
                    listing.text("alert.button.hide"),
                    actions.HIDE,
                    listing.market,
                    listing.item_id,
                ),
                _button(
                    key,
                    listing.text("alert.button.block"),
                    actions.BLOCK,
                    listing.market,
                    listing.seller_id,
                )
                if listing.seller_id is not None
                else None,
                _button(key, listing.text("alert.button.mute"), actions.MUTE, listing.search_id)
                if listing.search_id is not None
                else None,
            ]
        )
    kept = [[button for button in row if button] for row in rows]
    return {"inline_keyboard": [row for row in kept if row]}


def digest_text(listings: list[ListingView]) -> str:
    """Several finds as one message: a numbered line each, price first."""
    first = listings[0]
    heading = f"<b>{_e(first.text('alert.digest.heading', n=len(listings)))}</b>"
    if len({listing.search_name for listing in listings}) == 1 and first.search_name:
        name = first.search_name
        heading += " · " + (_a(first.search_link, name) if first.search_link else _e(name))
    lines = [heading, ""]
    for number, listing in enumerate(listings, start=1):
        parts = [
            f"<b>{_e(listing.price)}</b>",
            f"<i>{_e(listing.deal_badge)}</i>" if listing.deal_badge else None,
            _a(listing.url, listing.title[:80]),
            _e(listing.place) if listing.place else None,
        ]
        lines.append(f"{number}. " + " · ".join(part for part in parts if part))
    return "\n".join(lines)[:MAX_MESSAGE_CHARS]


# --- Refs -------------------------------------------------------------------------------


def make_ref(chat_id: str, message_id: int, mode: Mode) -> str:
    return f"tg:{chat_id}:{message_id}:{mode}"


def parse_ref(ref: str) -> tuple[str, int, Mode] | None:
    """The chat, message and mode in a ref, or None for one that is not Telegram's."""
    match = re.fullmatch(r"tg:(-?\d+):(\d+):([pgtd])", ref)
    if match is None:
        return None
    return match.group(1), int(match.group(2)), cast(Mode, match.group(3))


# --- Sending ----------------------------------------------------------------------------


class TelegramSender:
    """Posts alerts to one Telegram chat, group, or forum topic."""

    kind = "telegram"

    def __init__(
        self,
        config: dict[str, Any],
        *,
        api: TelegramApi,
        callback_key: bytes,
        limits: RateLimits | None = None,
        on_chat_moved: ChatMoved | None = None,
    ) -> None:
        self._options = TelegramOptions.from_config(config)
        self._api = api
        self._key = callback_key
        self._limits = limits or RateLimits()
        self._on_chat_moved = on_chat_moved

    @property
    def max_batch(self) -> int:
        return MAX_DIGEST

    @property
    def chat_id(self) -> str:
        return self._options.chat_id

    def messages(self, alerts: list[Alert]) -> list[Message]:
        """The requests `send` would make, in order: also what the dashboard previews."""
        digest_after = DIGEST_AFTER_GROUP if self._options.is_group else DIGEST_AFTER_PRIVATE
        views = [view(alert) for alert in alerts]
        groups = bundle(views, self._options.bundling, digest_after=digest_after)
        return [self._message(group) for group in groups]

    async def send(self, alerts: list[Alert]) -> SendResult:
        return await send_all(self.messages(alerts), self._post)

    async def send_status(self, message: str) -> SendResult:
        # Never silenced, not even on a quiet destination: a warning that searches are
        # failing is worth hearing.
        payload = self._base(silent=False, quiet_destination=False) | {
            "text": f"<b>{APP_NAME}</b>\n{_e(message)}"[:MAX_MESSAGE_CHARS],
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        return await send_all(
            [Message(payload, (), {"method": "sendMessage", "mode": "t"})], self._post
        )

    async def aclose(self) -> None:
        """Nothing to close: the HTTP client belongs to whoever made the `TelegramApi`."""

    # --- Building messages ---

    def _base(self, *, silent: bool, quiet_destination: bool = True) -> dict[str, Any]:
        params: dict[str, Any] = {"chat_id": self._options.chat_id}
        if self._options.thread_id:
            params["message_thread_id"] = self._options.thread_id
        if silent or (quiet_destination and self._options.silent):
            params["disable_notification"] = True
        return params

    def _message(self, group: list[ListingView]) -> Message:
        ids = tuple(listing.outbox_id for listing in group)
        if len(group) > 1:
            return self._digest(group, ids)
        listing = group[0]
        if listing.edit_ref is not None:
            return self._edit(listing)
        return self._listing(listing, ids)

    def _digest(self, group: list[ListingView], ids: tuple[int, ...]) -> Message:
        first = group[0]
        preview = next((listing.photos[0] for listing in group if listing.photos), None)
        payload = self._base(silent=all(listing.silent for listing in group)) | {
            "text": digest_text(group),
            "parse_mode": "HTML",
            "link_preview_options": (
                {"url": preview, "prefer_large_media": True, "show_above_text": True}
                if preview
                else {"is_disabled": True}
            ),
        }
        if first.search_link and len({listing.search_link for listing in group}) == 1:
            payload["reply_markup"] = {
                "inline_keyboard": [
                    [{"text": first.text("alert.button.search"), "url": first.search_link}]
                ]
            }
        return Message(payload, ids, {"method": "sendMessage", "mode": "d"})

    def _text_message(self, listing: ListingView, ids: tuple[int, ...]) -> Message:
        preview = (
            {"url": listing.photos[0], "prefer_large_media": True, "show_above_text": True}
            if listing.photos
            else {"is_disabled": True}
        )
        payload = self._base(silent=listing.silent) | {
            "text": caption(listing, limit=MAX_MESSAGE_CHARS),
            "parse_mode": "HTML",
            "link_preview_options": preview,
            "reply_markup": keyboard(listing, self._key),
        }
        return Message(payload, ids, {"method": "sendMessage", "mode": "t"})

    def _listing(self, listing: ListingView, ids: tuple[int, ...]) -> Message:
        text = self._text_message(listing, ids)
        if not listing.photos or self._options.style == "text":
            return text
        if self._options.style == "gallery" and len(listing.photos) > 1:
            media = [{"type": "photo", "media": photo} for photo in listing.photos[:MAX_ALBUM]]
            media[0] |= {"caption": caption(listing, links=True), "parse_mode": "HTML"}
            payload = self._base(silent=listing.silent) | {"media": media}
            return Message(
                payload, ids, {"method": "sendMediaGroup", "mode": "g", "fallback": text}
            )
        payload = self._base(silent=listing.silent) | {
            "photo": listing.photos[0],
            "caption": caption(listing),
            "parse_mode": "HTML",
            "reply_markup": keyboard(listing, self._key),
        }
        return Message(payload, ids, {"method": "sendPhoto", "mode": "p", "fallback": text})

    def _edit(self, listing: ListingView) -> Message:
        """Rewrite an alert already sent; if that cannot be done, reply to it instead.

        A reply is a new message, so it does not buzz: the person already heard about
        this listing once.
        """
        assert listing.edit_ref is not None  # only called for edits
        ids = (listing.outbox_id,)
        target = parse_ref(listing.edit_ref)
        quiet = replace(listing, silent=True)
        if target is None:
            return self._listing(quiet, ids)
        chat_id, message_id, mode = target
        reply = {
            "reply_parameters": {"message_id": message_id, "allow_sending_without_reply": True}
        }
        fresh = self._listing(quiet, ids)
        fresh = Message(fresh.payload | reply, ids, fresh.extra)
        if mode == "d" or chat_id != self._options.chat_id:
            return fresh
        where = {"chat_id": chat_id, "message_id": message_id}
        extra = {"mode": mode, "fallback": fresh, "ref": listing.edit_ref}
        if mode == "t":
            payload = where | {
                "text": caption(listing, limit=MAX_MESSAGE_CHARS),
                "parse_mode": "HTML",
                "link_preview_options": (
                    {"url": listing.photos[0], "prefer_large_media": True, "show_above_text": True}
                    if listing.photos
                    else {"is_disabled": True}
                ),
                "reply_markup": keyboard(listing, self._key),
            }
            return Message(payload, ids, {"method": "editMessageText", **extra})
        payload = where | {
            "caption": caption(listing, links=mode == "g"),
            "parse_mode": "HTML",
        }
        if mode == "p":
            payload["reply_markup"] = keyboard(listing, self._key)
        return Message(payload, ids, {"method": "editMessageCaption", **extra})

    # --- Posting ---

    async def _post(self, message: Message) -> Outcome:
        method = str(message.extra["method"])
        rate = GROUP_PER_S if self._options.is_group else PRIVATE_PER_S
        await self._limits.bucket(
            f"telegram:bot:{self._api.bot_key}", BOT_PER_S, BOT_PER_S
        ).acquire()
        await self._limits.bucket(f"telegram:chat:{self._options.chat_id}", rate, 3.0).acquire()
        try:
            result = await self._api.call(method, message.payload)
        except httpx.HTTPError as exc:
            return Outcome.transient(f"could not reach Telegram ({type(exc).__name__})")
        except TelegramError as error:
            return await self._failed(message, error)
        return Outcome.sent(self._ref(result, message))

    def _ref(self, result: Any, message: Message) -> str | None:
        if "ref" in message.extra:
            return str(message.extra["ref"])
        first = result[0] if isinstance(result, list) and result else result
        if not isinstance(first, dict) or not isinstance(first.get("message_id"), int):
            return None
        chat = first.get("chat") or {}
        chat_id = str(chat.get("id", self._options.chat_id))
        return make_ref(chat_id, first["message_id"], message.extra["mode"])

    async def _failed(self, message: Message, error: TelegramError) -> Outcome:
        lowered = error.description.lower()
        fallback = message.extra.get("fallback")
        if error.migrate_to and error.migrate_to != self._options.chat_id:
            return await self._moved(message, error.migrate_to)
        if error.retry_after is not None:
            log.warning("telegram.rate_limited", retry_after_s=error.retry_after)
            return Outcome.slow_down(f"Telegram: {error.description}", error.retry_after)
        if _NOT_MODIFIED in lowered:
            return Outcome.sent(message.extra.get("ref"))
        if isinstance(fallback, Message) and any(
            m in lowered for m in (*_PHOTO_MARKERS, *_EDIT_MARKERS)
        ):
            log.info(
                "telegram.falling_back", method=message.extra["method"], error=error.description
            )
            return await self._post(fallback)
        outcome = classify(error)
        if outcome.kind == "refused":
            log.error("telegram.rejected_payload", method=error.method, error=error.description)
        return outcome

    async def _moved(self, message: Message, new_chat: str) -> Outcome:
        old = self._options.chat_id
        log.warning("telegram.chat_moved", old=old, new=new_chat)
        self._options = replace(self._options, chat_id=new_chat)
        if self._on_chat_moved is not None:
            await self._on_chat_moved(old, new_chat)
        payload = {**message.payload, "chat_id": new_chat}
        return await self._post(Message(payload, message.outbox_ids, message.extra))


def classify(error: TelegramError) -> Outcome:
    """What a Telegram refusal means for the queue, and for the person reading why."""
    lowered = error.description.lower()
    text = f"Telegram: {error.description}"
    for marker, problem in _GONE_MARKERS:
        if marker in lowered:
            return Outcome.gone(text, problem)
    if error.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.NOT_FOUND):
        # 401 is a revoked token; 404 is what a mistyped one gets.
        return Outcome.gone(text, "alert.problem.telegram_token")
    if error.status_code == httpx.codes.FORBIDDEN:
        return Outcome.gone(text, "alert.problem.telegram_forbidden")
    if error.status_code == httpx.codes.BAD_REQUEST:
        return Outcome.refused(text)
    return Outcome.transient(text, "alert.problem.service_down")
