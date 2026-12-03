"""Zoekopdrachten: the list, one search's page, the editor, and the live preview.

Every change here ends with `core.searches_changed`, so the scheduler picks up a new or
edited search within a moment rather than at its next look at the database.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any, get_args

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from marktplaats_monitor import validation
from marktplaats_monitor.ai import planner
from marktplaats_monitor.ai.providers import AiError
from marktplaats_monitor.db.models import Search
from marktplaats_monitor.db.searches import DuplicateSearchError
from marktplaats_monitor.engine import health
from marktplaats_monitor.engine.judge import describe
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats import taxonomy, urls
from marktplaats_monitor.marktplaats.errors import (
    BlockedError,
    InvalidSearchError,
    NetworkError,
    RateLimitedError,
)
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.web import core, forms, i18n, payload, security, views
from marktplaats_monitor.web.routes import finds
from marktplaats_monitor.web.routes.alerts import morning_label, quiet_end, until

router = APIRouter()

# What the Skipped tab and its reason counts look back over.
_SKIPPED_WINDOW_S = 7 * 86_400
# Days in the per-day chart.
_CHART_DAYS = 14
_THUMBS = 4
_FINDS_SHOWN = 30
_SITES: tuple[str, ...] = get_args(SiteKey)


# --- Pages ---------------------------------------------------------------------------


@router.get("/searches")
async def searches_page(request: Request) -> Response:
    context = core.ctx(request)
    lang = await core.language(request)
    zone = await core.zone(context)
    snapshot = await health.snapshot(context.repo)
    today = await _finds_per_day(context, days=1)
    names = await _destination_names(context)
    rows = []
    for entry in snapshot.searches:
        search = entry.search
        found_today = today.get(search.id, {}).get(datetime.now(zone).date(), 0)
        thumbs = [
            item.listing.photo_url
            for item in await context.repo.feed.items(search_id=search.id, limit=_THUMBS)
            if item.listing.photo_url
        ]
        rows.append(
            {
                **views.search_line(entry, lang, finds_today=found_today, alive=snapshot.alive),
                "summary": views.summary(search, lang),
                "site_label": views.site_label(search.site),
                "interval_s": round(entry.interval_s),
                "paused": search.paused,
                "muted_until": _muted(search, lang, zone),
                "sends_to": await _sends_to(context, search, names, lang),
                "thumbs": thumbs,
                "ai": search.ai_mode != "off",
            }
        )
    return await core.render(
        request, "searches.html", {"nav": "searches", "searches": rows}, snapshot=snapshot
    )


@router.get("/searches/new")
async def new_search(request: Request) -> Response:
    """The editor, empty, or filled from ?url= (a pasted link) or ?q= (words)."""
    context = core.ctx(request)
    lang = await core.language(request)
    values = forms.blank()
    errors: dict[str, str] = {}
    link = request.query_params.get("url", "").strip()
    words = request.query_params.get("q", "").strip()
    if link:
        values["url"] = link
        try:
            spec = await _resolve(context, link)
        except InvalidSearchError as exc:
            errors["url"] = forms.link_message(exc, lang)
        else:
            values = forms.from_link(spec, link, values)
            values["name"] = forms.default_name(spec)
    elif words:
        values["query"] = words
    return await _editor(request, None, values, errors)


@router.post("/searches")
async def create_search(request: Request) -> Response:
    return await _save(request, None)


@router.post("/searches/new/plan")
async def plan_search(request: Request) -> Response:
    """ "Describe what you want": the AI's proposal, filled into the editor to be checked.
    Nothing is saved; the form keeps everything else that was typed."""
    context = core.ctx(request)
    lang = await core.language(request)
    values, _ = forms.read(await request.form())
    service = context.ai.service if context.ai is not None else None
    error = None
    if service is None:
        error = t("web.editor.ai_off", lang)
    elif not values["describe"]:
        error = t("web.plan.empty", lang)
    else:
        try:
            planned = await planner.suggest(
                service, values["describe"], site=values["site"], language=lang
            )
        except AiError as exc:
            error = t(f"web.ai.error.{exc.code}", lang)
        else:
            if planned.spec.query is None and planned.spec.l1_category_id is None:
                error = t("web.plan.nothing", lang)
            else:
                values = forms.from_plan(planned, values)
    if error is not None:
        return await _editor(request, None, values, {"describe": error}, status_code=400)
    return await _editor(request, None, values, {}, planned=True)


@router.post("/searches/new/fill")
async def fill_new_search(request: Request) -> Response:
    return await _fill(request, None)


@router.post("/searches/{search_id}/fill")
async def fill_search(request: Request, search_id: int) -> Response:
    return await _fill(request, await _search(core.ctx(request), search_id))


async def _fill(request: Request, search: Search | None) -> Response:
    """A link pasted into the editor fills its fields, so what the page shows is what
    will be searched; everything else typed stays. Nothing is saved."""
    context = core.ctx(request)
    lang = await core.language(request)
    values, _ = forms.read(await request.form())
    if not values["url"]:
        return await _editor(request, search, values, {})
    try:
        spec = await _resolve(context, values["url"])
    except InvalidSearchError as exc:
        return await _editor(
            request, search, values, {"url": forms.link_message(exc, lang)}, status_code=400
        )
    values = forms.from_link(spec, values["url"], values)
    return await _editor(request, search, values, {}, flash=t("web.editor.filled", lang))


@router.get("/searches/{search_id}")
async def search_page(request: Request, search_id: int, tab: str = "finds") -> Response:
    context = core.ctx(request)
    search = await _search(context, search_id)
    lang = await core.language(request)
    zone = await core.zone(context)
    now = core.now()
    snapshot = await health.snapshot(context.repo, now=now)
    entry = next(h for h in snapshot.searches if h.search.id == search_id)
    per_day = (await _finds_per_day(context, days=_CHART_DAYS)).get(search_id, {})
    today = datetime.fromtimestamp(now, zone).date()
    days = [today - timedelta(days=back) for back in range(_CHART_DAYS - 1, -1, -1)]
    tab = tab if tab in {"finds", "skipped", "health"} else "finds"
    page: dict[str, Any] = {
        "nav": "searches",
        "tab": tab,
        "s": {
            **views.search_line(entry, lang, alive=snapshot.alive),
            "summary": views.summary(search, lang),
            "site_label": views.site_label(search.site),
            "source_url": search.source_url,
            "interval_s": round(entry.interval_s),
            "paused": search.paused,
            "muted_until": _muted(search, lang, zone),
            "sends_to": await _sends_to(context, search, await _destination_names(context), lang),
            "ai_mode": search.ai_mode,
            "ai_wish": search.ai_wish,
            "rss_url": await _rss_url(request, search_id),
        },
        "numbers": {
            "today": per_day.get(today, 0),
            "yesterday": per_day.get(today - timedelta(days=1), 0),
            "week": sum(per_day.get(day, 0) for day in days[-7:]),
            "typical_price_cents": await context.repo.listings.typical_price(search_id),
            "sent_pct": await context.repo.feed.sent_percent(
                search_id, since=now - _SKIPPED_WINDOW_S
            ),
        },
        "days": [
            {"label": t(f"web.weekday.{day.weekday()}", lang), "count": per_day.get(day, 0)}
            for day in days
        ],
        "items": [],
        "rejections": [],
        "reason_counts": [],
        "timeline": _timeline(entry, lang, zone, now),
        "quiet_morning": morning_label(lang, zone, now),
    }
    if tab == "finds":
        prefs = await core.prefs(context)
        entries = await context.repo.feed.items(search_id=search_id, limit=_FINDS_SHOWN)
        verdicts = await finds.ai_views(context.repo, entries)
        page["items"] = [
            views.item(
                item,
                lang,
                zone,
                now=now,
                deal_badges=prefs.deal_badges,
                ai=verdicts.get(item.listing.dedup_key),
            )
            for item in entries
        ]
    elif tab == "skipped":
        since = now - _SKIPPED_WINDOW_S
        page["rejections"] = [
            {
                "when": i18n.when(record.created_at, lang, zone, now),
                "title": record.title or "",
                "url": record.url or search.source_url,
                "reason": describe(record.reason, record.params, lang),
                "price_cents": record.price_cents,
                "price_type": record.price_type or "UNKNOWN",
            }
            for record in await context.repo.feed.rejections(search_id)
            if record.created_at >= since
        ]
        counts = await context.repo.feed.rejection_counts(search_id, since=since)
        page["reason_counts"] = [
            (t(f"web.reason.{reason}", lang), n) for reason, n in counts.items()
        ]
    return await core.render(request, "search-detail.html", page, snapshot=snapshot)


@router.get("/searches/{search_id}/edit")
async def edit_search(request: Request, search_id: int) -> Response:
    context = core.ctx(request)
    search = await _search(context, search_id)
    chosen = await context.repo.destinations.chosen("search", search_id)
    return await _editor(request, search, forms.from_search(search, chosen), {})


@router.post("/searches/{search_id}")
async def save_search(request: Request, search_id: int) -> Response:
    search = await _search(core.ctx(request), search_id)
    return await _save(request, search)


# --- Changes -------------------------------------------------------------------------


@router.post("/searches/{search_id}/pause")
async def pause_search(request: Request, search_id: int) -> Response:
    """Pause or resume. The list's switch sends JSON; the search's page a form."""
    context = core.ctx(request)
    search = await _search(context, search_id)
    lang = await core.language(request)
    wants_json = request.headers.get("content-type", "").startswith("application/json")
    if wants_json:
        body = await _json(request)
        paused = bool(body.get("paused"))
    else:
        form = await request.form()
        paused = str(form.get("paused", "true")).lower() in {"1", "true", "on"}
    await context.repo.searches.set_paused(search_id, paused)
    core.searches_changed(context)
    message = t("web.searches.paused" if paused else "web.searches.resumed", lang, name=search.name)
    if wants_json:
        # The list repaints the row's status and its line from these, as a reload would.
        snapshot = await health.snapshot(context.repo)
        entry = next(h for h in snapshot.searches if h.search.id == search_id)
        line = views.search_line(entry, lang, alive=snapshot.alive)
        return core.answer(
            message,
            paused=paused,
            status=line["status"],
            status_text=t(f"web.status.{line['status']}", lang),
            why=line["why"],
        )
    return core.redirect(core.url("search_detail", id=search_id), message)


@router.post("/searches/{search_id}/mute")
async def mute_search(request: Request, search_id: int) -> Response:
    """Keep a search watching but quiet for a while (for=1h|morning), or end it (for=off).

    What it finds meanwhile is not sent afterwards: a mute means "not now", unlike a
    destination's pause, which holds alerts back until it ends.
    """
    context = core.ctx(request)
    search = await _search(context, search_id)
    lang = await core.language(request)
    choice = (await payload.fields(request)).get("for", "")
    zone = await core.zone(context)
    at = core.now()
    end = None if choice == "off" else quiet_end(choice, zone, at)
    if end is None and choice != "off":
        raise HTTPException(400)
    await context.repo.searches.mute(search_id, end)
    core.searches_changed(context)
    message = (
        t("web.detail.unmuted", lang, name=search.name)
        if end is None
        else t("web.detail.muted", lang, name=search.name, until=until(end, lang, zone, at))
    )
    return core.redirect(core.url("search_detail", id=search_id), message)


@router.post("/searches/{search_id}/duplicate")
async def duplicate_search(request: Request, search_id: int) -> Response:
    """A paused copy, opened in the editor so it can be changed before it runs."""
    context = core.ctx(request)
    search = await _search(context, search_id)
    lang = await core.language(request)
    name = t("web.searches.copy_name", lang, name=search.name)[: validation.MAX_NAME_LENGTH]
    copy_id = await context.repo.searches.duplicate(search_id, name=name)
    if copy_id is None:
        raise HTTPException(404)
    core.searches_changed(context)
    return core.redirect(
        core.url("search_edit", id=copy_id), t("web.searches.duplicated", lang, name=search.name)
    )


@router.post("/searches/{search_id}/delete")
async def delete_search(request: Request, search_id: int) -> Response:
    context = core.ctx(request)
    search = await _search(context, search_id)
    lang = await core.language(request)
    await context.repo.searches.delete(search_id)
    core.searches_changed(context)
    return core.redirect(core.url("searches"), t("web.searches.deleted", lang, name=search.name))


# --- For the page scripts ------------------------------------------------------------


@router.post("/api/preview")
async def preview(request: Request) -> JSONResponse:
    """What the editor's (or the wizard's) fields would find now. Body: the form's fields,
    as a form or JSON. The wizard's `max_price` and `mode` (link or words) are understood."""
    context = core.ctx(request)
    lang = await core.language(request)
    body = await _body(request)
    if "max_price" in body and "max_price_cents" not in body:
        body["max_price_cents"] = body["max_price"]
    mode = body.get("mode")
    if mode == "words":
        body["url"] = ""
    values, raw = forms.read(body)
    if mode == "link" and values["url"]:
        values["query"] = ""
    if context.previews is None:
        return _preview_error(t("web.preview.offline", lang))
    try:
        if values["url"] and values["url"] == values["filled_from"]:
            link = await _spec_for_preview(context, values["url"])
            spec = forms.spec_from_fields(values, link)
        elif values["url"]:
            spec = await _spec_for_preview(context, values["url"])
        else:
            spec = forms.spec_from_fields(values)
        forms.require_something(spec)
        filters = forms.filters(values, raw)
    except InvalidSearchError as exc:
        return _preview_error(forms.link_message(exc, lang))
    except validation.InvalidInputError as exc:
        return _preview_error(forms.message(exc, lang))
    answer = await context.previews.preview(spec, filters, lang)
    return JSONResponse({"ok": answer["error"] is None, **answer})


