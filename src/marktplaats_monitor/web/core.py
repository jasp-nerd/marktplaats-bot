"""What every dashboard page shares: the running app's parts, the page frame, and replies.

`WebContext` holds what the routes need (settings, the repository, the Marktplaats client
for previews, the AI hub) and lives on `app.state`. It is a plain record, not a container:
the app factory fills it once and nothing registers itself into it.
"""

from __future__ import annotations

import asyncio
import secrets
import sys
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import httpx
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from marktplaats_monitor import __version__, control, network
from marktplaats_monitor.ai.hub import AiHub
from marktplaats_monitor.ai.openrouter_oauth import PendingAuth
from marktplaats_monitor.config import Settings, in_container
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.settings import AppSettings
from marktplaats_monitor.engine import awake, health
from marktplaats_monitor.engine.update import releases
from marktplaats_monitor.engine.update.detect import InstallKind
from marktplaats_monitor.engine.update.runner import Phase, Updater
from marktplaats_monitor.i18n import Language
from marktplaats_monitor.marktplaats.client import MarktplaatsClient
from marktplaats_monitor.web import i18n, security, support, views
from marktplaats_monitor.web.security import LoginThrottle
from marktplaats_monitor.web.templating import STATIC_DIR, TEMPLATES, url

__all__ = ["STATIC_DIR", "TEMPLATES", "url"]

SESSION_COOKIE = "marktplaats_monitor_session"
FLASH_COOKIE = "mm_flash"
# Ties a browser to its setup wizard's answers, which stay on the server (`drafts`).
DRAFT_COOKIE = "mm_setup"
TROUBLESHOOTING_URL = (
    "https://github.com/jasp-nerd/marktplaats-monitor/blob/main/docs/troubleshooting.md"
)

# Refusals from Marktplaats usually lift within this long; past it the banner says how long.
_BLOCK_USUALLY_LIFTS_S = 3600
_REFUSALS = frozenset({"blocked", "rate_limited"})


@dataclass
class WebContext:
    settings: Settings
    repo: Repo
    updater: Updater
    # For previews, pasted links and the category filters; None in a dashboard on its own.
    client: MarktplaatsClient | None = None
    ai: AiHub | None = None
    # Set after any search is added, changed, paused or deleted, so the scheduler picks it
    # up within a moment instead of at its next look.
    searches_changed: asyncio.Event = field(default_factory=asyncio.Event)
    # Set when the app shuts down, so open live streams end instead of holding it up.
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    # For test sends, Telegram lookups and the AI's sign-in; opened with the app.
    http: httpx.AsyncClient | None = None
    # Each token's bot @name, as Telegram told us, or None when it couldn't say.
    bot_names: dict[str, str | None] = field(default_factory=dict)
    # Tokens Telegram said are not valid: the bot cannot run on them, so nothing pairs.
    rejected_tokens: set[str] = field(default_factory=set)
    # Set when the bot's token changes, for the running app to restart the bot on it.
    telegram_token_changed: asyncio.Event = field(default_factory=asyncio.Event)
    login_throttle: LoginThrottle = field(default_factory=LoginThrottle)
    # Set when phone access changes, for the server to listen on the new address.
    rebind: asyncio.Event = field(default_factory=asyncio.Event)
    # Where the server listens right now (None while it moves), and why the last move
    # failed, if it did.
    listening_on: str | None = None
    listen_error: str | None = None
    # OpenRouter sign-ins under way, by their `state`. The verifier never leaves the server.
    oauth: dict[str, PendingAuth] = field(default_factory=dict)
    # The setup wizard's answers per browser (DRAFT_COOKIE), so no webhook address or
    # password travels through hidden fields from page to page.
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Live previews, spaced out so typing in the editor cannot flood Marktplaats.
    previews: Any = None


def ctx(request: Request) -> WebContext:
    context: WebContext = request.app.state.ctx
    return context


TEMPLATES.env.globals.update(support_links=support.links)


def searches_changed(context: WebContext) -> None:
    """Tell the scheduler a search was added, edited, paused or deleted."""
    context.searches_changed.set()


