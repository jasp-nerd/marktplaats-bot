"""Settings: preferences that save as you change them, and the honest status of the rest.

The password and phone access are changed here too (routes/access.py). What is left in
the environment (how long finds are kept, ports, logging) is listed read-only under
Advanced with where each value came from, so nothing that shapes the app is hidden.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from marktplaats_monitor import control, instance
from marktplaats_monitor.config import DASHBOARD_MANAGED, Settings, in_container
from marktplaats_monitor.db.repo import Repo
from marktplaats_monitor.engine import awake, health, self_update
from marktplaats_monitor.engine.validation import InvalidInputError
from marktplaats_monitor.telemetry import service as telemetry
from marktplaats_monitor.web import core, security, views
from marktplaats_monitor.web.routes.searches import bookmarklet

router = APIRouter()

_COMMON_ZONES = (
    "Europe/Amsterdam",
    "Europe/Brussels",
    "Europe/Paris",
    "Europe/Berlin",
    "Europe/Madrid",
    "Europe/Rome",
    "Europe/London",
    "Europe/Dublin",
    "Europe/Lisbon",
    "Europe/Warsaw",
    "Europe/Prague",
    "Europe/Vienna",
    "Europe/Stockholm",
    "Europe/Helsinki",
    "Europe/Athens",
    "America/New_York",
    "UTC",
)


@router.get("/settings")
async def settings_page(request: Request) -> Response:
    context = core.ctx(request)
    repo = context.repo
    prefs = await repo.app_settings(default_timezone=context.settings.timezone)
    tz = ZoneInfo(prefs.timezone)
    snapshot = await health.snapshot(repo)
    now = int(time.time())
    queries = await repo.list_queries()
    sites: dict[str, dict[str, Any]] = {}
    for search in snapshot.searches:
        if search.paused:
            continue
        site = sites.setdefault(
            search.tld, {"tld": search.tld, "ok": True, "last": None, "same_results": 0}
        )
        if search.last_status == "http_403":
            site["ok"] = False
        # The watchdog's "same results lately": Vinted answers, one search just isn't moving.
        if search.checks_without_new_listings >= context.settings.watchdog_stale_cycles:
            site["same_results"] += 1
        if search.last_success_at:
            site["last"] = max(site["last"] or 0, search.last_success_at)
    totals = await repo.totals(tz)
    base = context.settings.web_public_url or str(request.base_url).rstrip("/")
    zones = list(_COMMON_ZONES)
    if prefs.timezone not in zones:
        zones.insert(0, prefs.timezone)
    blocked = await repo.list_blocked_sellers()
    last_update = await self_update.last_outcome(repo)
    access = await security.access(context.settings, repo)
    return await core.render(
        request,
        "settings.html",
        {
            "nav": "settings",
            "prefs": prefs,
            "zones": zones,
            "all_zones": sorted(available_timezones()),
            "local_time": datetime.now(tz).strftime("%H:%M"),
            "sites": [
                {
                    **site,
                    "name": f"vinted.{site['tld']}",
                    "last": views.ago(now - site["last"]) if site["last"] else "not yet",
                }
                for site in sites.values()
            ],
            "main_tld": queries[0].tld
            if queries
            else views.guess_tld(request.headers.get("accept-language")),
            "can_diagnose": context.client is not None,
            "finds": totals.listings_found,
            "blocked": [
                {
                    "id": b.seller_id,
                    "login": b.login or f"Seller {b.seller_id}",
                    "tld": f"vinted.{b.tld}" if b.tld else "",
                    "reason": b.reason,
                    "when": views.day_month(datetime.fromtimestamp(b.created_at, tz)),
                }
                for b in blocked
            ],
            "db_path": str(context.settings.db_path.resolve().parent),
            "retention": context.settings.item_retention_days,
            "access": access,
            "phone": core.phone_addresses(context.settings, access),
            "listen_error": context.listen_error,
            # A ready-made password to paste, so nobody has to invent one on the spot.
            "suggested_password": security.suggest_password(),
            "bookmarklet": bookmarklet(base),
            "self_hosting": core.SELF_HOSTING_URL,
            "install": context.updater.install,
            "update_last": last_update,
            "update_last_when": _when(last_update, tz),
            "environment": environment_settings(context.settings),
            "can_stop": not in_container(),
            "machine": await core.machine_switches(context),
            "how_to_start": control.how_to_start(context.settings),
            "telemetry": {
                "on": await telemetry.switched_on(context.settings, repo),
                "from_env": telemetry.from_environment(context.settings),
            },
        },
        snapshot=snapshot,
    )


_SOURCES = {
    "environment": "From the environment",
    "TZ": "From TZ",
    "env file": "From the .env file",
    "system": "This computer's time zone",
    "default": "Default",
}


def environment_settings(settings: Settings) -> list[dict[str, str]]:
    """Every setting the dashboard has no control for, with its value and where it's from.

    Read-only on purpose: these shape the process (where the database is, ports, logging)
    and take effect at a restart, so a switch here would promise more than it can do.
    The rest (the password, phone access, the Telegram bot) have controls of their own.
    """
    rows = []
    for name, field in Settings.model_fields.items():
        if name in DASHBOARD_MANAGED:
            continue
        rows.append(
            {
                "name": f"MARKTPLAATS_MONITOR_{name.upper()}",
                "value": _shown(getattr(settings, name)),
                "source": _SOURCES[settings.source(name)],
                "about": field.description or "",
            }
        )
    return rows


def _shown(value: object) -> str:
    if value is None:
        return "not set"
    if isinstance(value, bool):
        return "on" if value else "off"
    return str(value)


def _when(outcome: self_update.Outcome | None, tz: ZoneInfo) -> str | None:
    if outcome is None or not outcome.at:
        return None
    moment = datetime.fromtimestamp(outcome.at, tz)
    return f"{views.day_month(moment)}, {moment:%H:%M}"


# On-off preferences that need nothing but the database.
_SWITCHES: dict[str, Callable[[Repo, bool], Awaitable[None]]] = {
    "update_check": Repo.set_update_check,
    "deal_badges": Repo.set_deal_badges,
    "telemetry": telemetry.set_switch,
}


async def _set_machine(context: core.WebContext, key: str, *, on: bool) -> None:
    """Starting at login, or keeping the Mac awake: the installers' old questions."""
    if key == "keep_awake":
        await awake.set_wanted(context.repo, on)
        return
    try:
        await asyncio.to_thread(control.set_starts_at_login, context.settings, on)
    except control.ControlError as exc:
        raise InvalidInputError(key, str(exc)) from exc


