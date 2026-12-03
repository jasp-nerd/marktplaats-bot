"""The page templates and what every template may call, without the running app.

Kept apart from `core` (which needs the database) so the templates can be rendered with
made-up data: the preview test renders every page in every language this way, and that is
what keeps a renamed context variable or a missing translation from reaching a person.
"""

from __future__ import annotations

import hashlib
from functools import cache
from pathlib import Path
from typing import Any, Final

from fastapi.templating import Jinja2Templates

from marktplaats_monitor.web import i18n

HERE: Final = Path(__file__).parent
STATIC_DIR: Final = HERE / "static"

ROUTES: Final[dict[str, str]] = {
    "home": "/",
    "searches": "/searches",
    "search_new": "/searches/new",
    "search_edit": "/searches/{id}/edit",
    "search_detail": "/searches/{id}",
    "watchlist": "/watchlist",
    "alerts": "/alerts",
    "status": "/status",
    "settings": "/settings",
    "login": "/login",
    "language": "/language",
    "welcome": "/welcome",
    "welcome_alerts": "/welcome/alerts",
    "welcome_search": "/welcome/search",
    "welcome_ai": "/welcome/ai",
    "welcome_test": "/welcome/test",
    "welcome_ready": "/welcome/ready",
}


def url(name: str, **params: Any) -> str:
    return ROUTES[name].format(**params)


@cache
def _digest(path: str) -> str:
    return hashlib.sha256((STATIC_DIR / path).read_bytes()).hexdigest()[:10]


def static(path: str) -> str:
    """A static file's address with its content hash, so a new release is never stale."""
    return f"/static/{path}?v={_digest(path)}"


TEMPLATES: Final = Jinja2Templates(directory=str(HERE / "templates"))
TEMPLATES.env.trim_blocks = True
TEMPLATES.env.lstrip_blocks = True
TEMPLATES.env.globals.update(url=url, static=static)
i18n.install(TEMPLATES.env)
