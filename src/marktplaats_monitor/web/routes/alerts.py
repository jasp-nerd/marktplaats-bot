"""Meldingen: where alerts go. Adding a place, testing it, its options, quiet for a while,
what could not be sent, and the Telegram set-up the page script drives.

Secrets stay on the server: a card shows a webhook or topic only masked, and a bot token
or webhook address never goes back into a page or a log line.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import Any, Final
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import structlog
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from marktplaats_monitor import managed
from marktplaats_monitor.botctl import create_pairing
from marktplaats_monitor.db.models import Destination, Search
from marktplaats_monitor.deals import TIERS
from marktplaats_monitor.deliver import send_test
from marktplaats_monitor.deliver.dispatcher import awaiting_pairing
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.validation import InvalidInputError
from marktplaats_monitor.web import channels, core, destinations, i18n, payload, sample_alert

router = APIRouter()
log = structlog.get_logger(__name__)

# The pause reason that marks "quiet for a while", as opposed to a server's own request.
QUIET: Final = "quiet"
_QUIET_HOUR_S: Final = 3600
_MORNING: Final = time(8, 0)
# What "Not sent" looks back over.
_UNSENT_WINDOW_S: Final = 7 * 86_400
_UNSENT_SHOWN: Final = 50
_REASON_LIMIT: Final = 200
# Failed tries in a row before a card says so (a single hiccup is retried quietly).
_FAILING_FROM: Final = 3
_ON: Final = frozenset({"1", "on", "true", "yes"})
_KINDS_WITH_SOUND: Final = ("telegram", "discord")


# --- Reading a destination for the page ---------------------------------------------------


def until(timestamp: int, language: Language, zone: ZoneInfo, now: int) -> str:
    """A moment in the future as "tot 15:30", "tot morgen 08:00" or "tot 3 dec 08:00"."""
    moment = datetime.fromtimestamp(timestamp, zone)
    today = datetime.fromtimestamp(now, zone).date()
    clock = moment.strftime("%H:%M")
    days = (moment.date() - today).days
    if days <= 0:
        return t("web.alerts.until_today", language, time=clock)
    if days == 1:
        return t("web.alerts.until_tomorrow", language, time=clock)
    month = t(f"web.month.{moment.month}", language)
    return t("web.alerts.until_date", language, day=moment.day, month=month, time=clock)


def is_silent(config: dict[str, Any]) -> bool:
    """Whether every alert arrives without a sound."""
    tiers = config.get("silent_tiers")
    every_tier = isinstance(tiers, list) and set(TIERS) <= set(tiers)
    return bool(config.get("silent")) or every_tier


def _ntfy_target(config: dict[str, Any]) -> str:
    if url := str(config.get("url") or ""):
        parts = urlsplit(url)
        return f"{parts.netloc}/{parts.path.strip('/')[:6]}..."
    return f"ntfy.sh/{str(config.get('topic') or '')[:6]}..."


def _telegram_target(config: dict[str, Any], chat: str, language: Language) -> str:
    """A chat as people tell it apart: "Privéchat: Anna", "Groep: Familie"."""
    if config.get("chat_type") == "private":
        return t("web.alerts.target_private", language, chat=chat)
    if config.get("chat_type") not in {"group", "supergroup"}:
        return chat
    if topic := config.get("topic_title"):
        return t("web.alerts.target_topic", language, chat=chat, topic=topic)
    return t("web.alerts.target_group", language, chat=chat)


def _apprise_target(config: dict[str, Any]) -> str:
    urls = config.get("urls") or []
    first = str(urls[0]) if urls else ""
    return f"{first.split('://', 1)[0]}://..." if "://" in first else ""


def target(destination: Destination, language: Language) -> str:
    """Where a place sends, masked: enough to recognise it, never enough to use it."""
    config = destination.config
    match destination.kind:
        case "telegram" if awaiting_pairing(destination):
            return t("web.alerts.target_unpaired", language)
        case "telegram":
            return _telegram_target(config, channels.chat_name(destination), language)
        case "ntfy":
            return _ntfy_target(config)
        case "discord":
            return t("web.alerts.target_webhook", language, end=str(config.get("url") or "")[-4:])
        case "apprise":
            return _apprise_target(config)
        case _:
            return urlsplit(str(config.get("url") or "")).netloc


def problem(
    destination: Destination, language: Language, *, token_refused: str | None
) -> str | None:
    """What is wrong with a place, in words that name the fix, or None."""
    if not destination.active:
        reason = (destination.deactivated_reason or "").strip().rstrip(".")
        return t("web.alerts.problem.off", language, reason=reason[:_REASON_LIMIT])
    if destination.kind == "telegram":
        if token_refused:
            return token_refused
        if awaiting_pairing(destination):
            return t("web.alerts.problem.unpaired", language)
    if destination.failure_count >= _FAILING_FROM:
        return t("web.alerts.problem.failing", language, n=destination.failure_count)
    return None


def routes_text(
    destination: Destination,
    searches: list[Search],
    chosen: dict[int, list[int]],
    language: Language,
) -> str:
    """Which searches send here: "Alle zoekopdrachten", their names, or none."""
    names = [s.name for s in searches if s.route_all or destination.id in chosen.get(s.id, [])]
    if not names:
        return t("web.alerts.routes_none", language)
    if len(names) == len(searches):
        return t("web.alerts.routes_all", language)
    return ", ".join(names)


async def _destinations_view(
    request: Request, language: Language, zone: ZoneInfo, at: int
) -> list[dict[str, Any]]:
    context = core.ctx(request)
    repo = context.repo
    found = await repo.destinations.all()
    searches = await repo.searches.all()
    chosen = {s.id: await repo.destinations.chosen("search", s.id) for s in searches}
    refused = (
        channels.rejected_message(context, language)
        if any(d.kind == "telegram" for d in found) and await channels.token_rejected(context)
        else None
    )
    rows = []
    for d in found:
        if d.kind == "rss":
            continue  # a feed is read, not sent to; it has its own address in Settings
        rows.append(
            {
                "id": d.id,
                "kind": d.kind,
                "name": d.name,
                "target": target(d, language),
                "active": d.active,
                "paused_until": until(d.paused_until, language, zone, at)
                if d.paused_until is not None and d.is_paused(at)
                else None,
                "problem": problem(d, language, token_refused=refused),
                "last_ok": i18n.when(d.last_success_at, language, zone, at)
                if d.last_success_at is not None
                else None,
                "routes": routes_text(d, searches, chosen, language),
                "silent": is_silent(d.config),
                "notify_status": d.notify_status,
                "sample": sample_alert.look(d.kind, d.config, language),
                "testable": not awaiting_pairing(d),
            }
        )
    return rows


async def quiet_until(request: Request) -> int | None:
    """Until when every place is quiet, or None."""
    at = core.now()
    moments = [
        d.paused_until
        for d in await core.ctx(request).repo.destinations.all()
        if d.paused_reason == QUIET and d.paused_until is not None and d.paused_until > at
    ]
    return max(moments) if moments else None


async def page(
    request: Request,
    *,
    errors: dict[str, str] | None = None,
    kind: str | None = None,
    status_code: int = 200,
) -> Response:
    context = core.ctx(request)
    language = await core.language(request)
    zone = await core.zone(context)
    at = core.now()
    quiet = await quiet_until(request)
    unsent = [
        {
            "when": i18n.when(f.created_at, language, zone, at),
            "title": f.title,
            "place": f.destination_name,
            "reason": (f.error or t("web.alerts.unsent_unknown", language))[:_REASON_LIMIT],
        }
        for f in await context.repo.outbox.failed_since(at - _UNSENT_WINDOW_S, limit=_UNSENT_SHOWN)
    ]
    return await core.render(
        request,
        "alerts.html",
        {
            "nav": "alerts",
            "destinations": await _destinations_view(request, language, zone, at),
            "quiet_until": until(quiet, language, zone, at) if quiet else None,
            "quiet_morning": morning_label(language, zone, at),
            "unsent": unsent,
            **await channels.view(context, language, kind=kind, errors=errors, fresh_ntfy=True),
        },
        status_code=status_code,
    )


@router.get("/alerts")
async def alerts_page(request: Request) -> Response:
    return await page(request)


# --- Adding a place -----------------------------------------------------------------------


@router.post("/destinations")
async def add_destination(request: Request) -> Response:
    context = core.ctx(request)
    language = await core.language(request)
    form = await payload.fields(request)
    try:
        destination_id = await channels.add(context, form, language)
    except InvalidInputError as exc:
        if payload.wants_json(request):
            return core.refuse(exc.message, field=exc.field)
        return await page(
            request, errors={exc.field: exc.message}, kind=form.get("kind"), status_code=400
        )
    destination = await context.repo.destinations.get(destination_id)
    name = destination.name if destination else ""
    message = t("web.alerts.added", language, name=name)
    if payload.wants_json(request):
        return core.answer(message, id=destination_id, next=core.url("alerts"))
    return core.redirect(core.url("alerts"), message)


# --- One place --------------------------------------------------------------------------


async def _destination(request: Request, destination_id: int) -> Destination:
    destination = await core.ctx(request).repo.destinations.get(destination_id)
    if destination is None:
        raise HTTPException(status_code=404)
    return destination


def _on(value: str | None) -> bool:
    return (value or "").strip().lower() in _ON


async def set_silent(request: Request, destination: Destination, on: bool) -> None:
    """Every alert without a sound (on), or with (off). Telegram and Discord have their
    own switch; the tiers make ntfy and the rest quiet too."""
    config = {k: v for k, v in destination.config.items() if k not in {"silent", "silent_tiers"}}
    if on:
        config["silent_tiers"] = list(TIERS)
        if destination.kind in _KINDS_WITH_SOUND:
            config["silent"] = True
    await core.ctx(request).repo.destinations.set_config(destination.id, config)


@router.post("/destinations/{destination_id}/options")
async def set_options(request: Request, destination_id: int) -> Response:
    """The card's switches, saved one at a time (data-autosave)."""
    destination = await _destination(request, destination_id)
    form = await payload.fields(request)
    if "silent" in form:
        await set_silent(request, destination, _on(form["silent"]))
    if "notify_status" in form:
        await core.ctx(request).repo.destinations.set_notify_status(
            destination_id, _on(form["notify_status"])
        )
    return core.answer()


