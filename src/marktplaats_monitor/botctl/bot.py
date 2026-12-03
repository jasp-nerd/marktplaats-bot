"""The Telegram bot: pairing, a remote control for searches, and the buttons on alerts.

Telegram bots cannot message someone first, so the setup wizard shows a link with a one-time
code; tapping Start sends `/start <code>` and the bot records the chat. From then on the
chat is the remote control a phone needs:

- Paste a Marktplaats, 2dehands or 2ememain search link (or share it from the app) and the
  bot proposes it: what it finds, where, up to which price, how many are for sale now, with
  buttons for the radius (5, 10, 25, 50 km or the whole country), a maximum price, follow
  or cancel. Paste a listing link and it offers to follow that listing's price.
- `/zoek <what you want>` asks the AI for a search and proposes it the same way, with the
  description as the wish the AI judges each find against. Nothing is followed until
  "Volgen" is pressed.
- `/lijst`, `/zoek`, `/pauze`, `/hervat`, `/stil`, `/status`, `/postcode`, `/ai`, `/help`, in
  Dutch, English or French (see `commands`).
- Every alert's buttons: hide, block the seller, follow the price, ask the AI, mute the
  search for an hour. A pressed button turns into what it did ("Verborgen").

Only paired chats get answers: anyone can find a bot by name and message it. In a group,
everyone may look (`/lijst`, `/status`), but only the person who paired it may change
anything, and button data is signed (see `deliver.actions`), so a forged button does
nothing.

Raw Bot API over httpx with long polling, shared with the alert sender: the bot needs about
ten methods, and one HTTP stack is one place for timeouts and a revoked token.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from typing import Any, Final, cast, get_args
from zoneinfo import ZoneInfo

import httpx

from marktplaats_monitor.botctl.backend import Access, BotBackend, ChatInfo, SearchSummary
from marktplaats_monitor.botctl.commands import (
    RADII_KM,
    Command,
    PastedLink,
    find_link,
    menus,
    parse_amount,
    parse_command,
    parse_mute,
    parse_postcode,
    parse_targets,
)
from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.render import SITE_NAMES, format_money
from marktplaats_monitor.deliver.telegram import TelegramApi, TelegramError
from marktplaats_monitor.i18n import Language, normalise, t
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats import taxonomy
from marktplaats_monitor.marktplaats.errors import InvalidSearchError, MarketError
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec

log = get_logger(__name__)

POLL_TIMEOUT_S: Final = 25
MAX_BACKOFF_S: Final = 60.0
MUTE_BUTTON_S: Final = 3600
# Proposals live in memory: a pasted link nobody answers within the hour is forgotten.
PROPOSAL_TTL_S: Final = 3600
MAX_PROPOSALS: Final = 50
ALLOWED_UPDATES: Final = ("message", "channel_post", "callback_query")
_SITES: Final = frozenset(get_args(SiteKey))
_MARKETS: Final = frozenset({"nl", "be"})
# Callback data for "no thanks" on an offer that has no proposal behind it.
_NO_PROPOSAL = "-"


@dataclass(frozen=True, slots=True)
class Context:
    """Who is talking, where, and in which language to answer."""

    chat_id: int
    thread_id: int | None
    user_id: int | None
    language: Language
    access: Access
    private: bool

    def text(self, key: str, /, **values: object) -> str:
        return t(key, self.language, **values)


@dataclass(frozen=True, slots=True)
class Proposal:
    """A pasted search waiting for "Volgen", with the choices made so far."""

    token: str
    chat_id: int
    spec: SearchSpec
    name: str
    count: int | None
    created_at: float
    message_id: int | None = None
    # From `/zoek`: the wish the AI judges each find against once it is followed.
    wish: str | None = None


class Proposals:
    """The proposals waiting for an answer, oldest dropped first."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._items: dict[str, Proposal] = {}

    def add(
        self,
        chat_id: int,
        spec: SearchSpec,
        name: str,
        count: int | None,
        wish: str | None = None,
    ) -> Proposal:
        self._expire()
        while len(self._items) >= MAX_PROPOSALS:
            self._items.pop(next(iter(self._items)))
        token = secrets.token_urlsafe(6)
        proposal = Proposal(token, chat_id, spec, name, count, self._clock(), wish=wish)
        self._items[token] = proposal
        return proposal

    def get(self, token: str, chat_id: int) -> Proposal | None:
        self._expire()
        found = self._items.get(token)
        return found if found is not None and found.chat_id == chat_id else None

    def put(self, proposal: Proposal) -> None:
        self._items[proposal.token] = proposal

    def drop(self, token: str) -> None:
        self._items.pop(token, None)

    def _expire(self) -> None:
        cutoff = self._clock() - PROPOSAL_TTL_S
        for token in [k for k, v in self._items.items() if v.created_at < cutoff]:
            del self._items[token]


