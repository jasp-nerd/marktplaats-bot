"""JSON for the pages' scripts, plus the feeds and downloads.

The builder's filter lookups are thin pass-throughs: the taxonomy service does the
talking to Vinted, and a dashboard started without it (tests, or the web UI alone)
answers 503 rather than pretending the picker can work.
"""

from __future__ import annotations

import hmac
import time
from collections import Counter
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from marktplaats_monitor import __version__, control
from marktplaats_monitor.db import export as exporter
from marktplaats_monitor.db.repo import FeedItem, Query
from marktplaats_monitor.engine import health, self_update
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.client import PER_PAGE
from marktplaats_monitor.marktplaats.errors import VintedError
from marktplaats_monitor.marktplaats.models import Item
from marktplaats_monitor.marktplaats.taxonomy import FACET_CODES, Taxonomy
from marktplaats_monitor.web import core, forms, security, usage, views
from marktplaats_monitor.web.preview import TooSoonError, judge

router = APIRouter()

# An autocomplete needs two letters before it is worth asking Vinted.
_MIN_BRAND_QUERY = 2


@router.post("/api/out")
async def out_link(request: Request) -> Response:
    """The page's script says which outside link was opened (usage statistics)."""
    body = await request.body()
    usage.record_out_link(body[:64].decode("utf-8", errors="replace"))
    return Response(status_code=204)


@router.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    alive = await health.is_alive(core.ctx(request).repo)
    # "app" lets `marktplaats-monitor open` tell this apart from another program on the port.
    return JSONResponse(
        {"alive": alive, "app": "marktplaats-monitor", "version": __version__},
        status_code=200 if alive else 503,
    )


@router.get("/api/health")
async def api_health(request: Request) -> JSONResponse:
    context = core.ctx(request)
    snapshot = await health.snapshot(context.repo)
    versions = await self_update.update_facts(
        context.repo, context.updater.install, context.settings
    )
    return JSONResponse({**snapshot.as_dict(), **versions})


# --- The builder's filter data ---------------------------------------------------------


def _taxonomy(request: Request) -> Taxonomy:
    service = core.ctx(request).taxonomy
    if service is None:
        raise HTTPException(status_code=503, detail="The search builder is not available.")
    return service


def _known_tld(tld: str) -> str:
    if tld not in urls.KNOWN_TLDS:
        raise HTTPException(status_code=404, detail=f"vinted.{tld} is not a Vinted site.")
    return tld


def _id_list(raw: str) -> str:
    """Reduce user input to a comma-separated list of numeric ids, dropping the rest."""
    return ",".join(part.strip() for part in raw.split(",") if part.strip().isdigit())


@router.get("/api/filters/{tld}/categories")
async def filter_categories(request: Request, tld: str) -> JSONResponse:
    service = _taxonomy(request)
    try:
        tree = await service.categories(_known_tld(tld))
    except VintedError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    return JSONResponse({"categories": tree})


@router.get("/api/filters/{tld}/brands")
async def filter_brands(
    request: Request, tld: str, q: str = "", catalog_ids: str = ""
) -> JSONResponse:
    service = _taxonomy(request)
    if len(q.strip()) < _MIN_BRAND_QUERY:
        return JSONResponse({"brands": []})
    try:
        brands = await service.brands(_known_tld(tld), q, _id_list(catalog_ids))
    except VintedError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    return JSONResponse({"brands": brands})


@router.get("/api/filters/{tld}/facets/{code}")
async def filter_facet(
    request: Request, tld: str, code: str, catalog_ids: str = ""
) -> JSONResponse:
    service = _taxonomy(request)
    if code not in FACET_CODES:
        raise HTTPException(status_code=404, detail=f"No filter called {code!r}.")
    try:
        options = await service.facet_options(_known_tld(tld), code, _id_list(catalog_ids))
    except VintedError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    return JSONResponse({"options": options})


# --- Preview and reachability ------------------------------------------------------