@router.get("/api/categories/{site}/{l1}")
async def categories(site: str, l1: int) -> JSONResponse:
    """A main category's subcategories, for the editor's second picker."""
    if site not in _SITES:
        raise HTTPException(404)
    found = taxonomy.subcategories(site, l1)  # type: ignore[arg-type]
    return JSONResponse({"categories": [{"id": c.id, "name": c.name} for c in found]})


# --- The editor ----------------------------------------------------------------------


async def _save(request: Request, search: Search | None) -> Response:
    """Create or change a search from the editor's form; the form again on a problem."""
    context = core.ctx(request)
    lang = await core.language(request)
    values, raw = forms.read(await request.form())
    errors: dict[str, str] = {}
    draft = None
    try:
        if forms.fields_win(values, search):
            # The fields show the link and say what to search; the link fills in what
            # they cannot show (several subcategories, filters by name, a seller).
            own = search is not None and values["url"] == search.source_url
            base = search.spec if own and search else await _resolve(context, values["url"])
            spec = forms.spec_from_fields(values, base)
            source = values["url"] if spec == base else forms.link_of(spec)
        elif values["url"]:
            # A link the fields were not filled from (the page's script did not run): it wins.
            spec = await _resolve(context, values["url"])
            source = values["url"]
            values.update(forms.from_spec(spec, values))
        else:
            spec = forms.spec_from_fields(values, search.spec if search else None)
            same = search is not None and spec == search.spec
            source = search.source_url if same and search else forms.link_of(spec)
        forms.require_something(spec)
        draft = forms.draft(
            values,
            raw,
            spec,
            source,
            fallback_name=forms.default_name(spec),
            color=search.color if search else None,
        )
    except InvalidSearchError as exc:
        errors["url" if values["url"] else "query"] = forms.link_message(exc, lang)
    except validation.InvalidInputError as exc:
        errors[forms.field_of(exc)] = forms.message(exc, lang)
    destinations = await _destination_list(context)
    if not values["route_all"] and not values["dest_ids"] and destinations:
        errors["dest_ids"] = t("web.editor.error.no_destination", lang)
    if draft is None or errors:
        return await _editor(request, search, values, errors, status_code=400)
    try:
        if search is None:
            search_id = await context.repo.searches.add(draft)
        else:
            search_id = search.id
            await context.repo.searches.update(search_id, draft)
    except DuplicateSearchError as exc:
        errors[""] = t("web.editor.error.duplicate", lang, name=exc.existing.name)
        return await _editor(request, search, values, errors, status_code=400)
    await context.repo.destinations.set_routes(
        "search", search_id, values["dest_ids"], route_all=values["route_all"]
    )
    core.searches_changed(context)
    key = "web.searches.saved" if search else "web.searches.added"
    return core.redirect(core.url("search_detail", id=search_id), t(key, lang, name=draft.name))


