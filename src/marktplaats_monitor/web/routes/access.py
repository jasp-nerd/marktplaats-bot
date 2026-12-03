"""Who can open the dashboard: its password, and phone access.

A password is set, changed or removed in Settings, and one switch lets the phone and
other devices on the same network in: the server moves to every network interface inside
the running app (web/server.py), with no restart.

Two rules hold whatever is clicked: other devices are only let in while there is a
password, and the password can only be removed while they are not. The environment
(MARKTPLAATS_MONITOR_WEB_AUTH_TOKEN, MARKTPLAATS_MONITOR_WEB_HOST) still wins, and in a
container the port mapping decides who can connect, so the switch is not offered there.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from marktplaats_monitor import managed, network
from marktplaats_monitor.i18n import Language, t
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.validation import InvalidInputError
from marktplaats_monitor.web import core, payload, security
from marktplaats_monitor.web.routes.auth import sign_in

log = get_logger(__name__)
router = APIRouter()

_BACK = "/settings#access"


async def _current_password_ok(request: Request, typed: str) -> bool:
    """Whether `typed` is the password now, counting a wrong one like a wrong sign-in."""
    context = core.ctx(request)
    address = request.client.host if request.client else "unknown"
    if context.login_throttle.wait_s(address):
        return False
    if await security.password_matches(context.settings, context.repo, typed):
        return True
    context.login_throttle.failed(address)
    return False


def _checked(typed: str, lang: Language) -> str:
    """The new password, or InvalidInputError in the reader's words."""
    try:
        return security.check_new_password(typed)
    except InvalidInputError as exc:
        short = len(typed) < security.MIN_PASSWORD_LENGTH
        key = "web.access.password_short" if short else "web.access.password_long"
        raise InvalidInputError(
            "new_password", t(key, lang, n=security.MIN_PASSWORD_LENGTH)
        ) from exc


async def _set_new_password(
    request: Request, typed: str, response: JSONResponse, lang: Language
) -> None:
    """Store a new password and keep this browser signed in under it."""
    repo = core.ctx(request).repo
    await security.set_password(repo, _checked(typed, lang))
    sign_in(request, response, await security.start_session(repo))


@router.post("/settings/password")
async def set_password(request: Request) -> Response:
    """Set a first password, or change it, which needs the current one."""
    context = core.ctx(request)
    lang = await core.language(request)
    if security.password_from_env(context.settings):
        return core.refuse(t("web.access.from_env", lang), field="new_password")
    fields = await payload.fields(request)
    locked = await security.password_required(context.settings, context.repo)
    if locked and not await _current_password_ok(request, fields.get("current_password", "")):
        message = t("web.access.wrong_current", lang)
        return core.refuse(message, field="current_password", status_code=403)
    response = core.answer(t("web.access.password_saved", lang), next=_BACK)
    try:
        await _set_new_password(request, fields.get("new_password", ""), response, lang)
    except InvalidInputError as exc:
        return core.refuse(exc.message, field=exc.field)
    log.info("web.password_set")
    return response


@router.post("/settings/password/remove")
async def remove_password(request: Request) -> Response:
    context = core.ctx(request)
    lang = await core.language(request)
    field = "remove_password"
    if security.password_from_env(context.settings):
        return core.refuse(t("web.access.from_env", lang), field=field)
    access = await security.access(context.settings, context.repo)
    if not access.loopback and not access.container:
        return core.refuse(t("web.access.keep_while_phone", lang), field=field)
    fields = await payload.fields(request)
    if not await _current_password_ok(request, fields.get(field, "")):
        return core.refuse(t("web.access.wrong_current", lang), field=field, status_code=403)
    await security.set_password(context.repo, None)
    log.info("web.password_removed")
    response = core.answer(t("web.access.password_removed", lang), next=_BACK)
    response.delete_cookie(core.SESSION_COOKIE)
    return response


@router.post("/settings/phone")
async def phone_access(request: Request) -> Response:
    """Let other devices in, or keep the dashboard to this computer.

    Turning it on needs a password: one already set, or a new one in the same request,
    so there is never a moment when the dashboard is open to the network without one.
    """
    context = core.ctx(request)
    lang = await core.language(request)
    access = await security.access(context.settings, context.repo)
    if access.container:
        return core.refuse(t("web.settings.phone_docker", lang), field="allow")
    if access.host_from_env:
        message = t("web.access.host_from_env", lang, host=context.settings.web_host)
        return core.refuse(message, field="allow")
    fields = await payload.fields(request)
    allow = fields.get("allow") == "1"
    if allow and not context.settings.web_public_url and not network.lan_addresses():
        return core.refuse(t("web.access.no_private_network", lang), field="allow")
    response = core.answer(
        t("web.access.phone_on" if allow else "web.access.phone_off", lang), allow=allow
    )
    if allow and not access.password:
        if not fields.get("new_password"):
            message = t("web.settings.phone_needs_password", lang, n=security.MIN_PASSWORD_LENGTH)
            return core.refuse(message, field="allow")
        try:
            await _set_new_password(request, fields["new_password"], response, lang)
        except InvalidInputError as exc:
            return core.refuse(exc.message, field=exc.field)
        log.info("web.password_set")
    await managed.set_phone_access(context.repo, allow)
    log.info("web.phone_access", allowed=allow)
    context.listen_error = None
    context.rebind.set()
    return response


@router.get("/api/access")
async def access_status(request: Request) -> JSONResponse:
    """Where the dashboard listens now, for the page to wait out a move."""
    context = core.ctx(request)
    access = await security.access(context.settings, context.repo)
    body: dict[str, Any] = {
        "listening_on": context.listening_on,
        "wanted": access.host,
        "addresses": core.phone_addresses(context.settings, access),
        "error": context.listen_error,
    }
    return JSONResponse(body, headers={"Cache-Control": "no-store"})
