"""The "Update now" button and the progress it shows.

The button posts here, the upgrade runs in the background (engine/update/runner.py), and
the page polls the status until it is done, or until a new process answers after the
restart (a different `boot`). Like every other change, the POST passes the same-origin
check in server.py, so a page elsewhere cannot make the dashboard update itself.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from marktplaats_monitor.engine.update import runner
from marktplaats_monitor.web import core

router = APIRouter()


async def _status(request: Request) -> dict[str, Any]:
    context = core.ctx(request)
    lang = await core.language(request)
    last = await runner.last_outcome(context.repo)
    return {**context.updater.status(lang), "last": last.as_dict(lang) if last else None}


@router.get("/api/update")
async def update_status(request: Request) -> JSONResponse:
    return JSONResponse(await _status(request), headers={"Cache-Control": "no-store"})


@router.post("/api/update")
async def update_now(request: Request) -> JSONResponse:
    try:
        await core.ctx(request).updater.start()
    except runner.UpdateRefusedError as exc:
        # The page shows `message` where the banner's text was.
        message = exc.note.text(await core.language(request))
        return JSONResponse({**await _status(request), "ok": False, "message": message}, 409)
    return JSONResponse({**await _status(request), "ok": True}, status_code=202)