async def _editor(
    request: Request,
    search: Search | None,
    values: dict[str, Any],
    errors: dict[str, str],
    *,
    status_code: int = 200,
    planned: bool = False,
    flash: str | None = None,
) -> Response:
    context = core.ctx(request)
    site: SiteKey = values["site"]
    l1 = values["l1_category_id"]
    page = {
        "nav": "searches",
        "search": {"id": search.id, "name": search.name} if search else None,
        "form": values,
        "errors": errors or None,
        "sites": views.SITES,
        "radii": views.RADII,
        "intervals": forms.INTERVALS,
        "categories": [{"id": c.id, "name": c.name} for c in taxonomy.categories(site)],
        "subcategories": [{"id": c.id, "name": c.name} for c in taxonomy.subcategories(site, l1)]
        if l1
        else [],
        "facets": await _facets(context, values) if l1 else [],
        "price_type_choices": forms.PRICE_TYPE_CHOICES,
        "destinations": await _destination_list(context),
        "ai_on": context.ai is not None and context.ai.service is not None,
        "preview": None,
        "planned": planned,
    }
    if flash:
        page["flash"] = flash
    return await core.render(request, "search-edit.html", page, status_code=status_code)


async def _facets(context: core.WebContext, values: dict[str, Any]) -> list[dict[str, Any]]:
    """The chosen category's own filters, with counts, from Marktplaats. One request;
    without an answer the editor simply shows none (and keeps what the search had)."""
    if context.client is None:
        return []
    spec = SearchSpec(
        site=values["site"],
        l1_category_id=values["l1_category_id"],
        l2_category_ids=(values["l2_category_id"],) if values["l2_category_id"] else (),
    )
    try:
        found = await context.client.facets(spec)
    except Exception:  # noqa: BLE001 - a filter list is a nicety; the editor works without it
        return []
    return [
        {
            "key": facet.key,
            "label": facet.label,
            "values": [{"id": v.id, "label": v.label, "count": v.count} for v in facet.values],
        }
        for facet in found
        if facet.kind == "options" and any(v.id is not None for v in facet.values)
    ]