@router.post("/destinations/{destination_id}/silent")
async def set_silent_route(request: Request, destination_id: int) -> Response:
    destination = await _destination(request, destination_id)
    form = await payload.fields(request)
    await set_silent(request, destination, _on(form.get("silent", form.get("on"))))
    return core.answer()


@router.post("/destinations/{destination_id}/notify_status")
async def set_notify_status(request: Request, destination_id: int) -> Response:
    await _destination(request, destination_id)
    form = await payload.fields(request)
    on = _on(form.get("notify_status", form.get("on")))
    await core.ctx(request).repo.destinations.set_notify_status(destination_id, on)
    return core.answer()


@router.post("/destinations/{destination_id}/rename")
async def rename(request: Request, destination_id: int) -> Response:
    await _destination(request, destination_id)
    language = await core.language(request)
    name = (await payload.fields(request)).get("name", "").strip()[: destinations.MAX_NAME]
    if not name:
        return core.refuse(t("web.alerts.name_empty", language), field="name")
    await core.ctx(request).repo.destinations.rename(destination_id, name)
    return core.answer(t("web.common.saved", language))


@router.post("/destinations/{destination_id}/routes")
async def set_routes(request: Request, destination_id: int) -> Response:
    """Which searches send here: `all` on, or the ids in `search` (repeated or a list)."""
    await _destination(request, destination_id)
    repo = core.ctx(request).repo
    form = await request.form()
    every = _on(str(form.get("all") or ""))
    wanted = {int(v) for v in form.getlist("search") if isinstance(v, str) and v.isdigit()}
    active = [d.id for d in await repo.destinations.all(active_only=True)]
    for search in await repo.searches.all():
        chosen = set(
            active if search.route_all else await repo.destinations.chosen("search", search.id)
        )
        if every or search.id in wanted:
            if search.route_all:
                continue
            chosen.add(destination_id)
        else:
            chosen.discard(destination_id)
        await repo.destinations.set_routes("search", search.id, chosen, route_all=False)
    return core.answer(t("web.common.saved", await core.language(request)))


