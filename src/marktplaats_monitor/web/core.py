"""What every dashboard page shares: the running app's parts, templates, and the shell.

`WebContext` holds the things the routes need (settings, the repository, the Vinted
client for previews) and lives on `app.state`. It is a plain record, not a container:
the app factory fills it once and nothing registers itself into it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import httpx
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from marktplaats_monitor import __version__, control, network
from marktplaats_monitor.config import Settings, in_container
from marktplaats_monitor.db.repo import Repo
from marktplaats_monitor.engine import awake, health, updates
from marktplaats_monitor.engine.self_update import InstallKind, Phase, Updater
from marktplaats_monitor.marktplaats.client import VintedClient
from marktplaats_monitor.marktplaats.taxonomy import Taxonomy
from marktplaats_monitor.web import security, support, views
from marktplaats_monitor.web.preview import PreviewService
from marktplaats_monitor.web.security import LoginThrottle

HERE = Path(__file__).parent
STATIC_DIR = HERE / "static"
SESSION_COOKIE = "marktplaats_monitor_session"
FLASH_COOKIE = "vs_toast"
TROUBLESHOOTING_URL = "https://github.com/jasp-nerd/marktplaats-monitor/blob/main/docs/troubleshooting.md"
SELF_HOSTING_URL = "https://github.com/jasp-nerd/marktplaats-monitor/blob/main/docs/self-hosting.md"


@dataclass
class WebContext:
    settings: Settings
    repo: Repo
    updater: Updater
    taxonomy: Taxonomy | None = None
    client: VintedClient | None = None
    # Which watch kinds this build can run (Watcher.available_kinds).
    watch_kinds: frozenset[str] = frozenset()
    # Set when the app shuts down, so open live streams end instead of holding it up.
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    previews: PreviewService | None = None
    # For test sends and the Telegram bot's name; opened with the app, closed with it.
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


def ctx(request: Request) -> WebContext:
    context: WebContext = request.app.state.ctx
    return context


# --- Templates ---------------------------------------------------------------------

ROUTES = {
    "home": "/",
    "searches": "/searches",
    "search_new": "/searches/new",
    "search_edit": "/searches/{id}/edit",
    "search_detail": "/searches/{id}",
    "watchlist": "/watchlist",
    "alerts": "/alerts",
    "stats": "/stats",
    "settings": "/settings",
    "login": "/login",
    "welcome_1": "/welcome",
    "welcome_2": "/welcome/country",
    "welcome_3": "/welcome/search",
    "welcome_4": "/welcome/alerts",
    "welcome_5": "/welcome/test",
    "welcome_6": "/welcome/ready",
}


def url(name: str, **params: Any) -> str:
    return ROUTES[name].format(**params)


@cache
def _digest(path: str) -> str:
    return hashlib.sha256((STATIC_DIR / path).read_bytes()).hexdigest()[:10]


def static(path: str) -> str:
    """A static file's address with its content hash, so a new release is never stale."""
    return f"/static/{path}?v={_digest(path)}"


TEMPLATES = Jinja2Templates(directory=str(HERE / "templates"))
TEMPLATES.env.trim_blocks = True
TEMPLATES.env.lstrip_blocks = True
TEMPLATES.env.globals.update(url=url, static=static, money=views.money, support_links=support.links)
TEMPLATES.env.filters["tojson_attr"] = json.dumps


async def timezone(context: WebContext) -> ZoneInfo:
    prefs = await context.repo.app_settings(default_timezone=context.settings.timezone)
    return ZoneInfo(prefs.timezone)


async def needs_timezone(context: WebContext) -> bool:
    """Whether to ask the browser for its time zone: none was set and none could be read.

    Only then, so a zone someone picked, or set with TZ, is never replaced by a guess.
    """
    settings = context.settings
    if settings.timezone != "UTC" or "timezone" in settings.model_fields_set:
        return False
    return await context.repo.get_state_value("timezone") is None


# Most refusals from Vinted lift within this long; past it the banner says how long instead.
_BLOCK_USUALLY_LIFTS_S = 3600


