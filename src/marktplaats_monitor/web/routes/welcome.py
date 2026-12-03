"""The setup wizard: hello, where alerts go, the first search, AI, a test alert, ready.

The answers so far live on the server (`core.draft`, one per browser), never in hidden
fields: a webhook address or an e-mail password must not travel from page to page. What
is made along the way is real from the step that makes it on: the place for alerts in
step 2, the first search in step 3 (sending to that place). Going back and choosing
differently replaces what the wizard made, never anything else.

Fork C's home page sends a fresh install here: GET / redirects to /welcome while
`(await repo.settings.get()).onboarded` is False and there are no searches yet.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Final

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import Response

from marktplaats_monitor import control, managed, validation
from marktplaats_monitor.botctl.commands import parse_postcode
from marktplaats_monitor.db.models import Destination
from marktplaats_monitor.db.searches import DuplicateSearchError
from marktplaats_monitor.deliver import send_test
from marktplaats_monitor.engine import awake
from marktplaats_monitor.i18n import LANGUAGES, Language, t
from marktplaats_monitor.marktplaats import urls
from marktplaats_monitor.marktplaats.errors import (
    BlockedError,
    InvalidSearchError,
    NetworkError,
    RateLimitedError,
)
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft, SearchFilters
from marktplaats_monitor.telemetry import service as telemetry
from marktplaats_monitor.web import (
    ai_forms,
    channels,
    core,
    forms,
    payload,
    security,
    support,
    views,
)

router = APIRouter()
log = structlog.get_logger(__name__)

_SITES: Final = {key for key, _ in views.SITES}
_ON: Final = frozenset({"1", "on", "true", "yes"})
# Kinds whose address is a secret the page never shows again: an empty field keeps it.
_SECRET_FIELD: Final = {"discord": "discord_url", "apprise": "apprise_url"}


def _text(form: Mapping[str, Any], key: str) -> str:
    value = form.get(key)
    return value.strip() if isinstance(value, str) else ""


async def _language(request: Request) -> Language:
    """The page's language. A ?lang= from the wizard's footer is kept as the setting, so
    the next step (after a post and a redirect) speaks it too."""
    asked = (request.query_params.get("lang") or "").strip().lower()
    if asked in LANGUAGES:
        await core.ctx(request).repo.settings.update(language=asked)
    return await core.language(request)


async def _step(
    request: Request, template: str, step: int, page: dict[str, Any], *, status_code: int = 200
) -> Response:
    return await core.render_bare(
        request, template, {"step": step, "errors": None, **page}, status_code=status_code
    )


async def _destination(request: Request) -> Destination | None:
    """The place for alerts the wizard made, if it still exists."""
    raw = core.draft(request).get("dest_id")
    if not isinstance(raw, int):
        return None
    return await core.ctx(request).repo.destinations.get(raw)


# --- 1. Hello -------------------------------------------------------------------------


@router.get("/welcome")
async def hello(request: Request) -> Response:
    await _language(request)
    return await _step(request, "welcome-hello.html", 1, {})


@router.post("/welcome")
async def hello_done() -> Response:
    return core.redirect(core.url("welcome_alerts"))


# --- 2. Where alerts go -----------------------------------------------------------------


async def _alerts_page(
    request: Request,
    language: Language,
    *,
    kind: str | None,
    telegram_id: int | None,
    errors: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    made = await _destination(request)
    saved = made.kind if made is not None and made.kind == kind else None
    page = await channels.view(
        core.ctx(request),
        language,
        kind=kind,
        telegram_id=telegram_id,
        errors=errors,
        fresh_ntfy=False,
        saved=saved,
    )
    return await _step(request, "welcome-alerts.html", 2, page, status_code=status_code)


@router.get("/welcome/alerts")
async def alerts(request: Request) -> Response:
    language = await _language(request)
    kind = core.draft(request).get("kind")
    made = await _destination(request)
    telegram_id = made.id if made is not None and made.kind == "telegram" else None
    return await _alerts_page(request, language, kind=kind, telegram_id=telegram_id)


async def _place(
    request: Request, form: Mapping[str, Any], kind: str, language: Language
) -> int | None:
    """The place step 2 describes: kept, made, or None for "only in the browser"."""
    if kind == "skip":
        return None
    context = core.ctx(request)
    made = await _destination(request)
    if made is not None and made.kind == kind and kind != "telegram":
        secret = _SECRET_FIELD.get(kind)
        if secret is None or not _text(form, secret):
            return made.id  # the same choice again, with the address kept
    return await channels.add(context, form, language)


@router.post("/welcome/alerts")
async def alerts_done(request: Request) -> Response:
    context = core.ctx(request)
    language = await core.language(request)
    form = await payload.fields(request)
    kind = _text(form, "kind")
    raw_id = _text(form, "telegram_id")
    telegram_id = int(raw_id) if raw_id.isdigit() else None

    async def again(field: str, message: str) -> Response:
        return await _alerts_page(
            request,
            language,
            kind=kind or None,
            telegram_id=telegram_id,
            errors={field: message},
            status_code=400,
        )

    if not kind:
        return await again("kind", t("web.dest.pick", language))
    if kind == "telegram" and (token := _text(form, "telegram_token")):
        # Without the page script, the token comes with the form: keep it, then connect.
        try:
            await channels.save_telegram_token(context, token, language)
        except validation.InvalidInputError as exc:
            return await again("telegram_token", exc.message)
        return await _alerts_page(request, language, kind=kind, telegram_id=telegram_id)
    try:
        destination_id = await _place(request, form, kind, language)
    except validation.InvalidInputError as exc:
        return await again(exc.field, exc.message)
    made = await _destination(request)
    if made is not None and made.id != destination_id:
        await context.repo.destinations.delete(made.id)
    response = core.redirect(core.url("welcome_search"))
    core.keep_draft(request, response, {"kind": kind, "dest_id": destination_id})
    search_id = core.draft(request).get("search_id")
    if isinstance(search_id, int):
        await _route(request, search_id, destination_id)
    return response


async def _route(request: Request, search_id: int, destination_id: int | None) -> None:
    """The first search sends to the wizard's place (or, with none, wherever comes later)."""
    repo = core.ctx(request).repo
    if destination_id is None:
        await repo.destinations.set_routes("search", search_id, [], route_all=True)
    else:
        await repo.destinations.set_routes("search", search_id, [destination_id], route_all=False)


