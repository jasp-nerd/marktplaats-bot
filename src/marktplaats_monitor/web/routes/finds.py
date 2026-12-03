"""Vondsten: the feed, the actions on one listing, and the live stream of new finds.

The live stream is Server-Sent Events: the page opens `/api/live` and the server sends
each newly found listing as a ready-made row. The database is the message bus. Every
listing gets a `seq` when it is stored, and the stream asks for anything after the last
one it sent, about once a second. No queue to lose things in, and a reconnect picks up
exactly where it left off through Last-Event-ID.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse

from marktplaats_monitor import validation
from marktplaats_monitor.botctl.telegram_bot import RepoBackend
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db import export as exporter
from marktplaats_monitor.db.feed import FeedSort
from marktplaats_monitor.db.models import FeedItem, MarkFilter, Search, market_of
from marktplaats_monitor.deliver.dispatcher import awaiting_pairing
from marktplaats_monitor.engine import health
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.web import core, i18n, payload, security, support, views

router = APIRouter()

PAGE_SIZE = 60
# Sorting by deal or showing only deals looks at this many recent finds rather than paging.
SORT_WINDOW = 240

# How often the live stream looks for new finds, how long one connection lasts before the
# browser is asked to reconnect (EventSource does that by itself, losing nothing), and how
# often an idle stream says it is still there.
LIVE_POLL_S = 1.5
LIVE_MAX_S = 300.0
LIVE_KEEPALIVE_S = 20.0

_SORTS: dict[str, FeedSort] = {"newest": "newest", "cheap": "cheapest", "deal": "deal"}
_SHOWS = ("all", "today", "deals", "saved", "hidden")


async def finds_today(repo: Repo, zone: ZoneInfo) -> dict[int, int]:
    """How many listings each search found since midnight on the reader's clock."""
    day = datetime.now(zone).date().isoformat()
    activity = await repo.stats.activity(zone, days=1)
    return {row.search_id: row.count for row in activity.daily_finds if row.day == day}


def _card(it: dict[str, Any], lang: Language) -> str:
    return core.TEMPLATES.get_template("partials/card.html").render(it=it, lang=lang)


def _cents(raw: str, lang: Language, field: str) -> tuple[int | None, str | None]:
    """A price from the filter box, or the reason it is not one."""
    if not raw.strip():
        return None, None
    try:
        return validation.parse_price_cents(raw, field=field), None
    except validation.InvalidInputError:
        return None, t("web.feed.price_bad", lang)


def _wish_hash(search: Search) -> str:
    """The key a verdict for this search is stored under. Asked from the feed for a search
    without a wish of its own, the question is its name (as RepoBackend asks it)."""
    if search.wish_hash is not None:
        return search.wish_hash
    return hashlib.sha256(f"{search.name}\ntext".encode()).hexdigest()


def _texts(raw: Any) -> list[str]:
    return [str(text) for text in raw if text] if isinstance(raw, list) else []


def _checks(raw: Any) -> list[dict[str, str]]:
    """A stored verdict's requirement checklist, as the row's "Waarom?" lists it."""
    if not isinstance(raw, list):
        return []
    return [
        {"text": str(check["text"]), "status": str(check["status"])}
        for check in raw
        if isinstance(check, dict) and check.get("status") in {"met", "unmet", "unknown"}
    ]


async def ai_views(repo: Repo, entries: list[FeedItem]) -> dict[str, dict[str, Any]]:
    """The AI verdict for the rows that have one: summary, fair price and what "Waarom?"
    opens. Also the search page's finds."""
    wishes: dict[int, str | None] = {}
    found: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if entry.ai_decision is None or entry.search_id is None:
            continue
        if entry.search_id not in wishes:
            search = await repo.searches.get(entry.search_id)
            wishes[entry.search_id] = _wish_hash(search) if search else None
        wish = wishes[entry.search_id]
        record = await repo.ai.cached(entry.listing.dedup_key, wish) if wish else None
        view = views.ai_view(entry.ai_decision)
        if view is not None and record is not None:
            verdict = record.verdict
            view.update(
                summary=verdict.get("summary"),
                fair_low_cents=verdict.get("fair_price_low_cents"),
                fair_high_cents=verdict.get("fair_price_high_cents"),
                requirements=_checks(verdict.get("requirements")),
                reasons=_texts(verdict.get("reasons")),
                red_flags=_texts(verdict.get("red_flags")),
                ask_seller=verdict.get("ask_seller") or None,
            )
        if view is not None:
            found[entry.listing.dedup_key] = view
    return found


