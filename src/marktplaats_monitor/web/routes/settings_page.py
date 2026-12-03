"""Settings: preferences that save as you change them, and the honest status of the rest.

Every simple choice posts one field to POST /settings as it changes (data-autosave in
ui/forms.js: switches send "on" or "off") and gets {ok, message} back. The password and
phone access are changed here too (routes/access.py), the AI connection in routes/ai.py.
What is fixed by the environment, the request budget among it, is shown read-only with
the variable that sets it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import Response

from marktplaats_monitor import __version__, control, instance, validation
from marktplaats_monitor.config import in_container
from marktplaats_monitor.db.models import Market
from marktplaats_monitor.engine import awake
from marktplaats_monitor.engine.update import releases
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.telemetry import service as telemetry
from marktplaats_monitor.web import ai_forms, core, payload, security

router = APIRouter()

COMMON_ZONES = (
    "Europe/Amsterdam",
    "Europe/Brussels",
    "Europe/Paris",
    "Europe/Berlin",
    "Europe/Luxembourg",
    "Europe/London",
    "Europe/Dublin",
    "Europe/Madrid",
    "Europe/Lisbon",
    "Europe/Rome",
    "Europe/Vienna",
    "Europe/Warsaw",
    "Europe/Stockholm",
    "Europe/Helsinki",
    "Europe/Athens",
    "America/New_York",
    "UTC",
)
_MARKET_LABELS: dict[Market, str] = {"nl": "marktplaats.nl", "be": "2dehands.be / 2ememain.be"}
_BUDGET_VAR = "MARKTPLAATS_MONITOR_MAX_REQUESTS_PER_S"
_TELEMETRY_VAR = "MARKTPLAATS_MONITOR_TELEMETRY"


def _day_month(timestamp: int, zone: ZoneInfo, lang: Language) -> str:
    moment = datetime.fromtimestamp(timestamp, zone)
    return f"{moment.day} {t(f'web.month.{moment.month}', lang)} {moment.year}"


async def _ai_budget(context: core.WebContext, lang: Language) -> tuple[int | None, str | None]:
    """The AI's daily limit in cents (of a dollar, as the providers bill) and today's spend."""
    hub = context.ai
    if hub is None:
        return None, None
    cfg = await hub.config()
    limit = cfg.daily_budget_usd if cfg is not None else None
    spent = None
    if hub.service is not None:
        dollars = await hub.service.budget.spent_today()
        spent = t("web.settings.ai_spent", lang, amount=f"$ {dollars:.2f}")
    return (round(limit * 100) if limit is not None else None), spent


@router.get("/settings")
async def settings_page(request: Request) -> Response:
    context = core.ctx(request)
    repo, settings = context.repo, context.settings
    lang = await core.language(request)
    zone = await core.zone(context)
    prefs = await core.prefs(context)
    timezone = prefs.timezone or settings.timezone
    zones = list(COMMON_ZONES)
    if timezone not in zones:
        zones.insert(0, timezone)
    telemetry_from_env = telemetry.from_environment(settings)
    locked = {"request_budget": _BUDGET_VAR}
    if telemetry_from_env:
        locked["telemetry"] = _TELEMETRY_VAR
    budget_cents, spent_today = await _ai_budget(context, lang)
    access = await security.access(settings, repo)
    checking = prefs.update_check or prefs.auto_update
    latest = await releases.latest_version(repo) if checking else None
    return await core.render(
        request,
        "settings.html",
        {
            "nav": "settings",
            "prefs": {
                "language": prefs.language or lang,
                "theme": prefs.theme,
                "timezone": timezone,
                "deal_badges": prefs.deal_badges,
                "update_check": prefs.update_check,
                "auto_update": prefs.auto_update,
                "telemetry": await telemetry.switched_on(settings, repo),
                "healthcheck_url": prefs.healthcheck_url,
                "request_budget": f"{settings.max_requests_per_s:g}",
                "ai_daily_budget_cents": budget_cents,
            },
            "locked": locked,
            "timezones": zones,
            **await ai_forms.providers(context, next_url="/settings#ai"),
            "ai_spent_today": spent_today,
            "access": {
                "password": access.password,
                "phone": not access.loopback,
                "container": access.container,
                "from_env": access.password_from_env,
                "host_from_env": access.host_from_env,
            },
            "phone": core.phone_addresses(settings, access),
            "listen_error": context.listen_error,
            "password_min": security.MIN_PASSWORD_LENGTH,
            "suggested_password": security.suggest_password(),
            "machine": await core.machine_switches(context),
            "update": core.update_offer(context.updater, latest, lang),
            "can_auto_update": context.updater.install.can_update_automatically,
            "version": __version__,
            "blocked": [
                {
                    "seller_id": b.seller_id,
                    "market": b.market,
                    "name": b.name or t("web.watch.seller_n", lang, id=b.seller_id),
                    "site_label": _MARKET_LABELS[b.market],
                    "since": _day_month(b.created_at, zone, lang),
                }
                for b in await repo.sellers.all()
            ],
            "data_dir": str(settings.db_path.resolve().parent),
            "can_stop": not in_container(),
        },
    )


def _switch(value: str) -> bool:
    """A switch as ui/forms.js sends it ("on"/"off"), or as a script might ("1", "true")."""
    return value.lower() in {"on", "1", "true", "yes"}


def _with_scheme(url: str) -> str:
    """A pasted address without http(s):// in front gets https://."""
    if url and not url.startswith(("http://", "https://")):
        return f"https://{url}"
    return url