def _with_scheme(url: str) -> str:
    """A pasted address without http(s):// in front gets https://."""
    if url and not url.startswith(("http://", "https://")):
        return f"https://{url}"
    return url


async def _set_auto_update(context: core.WebContext, enabled: bool) -> None:
    if enabled and not context.updater.install.can_update_automatically:
        raise InvalidInputError(
            "auto_update",
            "This copy can't update itself unattended. The Updates section says how to update it.",
        )
    await context.repo.set_auto_update(enabled)


@router.post("/settings")
async def save_setting(request: Request) -> Response:
    """Save one preference. The page sends each change as it happens."""
    context = core.ctx(request)
    repo = context.repo
    form = await request.form()
    key = str(form.get("key") or "")
    value = str(form.get("value") or "")
    try:
        match key:
            case "timezone":
                await repo.set_timezone(value)
            case "timezone_guess":
                # Sent once by a browser when the computer's own zone couldn't be read.
                if await core.needs_timezone(core.ctx(request)):
                    await repo.set_timezone(value)
            case "theme":
                await repo.set_theme(value)
            case "update_check" | "deal_badges" | "telemetry":
                await _SWITCHES[key](repo, value == "1")
            case "start_at_login" | "keep_awake":
                await _set_machine(context, key, on=value == "1")
            case "auto_update":
                await _set_auto_update(context, value == "1")
            case "healthcheck_url":
                await repo.set_healthcheck_url(_with_scheme(value.strip()) or None)
            case _:
                return JSONResponse({"ok": False, "error": "Unknown setting."}, status_code=400)
    except InvalidInputError as exc:
        return JSONResponse({"ok": False, "field": key, "error": exc.message}, status_code=400)
    return JSONResponse({"ok": True})


@router.post("/settings/stop")
async def stop_app(request: Request) -> Response:
    """Settings, Stop marktplaats-monitor: the app notices within a second and shuts down cleanly,
    and stays stopped, even at the next login, until it is opened again (instance.py)."""
    settings = core.ctx(request).settings
    if in_container():
        return core.redirect("/settings#general", "In Docker, stop it with: docker compose stop")
    instance.mark_stopped(settings)
    return await core.render(
        request, "stopped.html", {"how_to_start": control.how_to_start(settings)}
    )


@router.post("/settings/blocked/{seller_id}/unblock")
async def unblock(request: Request, seller_id: int) -> Response:
    await core.ctx(request).repo.unblock_seller(seller_id)
    return core.redirect("/settings#blocked", "Unblocked. Their listings can alert you again.")
