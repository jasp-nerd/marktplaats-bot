"""Reading what a page sent: a form post, or the JSON the page scripts send (lib/dom.js)."""

from __future__ import annotations

import json

from fastapi import Request


async def fields(request: Request) -> dict[str, str]:
    """Every field as text. JSON values that are not text become their JSON form."""
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            data = json.loads(await request.body() or b"{}")
        except ValueError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(key): value if isinstance(value, str) else json.dumps(value)
            for key, value in data.items()
        }
    form = await request.form()
    return {key: value for key, value in form.items() if isinstance(value, str)}


def wants_json(request: Request) -> bool:
    """The page script asked (it sends Accept: application/json); a plain form did not."""
    return "application/json" in request.headers.get("accept", "")