async def prefs(context: WebContext) -> AppSettings:
    return await context.repo.settings.get()


async def language(request: Request) -> Language:
    """The page's language: the saved choice, else ?lang=, else what the browser asks for."""
    saved = (await ctx(request).repo.settings.get()).language
    return i18n.for_request(request, saved)


async def zone(context: WebContext) -> ZoneInfo:
    chosen = (await context.repo.settings.get()).timezone
    return ZoneInfo(chosen or context.settings.timezone)


async def needs_timezone(context: WebContext) -> bool:
    """Ask the browser for its time zone only when none was chosen or could be read.

    So a zone someone picked, or set with TZ, is never replaced by a guess.
    """
    settings = context.settings
    if settings.timezone != "UTC" or "timezone" in settings.model_fields_set:
        return False
    return (await context.repo.settings.get()).timezone is None


def draft(request: Request) -> dict[str, Any]:
    """This browser's setup answers so far (empty before the first step is saved)."""
    key = request.cookies.get(DRAFT_COOKIE)
    return ctx(request).drafts.get(key, {}) if key else {}


def keep_draft(request: Request, response: Response, values: dict[str, Any]) -> None:
    """Remember setup answers for this browser, on the server."""
    context = ctx(request)
    key = request.cookies.get(DRAFT_COOKIE)
    if not key or key not in context.drafts:
        key = secrets.token_urlsafe(18)
        response.set_cookie(DRAFT_COOKIE, key, httponly=True, samesite="lax", max_age=86_400)
    context.drafts[key] = {**context.drafts.get(key, {}), **values}


def drop_draft(request: Request) -> None:
    key = request.cookies.get(DRAFT_COOKIE)
    if key:
        ctx(request).drafts.pop(key, None)


async def shell(
    context: WebContext, lang: Language, snapshot: health.Snapshot | None = None
) -> dict[str, Any]:
    """What the frame around every page shows: counts, banners, the ring around Rein."""
    snapshot = snapshot or await health.snapshot(context.repo)
    settings = await context.repo.settings.get()
    now = snapshot.generated_at
    active = [h for h in snapshot.searches if not h.search.paused]

    waits = [
        max(int(h.state.last_check_at + h.interval_s) - now, 0)
        for h in active
        if h.state.last_check_at is not None
    ]
    next_check = min(waits) if waits else None
    interval = min((h.interval_s for h in active), default=60.0)

    refused = [h for h in active if h.state.last_error_kind in _REFUSALS]
    blocked = None
    if refused:
        last_good = max((h.state.last_success_at or 0 for h in refused), default=0)
        blocked = {
            "site": ", ".join(sorted({views.site_label(h.search.site) for h in refused})),
            "searches": len(refused),
            "for": views.duration(now - last_good, lang) if last_good else None,
            "long": bool(last_good) and now - last_good >= _BLOCK_USUALLY_LIFTS_S,
        }

    # Installing updates by itself means checking for them too, whatever the other switch says.
    checking = settings.update_check or settings.auto_update
    latest = await releases.latest_version(context.repo) if checking else None
    access = await security.access(context.settings, context.repo)
    return {
        "version": __version__,
        "searches_active": len(active),
        "searches_total": len(snapshot.searches),
        "next_check_s": next_check,
        "tick": round(1 - min(next_check / interval, 1), 3) if next_check is not None else 1,
        "alive": snapshot.alive,
        "blocked": blocked,
        "new_version": update_offer(context.updater, latest),
        "theme": settings.theme,
        "deal_badges": settings.deal_badges,
        "auth": access.password,
        "exposed": context.settings.web_enabled and access.exposed_without_password,
        "guess_timezone": await needs_timezone(context),
    }