async def _rows(
    request: Request, lang: Language, *, before: int | None = None
) -> tuple[list[dict[str, Any]], int | None, dict[str, Any]]:
    """The rows the page's filters ask for, the cursor for "Show older", and the filters."""
    context = core.ctx(request)
    repo = context.repo
    params = request.query_params
    zone = await core.zone(context)
    prefs = await core.prefs(context)
    show = params.get("show", "all")
    show = show if show in _SHOWS else "all"
    marks: dict[str, MarkFilter] = {"saved": "saved", "hidden": "hidden"}
    since = None
    if show == "today":
        since = int(datetime.now(zone).replace(hour=0, minute=0, second=0).timestamp())
    search = params.get("search", "")
    sort = params.get("sort", "newest")
    sort = sort if sort in _SORTS else "newest"
    low, low_error = _cents(params.get("min", ""), lang, "min")
    high, high_error = _cents(params.get("max", ""), lang, "max")
    errors = {key: e for key, e in (("min", low_error), ("max", high_error)) if e}
    if low is not None and high is not None and low > high:
        errors["min"] = t("web.feed.price_swapped", lang)
    if errors:
        low = high = None
    windowed = sort != "newest" or show == "deals"
    entries = await repo.feed.items(
        search_id=int(search) if search.isdigit() else None,
        mark=marks.get(show, "visible"),
        text=params.get("q") or None,
        min_price_cents=low,
        max_price_cents=high,
        before_seq=before,
        since=since,
        sort=_SORTS[sort],
        limit=SORT_WINDOW if windowed else PAGE_SIZE,
    )
    now = int(time.time())
    ai = await ai_views(repo, entries)
    rows = [
        views.item(
            entry,
            lang,
            zone,
            now=now,
            deal_badges=prefs.deal_badges,
            ai=ai.get(entry.listing.dedup_key),
        )
        for entry in entries
    ]
    if show == "deals":
        rows = [row for row in rows if row["deal_pct"]]
    more = None if windowed or len(entries) < PAGE_SIZE else entries[-1].seq
    filters = {
        "show": show,
        "search_filter": search if search.isdigit() else "",
        "sort": sort,
        "q": params.get("q") or None,
        "min_cents": low,
        "max_cents": high,
        "price_errors": errors or None,
        "filtered": bool(
            params.get("q")
            or search.isdigit()
            or low is not None
            or high is not None
            or errors
            or show != "all"
        ),
    }
    return rows, more, filters


@router.get("/")
async def home(request: Request) -> Response:
    context = core.ctx(request)
    repo = context.repo
    prefs = await core.prefs(context)
    snapshot = await health.snapshot(repo)
    if not snapshot.searches and not prefs.onboarded:
        return RedirectResponse(core.url("welcome"), status_code=303)
    lang = await core.language(request)
    zone = await core.zone(context)
    today = await finds_today(repo, zone)
    lines = [
        views.search_line(h, lang, finds_today=today.get(h.search.id, 0), alive=snapshot.alive)
        for h in snapshot.searches
    ]
    rows, more, filters = await _rows(request, lang)
    totals = await repo.stats.totals(zone)
    checks = [h.state.last_check_at for h in snapshot.searches if h.state.last_check_at]
    waiting = sum(1 for line in lines if line["status"] in ("blocked", "stuck"))
    destinations = await repo.destinations.all(active_only=True)
    no_destinations = not [d for d in destinations if not awaiting_pairing(d)]
    has_hidden = bool(await repo.feed.items(mark="hidden", limit=1))
    # Asked only when everything works; a problem on the page comes first.
    trouble = waiting > 0 or no_destinations or not snapshot.alive
    show_support = not trouble and await support.card_on_visit(repo) is not None
    # Shown once as new: the next visit has seen them.
    await repo.feed.mark_seen([row["id"] for row in rows if row["is_new"]])
    return await core.render(
        request,
        "index.html",
        {
            "nav": "home",
            "searches": lines,
            "items": rows,
            "more": more,
            "empty": totals.listings_found == 0,
            "view": "list",
            "found_total": totals.listings_found,
            "found_today": totals.found_today,
            "has_hidden": has_hidden,
            "latest_seq": await repo.feed.latest_seq(),
            "no_destinations": no_destinations,
            "last_check_s": int(time.time()) - max(checks) if checks else None,
            "waiting": waiting,
            "show_support": show_support,
            **filters,
        },
        snapshot=snapshot,
    )