# --- Wording a search -------------------------------------------------------------------


def search_name(spec: SearchSpec) -> str:
    """What to call a pasted search: its words, else its category, else its site."""
    if spec.query:
        return spec.query
    for category_id in (*spec.l2_category_ids[:1], spec.l1_category_id):
        if category_id is not None and (found := taxonomy.category(spec.site, category_id)):
            return found.short_name
    return SITE_NAMES[spec.site]


def price_limits(spec: SearchSpec) -> tuple[int | None, int | None]:
    for entry in spec.ranges:
        key, low, high = entry.split(":")
        if key == "PriceCents":
            return (int(low) if low != "null" else None, int(high) if high != "null" else None)
    return None, None


def with_max_price(spec: SearchSpec, cents: int | None) -> SearchSpec:
    low, _ = price_limits(spec)
    others = tuple(entry for entry in spec.ranges if not entry.startswith("PriceCents:"))
    if low is None and cents is None:
        return spec.model_copy(update={"ranges": others})
    entry = (
        f"PriceCents:{low if low is not None else 'null'}:{cents if cents is not None else 'null'}"
    )
    return spec.model_copy(update={"ranges": tuple(sorted((*others, entry)))})


def describe(spec: SearchSpec, language: Language) -> str:
    """ "Marktplaats · tot € 300 · binnen 25 km van 1012AB"."""
    low, high = price_limits(spec)
    if low is not None and high is not None:
        price = t(
            "bot.proposal.price_between",
            language,
            low=format_money(low, language),
            high=format_money(high, language),
        )
    elif high is not None:
        price = t("bot.proposal.price_max", language, price=format_money(high, language))
    elif low is not None:
        price = t("bot.proposal.price_min", language, price=format_money(low, language))
    else:
        price = t("bot.proposal.price_any", language)
    if spec.postcode and spec.distance_m:
        where = t(
            "bot.proposal.within", language, km=spec.distance_m // 1000, postcode=spec.postcode
        )
    else:
        where = t(
            "bot.proposal.everywhere_nl" if spec.site == "nl" else "bot.proposal.everywhere_be",
            language,
        )
    return " · ".join((SITE_NAMES[spec.site], price, where))


def proposal_text(proposal: Proposal, language: Language) -> str:
    lines = [f"<b>{html.escape(proposal.name)}</b>", html.escape(describe(proposal.spec, language))]
    if proposal.count is not None:
        lines.append(t("bot.proposal.count", language, n=proposal.count))
    if proposal.wish:
        lines.append(t("bot.proposal.wish", language, wish=html.escape(proposal.wish)))
    lines.append(t("bot.proposal.promise", language))
    return "\n".join(lines)


def proposal_keyboard(proposal: Proposal, key: bytes, language: Language) -> dict[str, Any]:
    chosen = (
        proposal.spec.distance_m // 1000
        if proposal.spec.postcode and proposal.spec.distance_m
        else None
    )
    radius_row = []
    for km in RADII_KM:
        if km is None:
            label = t(
                "bot.proposal.radius_all_nl"
                if proposal.spec.site == "nl"
                else "bot.proposal.radius_all_be",
                language,
            )
        else:
            label = t("bot.proposal.radius", language, km=km)
        if km == chosen:
            label = f"\u2022 {label}"
        radius_row.append(
            {
                "text": label,
                "callback_data": actions.encode(
                    key, actions.PROPOSAL, proposal.token, f"r{km or 0}"
                ),
            }
        )
    return {
        "inline_keyboard": [
            radius_row,
            [
                {
                    "text": t("bot.proposal.max_price", language),
                    "callback_data": actions.encode(key, actions.PROPOSAL, proposal.token, "p"),
                },
                {
                    "text": t("bot.proposal.follow", language),
                    "callback_data": actions.encode(key, actions.PROPOSAL, proposal.token, "ok"),
                },
            ],
            [
                {
                    "text": t("bot.proposal.cancel", language),
                    "callback_data": actions.encode(key, actions.PROPOSAL, proposal.token, "no"),
                }
            ],
        ]
    }