@router.post("/api/preview")
async def preview(request: Request) -> JSONResponse:
    """What a search in the editor would match on Vinted right now, and why not the rest."""
    context = core.ctx(request)
    values = forms.values_from_form(await request.form())
    parsed, errors = forms.best_effort(
        values, default_interval=context.settings.poll_default_interval_s
    )
    if parsed is None:
        return JSONResponse({"errors": errors, "count": None})
    if context.previews is None:
        return JSONResponse(
            {"errors": errors, "error": "Previews work while the app itself is running."},
            status_code=503,
        )
    try:
        items = await context.previews.listings(parsed.tld, parsed.params)
    except TooSoonError as exc:
        return JSONResponse({"wait": round(exc.wait_s, 1)}, status_code=429)
    except VintedError as exc:
        return JSONResponse(
            {"errors": errors, "error": f"Vinted didn't answer the preview: {exc}"},
            status_code=502,
        )
    query = Query(
        id=0,
        name=parsed.name,
        url=parsed.url,
        tld=parsed.tld,
        params=parsed.params,
        poll_interval_s=parsed.poll_interval_s,
        paused=False,
        **parsed.filters,
    )
    editing = request.query_params.get("search", "")
    typical = await context.repo.typical_prices(int(editing)) if editing.isdigit() else {}
    outcome = judge(items, query, typical)
    now = int(time.time())
    newest = outcome.matched[0] if outcome.matched else None
    return JSONResponse(
        {
            "errors": errors,
            "count": len(outcome.matched),
            "seen": outcome.seen,
            # Only the first page is read; when it was full, more may match past it.
            "page_full": outcome.seen >= PER_PAGE,
            "site": f"vinted.{parsed.tld}",
            "url": parsed.url,
            # Read back in words, so a price limit in a pasted link is visibly understood.
            "understood": f"{views.search_summary(query)}, vinted.{parsed.tld}",
            "newest": (
                views.ago(now - newest.photo_ts) if newest is not None and newest.photo_ts else None
            ),
            "thumbs": [
                {
                    "photo": item.photo_url,
                    "total": views.money(item.total_price or item.price, item.currency),
                    "url": item.url,
                    "title": item.title,
                }
                for item in outcome.matched[:3]
            ],
            "receipt": [
                {
                    "label": views.REJECTION_WORDS.get(reason, (reason, "x"))[0],
                    "icon": views.REJECTION_WORDS.get(reason, (reason, "x"))[1],
                    "removed": count,
                }
                for reason, count in outcome.removed
            ],
            "seller_filters": query.needs_seller_profile,
            "brand_names": brand_names(parsed.params, items),
        }
    )


def brand_names(params: dict[str, str], items: list[Item]) -> dict[str, str]:
    """The name of a search's one brand, read off its results.

    A pasted link only carries brand ids, and Vinted has no way to look one up. With a
    single brand every result is that brand, so the name most results agree on is it.
    With several there is no telling which name is which id, so nothing is guessed.
    """
    ids = [part for part in params.get("brand_ids", "").split(",") if part.isdigit()]
    seen = Counter(item.brand for item in items if item.brand)
    if len(ids) != 1 or not seen:
        return {}
    name, count = seen.most_common(1)[0]
    return {ids[0]: name} if count * 2 > sum(seen.values()) else {}


@router.post("/api/diagnose")
async def diagnose(request: Request) -> JSONResponse:
    """Can this computer use Vinted right now? One small request, answered in words."""
    context = core.ctx(request)
    form = await request.form()
    tld = str(form.get("tld") or "")
    if tld not in urls.KNOWN_TLDS:
        return JSONResponse({"error": "Pick one of Vinted's country sites."}, status_code=400)
    if context.client is None:
        return JSONResponse(
            {"error": "The check works while the app itself is running."}, status_code=503
        )
    result = await context.client.diagnose(tld)
    return JSONResponse(result.model_dump())


# --- Feeds and downloads -----------------------------------------------------------