@router.get("/api/finds")
async def older_finds(request: Request, before: int) -> JSONResponse:
    lang = await core.language(request)
    rows, more, _ = await _rows(request, lang, before=before)
    return JSONResponse({"html": "".join(_card(row, lang) for row in rows), "more": more})


@router.post("/support/hide")
async def hide_support_card(request: Request) -> Response:
    """The support card's "Don't show again". The page script posts it in the background;
    without the script the form posts here and lands back on Vondsten."""
    await core.ctx(request).repo.state.set("support_opted_out", "1")
    if payload.wants_json(request):
        return core.answer()
    return RedirectResponse(core.url("home"), status_code=303)


# --- Actions on one listing ------------------------------------------------------------


async def _entry(request: Request, item_id: str) -> FeedItem:
    entry = await core.ctx(request).repo.feed.get(item_id)
    if entry is None:
        raise HTTPException(
            status_code=404, detail=t("web.feed.gone", await core.language(request))
        )
    return entry


# What the page script sends, and the mark it means. "shown" and "unsaved" undo.
_MARKS: dict[str, Literal["saved", "hidden"] | None] = {
    "saved": "saved",
    "hidden": "hidden",
    "unsaved": None,
    "shown": None,
    "none": None,
}


@router.post("/api/items/{item_id}/mark")
async def mark_item(request: Request, item_id: str) -> JSONResponse:
    entry = await _entry(request, item_id)
    mark = (await payload.fields(request)).get("mark", "")
    repo = core.ctx(request).repo
    if mark == "seen":
        await repo.feed.mark_seen([entry.listing.dedup_key])
        return core.answer()
    if mark not in _MARKS:
        return core.refuse(t("web.feed.mark_bad", await core.language(request)), field="mark")
    await repo.feed.set_mark(entry.listing.dedup_key, _MARKS[mark])
    return core.answer(mark=mark)


@router.post("/api/items/{item_id}/block-seller")
async def block_seller(request: Request, item_id: str) -> JSONResponse:
    listing = (await _entry(request, item_id)).listing
    lang = await core.language(request)
    if listing.seller_id is None:
        return core.refuse(t("web.feed.no_seller", lang))
    await core.ctx(request).repo.sellers.block(
        market_of(listing.site), listing.seller_id, name=listing.seller_name, reason="dashboard"
    )
    return core.answer(t("web.js.blocked", lang))


@router.post("/api/items/{item_id}/watch")
async def watch_item(request: Request, item_id: str) -> JSONResponse:
    listing = (await _entry(request, item_id)).listing
    lang = await core.language(request)
    try:
        await core.ctx(request).repo.watches.add(
            kind="listing", site=listing.site, target_id=listing.item_id, label=listing.title
        )
    except validation.InvalidInputError:
        return core.refuse(t("web.watch.already", lang), status_code=409)
    return core.answer(t("web.js.watch_ok", lang))


@router.post("/api/items/{item_id}/follow-seller")
async def follow_seller(request: Request, item_id: str) -> JSONResponse:
    listing = (await _entry(request, item_id)).listing
    lang = await core.language(request)
    if listing.seller_id is None:
        return core.refuse(t("web.feed.no_seller", lang))
    label = listing.seller_name or t("web.watch.seller_n", lang, id=listing.seller_id)
    try:
        await core.ctx(request).repo.watches.add(
            kind="seller", site=listing.site, target_id=str(listing.seller_id), label=label
        )
    except validation.InvalidInputError:
        return core.refuse(t("web.watch.already", lang), status_code=409)
    return core.answer(t("web.feed.follow_done", lang, name=label))


def _ai_backend(request: Request) -> RepoBackend:
    """The Telegram bot's way of asking for a verdict, shared: one place that knows it."""
    backend: RepoBackend | None = getattr(request.app.state, "ai_backend", None)
    if backend is None:
        context = core.ctx(request)
        backend = RepoBackend(context.repo, context.settings, ai=context.ai)
        request.app.state.ai_backend = backend
    return backend


@router.post("/api/items/{item_id}/ai")
async def ask_ai(request: Request, item_id: str) -> JSONResponse:
    entry = await _entry(request, item_id)
    lang = await core.language(request)
    answer = await _ai_backend(request).request_ai_verdict(
        entry.listing.dedup_key, search_id=entry.search_id, chat_id=0
    )
    match answer:
        case "not_configured":
            return core.refuse(t("web.feed.ai_off", lang))
        case "unknown_listing":
            return core.refuse(t("web.feed.ai_no_search", lang))
        case "done":
            return core.answer(t("web.feed.ai_done", lang))
        case _:
            return core.answer(t("web.js.ai_ok", lang))


