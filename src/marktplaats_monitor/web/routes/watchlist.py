"""Volgen: single listings watched for a price drop, reservation or sale, and sellers
followed for new listings (engine/watcher.py checks them on a slow budget).

A watch is added from a find's menu (routes/finds.py) or by pasting a link here: a link
to one listing watches it, a link to a seller's page follows the seller.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from marktplaats_monitor import validation
from marktplaats_monitor.db.models import Watch, market_of
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.errors import InvalidSearchError
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.web import core, i18n, payload, views

router = APIRouter()

_STATUSES = frozenset({"active", "reserved", "gone"})


def seller_url(site: SiteKey, seller_id: str) -> str:
    """A seller's page. Any name works in the path: the site redirects to their own."""
    return f"{urls.site_root(site)}/u/verkoper/{seller_id}/"


def _checked(watch: Watch, lang: Language, now: int) -> str | None:
    if watch.last_checked_at is None:
        return None
    return i18n.ago(now - watch.last_checked_at, lang)


async def _page(
    request: Request, *, errors: dict[str, str] | None = None, status_code: int = 200
) -> Response:
    context = core.ctx(request)
    repo = context.repo
    lang = await core.language(request)
    zone = await core.zone(context)
    now = int(time.time())
    watches = await repo.watches.all()
    midnight = int(datetime.now(zone).replace(hour=0, minute=0, second=0).timestamp())
    today = await repo.feed.items(mark="all", since=midnight, limit=500, without_blocked=False)
    per_watch: dict[int, int] = {}
    for entry in today:
        if entry.watch_id is not None:
            per_watch[entry.watch_id] = per_watch.get(entry.watch_id, 0) + 1
    listings: list[dict[str, Any]] = []
    sellers: list[dict[str, Any]] = []
    for watch in watches:
        if watch.kind == "seller":
            sellers.append(
                {
                    "id": watch.id,
                    "name": watch.label,
                    "url": seller_url(watch.site, watch.target_id),
                    "site_label": views.site_label(watch.site),
                    "checked": _checked(watch, lang, now),
                    "new_today": per_watch.get(watch.id, 0),
                }
            )
            continue
        found = await repo.feed.get(f"{market_of(watch.site)}:{watch.target_id}")
        status = watch.last_status if watch.last_status in _STATUSES else "active"
        first_price = found.listing.price_cents if found is not None else None
        listings.append(
            {
                "id": watch.id,
                "title": watch.label,
                "url": urls.listing_url(watch.site, watch.target_id),
                "photo": found.listing.photo_url if found is not None else None,
                "price_cents": watch.last_price_cents,
                "price_type": watch.last_price_type or "FIXED",
                "first_price_cents": first_price,
                "status": status,
                "checked": _checked(watch, lang, now),
                "since": i18n.day_month(watch.created_at, lang, zone),
            }
        )
    tab = request.query_params.get("tab")
    if tab not in ("listings", "sellers"):
        tab = "sellers" if sellers and not listings else "listings"
    return await core.render(
        request,
        "watchlist.html",
        {
            "nav": "watchlist",
            "tab": tab,
            "listings": listings,
            "sellers": sellers,
            "errors": errors,
        },
        status_code=status_code,
    )


@router.get("/watchlist")
async def watchlist(request: Request) -> Response:
    return await _page(request)


def _target(link: str, lang: Language) -> tuple[str, SiteKey, str, str]:
    """(kind, site, target id, placeholder label) for a pasted link, or InvalidInputError.

    The placeholder label is replaced by the real title or name after the first check.
    """
    if not link:
        raise validation.InvalidInputError("url", t("web.watch.link_empty", lang))
    try:
        site = urls.site_of_url(link)
    except InvalidSearchError as exc:
        raise validation.InvalidInputError("url", t("web.watch.link_other_site", lang)) from exc
    item_id = urls.listing_id_of_url(link)
    if item_id is not None:
        return "listing", site, item_id, t("web.watch.listing_n", lang, id=item_id)
    try:
        spec = urls.parse_search_url(link)
    except InvalidSearchError as exc:
        raise validation.InvalidInputError("url", t("web.watch.link_unknown", lang)) from exc
    if len(spec.seller_ids) == 1:
        seller_id = str(spec.seller_ids[0])
        return "seller", site, seller_id, t("web.watch.seller_n", lang, id=seller_id)
    raise validation.InvalidInputError("url", t("web.watch.link_unknown", lang))


@router.post("/watchlist")
async def add_watch(request: Request) -> Response:
    """Watch the listing, or follow the seller, a pasted link points at."""
    lang = await core.language(request)
    link = (await payload.fields(request)).get("url", "").strip()
    try:
        kind, site, target_id, label = _target(link, lang)
        if kind == "listing":
            found = await core.ctx(request).repo.feed.get(f"{market_of(site)}:{target_id}")
            label = found.listing.title if found is not None else label
        await core.ctx(request).repo.watches.add(
            kind="listing" if kind == "listing" else "seller",
            site=site,
            target_id=target_id,
            label=label,
        )
    except validation.InvalidInputError as exc:
        # The repository's "already watched" is in English: say it in the reader's words.
        message = exc.message if exc.field == "url" else t("web.watch.already", lang)
        return await _page(request, errors={"url": message}, status_code=400)
    tab = "sellers" if kind == "seller" else "listings"
    flash = t("web.js.follow_ok" if kind == "seller" else "web.js.watch_ok", lang)
    return core.redirect(f"{core.url('watchlist')}?tab={tab}", flash)


@router.post("/watchlist/{watch_id}/delete")
async def stop_following(request: Request, watch_id: int) -> Response:
    repo = core.ctx(request).repo
    watch = await repo.watches.get(watch_id)
    lang = await core.language(request)
    if watch is None:
        return core.redirect(core.url("watchlist"))
    await repo.watches.delete(watch_id)
    tab = "sellers" if watch.kind == "seller" else "listings"
    return core.redirect(
        f"{core.url('watchlist')}?tab={tab}", t("web.watch.stopped", lang, name=watch.label)
    )