# --- Helpers -------------------------------------------------------------------------


async def _search(context: core.WebContext, search_id: int) -> Search:
    search = await context.repo.searches.get(search_id)
    if search is None:
        raise HTTPException(404)
    return search


async def _resolve(context: core.WebContext, url: str) -> SearchSpec:
    """A pasted link as the site reads it; offline when Marktplaats cannot be asked."""
    client = context.client
    if client is None:
        return urls.parse_search_url(url)
    try:
        spec: SearchSpec = await client.resolve_search_url(url)
    except (NetworkError, BlockedError, RateLimitedError) as exc:
        if urls.is_short_link(url):
            raise InvalidSearchError(str(exc), reason="needs_online") from exc
        return urls.parse_search_url(url)
    return spec


async def _spec_for_preview(context: core.WebContext, url: str) -> SearchSpec:
    """Read offline first: a preview should not cost a request just to read its link."""
    try:
        return urls.parse_search_url(url)
    except InvalidSearchError as exc:
        if exc.reason in {"needs_online", "unknown_category"} or urls.is_short_link(url):
            return await _resolve(context, url)
        raise


async def _finds_per_day(context: core.WebContext, *, days: int) -> dict[int, dict[date, int]]:
    zone = await core.zone(context)
    activity = await context.repo.stats.activity(zone, days=days)
    counts: dict[int, dict[date, int]] = {}
    for entry in activity.daily_finds:
        counts.setdefault(entry.search_id, {})[date.fromisoformat(entry.day)] = entry.count
    return counts