@router.post("/destinations/{destination_id}/test")
async def test_destination(request: Request, destination_id: int) -> Response:
    """Send a sample alert. One that gets through switches a stopped place back on."""
    context = core.ctx(request)
    assert context.http is not None  # opened by the app's lifespan
    destination = await _destination(request, destination_id)
    language = await core.language(request)
    result = await send_test(
        destination.kind,
        destination.config,
        name=destination.name,
        client=context.http,
        telegram_token=await managed.telegram_token(context.settings, context.repo),
        language=language,
        with_ai=context.ai is not None and context.ai.service is not None,
    )
    log.info("destination.tested", destination_id=destination_id, ok=result.ok)
    if not result.ok:
        return core.refuse(result.message)
    if not destination.active:
        await context.repo.destinations.set_active(destination_id, True)
    await context.repo.destinations.note_success(destination_id)
    return core.answer(result.message)


@router.post("/destinations/{destination_id}/delete")
async def delete_destination(request: Request, destination_id: int) -> Response:
    destination = await _destination(request, destination_id)
    await core.ctx(request).repo.destinations.delete(destination_id)
    language = await core.language(request)
    return core.redirect(
        core.url("alerts"), t("web.alerts.removed", language, name=destination.name)
    )


# --- Quiet for a while ------------------------------------------------------------------