# --- Live --------------------------------------------------------------------------------


@router.get("/api/live")
async def live(request: Request, after: int | None = None) -> StreamingResponse:
    """New finds as they are stored, as `find` events carrying the rendered row."""
    context = core.ctx(request)
    repo = context.repo
    resume = request.headers.get("last-event-id", "")
    start = int(resume) if resume.isdigit() else after
    cursor: int = start if start is not None else await repo.feed.latest_seq()
    lang = await core.language(request)
    zone = await core.zone(context)
    deal_badges = (await core.prefs(context)).deal_badges

    async def events() -> AsyncIterator[str]:
        nonlocal cursor
        started = time.monotonic()
        quiet_since = started
        yield "retry: 3000\n\n"
        while time.monotonic() - started < LIVE_MAX_S and not context.stop.is_set():
            if await request.is_disconnected():
                return
            entries = await repo.feed.after(cursor)
            blocked = await repo.sellers.blocked() if entries else frozenset()
            for entry in entries:
                cursor = entry.seq
                listing = entry.listing
                if "hidden" in entry.marks or (
                    listing.seller_id is not None
                    and (market_of(listing.site), listing.seller_id) in blocked
                ):
                    continue
                row = views.item(entry, lang, zone, now=int(time.time()), deal_badges=deal_badges)
                row["is_new"] = True
                data = json.dumps({"seq": entry.seq, "id": row["id"], "html": _card(row, lang)})
                yield f"id: {entry.seq}\nevent: find\ndata: {data}\n\n"
                quiet_since = time.monotonic()
            if time.monotonic() - quiet_since > LIVE_KEEPALIVE_S:
                yield ": keepalive\n\n"
                quiet_since = time.monotonic()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(context.stop.wait(), timeout=LIVE_POLL_S)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- Feeds and downloads -----------------------------------------------------------


@router.get("/rss/{search_id}.xml")
async def rss(request: Request, search_id: int, key: str = "") -> Response:
    """A search's finds for a feed reader. Feed readers cannot sign in, so the key is in
    the address (only needed while the dashboard has a password)."""
    context = core.ctx(request)
    lang = await core.language(request)
    if await security.password_required(context.settings, context.repo):
        expected = await security.feed_key(context.repo)
        if not (key and hmac.compare_digest(key.encode(), expected.encode())):
            return Response(t("web.feed.rss_key", lang), status_code=401)
    search = await context.repo.searches.get(search_id)
    if search is None:
        raise HTTPException(status_code=404)
    entries = await context.repo.feed.items(search_id=search_id, limit=50)
    rows = []
    for entry in entries:
        listing = entry.listing
        published = format_datetime(datetime.fromtimestamp(entry.first_seen_at, tz=UTC))
        price = i18n.price(listing.price_type, listing.price_cents, lang)
        rows.append(
            "<item>"
            f"<title>{xml_escape(listing.title)}</title>"
            f"<link>{xml_escape(listing.url)}</link>"
            f"<guid isPermaLink='false'>{xml_escape(listing.dedup_key)}</guid>"
            f"<pubDate>{published}</pubDate>"
            f"<description>{xml_escape(price)}</description>"
            "</item>"
        )
    body = (
        "<?xml version='1.0' encoding='UTF-8'?><rss version='2.0'><channel>"
        f"<title>{xml_escape(search.name)}</title>"
        f"<description>{xml_escape(t('web.feed.rss_about', lang))}</description>"
        f"<link>{xml_escape(search.source_url)}</link>{''.join(rows)}</channel></rss>"
    )
    return Response(body, media_type="application/rss+xml")


@router.get("/export.{fmt}")
async def export(
    request: Request, fmt: Literal["csv", "json"], search: int | None = None
) -> Response:
    """Every stored find, the same columns as `marktplaats-monitor export`."""
    entries = await core.ctx(request).repo.feed.all_found(search_id=search)
    stamp = time.strftime("%Y-%m-%d")
    return Response(
        exporter.render(entries, fmt),
        media_type="text/csv" if fmt == "csv" else "application/json",
        headers={
            "Content-Disposition": f'attachment; filename="marktplaats-monitor-{stamp}.{fmt}"'
        },
    )