async def _destination_list(context: core.WebContext) -> list[dict[str, Any]]:
    return [
        {"id": d.id, "kind": d.kind, "name": d.name}
        for d in await context.repo.destinations.all()
        if d.kind != "rss"
    ]


async def _destination_names(context: core.WebContext) -> dict[int, str]:
    return {d.id: d.name for d in await context.repo.destinations.all()}


async def _sends_to(
    context: core.WebContext, search: Search, names: dict[int, str], lang: Language
) -> str:
    routed = await context.repo.destinations.routed("search", search.id)
    if not routed:
        return t("web.searches.sends_nowhere", lang)
    if search.route_all:
        return t("web.searches.sends_everywhere", lang)
    return ", ".join(names.get(i, "?") for i in routed)


def _muted(search: Search, lang: Language, zone: Any) -> str | None:
    at = core.now()
    if not search.is_muted(at) or search.muted_until is None:
        return None
    return until(search.muted_until, lang, zone, at)


async def _rss_url(request: Request, search_id: int) -> str:
    """The search's feed address, with the key a feed reader needs while there is a password."""
    context = core.ctx(request)
    address = f"{str(request.base_url).rstrip('/')}/rss/{search_id}.xml"
    if await security.password_required(context.settings, context.repo):
        return f"{address}?key={await security.feed_key(context.repo)}"
    return address