def quiet_end(choice: str, zone: ZoneInfo, at: int) -> int | None:
    """When "quiet for 1h" or "until the morning" ends; None for anything else."""
    if choice == "1h":
        return at + _QUIET_HOUR_S
    if choice == "morning":
        now = datetime.fromtimestamp(at, zone)
        morning = datetime.combine(now.date(), _MORNING, tzinfo=zone)
        if morning <= now:
            morning = datetime.combine(now.date() + timedelta(days=1), _MORNING, tzinfo=zone)
        return int(morning.timestamp())
    return None


def morning_label(language: Language, zone: ZoneInfo, at: int) -> str:
    """The "until the morning" button, worded for when it ends: before eight it is this
    morning, so "until tomorrow" would be wrong."""
    end = quiet_end("morning", zone, at)
    assert end is not None  # "morning" always has an end
    tomorrow = datetime.fromtimestamp(end, zone).date() > datetime.fromtimestamp(at, zone).date()
    return t("web.alerts.quiet_morning" if tomorrow else "web.alerts.quiet_morning_today", language)


@router.post("/alerts/quiet")
async def quiet(request: Request) -> Response:
    """Pause every place for a while (for=1h|morning), or end the quiet (for=off).

    What comes in meanwhile waits and goes out afterwards; what grows stale by then
    expires on its own.
    """
    context = core.ctx(request)
    language = await core.language(request)
    choice = (await payload.fields(request)).get("for", "")
    at = core.now()
    repo = context.repo
    if choice == "off":
        for d in await repo.destinations.all():
            if d.paused_reason == QUIET and d.is_paused(at):
                await repo.destinations.pause(d.id, until=at, reason=QUIET)
        return core.redirect(core.url("alerts"), t("web.alerts.quiet_ended", language))
    zone = await core.zone(context)
    end = quiet_end(choice, zone, at)
    if end is None:
        raise HTTPException(status_code=400)
    for d in await repo.destinations.all(active_only=True):
        # A longer pause the server asked for stays.
        if not d.is_paused(at) or d.paused_reason == QUIET or (d.paused_until or 0) < end:
            await repo.destinations.pause(d.id, until=end, reason=QUIET)
    log.info("alerts.quiet", until=end)
    return core.redirect(
        core.url("alerts"),
        t("web.alerts.quiet_on", language, until=until(end, language, zone, at)),
    )


# --- Telegram -------------------------------------------------------------------------


@router.post("/destinations/telegram/token")
async def telegram_token(request: Request) -> Response:
    """Check a pasted bot token with Telegram and keep it. Answers {bot} (no @)."""
    context = core.ctx(request)
    language = await core.language(request)
    form = await payload.fields(request)
    raw = form.get("token") or form.get("telegram_token") or ""
    try:
        bot = await channels.save_telegram_token(context, raw, language)
    except InvalidInputError as exc:
        return core.refuse(exc.message, field="telegram_token")
    return core.answer(t("web.tg.found", language, bot=f"@{bot}"), bot=bot)


@router.post("/destinations/telegram/pair")
async def telegram_pair(request: Request) -> Response:
    """A one-time code for a chat to claim: {id, link, group_link, command}."""
    context = core.ctx(request)
    language = await core.language(request)
    if await managed.telegram_token(context.settings, context.repo) is None:
        return core.refuse(t("web.tg.needs_bot", language), field="telegram_token")
    if await channels.token_rejected(context):
        return core.refuse(channels.rejected_message(context, language))
    destination_id, code = await create_pairing(context.repo, None)
    bot = await channels.bot_username(context)
    return core.answer(id=destination_id, **channels.pairing_links(bot, code))


@router.get("/destinations/telegram/pair/{destination_id}")
async def telegram_paired(request: Request, destination_id: int) -> Response:
    """Whether a chat claimed the code yet: {paired, chat}."""
    destination = await _destination(request, destination_id)
    paired = destination.kind == "telegram" and not awaiting_pairing(destination)
    return core.answer(paired=paired, chat=channels.chat_name(destination) if paired else None)
