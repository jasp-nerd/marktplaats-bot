"""The AI connection: saving and testing the provider card (Settings and setup step 4),
disconnecting, and connecting OpenRouter in one click.

The OpenRouter sign-in is OAuth with PKCE (ai/openrouter_oauth.py): the browser goes to
OpenRouter and comes back here with a code, which is traded for a key with a verifier
that never left this server. Keys never go back into a page or a log line.
"""

from __future__ import annotations

from typing import Final

import httpx
import structlog
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from marktplaats_monitor.ai import openrouter_oauth
from marktplaats_monitor.ai.config import preset
from marktplaats_monitor.i18n import t
from marktplaats_monitor.web import ai_forms, core, payload, security

router = APIRouter()
log = structlog.get_logger(__name__)

SETTINGS_AI: Final = "/settings#ai"
# Sign-ins someone started and never finished are dropped past this many.
_PENDING_KEPT: Final = 8
# Where each sign-in returns to, by its state.
_return_to: dict[str, str] = {}


def safe_next(raw: str | None, default: str = SETTINGS_AI) -> str:
    """A page of this dashboard to go back to; anything else becomes `default`."""
    value = (raw or "").strip()
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return default
    return value


@router.post("/settings/ai")
async def save_ai(request: Request) -> Response:
    """Save the provider card. JSON callers get {ok, errors}; a plain form a redirect."""
    context = core.ctx(request)
    language = await core.language(request)
    form = await payload.fields(request)
    back = safe_next(form.get("next"))
    allowed = await security.may_set_command(request, context.settings, context.repo)
    errors = await ai_forms.save(context, form, language, commands_allowed=allowed)
    if errors:
        field, message = next(iter(errors.items()))
        if payload.wants_json(request):
            return core.refuse(message, field=field)
        return core.redirect(back, message)
    log.info("ai.saved", preset=context.ai.preset if context.ai else None)
    message = t("web.ai.saved", language)
    if payload.wants_json(request):
        return core.answer(message, next=back)
    return core.redirect(back, message)


@router.post("/settings/ai/disconnect")
async def disconnect_ai(request: Request) -> Response:
    context = core.ctx(request)
    language = await core.language(request)
    if context.ai is not None:
        await context.ai.disconnect()
    form = await payload.fields(request)
    return core.redirect(safe_next(form.get("next")), t("web.ai.disconnected", language))


@router.post("/api/ai/test")
async def test_ai(request: Request) -> Response:
    """Try the card's choice (or the saved connection) with one tiny question."""
    context = core.ctx(request)
    language = await core.language(request)
    allowed = await security.may_set_command(request, context.settings, context.repo)
    form = await payload.fields(request)
    ok, message = await ai_forms.test(context, form, language, commands_allowed=allowed)
    return core.answer(message) if ok else core.refuse(message)


@router.get("/ai/openrouter/start")
async def openrouter_start(request: Request) -> Response:
    context = core.ctx(request)
    base = f"{request.url.scheme}://{request.url.netloc}"
    pending = openrouter_oauth.start(f"{base}/ai/openrouter/callback")
    while len(context.oauth) >= _PENDING_KEPT:
        oldest = next(iter(context.oauth))
        context.oauth.pop(oldest)
        _return_to.pop(oldest, None)
    context.oauth[pending.state] = pending
    _return_to[pending.state] = safe_next(request.query_params.get("next"))
    return RedirectResponse(pending.url, status_code=303)


@router.get("/ai/openrouter/callback")
async def openrouter_callback(request: Request) -> Response:
    context = core.ctx(request)
    language = await core.language(request)
    state = request.query_params.get("state") or ""
    code = request.query_params.get("code") or ""
    pending = context.oauth.pop(state, None)
    back = _return_to.pop(state, SETTINGS_AI)
    if pending is None:
        return core.redirect(back, t("web.ai.oauth.expired", language))
    if not code:
        return core.redirect(back, t("web.ai.oauth.cancelled", language))
    assert context.http is not None and context.ai is not None
    try:
        key = await openrouter_oauth.exchange_code(
            context.http, code=code, verifier=pending.verifier
        )
    except openrouter_oauth.OAuthError as exc:
        log.info("ai.openrouter_refused", status=exc.status)
        return core.redirect(back, t("web.ai.oauth.refused", language))
    except httpx.HTTPError as exc:
        log.info("ai.openrouter_unreachable", error=type(exc).__name__)
        return core.redirect(back, t("web.ai.oauth.unreachable", language))
    cfg = preset("openrouter").config(api_key=key.get_secret_value())
    await ai_forms.keep(context, cfg, "openrouter")
    log.info("ai.openrouter_connected")
    return core.redirect(back, t("web.ai.oauth.connected", language))