@router.get("/rss/{query_id}.xml")
async def rss(request: Request, query_id: int, key: str = "") -> Response:
    """A search's finds for a feed reader. Feed readers cannot sign in, so the key is in the URL."""
    context = core.ctx(request)
    locked = await security.password_required(context.settings, context.repo)
    feed_key = await security.feed_key(context.repo) if locked else ""
    if locked and not (key and hmac.compare_digest(key.encode(), feed_key.encode())):
        return Response(
            "This feed needs its key. Copy the feed address from the search's page in the "
            "dashboard: it ends in ?key=...",
            401,
        )
    query = await context.repo.get_query(query_id)
    if query is None:
        raise HTTPException(status_code=404, detail="No such search.")
    entries = await context.repo.rss_items(query_id)
    return Response(content=_rss_feed(query, entries), media_type="application/rss+xml")


def _rss_feed(query: Query, entries: list[FeedItem]) -> str:
    rows = []
    for entry in entries:
        item = entry.item
        total = item.total_price if item.total_price is not None else item.price
        description = f"{views.money(total, item.currency)} incl. fees"
        published = format_datetime(datetime.fromtimestamp(entry.first_seen_at, tz=UTC))
        rows.append(
            "<item>"
            f"<title>{xml_escape(item.title)}</title>"
            f"<link>{xml_escape(item.url)}</link>"
            f"<guid isPermaLink='false'>{item.item_id}</guid>"
            f"<pubDate>{published}</pubDate>"
            f"<description>{xml_escape(description)}</description>"
            "</item>"
        )
    return (
        "<?xml version='1.0' encoding='UTF-8'?>"
        "<rss version='2.0'><channel>"
        f"<title>{xml_escape(query.name)}</title>"
        "<description>New Vinted listings matching this search</description>"
        f"<link>{xml_escape(query.url)}</link>"
        f"{''.join(rows)}"
        "</channel></rss>"
    )


@router.get("/export.{fmt}")
async def export(
    request: Request, fmt: Literal["csv", "json"], search: int | None = None
) -> Response:
    """Every stored find, the same columns as `marktplaats-monitor export`."""
    entries = await core.ctx(request).repo.all_found(query_id=search)
    stamp = time.strftime("%Y-%m-%d")
    return Response(
        exporter.render(entries, fmt),
        media_type="text/csv" if fmt == "csv" else "application/json",
        headers={
            "Content-Disposition": f'attachment; filename="marktplaats-monitor-finds-{stamp}.{fmt}"'
        },
    )


@router.get("/manifest.webmanifest")
async def manifest() -> JSONResponse:
    icon = core.static
    body: dict[str, Any] = {
        "id": "/",
        "name": "marktplaats-monitor",
        "short_name": "marktplaats-monitor",
        "description": "Nieuwe advertenties op Marktplaats en 2dehands, binnen seconden.",
        "lang": "nl",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#fbfbfa",
        "theme_color": "#116db4",
        "icons": [
            {"src": icon("img/icons/icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": icon("img/icons/icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {
                "src": icon("img/icons/icon-maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
        # Right-click on the Dock or taskbar icon, or a long press on a phone.
        "shortcuts": [
            {"name": "Vondsten", "url": "/"},
            {"name": "Zoekopdrachten", "url": "/searches"},
            {"name": "Meldingen", "url": "/alerts"},
        ],
    }
    return JSONResponse(body, media_type="application/manifest+json")


@router.get("/sw.js")
async def service_worker() -> Response:
    """Served from the root, not /static/, so it may look after every page."""
    return Response(
        (core.STATIC_DIR / "js" / "sw.js").read_bytes(),
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/offline")
async def offline(request: Request) -> Response:
    """What the service worker keeps for when marktplaats-monitor isn't running."""
    settings = core.ctx(request).settings
    page = core.TEMPLATES.get_template("offline.html").render(
        how_to_start=control.how_to_start(settings)
    )
    return Response(page, media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/favicon.ico")
def favicon() -> Response:
    return Response(
        (core.STATIC_DIR / "img/icons/favicon.ico").read_bytes(),
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=86400"},
    )