# --- The bot ----------------------------------------------------------------------------


class TelegramBot:
    """Answers one bot's updates. `run` polls; `handle` takes one update (for tests too)."""

    def __init__(
        self,
        api: TelegramApi,
        backend: BotBackend,
        *,
        callback_key: bytes,
        language: Language = "nl",
        tz: tzinfo | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._api = api
        self._backend = backend
        self._key = callback_key
        self._language = language
        self._tz = tz or ZoneInfo("Europe/Amsterdam")
        self._clock = clock
        self._username: str | None = None
        self._proposals = Proposals(clock)
        # Who the bot asked for a maximum price, by chat and person, and for which proposal.
        # Only the person who tapped "Max prijs" answers: in a group, anyone else typing a
        # number must not change the owner's proposal.
        self._awaiting_price: dict[tuple[int, int | None], str] = {}

    async def setup(self) -> None:
        """Learn the bot's name (to tell `/lijst@thisbot` from another bot's) and set the
        command menu in each language."""
        me = await self._api.call("getMe")
        self._username = str(me.get("username") or "") or None
        for params in menus(self._language):
            await self._api.call("setMyCommands", params)

    async def run(self, stop: asyncio.Event) -> None:
        """Poll for updates until `stop` is set. Raises `TelegramError` for a token
        Telegram refuses: retrying a revoked token only gets the address throttled."""
        await self.setup()
        offset: int | None = None
        backoff = 1.0
        while not stop.is_set():
            try:
                updates = await self._next_updates(offset, stop)
            except TelegramError as error:
                if error.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.NOT_FOUND):
                    raise
                # 409: another copy of the app polls the same bot. Say so and keep trying.
                log.warning("telegram_bot.poll_refused", error=error.description)
                updates = None
            except httpx.HTTPError as exc:
                log.info("telegram_bot.poll_failed", error=type(exc).__name__)
                updates = None
            if updates is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_S)
                continue
            backoff = 1.0
            for update in updates:
                offset = int(update["update_id"]) + 1
                await self.handle(update)

    async def _next_updates(
        self, offset: int | None, stop: asyncio.Event
    ) -> list[dict[str, Any]] | None:
        """One long poll, given up at once when `stop` is set."""
        params: dict[str, Any] = {
            "timeout": POLL_TIMEOUT_S,
            "allowed_updates": list(ALLOWED_UPDATES),
        }
        if offset is not None:
            params["offset"] = offset
        poll = asyncio.ensure_future(
            self._api.call("getUpdates", params, timeout_s=POLL_TIMEOUT_S + 10)
        )
        stopping = asyncio.ensure_future(stop.wait())
        try:
            await asyncio.wait({poll, stopping}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()
        if not poll.done():
            poll.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await poll
            return []
        updates = poll.result()
        return updates if isinstance(updates, list) else []

    async def handle(self, update: dict[str, Any]) -> None:
        """Answer one update. A failure answering one never stops the bot."""
        try:
            if message := update.get("message"):
                await self._on_message(message)
            elif post := update.get("channel_post"):
                await self._on_channel_post(post)
            elif query := update.get("callback_query"):
                await self._on_callback(query)
        except (TelegramError, httpx.HTTPError, MarketError) as exc:
            log.warning("telegram_bot.update_failed", error=str(exc)[:200])
        except Exception:  # one bad update must not stop the bot; logged in full
            log.exception("telegram_bot.update_crashed")

    # --- Messages ---

    async def _on_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        chat_id = int(chat["id"])
        if moved := message.get("migrate_to_chat_id"):
            await self._backend.chat_moved(chat_id, int(moved))
            return
        language = (
            normalise(sender.get("language_code"))
            if sender.get("language_code")
            else self._language
        )
        text = str(message.get("text") or "")
        command = parse_command(text, self._username)
        user_id = int(sender["id"]) if sender.get("id") else None
        thread_id = message.get("message_thread_id") if message.get("is_topic_message") else None
        if command is not None and command.name == "start":
            await self._start(message, command, language, thread_id)
            return
        access = await self._backend.chat_access(chat_id, user_id)
        if access == "none":
            return
        ctx = Context(chat_id, thread_id, user_id, language, access, chat.get("type") == "private")
        if command is not None:
            await self._command(ctx, command)
            return
        if text.startswith("/"):
            if ctx.private:
                await self._say(ctx, ctx.text("bot.unknown_command"))
            return
        if (chat_id, user_id) in self._awaiting_price and await self._price_answer(ctx, text):
            return
        if link := find_link(text):
            await self._link(ctx, link)
        elif ctx.private:
            await self._say(ctx, ctx.text("bot.hint"))

    async def _on_channel_post(self, post: dict[str, Any]) -> None:
        """A channel only pairs: replies there would be posts every subscriber reads."""
        command = parse_command(str(post.get("text") or ""), self._username)
        if command is None or command.name != "start" or not command.args:
            return
        chat = post["chat"]
        info = ChatInfo(int(chat["id"]), "channel", chat.get("title"), None)
        if await self._backend.claim_pairing(command.args.split()[0], info):
            log.info("telegram_bot.paired", chat_type="channel")

    async def _start(
        self, message: dict[str, Any], command: Command, language: Language, thread_id: int | None
    ) -> None:
        chat = message["chat"]
        sender = message.get("from") or {}
        user_id = int(sender["id"]) if sender.get("id") else None
        ctx = Context(
            int(chat["id"]), thread_id, user_id, language, "none", chat.get("type") == "private"
        )
        code = command.args.split()[0] if command.args else ""
        if not code:
            paired = await self._backend.chat_access(ctx.chat_id, user_id) != "none"
            await self._say(
                ctx, ctx.text("bot.start.welcome_back" if paired else "bot.start.hello")
            )
            return
        title = chat.get("title") or " ".join(
            p for p in (chat.get("first_name"), chat.get("last_name")) if p
        )
        info = ChatInfo(ctx.chat_id, chat.get("type", "private"), title or None, user_id, thread_id)
        if not await self._backend.claim_pairing(code, info):
            await self._say(ctx, ctx.text("bot.start.expired"))
            return
        log.info("telegram_bot.paired", chat_type=info.chat_type)
        await self._say(ctx, ctx.text("bot.start.paired"))

    async def _command(self, ctx: Context, command: Command) -> None:
        match command.name:
            case "list":
                await self._say(ctx, await self._list_text(ctx))
            case "status":
                await self._say(ctx, await self._status_text(ctx))
            case "ai":
                await self._say(ctx, await self._ai_text(ctx))
            case "help":
                await self._say(ctx, ctx.text("bot.help"))
            case _ if ctx.access != "owner":
                await self._say(ctx, ctx.text("bot.owner_only"))
            case "plan":
                await self._plan(ctx, command.args)
            case "pause" | "resume":
                await self._say(ctx, await self._pause_text(ctx, command))
            case "mute":
                await self._say(ctx, await self._mute_text(ctx, command.args))
            case "postcode":
                await self._say(ctx, await self._postcode_text(ctx, command.args))

    async def _list_text(self, ctx: Context) -> str:
        searches = await self._backend.list_searches(ctx.chat_id)
        if not searches:
            return ctx.text("bot.list.empty")
        lines = [f"<b>{ctx.text('bot.list.heading')}</b>"]
        lines += [_search_line(search, ctx) for search in searches]
        lines.append(ctx.text("bot.list.footer"))
        return "\n".join(lines)

    async def _pause_text(self, ctx: Context, command: Command) -> str:
        paused = command.name == "pause"
        verb = "pause" if paused else "resume"
        targets = parse_targets(command.args)
        if targets is None:
            return ctx.text(f"bot.{verb}.which")
        changed = await self._backend.set_paused(
            None if targets == "all" else targets, paused=paused
        )
        if not changed:
            return ctx.text("bot.pause.none_found")
        names = ", ".join(f"“{html.escape(search.name)}”" for search in changed)
        return ctx.text(f"bot.{verb}.done", names=names)

    async def _mute_text(self, ctx: Context, args: str) -> str:
        request = parse_mute(args, datetime.fromtimestamp(self._clock(), tz=self._tz))
        if request is None:
            return ctx.text("bot.mute.help")
        await self._backend.mute_chat(ctx.chat_id, request.until)
        if request.until is None:
            return ctx.text("bot.mute.off")
        return ctx.text("bot.mute.on", until=self._clock_text(request.until, ctx.language))

    async def _postcode_text(self, ctx: Context, args: str) -> str:
        if not args.strip():
            current = await self._backend.postcode(ctx.chat_id)
            return (
                ctx.text("bot.postcode.current", postcode=current)
                if current
                else ctx.text("bot.postcode.help")
            )
        postcode = parse_postcode(args) or parse_postcode(args, "be-nl")
        if postcode is None:
            return ctx.text("bot.postcode.invalid")
        await self._backend.set_postcode(ctx.chat_id, postcode)
        return ctx.text("bot.postcode.saved", postcode=postcode)

    async def _status_text(self, ctx: Context) -> str:
        report = await self._backend.status(ctx.chat_id)
        lines = [
            f"<b>{ctx.text('bot.status.running' if report.running else 'bot.status.stopped')}</b>"
        ]
        if report.last_check_at is not None:
            ago = max(0, int(self._clock()) - report.last_check_at)
            lines.append(ctx.text("bot.status.last_check", seconds=ago))
        failing = [s for s in report.searches if s.state == "failing"]
        lines.append(
            ctx.text("bot.status.searches", total=len(report.searches), failing=len(failing))
        )
        lines += [
            f"{html.escape(s.name)}: {html.escape(s.problem or '')}".rstrip(": ") for s in failing
        ]
        if report.queued_alerts:
            lines.append(ctx.text("bot.status.queued", n=report.queued_alerts))
        if report.muted_until and report.muted_until > self._clock():
            lines.append(
                ctx.text(
                    "bot.status.muted", until=self._clock_text(report.muted_until, ctx.language)
                )
            )
        return "\n".join(lines)

    async def _ai_text(self, ctx: Context) -> str:
        status = await self._backend.ai_status()
        if not status.configured:
            url = await self._backend.dashboard_url()
            text = ctx.text("bot.ai.off")
            return f"{text}\n{html.escape(url)}" if url else text
        lines = [ctx.text(f"bot.ai.mode.{status.mode}")]
        if status.model:
            lines.append(ctx.text("bot.ai.model", model=html.escape(status.model)))
        spent = f"${status.spent_today_usd:.2f}"
        if status.daily_cap_usd is not None:
            lines.append(
                ctx.text("bot.ai.spent_capped", spent=spent, cap=f"${status.daily_cap_usd:.2f}")
            )
        else:
            lines.append(ctx.text("bot.ai.spent", spent=spent))
        return "\n".join(lines)

    # --- Pasted links ---

    async def _link(self, ctx: Context, link: PastedLink) -> None:
        if ctx.access != "owner":
            await self._say(ctx, ctx.text("bot.owner_only"))
            return
        if link.kind == "listing" and link.item_id:
            keyboard = {
                "inline_keyboard": [
                    [
                        {
                            "text": ctx.text("alert.button.watch"),
                            "callback_data": actions.encode(
                                self._key, actions.WATCH, link.site, link.item_id
                            ),
                        },
                        {
                            "text": ctx.text("bot.no_thanks"),
                            "callback_data": actions.encode(
                                self._key, actions.PROPOSAL, _NO_PROPOSAL, "no"
                            ),
                        },
                    ]
                ]
            }
            await self._say(ctx, ctx.text("bot.watch.offer"), keyboard=keyboard)
            return
        try:
            spec = await self._backend.resolve_search(link.url)
        except InvalidSearchError as exc:
            await self._say(
                ctx,
                ctx.text(f"bot.link.{exc.reason}")
                if exc.reason in _LINK_REASONS
                else ctx.text("bot.link.refused"),
            )
            return
        proposal = self._proposals.add(
            ctx.chat_id, spec, search_name(spec), await self._backend.count_matches(spec)
        )
        await self._show_proposal(ctx, proposal)

    async def _plan(self, ctx: Context, description: str) -> None:
        """`/zoek racefiets voor 1,80 m tot 300 euro`: the AI's search, as a proposal."""
        if not description.strip():
            await self._say(ctx, ctx.text("bot.plan.help"))
            return
        with contextlib.suppress(TelegramError):
            await self._api.call("sendChatAction", {"chat_id": ctx.chat_id, "action": "typing"})
        idea = await self._backend.plan_search(
            description.strip(), chat_id=ctx.chat_id, language=ctx.language
        )
        if isinstance(idea, str):
            text = ctx.text(f"bot.plan.{idea}")
            if idea == "not_configured" and (url := await self._backend.dashboard_url()):
                text = f"{text}\n{html.escape(url)}"
            await self._say(ctx, text)
            return
        proposal = self._proposals.add(
            ctx.chat_id,
            idea.spec,
            search_name(idea.spec),
            await self._backend.count_matches(idea.spec),
            wish=idea.wish,
        )
        await self._show_proposal(ctx, proposal)

    async def _show_proposal(self, ctx: Context, proposal: Proposal) -> None:
        sent = await self._say(
            ctx,
            proposal_text(proposal, ctx.language),
            keyboard=proposal_keyboard(proposal, self._key, ctx.language),
        )
        message_id = sent.get("message_id") if isinstance(sent, dict) else None
        self._proposals.put(replace(proposal, message_id=message_id))

    async def _price_answer(self, ctx: Context, text: str) -> bool:
        """The answer to "what may it cost at most?". False if it is not an amount."""
        amount = parse_amount(text)
        if amount is None:
            return False
        token = self._awaiting_price.pop((ctx.chat_id, ctx.user_id))
        proposal = self._proposals.get(token, ctx.chat_id)
        if proposal is None:
            await self._say(ctx, ctx.text("bot.proposal.expired"))
            return True
        spec = with_max_price(proposal.spec, None if amount == "none" else amount)
        if proposal.message_id is not None:
            # The old proposal's buttons would now follow the old price.
            with contextlib.suppress(TelegramError):
                await self._api.call(
                    "editMessageReplyMarkup",
                    {
                        "chat_id": ctx.chat_id,
                        "message_id": proposal.message_id,
                        "reply_markup": {"inline_keyboard": []},
                    },
                )
        updated = replace(
            proposal, spec=spec, count=await self._backend.count_matches(spec), message_id=None
        )
        await self._show_proposal(ctx, updated)
        return True

    # --- Buttons ---

    async def _on_callback(self, query: dict[str, Any]) -> None:
        data = str(query.get("data") or "")
        sender = query.get("from") or {}
        language = (
            normalise(sender.get("language_code"))
            if sender.get("language_code")
            else self._language
        )
        message = query.get("message") or {}
        chat = message.get("chat") or {}
        if data == actions.DONE:
            await self._answer(query, t("bot.button.done", language))
            return
        action = actions.decode(self._key, data)
        if action is None or not chat.get("id"):
            await self._answer(query, t("bot.button.outdated", language))
            return
        chat_id = int(chat["id"])
        user_id = int(sender["id"]) if sender.get("id") else None
        access = await self._backend.chat_access(chat_id, user_id)
        if access != "owner":
            await self._answer(query, t("bot.owner_only", language) if access == "member" else "")
            return
        thread_id = message.get("message_thread_id") if message.get("is_topic_message") else None
        ctx = Context(chat_id, thread_id, user_id, language, access, chat.get("type") == "private")
        if action.verb == actions.PROPOSAL:
            await self._proposal_choice(ctx, query, action.fields)
            return
        toast, done = await self._act(ctx, action)
        await self._answer(query, toast)
        if done is not None and message.get("reply_markup"):
            markup = done_markup(message["reply_markup"], data, done)
            with contextlib.suppress(TelegramError):
                await self._api.call(
                    "editMessageReplyMarkup",
                    {
                        "chat_id": chat_id,
                        "message_id": message["message_id"],
                        "reply_markup": markup,
                    },
                )

    async def _act(self, ctx: Context, action: actions.Action) -> tuple[str, str | None]:  # noqa: PLR0911 - one exit per verb and outcome
        """Carry out an alert button. Returns the toast and what the button now says."""
        fields = action.fields
        if action.verb == actions.MUTE and len(fields) == 1 and fields[0].isdigit():
            until = int(self._clock()) + MUTE_BUTTON_S
            name = await self._backend.mute_search(int(fields[0]), until)
            if name is None:
                return ctx.text("bot.action.search_gone"), None
            clock = self._clock_text(until, ctx.language)
            return ctx.text("bot.action.muted", name=name, until=clock), ctx.text(
                "bot.done.muted", until=clock
            )
        if len(fields) < 2:  # noqa: PLR2004 - every other verb has a place and an id
            return ctx.text("bot.button.outdated"), None
        place, target = fields[0], fields[1]
        if action.verb == actions.WATCH and place in _SITES:
            outcome = await self._backend.watch_listing(
                cast(SiteKey, place), target, chat_id=ctx.chat_id
            )
            done = ctx.text("bot.done.watching") if outcome != "unknown" else None
            return ctx.text(f"bot.action.watch_{outcome}"), done
        if place not in _MARKETS:
            return ctx.text("bot.button.outdated"), None
        if action.verb == actions.HIDE:
            if await self._backend.hide_listing(f"{place}:{target}"):
                return ctx.text("bot.action.hidden"), ctx.text("bot.done.hidden")
            return ctx.text("bot.action.unknown_listing"), None
        if action.verb == actions.BLOCK and target.isdigit():
            name = await self._backend.block_seller(place, int(target))
            return ctx.text(
                "bot.action.blocked", name=name or ctx.text("bot.action.this_seller")
            ), ctx.text("bot.done.blocked")
        if action.verb == actions.AI and len(fields) == 3:  # noqa: PLR2004 - market, item, search
            search_id = int(fields[2]) if fields[2].isdigit() else None
            requested = await self._backend.request_ai_verdict(
                f"{place}:{target}", search_id=search_id, chat_id=ctx.chat_id
            )
            done = ctx.text("bot.done.ai") if requested in ("queued", "done") else None
            return ctx.text(f"bot.action.ai_{requested}"), done
        return ctx.text("bot.button.outdated"), None

    async def _proposal_choice(
        self, ctx: Context, query: dict[str, Any], fields: tuple[str, ...]
    ) -> None:
        message = query.get("message") or {}
        token, choice = (*fields, "", "")[:2]
        if token == _NO_PROPOSAL or (proposal := self._proposals.get(token, ctx.chat_id)) is None:
            await self._answer(
                query, "" if token == _NO_PROPOSAL else ctx.text("bot.proposal.expired")
            )
            await self._edit_text(
                message,
                ctx.text(
                    "bot.proposal.cancelled" if token == _NO_PROPOSAL else "bot.proposal.expired"
                ),
            )
            return
        if choice == "no":
            self._proposals.drop(token)
            await self._answer(query, "")
            await self._edit_text(message, ctx.text("bot.proposal.cancelled"))
            return
        if choice == "ok":
            self._proposals.drop(token)
            added = await self._backend.add_search(
                proposal.spec, name=proposal.name, chat_id=ctx.chat_id, wish=proposal.wish
            )
            await self._answer(query, "")
            key = "bot.proposal.duplicate" if added.duplicate else "bot.proposal.added"
            await self._edit_text(message, ctx.text(key, name=html.escape(added.name), id=added.id))
            return
        if choice == "p":
            self._awaiting_price[ctx.chat_id, ctx.user_id] = token
            await self._answer(query, "")
            await self._say(ctx, ctx.text("bot.proposal.ask_price"), force_reply=True)
            return
        await self._radius(ctx, query, proposal, choice)

    async def _radius(
        self, ctx: Context, query: dict[str, Any], proposal: Proposal, choice: str
    ) -> None:
        km_text = choice.removeprefix("r")
        if not choice.startswith("r") or not km_text.isdigit():
            await self._answer(query, ctx.text("bot.button.outdated"))
            return
        km = int(km_text)
        spec = proposal.spec
        if km == 0:
            spec = spec.model_copy(update={"postcode": None, "distance_m": None})
        else:
            postcode = spec.postcode or await self._backend.postcode(ctx.chat_id)
            if postcode is None:
                await self._answer(query, ctx.text("bot.proposal.need_postcode"))
                return
            spec = spec.model_copy(update={"postcode": postcode, "distance_m": km * 1000})
        updated = replace(proposal, spec=spec, count=await self._backend.count_matches(spec))
        self._proposals.put(updated)
        await self._answer(query, "")
        message = query.get("message") or {}
        with contextlib.suppress(TelegramError):
            await self._api.call(
                "editMessageText",
                {
                    "chat_id": ctx.chat_id,
                    "message_id": message.get("message_id"),
                    "text": proposal_text(updated, ctx.language),
                    "parse_mode": "HTML",
                    "reply_markup": proposal_keyboard(updated, self._key, ctx.language),
                },
            )

    # --- Talking ---

    async def _say(
        self,
        ctx: Context,
        text: str,
        *,
        keyboard: dict[str, Any] | None = None,
        force_reply: bool = False,
    ) -> Any:
        params: dict[str, Any] = {
            "chat_id": ctx.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        }
        if ctx.thread_id is not None:
            params["message_thread_id"] = ctx.thread_id
        if keyboard is not None:
            params["reply_markup"] = keyboard
        elif force_reply:
            params["reply_markup"] = {"force_reply": True, "selective": True}
        return await self._api.call("sendMessage", params)

    async def _answer(self, query: dict[str, Any], text: str) -> None:
        params: dict[str, Any] = {"callback_query_id": query["id"]}
        if text:
            params["text"] = text[:200]
        with contextlib.suppress(TelegramError):
            await self._api.call("answerCallbackQuery", params)

    async def _edit_text(self, message: dict[str, Any], text: str) -> None:
        if not message.get("message_id"):
            return
        with contextlib.suppress(TelegramError):
            await self._api.call(
                "editMessageText",
                {
                    "chat_id": message["chat"]["id"],
                    "message_id": message["message_id"],
                    "text": text,
                    "parse_mode": "HTML",
                },
            )

    def _clock_text(self, moment: int, language: Language) -> str:
        """ "15:30", or "morgen 08:00" when it is not today."""
        local = datetime.fromtimestamp(moment, tz=self._tz)
        today = datetime.fromtimestamp(self._clock(), tz=self._tz).date()
        clock = local.strftime("%H:%M")
        if local.date() == today:
            return clock
        if (local.date() - today).days == 1:
            return t("bot.time.tomorrow", language, time=clock)
        return t("bot.time.date", language, date=local.strftime("%d-%m"), time=clock)


_LINK_REASONS: Final = frozenset(
    {
        "listing_link",
        "not_marktplaats",
        "no_words_or_category",
        "unknown_category",
        "bad_range",
        "needs_online",
        "not_a_search",
        "empty",
    }
)


def _search_line(search: SearchSummary, ctx: Context) -> str:
    parts = [
        f"<b>{search.id}</b>",
        html.escape(search.name),
        f"<i>{ctx.text(f'bot.state.{search.state}')}</i>",
    ]
    if search.finds_today:
        parts.append(ctx.text("bot.list.today", n=search.finds_today))
    return " · ".join(parts)


def done_markup(markup: dict[str, Any], pressed: str, label: str) -> dict[str, Any]:
    """The same buttons, with the pressed one saying what it did and doing nothing more."""
    return {
        "inline_keyboard": [
            [
                {"text": label, "callback_data": actions.DONE}
                if button.get("callback_data") == pressed
                else button
                for button in row
            ]
            for row in markup.get("inline_keyboard", [])
        ]
    }