async def shell(context: WebContext, snapshot: health.Snapshot | None = None) -> dict[str, Any]:
    """What the frame around every page shows: counts, banners, the next-check ring."""
    snapshot = snapshot or await health.snapshot(context.repo)
    prefs = await context.repo.app_settings(default_timezone=context.settings.timezone)
    queries = {query.id: query for query in await context.repo.list_queries()}
    states = {state.query_id: state for state in await context.repo.all_states()}
    now = int(time.time())
    active = [search for search in snapshot.searches if not search.paused]

    waits = []
    for search in active:
        state, query = states.get(search.query_id), queries.get(search.query_id)
        if state and query and state.last_polled_at:
            waits.append(max(state.last_polled_at + query.poll_interval_s - now, 0))
    next_check = min(waits) if waits else None
    interval = min((queries[s.query_id].poll_interval_s for s in active), default=60)

    refused = [search for search in active if search.last_status == "http_403"]
    blocked = None
    if refused:
        sites = sorted({f"vinted.{search.tld}" for search in refused})
        # Since the last good check of any of them: the banner said "clears up within an
        # hour" an hour and a half in, which reads as a promise broken.
        last_good = max((search.last_success_at or 0 for search in refused), default=0)
        blocked = {
            "site": ", ".join(sites),
            "searches": len(refused),
            "for": views.duration(now - last_good) if last_good else None,
            "long": bool(last_good) and now - last_good >= _BLOCK_USUALLY_LIFTS_S,
        }

    # Installing updates by itself means checking for them too, whatever the other switch says.
    checking = prefs.update_check or prefs.auto_update
    update = update_offer(context.updater, prefs.latest_version if checking else None)
    access = await security.access(context.settings, context.repo)

    return {
        "version": __version__,
        "searches_active": len(active),
        "searches_total": len(snapshot.searches),
        "next_check_s": next_check,
        "tick": round(1 - (next_check or 0) / interval, 3) if next_check is not None else 1,
        "alive": snapshot.alive,
        "blocked": blocked,
        "new_version": update,
        "theme": prefs.theme,
        "deal_badges": prefs.deal_badges,
        "auth": access.password,
        "exposed": context.settings.web_enabled and access.exposed_without_password,
        "new_count": 0,
        "troubleshooting": TROUBLESHOOTING_URL,
        "guess_timezone": await needs_timezone(context),
    }


# A container may have come from a NAS app store rather than a compose file, and the app
# cannot tell which, so the update hint names both.
_DOCKER_HINT = (
    "Installed from a NAS app store? Update the app there. Started with docker compose? "
    "In the folder with its docker-compose.yml, run:"
)


def update_offer(updater: Updater, latest: str | None) -> dict[str, Any] | None:
    """What the update banner and the settings page offer, or None for nothing to say.

    An update under way is shown even with the check switched off, since someone started it.
    """
    busy = updater.phase is not Phase.IDLE
    if not busy and not updates.is_newer(latest):
        return None
    version = updater.target if busy and updater.target else latest
    assert version is not None  # is_newer(None) is False
    install = updater.install
    return {
        "version": version,
        "notes": updates.release_notes_url(version),
        "can_upgrade": install.can_upgrade,
        "restarts": install.restarts_itself,
        "command": install.manual_command,
        "hint": _DOCKER_HINT if install.kind is InstallKind.DOCKER else install.manual_hint,
        "status": updater.status(),
    }


async def render(
    request: Request,
    template: str,
    page: dict[str, Any],
    *,
    status_code: int = 200,
    snapshot: health.Snapshot | None = None,
) -> HTMLResponse:
    context = ctx(request)
    # A confirmation from the change that redirected here, shown once.
    raw_flash = request.cookies.get(FLASH_COOKIE)
    flash = unquote(raw_flash) if raw_flash else None
    response = TEMPLATES.TemplateResponse(
        request,
        template,
        {"app": await shell(context, snapshot), "flash": flash, **page},
        status_code=status_code,
    )
    if raw_flash:
        response.delete_cookie(FLASH_COOKIE)
    return response


def redirect(target: str, flash: str | None = None) -> RedirectResponse:
    """Redirect after a change, carrying a confirmation the next page shows once."""
    response = RedirectResponse(target, status_code=303)
    if flash:
        # Cookie values are Latin-1 on the wire, and names carry euro signs and emoji.
        response.set_cookie(
            FLASH_COOKIE, quote(flash, safe=""), max_age=30, samesite="lax", httponly=True
        )
    return response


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
    """The two choices about this computer that the installers used to ask in the
    terminal: starting at login, and keeping a Mac awake. None hides a switch where it
    doesn't apply (no installer service, not a Mac, a container)."""
    settings = context.settings
    login = await asyncio.to_thread(control.starts_at_login, settings)
    keep_awake = None
    if awake.available() and not in_container():
        keep_awake = await awake.wanted(context.repo, settings)
    return {
        "login": login,
        "login_word": "sign in" if sys.platform == "win32" else "log in",
        "keep_awake": keep_awake,
    }