async def _set_machine(context: core.WebContext, key: str, *, on: bool, lang: Language) -> None:
    """Starting at login, or keeping the Mac awake: the installers' old questions."""
    if key == "keep_awake":
        await awake.set_wanted(context.repo, on)
        return
    try:
        await asyncio.to_thread(control.set_starts_at_login, context.settings, on)
    except control.ControlError as exc:
        raise validation.InvalidInputError(key, t("web.settings.login_failed", lang)) from exc


_BAD_VALUE = {
    "timezone": "web.settings.timezone_bad",
    "healthcheck_url": "web.settings.healthcheck_bad",
}


async def _update(context: core.WebContext, key: str, value: object, lang: Language) -> None:
    """One dashboard preference. Its own checks speak English, so a refusal is reworded."""
    try:
        await context.repo.settings.update(**{key: value})
    except validation.InvalidInputError as exc:
        message = t(_BAD_VALUE.get(key, "web.settings.bad_value"), lang)
        raise validation.InvalidInputError(key, message) from exc


# Preferences that need nothing but the database: a choice as sent, or a switch.
_CHOICES = frozenset({"language", "theme", "timezone"})
_SWITCHES = frozenset({"deal_badges", "update_check"})


async def _timezone_guess(context: core.WebContext, value: str, lang: Language) -> None:
    """The browser's own zone, sent once by ui/shell.js when none could be read here: never
    in place of one that was chosen or set."""
    if await core.needs_timezone(context):
        await _update(context, "timezone", value, lang)


async def _auto_update(context: core.WebContext, value: str, lang: Language) -> None:
    on = _switch(value)
    if on and not context.updater.install.can_update_automatically:
        message = t("web.settings.auto_update_cannot", lang)
        raise validation.InvalidInputError("auto_update", message)
    await _update(context, "auto_update", on, lang)


async def _healthcheck(context: core.WebContext, value: str, lang: Language) -> None:
    await _update(context, "healthcheck_url", _with_scheme(value.strip()) or None, lang)


async def _telemetry(context: core.WebContext, value: str, lang: Language) -> None:
    if telemetry.from_environment(context.settings):
        message = t("web.settings.locked", lang, var=_TELEMETRY_VAR)
        raise validation.InvalidInputError("telemetry", message)
    await telemetry.set_switch(context.repo, _switch(value))


async def _login(context: core.WebContext, value: str, lang: Language) -> None:
    await _set_machine(context, "start_at_login", on=_switch(value), lang=lang)


async def _awake(context: core.WebContext, value: str, lang: Language) -> None:
    await _set_machine(context, "keep_awake", on=_switch(value), lang=lang)


async def _request_budget(context: core.WebContext, value: str, lang: Language) -> None:
    del context, value
    message = t("web.settings.locked", lang, var=_BUDGET_VAR)
    raise validation.InvalidInputError("request_budget", message)


_Saver = Callable[[core.WebContext, str, Language], Awaitable[None]]


async def _save(context: core.WebContext, key: str, value: str, lang: Language) -> None:
    """Save one preference. Raises InvalidInputError, in the reader's words."""
    if key in _CHOICES or key in _SWITCHES:
        await _update(context, key, value if key in _CHOICES else _switch(value), lang)
        return
    saver = _SAVERS.get(key)
    if saver is None:
        raise validation.InvalidInputError(key, t("web.settings.unknown", lang))
    await saver(context, value, lang)


async def _save_ai_budget(context: core.WebContext, value: str, lang: Language) -> None:
    hub = context.ai
    cfg = await hub.config() if hub is not None else None
    if hub is None or cfg is None:
        raise validation.InvalidInputError("ai_daily_budget", t("web.settings.ai_first", lang))
    try:
        cents = validation.parse_price_cents(value, field="ai_daily_budget")
    except validation.InvalidInputError as exc:
        message = t("web.settings.ai_budget_bad", lang)
        raise validation.InvalidInputError("ai_daily_budget", message) from exc
    budget = cents / 100 if cents is not None else None
    await hub.save(cfg.model_copy(update={"daily_budget_usd": budget}), preset=hub.preset)


_SAVERS: dict[str, _Saver] = {
    "timezone_guess": _timezone_guess,
    "auto_update": _auto_update,
    "healthcheck_url": _healthcheck,
    "telemetry": _telemetry,
    "start_at_login": _login,
    "keep_awake": _awake,
    "ai_daily_budget": _save_ai_budget,
    "request_budget": _request_budget,
}


@router.post("/settings")
async def save_setting(request: Request) -> Response:
    """Save one preference: the page sends each change as it happens, one field a post."""
    context = core.ctx(request)
    lang = await core.language(request)
    fields = await payload.fields(request)
    if len(fields) != 1:
        return core.refuse(t("web.settings.unknown", lang))
    key, value = next(iter(fields.items()))
    try:
        await _save(context, key, value, lang)
    except validation.InvalidInputError as exc:
        return core.refuse(exc.message, field=key)
    return core.answer(t("web.common.saved", lang))


@router.post("/settings/stop")
async def stop_app(request: Request) -> Response:
    """Settings, Stop marktplaats-monitor: the app notices within a second and shuts down
    cleanly, and stays stopped, even at the next login, until it is opened again."""
    settings = core.ctx(request).settings
    lang = await core.language(request)
    if in_container():
        return core.redirect("/settings#about", t("web.settings.stop_docker", lang))
    instance.mark_stopped(settings)
    return await core.render_bare(
        request, "stopped.html", {"how_to_start": control.how_to_start(settings, lang)}
    )


@router.post("/sellers/{market}/{seller_id}/unblock")
async def unblock(request: Request, market: Market, seller_id: int) -> Response:
    await core.ctx(request).repo.sellers.unblock(market, seller_id)
    lang = await core.language(request)
    return core.redirect("/settings#data", t("web.settings.unblocked", lang))