def update_offer(updater: Updater, latest: str | None) -> dict[str, Any] | None:
    """What the update banner and the settings page offer, or None for nothing to say.

    An update under way is shown even with the check switched off, since someone started it.
    """
    busy = updater.phase is not Phase.IDLE
    if not busy and not releases.is_newer(latest):
        return None
    version = updater.target if busy and updater.target else latest
    if version is None:
        return None
    install = updater.install
    return {
        "version": version,
        "notes": releases.release_notes_url(version),
        "can_upgrade": install.can_upgrade,
        "restarts": install.restarts_itself,
        "command": install.manual_command,
        "hint": _DOCKER_HINT if install.kind is InstallKind.DOCKER else install.manual_hint,
        "status": updater.status(),
    }


# A container may come from a NAS app store rather than a compose file, and the app cannot
# tell which, so the hint names both.
_DOCKER_HINT = (
    "Uit de app-winkel van je NAS? Werk hem daar bij. Gestart met docker compose? "
    "Voer in de map met docker-compose.yml uit:"
)


async def render(
    request: Request,
    template: str,
    page: dict[str, Any],
    *,
    status_code: int = 200,
    snapshot: health.Snapshot | None = None,
) -> HTMLResponse:
    """A page inside the app frame, in the reader's language."""
    context = ctx(request)
    lang = await language(request)
    # A confirmation from the change that redirected here, shown once.
    raw_flash = request.cookies.get(FLASH_COOKIE)
    values: dict[str, Any] = {
        "app": await shell(context, lang, snapshot),
        "flash": unquote(raw_flash) if raw_flash else None,
        "lang": lang,
        "nav": None,
        "q": None,
        "ai_on": context.ai is not None and context.ai.service is not None,
        **page,
    }
    response = TEMPLATES.TemplateResponse(request, template, values, status_code=status_code)
    if raw_flash:
        response.delete_cookie(FLASH_COOKIE)
    return response


async def render_bare(
    request: Request, template: str, page: dict[str, Any], *, status_code: int = 200
) -> HTMLResponse:
    """A page outside the app frame (setup, sign in), still in the reader's language."""
    values = {"lang": await language(request), "app": None, "flash": None, **page}
    return TEMPLATES.TemplateResponse(request, template, values, status_code=status_code)


def redirect(target: str, flash: str | None = None) -> RedirectResponse:
    """Redirect after a change, carrying a confirmation the next page shows once."""
    response = RedirectResponse(target, status_code=303)
    if flash:
        # Cookie values are Latin-1 on the wire, and names carry euro signs.
        response.set_cookie(
            FLASH_COOKIE, quote(flash, safe=""), max_age=30, samesite="lax", httponly=True
        )
    return response


def answer(message: str | None = None, **extra: Any) -> JSONResponse:
    """The JSON reply of a change the page script made: {ok, message, ...}."""
    return JSONResponse({"ok": True, "message": message, **extra})


def refuse(message: str, *, field: str | None = None, status_code: int = 400) -> JSONResponse:
    """A change that could not be made, in words for the person, naming the field if any."""
    body: dict[str, Any] = {"ok": False, "message": message}
    if field:
        body["errors"] = {field: message}
    return JSONResponse(body, status_code=status_code)


def phone_addresses(settings: Settings, access: security.Access) -> list[str]:
    """The addresses a phone on the same network can open the dashboard at.

    Only this computer can while it listens on loopback, so there is nothing to offer.
    Inside a container the machine's own address is not visible, so only a configured
    public URL is trusted there.
    """
    if settings.web_public_url:
        return [settings.web_public_url.rstrip("/")]
    if access.loopback or access.container:
        return []
    return [f"http://{address}:{settings.web_port}" for address in network.lan_addresses()]


async def machine_switches(context: WebContext) -> dict[str, Any]:
    """Starting at login and keeping a Mac awake. None hides a switch where it doesn't
    apply (no installer service, not a Mac, a container)."""
    settings = context.settings
    login = await asyncio.to_thread(control.starts_at_login, settings)
    keep_awake = None
    if awake.available() and not in_container():
        keep_awake = await awake.wanted(context.repo, settings)
    return {"login": login, "keep_awake": keep_awake, "windows": sys.platform == "win32"}


def now() -> int:
    return int(time.time())
