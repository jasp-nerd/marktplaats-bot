"""Signing in, when the dashboard has a password, and the language switch.

The language switch lives here because it is the one change a visitor makes before
anything else, on the sign-in page and the setup wizard included.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from marktplaats_monitor.config import in_container
from marktplaats_monitor.i18n import LANGUAGES, t
from marktplaats_monitor.web import core, payload, security

router = APIRouter()


def safe_next(target: str | None) -> str:
    """Only ever send people back to a page of this dashboard."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return "/"


def sign_in(request: Request, response: Response, token: str) -> None:
    """Give this browser the session cookie for `token` (security.start_session)."""
    response.set_cookie(
        core.SESSION_COOKIE,
        token,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        max_age=security.SESSION_MAX_AGE_S,
    )


async def _form(
    request: Request, error: str | None, next_url: str, status_code: int = 200
) -> Response:
    settings = core.ctx(request).settings
    return await core.render_bare(
        request,
        "login.html",
        {
            "error": error,
            "next": safe_next(next_url),
            "from_env": security.password_from_env(settings),
            "container": in_container(),
        },
        status_code=status_code,
    )


@router.get("/login")
async def login_form(request: Request, next: str | None = None) -> Response:
    context = core.ctx(request)
    if not await security.password_required(context.settings, context.repo):
        return RedirectResponse(safe_next(next), status_code=303)
    return await _form(request, None, next or "/")


@router.post("/login")
async def login(request: Request) -> Response:
    context = core.ctx(request)
    fields = await payload.fields(request)
    next_url = fields.get("next", "/")
    if not await security.password_required(context.settings, context.repo):
        return RedirectResponse(safe_next(next_url), status_code=303)
    lang = await core.language(request)
    address = request.client.host if request.client else "unknown"
    if wait_s := context.login_throttle.wait_s(address):
        minutes = max(1, round(wait_s / 60))
        response = await _form(
            request, t("web.login.too_many", lang, n=minutes), next_url, status_code=429
        )
        response.headers["Retry-After"] = str(wait_s)
        return response
    if not await security.password_matches(
        context.settings, context.repo, fields.get("password", "")
    ):
        context.login_throttle.failed(address)
        return await _form(request, t("web.login.wrong", lang), next_url, status_code=401)
    context.login_throttle.succeeded(address)
    response = RedirectResponse(safe_next(next_url), status_code=303)
    sign_in(request, response, await security.start_session(context.repo))
    return response


@router.post("/logout")
async def logout(request: Request) -> Response:
    """Sign out, revoking the session on the server too, not just in this browser."""
    await security.end_session(core.ctx(request).repo, request.cookies.get(core.SESSION_COOKIE))
    response = RedirectResponse(core.url("login"), status_code=303)
    response.delete_cookie(core.SESSION_COOKIE)
    return response


@router.post("/language")
async def choose_language(request: Request) -> Response:
    """The language menu: saved for the whole dashboard, then back to the same page.

    The footer's buttons send `language`; a script may send `lang`.
    """
    fields = await payload.fields(request)
    lang = fields.get("language") or fields.get("lang", "")
    next_url = safe_next(fields.get("next"))
    if lang in LANGUAGES:
        await core.ctx(request).repo.settings.update(language=lang)
    if payload.wants_json(request):
        return core.answer(next=next_url)
    return RedirectResponse(next_url, status_code=303)
