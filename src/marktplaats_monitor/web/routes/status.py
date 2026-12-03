"""Status: is everything working, in plain words, and what it found lately.

Built from the same health snapshot as the frame around every page, so the headline here
never disagrees with the ring around Rein. "Check now" asks Marktplaats once, through the
running app's own client, and says in words what it found.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from marktplaats_monitor.db.models import DeliveryCounts
from marktplaats_monitor.deliver.dispatcher import awaiting_pairing
from marktplaats_monitor.engine import health
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.marktplaats.models import Diagnosis, SiteKey
from marktplaats_monitor.web import core, i18n, payload, views
from marktplaats_monitor.web.routes.finds import finds_today

router = APIRouter()

_DAYS = (7, 30, 90)
_REFUSALS = frozenset({"blocked", "rate_limited"})


def _sites(snapshot: health.Snapshot, lang: Language) -> list[dict[str, Any]]:
    """Each site the searches use: reachable, slowed down by Marktplaats, or not reached."""
    now = snapshot.generated_at
    by_site: dict[SiteKey, list[health.SearchHealth]] = {}
    for h in snapshot.searches:
        if not h.search.paused:
            by_site.setdefault(h.search.site, []).append(h)
    sites = []
    for site, searches in by_site.items():
        kinds = {h.state.last_error_kind for h in searches if h.state.last_error_kind}
        last_good = max((h.state.last_success_at or 0 for h in searches), default=0)
        state = "bad" if kinds - _REFUSALS else "warn" if kinds else "ok"
        if state == "ok":
            text = (
                t("web.status.site_answered", lang, ago=i18n.ago(now - last_good, lang))
                if last_good
                else t("web.status.site_not_yet", lang)
            )
        elif state == "warn":
            text = t("web.status.site_slowed", lang)
        else:
            text = t("web.status.site_failing", lang)
        sites.append({"key": site, "label": views.site_label(site), "state": state, "text": text})
    return sites


def _per_day(daily: dict[str, int], days: int, today: date, lang: Language) -> list[dict[str, Any]]:
    out = []
    for back in range(days - 1, -1, -1):
        day = today - timedelta(days=back)
        label = f"{day.day} {t(f'web.month.{day.month}', lang)}"
        out.append({"label": label, "count": daily.get(day.isoformat(), 0)})
    return out


def _market_card(snapshot: health.Snapshot, lang: Language) -> dict[str, Any]:
    """Are the searches being checked, and does Marktplaats answer them?"""
    active = [h for h in snapshot.searches if not h.search.paused]
    last_check = max((h.state.last_check_at or 0 for h in active), default=0)
    failing = [h for h in active if h.state.last_error_kind is not None]
    refused = [h for h in failing if h.state.last_error_kind in _REFUSALS]
    if not snapshot.alive and active:
        state, text = "bad", t("web.status.market_down", lang)
    elif refused:
        state, text = "warn", t("web.status.market_slowed", lang)
    elif failing:
        state, text = "warn", i18n.tn("web.status.market_failing", len(failing), lang)
    else:
        state = "ok"
        text = t("web.status.market_ok" if active else "web.status.market_idle", lang)
    ago = i18n.ago(snapshot.generated_at - last_check, lang) if last_check else None
    return {
        "key": "market",
        "state": state,
        "title": t("web.status.card_market", lang),
        "text": text,
        "when": t("web.status.last_check", lang, ago=ago) if ago else None,
        "ago": ago,
    }


async def _delivery_card(
    context: core.WebContext, counts: list[DeliveryCounts], lang: Language
) -> dict[str, Any]:
    """Do alerts reach the places they are sent to?"""
    destinations = await context.repo.destinations.all(active_only=True)
    ready = [d for d in destinations if not awaiting_pairing(d)]
    sent = sum(c.sent for c in counts)
    failed = sum(c.failed for c in counts)
    if not ready:
        state, text = "warn", t("web.status.delivery_none", lang)
    elif failed and failed >= sent:
        state, text = "bad", t("web.status.delivery_failing", lang)
    elif failed:
        state, text = "warn", i18n.tn("web.status.delivery_some_failed", failed, lang)
    else:
        state, text = "ok", i18n.tn("web.status.delivery_ok", len(ready), lang)
    title = t("web.status.card_delivery", lang)
    return {"key": "delivery", "state": state, "title": title, "text": text, "when": None}


async def _ai_card(context: core.WebContext, lang: Language) -> dict[str, Any] | None:
    hub = context.ai
    if hub is None or hub.service is None:
        return None
    spent = await hub.service.budget.spent_today()
    return {
        "key": "ai",
        "state": "ok",
        "title": t("web.status.card_ai", lang),
        "text": t("web.status.ai_spent", lang, amount=f"$ {spent:.2f}"),
        "when": None,
    }


def _budget(context: core.WebContext, snapshot: health.Snapshot, lang: Language) -> dict[str, Any]:
    """How much of the request budget the searches plan to use, per minute."""
    active = [h for h in snapshot.searches if not h.search.paused]
    planned = sum(1 / h.interval_s for h in active if h.interval_s > 0)
    limit = context.settings.max_requests_per_s
    return {
        "used_per_s": f"{planned:.2f}",
        "limit_per_s": limit,
        "text": t(
            "web.status.budget",
            lang,
            used=i18n.number(round(planned * 60), lang),
            limit=f"{limit:g}",
        ),
    }


@router.get("/status")
async def status_page(request: Request, days: int = 7) -> Response:
    context = core.ctx(request)
    repo = context.repo
    lang = await core.language(request)
    zone = await core.zone(context)
    days = days if days in _DAYS else 7
    snapshot = await health.snapshot(repo)
    today = await finds_today(repo, zone)
    counts = await repo.stats.delivery_counts()
    market = _market_card(snapshot, lang)
    checks = [market, await _delivery_card(context, counts, lang)]
    if (ai := await _ai_card(context, lang)) is not None:
        checks.append(ai)
    ok = all(c["state"] == "ok" for c in checks)
    if ok:
        headline = (
            t("web.status.headline_ok", lang, ago=market["ago"])
            if market["ago"]
            else t("web.status.headline_ok_new", lang)
        )
    else:
        headline = next(c["text"] for c in checks if c["state"] != "ok")
    activity = await repo.stats.activity(zone, days=days)
    daily: dict[str, int] = {}
    for row in activity.daily_finds:
        daily[row.day] = daily.get(row.day, 0) + row.count
    totals = await repo.stats.totals(zone)
    sent = sum(c.sent for c in counts)
    failed = sum(c.failed for c in counts)
    return await core.render(
        request,
        "status.html",
        {
            "nav": "status",
            "ok": ok,
            "headline": headline,
            "checks": checks,
            "sites": _sites(snapshot, lang),
            "searches": [
                views.search_line(
                    h, lang, finds_today=today.get(h.search.id, 0), alive=snapshot.alive
                )
                for h in snapshot.searches
            ],
            "budget": _budget(context, snapshot, lang),
            "days": days,
            "totals": {
                "found": sum(daily.values()),
                "today": totals.found_today,
                "sent": sent,
                "delivered_pct": round(sent * 100 / (sent + failed)) if sent + failed else None,
            },
            "per_day": _per_day(daily, days, datetime.now(zone).date(), lang),
            "per_place": [
                {"name": c.name, "kind": c.kind, "sent": c.sent, "failed": c.failed}
                for c in counts
                if c.sent or c.failed
            ],
        },
        snapshot=snapshot,
    )


def _diagnosis_words(result: Diagnosis, lang: Language) -> str:
    """The check's answer for the person: the client's own message is English."""
    site = views.site_label(result.site)
    if result.reachable and result.search_ok:
        return t("web.status.diagnose_ok", lang, site=site, ms=result.elapsed_ms)
    return t(f"web.status.diagnose_{result.problem or 'unexpected'}", lang, site=site)


@router.post("/api/diagnose")
async def diagnose(request: Request) -> JSONResponse:
    """Can this computer search Marktplaats right now? One small request, answered in words.

    Takes `site` (nl, be-nl, be-fr); without one, the site most searches use.
    """
    context = core.ctx(request)
    lang = await core.language(request)
    if context.client is None:
        return core.refuse(t("web.status.diagnose_unavailable", lang), status_code=503)
    chosen = (await payload.fields(request)).get("site", "")
    site: SiteKey
    if chosen in views.SITE_LABELS:
        site = chosen
    else:
        searches = await context.repo.searches.all()
        used = [s.site for s in searches] or ["nl"]
        site = max(set(used), key=used.count)
    result = await context.client.diagnose(site)
    words = _diagnosis_words(result, lang)
    if not (result.reachable and result.search_ok):
        return core.refuse(words, status_code=502)
    return core.answer(words, site=site)