# --- 3. The first search --------------------------------------------------------------


def _blank_search() -> dict[str, Any]:
    return {
        "url": "",
        "query": "",
        "postcode": "",
        "distance_km": None,
        "max_price_cents": None,
        "site": "nl",
    }


async def _search_page(
    request: Request,
    *,
    mode: str,
    values: Mapping[str, Any],
    errors: dict[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    page = {
        "mode": mode,
        "form": dict(values),
        "sites": views.SITES,
        "radii": views.RADII,
        "preview": None,
        "errors": errors,
    }
    return await _step(request, "welcome-search.html", 3, page, status_code=status_code)


@router.get("/welcome/search")
async def search(request: Request) -> Response:
    await _language(request)
    kept = core.draft(request)
    values = kept.get("search_form") or _blank_search()
    return await _search_page(request, mode=kept.get("search_mode") or "link", values=values)


async def _resolve(request: Request, url: str) -> SearchSpec:
    """A pasted link as the site reads it; read offline when the site cannot be asked.

    Raises InvalidSearchError for a link that is not a search.
    """
    client = core.ctx(request).client
    if client is None:
        return urls.parse_search_url(url)
    try:
        return await client.resolve_search_url(url)
    except (NetworkError, BlockedError, RateLimitedError):
        if urls.is_short_link(url):
            raise
        return urls.parse_search_url(url)


def _from_words(
    values: dict[str, Any], form: Mapping[str, Any], language: Language
) -> tuple[SearchSpec, SearchFilters]:
    """The search typed as words, a postcode, a distance and a price. Raises
    InvalidInputError naming the field."""
    site: SiteKey = values["site"]
    query = values["query"]
    if not query:
        raise validation.InvalidInputError("query", t("wizard.error.query", language))
    postcode = None
    if values["postcode"]:
        postcode = parse_postcode(values["postcode"], site)
        if postcode is None:
            raise validation.InvalidInputError("postcode", t("web.editor.error.postcode", language))
    raw_km = _text(form, "distance_km")
    km = int(raw_km) if raw_km.isdigit() and int(raw_km) in views.RADII else None
    values["distance_km"] = km
    try:
        cents = validation.parse_price_cents(_text(form, "max_price") or None, field="max_price")
    except validation.InvalidInputError as exc:
        raise validation.InvalidInputError("max_price", forms.message(exc, language)) from exc
    values["max_price_cents"] = cents
    spec = SearchSpec(
        site=site,
        query=query,
        postcode=postcode,
        distance_m=km * 1000 if postcode and km else None,
    )
    return spec, SearchFilters(max_price_cents=cents)


async def _store_search(request: Request, draft: SearchDraft) -> int:
    """Make the first search, or change the one the wizard made before; an identical
    search that already exists is used as it is."""
    repo = core.ctx(request).repo
    earlier = core.draft(request).get("search_id")
    try:
        if isinstance(earlier, int) and await repo.searches.get(earlier) is not None:
            await repo.searches.update(earlier, draft)
            return earlier
        return await repo.searches.add(draft)
    except DuplicateSearchError:
        existing = await repo.searches.find_by_spec(draft.spec)
        if existing is None:
            raise
        return existing.id


@router.post("/welcome/search")
async def search_done(request: Request) -> Response:
    context = core.ctx(request)
    language = await core.language(request)
    form = await payload.fields(request)
    mode = "words" if _text(form, "mode") == "words" else "link"
    site = _text(form, "site")
    values: dict[str, Any] = {
        **_blank_search(),
        "url": _text(form, "url"),
        "query": _text(form, "query"),
        "postcode": _text(form, "postcode"),
        "site": site if site in _SITES else "nl",
    }

    async def again(field: str, message: str) -> Response:
        return await _search_page(
            request, mode=mode, values=values, errors={field: message}, status_code=400
        )

    filters = SearchFilters()
    try:
        if mode == "link":
            if not values["url"]:
                return await again("url", t("wizard.error.url", language))
            spec = await _resolve(request, values["url"])
        else:
            spec, filters = _from_words(values, form, language)
    except InvalidSearchError as exc:
        return await again("url", forms.link_message(exc, language))
    except validation.InvalidInputError as exc:
        return await again(exc.field, exc.message)
    except NetworkError:
        return await again("url", t("wizard.error.offline", language))
    draft = SearchDraft(
        name=forms.default_name(spec),
        source_url=urls.search_url(spec),
        spec=spec,
        filters=filters,
    )
    search_id = await _store_search(request, draft)
    destination = await _destination(request)
    await _route(request, search_id, destination.id if destination else None)
    core.searches_changed(context)
    log.info("welcome.search_made", search_id=search_id, mode=mode)
    response = core.redirect(core.url("welcome_ai"))
    core.keep_draft(
        request,
        response,
        {"search_id": search_id, "search_mode": mode, "search_form": values},
    )
    return response


# --- 4. AI (optional) -------------------------------------------------------------------


async def _ai_page(
    request: Request,
    *,
    wish: str,
    form: Mapping[str, Any] | None = None,
    errors: Mapping[str, str] | None = None,
    status_code: int = 200,
) -> Response:
    context = core.ctx(request)
    page = await ai_forms.providers(
        context, next_url=core.url("welcome_ai"), form=form, errors=errors
    )
    return await _step(
        request, "welcome-ai.html", 4, {**page, "wish": wish}, status_code=status_code
    )


async def _first_search_wish(request: Request) -> str:
    search_id = core.draft(request).get("search_id")
    if not isinstance(search_id, int):
        return ""
    found = await core.ctx(request).repo.searches.get(search_id)
    return (found.ai_wish or "") if found else ""


@router.get("/welcome/ai")
async def ai(request: Request) -> Response:
    await _language(request)
    return await _ai_page(request, wish=await _first_search_wish(request))


@router.post("/welcome/ai")
async def ai_done(request: Request) -> Response:
    context = core.ctx(request)
    language = await core.language(request)
    form = await payload.fields(request)
    if _text(form, "skip"):
        return core.redirect(core.url("welcome_test"))
    hub = context.ai
    connected = hub is not None and hub.service is not None
    choice = _text(form, "preset")
    # "Continue" with the default OpenRouter choice and nothing connected: nothing to save.
    if choice and not (choice == "openrouter" and not connected):
        allowed = await security.may_set_command(request, context.settings, context.repo)
        errors = await ai_forms.save(context, form, language, commands_allowed=allowed)
        if errors:
            return await _ai_page(
                request, wish=_text(form, "wish"), form=form, errors=errors, status_code=400
            )
    await _keep_wish(request, _text(form, "wish"))
    return core.redirect(core.url("welcome_test"))


async def _keep_wish(request: Request, wish: str) -> None:
    """The wish goes on the first search; the AI reads along once it is connected."""
    context = core.ctx(request)
    search_id = core.draft(request).get("search_id")
    if not isinstance(search_id, int):
        return
    found = await context.repo.searches.get(search_id)
    if found is None:
        return
    connected = context.ai is not None and context.ai.service is not None
    mode = "annotate" if wish and connected else "off"
    if (found.ai_wish or "", found.ai_mode) == (wish, mode):
        return
    changed = SearchDraft.model_validate(
        {
            **found.model_dump(include=set(SearchDraft.model_fields)),
            "ai_wish": wish or None,
            "ai_mode": mode,
        }
    )
    await context.repo.searches.update(search_id, changed)
    core.searches_changed(context)


# --- 5. A test alert --------------------------------------------------------------------


@router.get("/welcome/test")
async def test(request: Request) -> Response:
    await _language(request)
    made = await _destination(request)
    dest = {"kind": made.kind, "name": made.name} if made is not None else None
    sent = bool(core.draft(request).get("sent"))
    return await _step(request, "welcome-test.html", 5, {"dest": dest, "sent": sent})


@router.post("/welcome/test/send")
async def test_send(request: Request) -> Response:
    """Send a sample alert to the wizard's place: {ok, message}, the fix named."""
    context = core.ctx(request)
    assert context.http is not None  # opened by the app's lifespan
    language = await core.language(request)
    made = await _destination(request)
    if made is None:
        return core.refuse(t("wizard.error.no_place", language))
    result = await send_test(
        made.kind,
        made.config,
        name=made.name,
        client=context.http,
        telegram_token=await managed.telegram_token(context.settings, context.repo),
        language=language,
        with_ai=context.ai is not None and context.ai.service is not None,
    )
    log.info("welcome.test_sent", kind=made.kind, ok=result.ok)
    if not result.ok:
        return core.refuse(result.message)
    response = core.answer(result.message)
    core.keep_draft(request, response, {"sent": True})
    return response


@router.post("/welcome/test")
async def test_done() -> Response:
    return core.redirect(core.url("welcome_ready"))


# --- 6. Ready ---------------------------------------------------------------------------


@router.get("/welcome/ready")
async def ready(request: Request) -> Response:
    context = core.ctx(request)
    await _language(request)
    search_id = core.draft(request).get("search_id")
    first = await context.repo.searches.get(search_id) if isinstance(search_id, int) else None
    made = await _destination(request)
    hub = context.ai
    ai_label = None
    if hub is not None and hub.service is not None and hub.preset:
        ai_label = ai_forms.preset_label(hub.preset)
    bot = await channels.bot_username(context) if made and made.kind == "telegram" else None
    page = {
        "summary": {
            "search": first.name if first else None,
            "place": made.name if made else None,
            "ai": ai_label,
        },
        "machine": await core.machine_switches(context),
        "telemetry": await telemetry.switched_on(context.settings, context.repo),
        "telegram_bot": f"@{bot}" if bot else None,
    }
    return await _step(request, "welcome-ready.html", 6, page)


def _on(form: Mapping[str, Any], key: str) -> bool:
    return _text(form, key).lower() in _ON


@router.post("/welcome/finish")
async def finish(request: Request) -> Response:
    """Setup is done: the switches as set, and on to the finds."""
    context = core.ctx(request)
    form = await payload.fields(request)
    machine = await core.machine_switches(context)
    if machine["login"] is not None and _on(form, "start_at_login") != machine["login"]:
        try:
            await asyncio.to_thread(
                control.set_starts_at_login, context.settings, _on(form, "start_at_login")
            )
        except control.ControlError as exc:
            log.warning("welcome.start_at_login_failed", error=str(exc))
    if machine["keep_awake"] is not None:
        await awake.set_wanted(context.repo, _on(form, "keep_awake"))
    if not telemetry.from_environment(context.settings):
        await telemetry.set_switch(context.repo, _on(form, "telemetry"))
    await context.repo.settings.update(onboarded=True)
    await support.note_setup(context.repo)
    core.drop_draft(request)
    log.info("welcome.finished")
    return core.redirect(core.url("home"))


@router.post("/welcome/skip")
async def skip(request: Request) -> Response:
    """Skip setup: the dashboard opens as it is; everything can be set up from there."""
    await core.ctx(request).repo.settings.update(onboarded=True)
    core.drop_draft(request)
    log.info("welcome.skipped")
    return core.redirect(core.url("home"))
