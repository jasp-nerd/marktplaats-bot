"""Where alerts go: what partials/channels.html shows, and storing the place it describes.

Shared by setup step 2 and the Alerts page's "add a place" dialog, so both offer the same
choices and refuse the same mistakes in the same words.

Telegram is set up on the page itself (static/js/pages/telegram.js): a pasted bot token is
checked with Telegram and kept, then a one-time code connects a chat. The token never goes
back into a page and is never logged: Telegram's address for a bot contains it, so even
httpx's error messages about a request are left out of the logs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, cast

import httpx
import structlog

from marktplaats_monitor import managed
from marktplaats_monitor.db.models import Destination, DestinationKind
from marktplaats_monitor.deliver.dispatcher import awaiting_pairing
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.validation import InvalidInputError
from marktplaats_monitor.web import destinations
from marktplaats_monitor.web.core import WebContext

log = structlog.get_logger(__name__)

KINDS: Final = ("telegram", "ntfy", "discord", "apprise")
NTFY_SERVER: Final = "https://ntfy.sh"
_TELEGRAM_API: Final = "https://api.telegram.org"
_TELEGRAM_TIMEOUT_S: Final = 10.0
# The ntfy topic offered for a new place, kept until a place uses it: someone who reads
# it, installs ntfy and comes back to a reloaded page must still see the topic they scanned.
_NTFY_TOPIC_KEY: Final = "ntfy_topic_offered"
_ENV_TOKEN: Final = "MARKTPLAATS_MONITOR_TELEGRAM_BOT_TOKEN"


class TokenRejectedError(InvalidInputError):
    """Telegram itself says the token is not valid (as opposed to not answering)."""


def _text(form: Mapping[str, Any], key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


# --- The Telegram bot -------------------------------------------------------------------


async def telegram_bot_name(http: httpx.AsyncClient, token: str, language: Language) -> str:
    """Ask Telegram which bot a token belongs to (its username, without the @).

    Raises TokenRejectedError when Telegram refuses the token, InvalidInputError when it
    cannot be asked.
    """
    try:
        response = await http.get(f"{_TELEGRAM_API}/bot{token}/getMe", timeout=_TELEGRAM_TIMEOUT_S)
    except httpx.HTTPError as exc:
        log.info("telegram.getme_failed", error=type(exc).__name__)
        raise InvalidInputError("telegram_token", t("web.tg.unreachable", language)) from exc
    # 401 for a token that was never valid or was revoked, 404 for a mangled one.
    if response.status_code in {401, 404}:
        raise TokenRejectedError("telegram_token", t("web.tg.token_refused", language))
    try:
        username = (response.json().get("result") or {}).get("username")
    except (ValueError, AttributeError):
        username = None
    if response.status_code != httpx.codes.OK or not isinstance(username, str):
        log.info("telegram.getme_failed", status=response.status_code)
        raise InvalidInputError(
            "telegram_token", t("web.tg.odd_answer", language, status=response.status_code)
        )
    return username


async def bot_username(context: WebContext) -> str | None:
    """The bot's username, asked of Telegram once per token and remembered.

    A failed lookup is remembered too: pairing still works with the code alone.
    """
    token = await managed.telegram_token(context.settings, context.repo)
    if token is None or context.http is None:
        return None
    if token not in context.bot_names:
        try:
            context.bot_names[token] = await telegram_bot_name(context.http, token, "en")
        except TokenRejectedError:
            context.bot_names[token] = None
            context.rejected_tokens.add(token)
        except InvalidInputError:
            context.bot_names[token] = None
    return context.bot_names[token]


async def token_rejected(context: WebContext) -> bool:
    """Whether Telegram refused the saved token, so the bot cannot run on it."""
    token = await managed.telegram_token(context.settings, context.repo)
    await bot_username(context)
    return token is not None and token in context.rejected_tokens


def rejected_message(context: WebContext, language: Language) -> str:
    """Why no chat can be connected while Telegram refuses the token, and the fix."""
    if managed.telegram_token_from_env(context.settings):
        return t("web.tg.rejected_env", language, name=_ENV_TOKEN)
    return t("web.tg.rejected", language)


async def save_telegram_token(context: WebContext, raw: str, language: Language) -> str:
    """Check a pasted token (or BotFather's whole message) with Telegram and keep it.

    Returns the bot's username. The running bot is told at once, so pairing works
    straight after. Raises InvalidInputError for the `telegram_token` field.
    """
    assert context.http is not None  # opened by the app's lifespan
    if managed.telegram_token_from_env(context.settings):
        raise InvalidInputError(
            "telegram_token", t("web.tg.token_from_env", language, name=_ENV_TOKEN)
        )
    token = managed.find_telegram_token(raw)
    if token is None:
        raise InvalidInputError("telegram_token", t("web.tg.not_a_token", language))
    name = await telegram_bot_name(context.http, token, language)
    await managed.set_telegram_token(context.repo, token)
    context.bot_names[token] = name
    context.rejected_tokens.discard(token)
    context.telegram_token_changed.set()
    log.info("telegram.token_saved", bot=name)
    return name


def pairing_links(bot: str | None, code: str) -> dict[str, str | None]:
    """How a chat claims a pairing code: a link, a group link and the command to send.

    Naming the bot in the command is what gets it through in a group with other bots:
    Telegram only hands a bare /start to the bot that spoke last.
    """
    return {
        "link": f"https://t.me/{bot}?start={code}" if bot else None,
        "group_link": f"https://t.me/{bot}?startgroup={code}" if bot else None,
        "command": f"/start@{bot} {code}" if bot else f"/start {code}",
    }


def chat_name(destination: Destination) -> str:
    """The connected chat as people know it: its title, else the place's name."""
    return str(destination.config.get("chat_title") or destination.name)


async def telegram_view(
    context: WebContext, language: Language, destination_id: int | None
) -> dict[str, Any]:
    """The `telegram` part of partials/channels.html. The token itself never appears."""
    token = await managed.telegram_token(context.settings, context.repo)
    bot = await bot_username(context)
    destination = None
    if destination_id is not None:
        found = await context.repo.destinations.get(destination_id)
        if found is not None and found.kind == "telegram":
            destination = found
    paired = destination is not None and not awaiting_pairing(destination)
    return {
        "configured": token is not None,
        "bot": f"@{bot}" if bot else None,
        "paired": paired,
        "chat": chat_name(destination) if destination is not None and paired else None,
        "dest_id": destination.id if destination is not None else None,
        "rejected": rejected_message(context, language) if await token_rejected(context) else None,
    }


# --- ntfy -----------------------------------------------------------------------------


async def ntfy_topic(context: WebContext, *, fresh_if_used: bool) -> str:
    """The ntfy topic to offer, the same on every load and after a restart.

    Setup keeps offering its topic even once its place uses it (going back must show the
    topic the phone subscribed to). The Alerts page asks for a fresh one when a place uses
    it already, so a second phone place does not share the first one's topic.
    """
    repo = context.repo
    topic = await repo.state.get(_NTFY_TOPIC_KEY)
    if topic and fresh_if_used:
        used = {
            str(d.config.get("topic") or "")
            for d in await repo.destinations.all()
            if d.kind == "ntfy"
        }
        if topic in used:
            topic = None
    if not topic:
        topic = destinations.new_ntfy_topic()
        await repo.state.set(_NTFY_TOPIC_KEY, topic)
    return topic


# --- The whole choice -------------------------------------------------------------------


async def view(
    context: WebContext,
    language: Language,
    *,
    kind: str | None,
    telegram_id: int | None = None,
    errors: Mapping[str, str] | None = None,
    fresh_ntfy: bool,
    saved: str | None = None,
) -> dict[str, Any]:
    """Everything partials/channels.html takes. `saved` is the kind whose secret address
    is already kept (the field then says "saved" instead of asking again)."""
    topic = await ntfy_topic(context, fresh_if_used=fresh_ntfy)
    return {
        "kind": kind,
        "errors": dict(errors) if errors else None,
        "telegram": await telegram_view(context, language, telegram_id),
        "ntfy": {
            "topic": topic,
            "server": NTFY_SERVER,
            "subscribe_url": f"{NTFY_SERVER}/{topic}",
        },
        "discord_saved": saved == "discord",
        "apprise_saved": saved == "apprise",
    }


async def paired_chat(context: WebContext, form: Mapping[str, Any], language: Language) -> int:
    """The Telegram place connected on the page. It exists from pairing on; this only
    checks that a chat claimed it, and renames it when a name was typed."""
    raw_id = _text(form, "telegram_id")
    found = await context.repo.destinations.get(int(raw_id)) if raw_id.isdigit() else None
    if found is None or found.kind != "telegram" or awaiting_pairing(found):
        raise InvalidInputError("telegram", t("web.tg.connect_first", language))
    if name := _text(form, "name")[: destinations.MAX_NAME]:
        await context.repo.destinations.rename(found.id, name)
    return found.id


async def add(context: WebContext, form: Mapping[str, Any], language: Language) -> int:
    """Store the place a filled-in choice describes. Raises InvalidInputError naming the
    field to fix (`kind` when nothing was picked)."""
    assert context.http is not None  # opened by the app's lifespan
    kind = _text(form, "kind")
    if kind == "telegram":
        return await paired_chat(context, form, language)
    if kind not in KINDS:
        raise InvalidInputError("kind", t("web.dest.kind", language))
    name, config = destinations.build(kind, form, language)
    destinations.check(kind, config, context.http, language)
    destination_id = await context.repo.destinations.add(
        kind=cast("DestinationKind", kind), name=name, config=config
    )
    log.info("destination.added", destination_id=destination_id, kind=kind)
    return destination_id
