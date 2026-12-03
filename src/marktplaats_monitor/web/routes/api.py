"""What browsers and other programs ask for outside the pages: the app manifest, the
service worker and its offline page, the icon and the health checks.

/healthz is for container health checks and `marktplaats-monitor open` (which tells this
app apart from another program on the port by `app`); /api/health is the full picture for
a script or an AI agent looking after the app.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from marktplaats_monitor import __version__, control
from marktplaats_monitor.engine import health
from marktplaats_monitor.engine.update import releases
from marktplaats_monitor.i18n import t
from marktplaats_monitor.web import core
from marktplaats_monitor.web.templating import static

router = APIRouter()


@router.get("/healthz")
async def healthz(request: Request) -> JSONResponse:
    alive = await health.is_alive(core.ctx(request).repo)
    return JSONResponse(
        {"alive": alive, "app": "marktplaats-monitor", "version": __version__},
        status_code=200 if alive else 503,
    )


@router.get("/api/health")
async def api_health(request: Request) -> JSONResponse:
    context = core.ctx(request)
    snapshot = await health.snapshot(context.repo)
    versions = await releases.update_facts(context.repo, context.updater.install)
    return JSONResponse({**snapshot.as_dict(), **versions})


@router.get("/manifest.webmanifest")
async def manifest(request: Request) -> JSONResponse:
    lang = await core.language(request)
    body: dict[str, Any] = {
        "id": "/",
        "name": "marktplaats-monitor",
        "short_name": "marktplaats-monitor",
        "description": t("web.app.manifest_description", lang),
        "lang": lang,
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#fbfbfa",
        "theme_color": "#116db4",
        "icons": [
            {"src": static("img/icons/icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": static("img/icons/icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {
                "src": static("img/icons/icon-maskable-512.png"),
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
        # Right-click on the Dock or taskbar icon, or a long press on a phone.
        "shortcuts": [
            {"name": t("web.nav.home", lang), "url": core.url("home")},
            {"name": t("web.nav.searches", lang), "url": core.url("searches")},
            {"name": t("web.nav.watchlist", lang), "url": core.url("watchlist")},
            {"name": t("web.nav.alerts", lang), "url": core.url("alerts")},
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
    lang = await core.language(request)
    page = core.TEMPLATES.get_template("offline.html").render(
        lang=lang, how_to_start=control.how_to_start(core.ctx(request).settings, lang)
    )
    return Response(page, media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/favicon.ico")
def favicon() -> Response:
    return Response(
        (core.STATIC_DIR / "img/icons/favicon.ico").read_bytes(),
        media_type="image/x-icon",
        headers={"Cache-Control": "public, max-age=86400"},
    )
