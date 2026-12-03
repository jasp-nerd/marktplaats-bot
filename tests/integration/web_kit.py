"""What the dashboard's tests share: an app on a real database, Marktplaats faked.

Pages are driven through Starlette's test client. Marktplaats is `MarketFake` (lined-up
listings, links read offline), outgoing requests (test alerts, Telegram, the AI) go to an
httpx mock that records them, so nothing reaches the network.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from marktplaats_monitor.ai.hub import AiHub
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.marktplaats import taxonomy, urls
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from marktplaats_monitor.web.server import SESSION_COOKIE, create_app
from tests.conftest import LOCAL_CLIENT
from tests.fakes import FakeClient

__all__ = ["BASE", "SESSION_COOKIE", "MarketFake", "Outgoing", "add_search", "text_of"]

BASE = "http://127.0.0.1"


@dataclass
class MarketFake(FakeClient):
    """`FakeClient` plus what the editor needs: pasted links and the category filters."""

    facet_answers: tuple[taxonomy.Facet, ...] = ()
    resolved: list[str] = field(default_factory=list)

    async def resolve_search_url(self, url: str) -> SearchSpec:
        self.resolved.append(url)
        return urls.parse_search_url(url)

    async def facets(self, spec: SearchSpec) -> tuple[taxonomy.Facet, ...]:
        del spec
        return self.facet_answers


class Outgoing:
    """Records what the app sent out (test alerts, Telegram, the AI), answering with a
    chosen status and JSON body."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body: Any = {"ok": True, "result": {}}
        self.answers: dict[str, tuple[int, Any]] = {}

    def answer(self, url_part: str, status: int, body: Any) -> None:
        """Answer requests whose URL contains `url_part` like this."""
        self.answers[url_part] = (status, body)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        for part, (status, body) in self.answers.items():
            if part in str(request.url):
                return httpx.Response(status, json=body)
        return httpx.Response(self.status, json=self.body)


def web_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "db_path": tmp_path / "app.db",
        "web_enabled": True,
        "timezone": "UTC",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture
def outgoing() -> Outgoing:
    return Outgoing()


@pytest.fixture
def market() -> MarketFake:
    return MarketFake()


@pytest.fixture
def make_web(
    tmp_path: Path, repo: Repo, outgoing: Outgoing, market: MarketFake
) -> Iterator[Callable[..., TestClient]]:
    """Builds a dashboard with these settings, signed in if it has a password.

    Keyword arguments that are settings go to Settings; the rest to create_app.
    """
    opened: list[TestClient] = []

    def build(*, signed_in: bool = True, **kwargs: Any) -> TestClient:
        settings_kw = {k: v for k, v in kwargs.items() if k in Settings.model_fields}
        app_kw = {k: v for k, v in kwargs.items() if k not in Settings.model_fields}
        http = httpx.AsyncClient(transport=httpx.MockTransport(outgoing.handler))
        app_kw.setdefault("client", market)
        app_kw.setdefault("ai", AiHub(repo, http))
        app = create_app(web_settings(tmp_path, **settings_kw), repo, http=http, **app_kw)
        client = TestClient(app, base_url=BASE, client=LOCAL_CLIENT)
        client.__enter__()
        opened.append(client)
        token = settings_kw.get("web_auth_token")
        if signed_in and token is not None:
            client.post("/login", data={"password": token.get_secret_value()})
        return client

    yield build
    for client in opened:
        client.__exit__(None, None, None)


@pytest.fixture
def web(make_web: Callable[..., TestClient]) -> TestClient:
    return make_web()


async def add_search(repo: Repo, name: str = "Racefiets", **fields: Any) -> int:
    """A stored search, as the editor would make it."""
    spec = fields.pop("spec", SearchSpec(site="nl", query=name.lower()))
    draft = SearchDraft(name=name, source_url=urls.search_url(spec), spec=spec, **fields)
    return await repo.searches.add(draft)


_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def text_of(html: str) -> str:
    """A page's visible words, for asserting on what a person reads."""
    without_scripts = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    return _SPACE.sub(" ", _TAGS.sub(" ", without_scripts)).strip()