def _timeline(
    entry: health.SearchHealth, lang: Language, zone: Any, now: int
) -> list[dict[str, Any]]:
    """What the search's state says happened lately, newest first."""
    state, search = entry.state, entry.search
    events: list[tuple[int, str, str]] = []
    if state.last_error is not None and state.last_check_at is not None:
        events.append(
            (state.last_check_at, "bad", t("web.detail.event_failed", lang, error=state.last_error))
        )
    if state.last_success_at is not None:
        events.append((state.last_success_at, "ok", t("web.detail.event_checked", lang)))
    if state.last_new_at is not None:
        events.append((state.last_new_at, "ok", t("web.detail.event_found", lang)))
    if state.blocks or state.rate_limits:
        events.append(
            (
                state.last_check_at or now,
                "warn",
                t("web.detail.event_slowed", lang, n=state.blocks + state.rate_limits),
            )
        )
    if search.paused:
        events.append((search.updated_at, "warn", entry.describe(lang)))
    events.append((search.created_at, "ok", t("web.detail.event_added", lang)))
    events.sort(key=lambda event: event[0], reverse=True)
    return [
        {"when": i18n.when(at, lang, zone, now), "kind": kind, "text": text}
        for at, kind, text in events
    ]


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def _body(request: Request) -> dict[str, Any]:
    """A form or a JSON object, as a plain dict with lists kept for repeated fields."""
    if request.headers.get("content-type", "").startswith("application/json"):
        return await _json(request)
    form = await request.form()
    body: dict[str, Any] = {}
    for key in form:
        items = form.getlist(key)
        body[key] = items if len(items) > 1 or key in _LISTS else items[0]
    return body


_LISTS = frozenset({"attr_ids", "price_types", "dest_ids"})


def _preview_error(message: str) -> JSONResponse:
    return JSONResponse(
        {
            "ok": False,
            "count_text": "",
            "line": "",
            "items": [],
            "removed": [],
            "backtest": None,
            "error": message,
        }
    )
