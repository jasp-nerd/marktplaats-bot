"""Status: is everything working, in plain words, and the "Check now" button."""

from __future__ import annotations

import time
from collections.abc import Callable

from fastapi.testclient import TestClient

from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.engine.health import HEARTBEAT_STALE_S
from marktplaats_monitor.i18n import t
from marktplaats_monitor.marktplaats.models import Diagnosis, SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec
from tests.fakes import listing
from tests.integration.web_kit import MarketFake, add_search, text_of

JSON = {"Accept": "application/json"}


async def running(repo: Repo, *, checked_ago: int = 5) -> int:
    """A search the app checked a moment ago, with the heartbeat fresh."""
    search_id = await add_search(repo)
    search = await repo.searches.get(search_id)
    assert search is not None
    now = int(time.time())
    await repo.listings.record_check(
        search, [Decision(listing("m1"), "sent")], at=now - checked_ago, window_from_ms=None
    )
    await repo.state.set("heartbeat_at", str(now))
    return search_id


async def test_a_healthy_app_says_everything_works(web: TestClient, repo: Repo) -> None:
    await running(repo)
    await repo.destinations.add(kind="webhook", name="hook", config={"url": "https://e.x/h"})

    page = text_of(web.get("/status").text)

    assert t("web.status.ok_title", "nl") in page
    assert t("web.status.market_ok", "nl") in page


async def test_without_a_place_to_send_the_page_says_so(web: TestClient, repo: Repo) -> None:
    await running(repo)

    page = text_of(web.get("/status").text)

    assert (
        t("web.status.worried_title", "nl") in page,
        t("web.status.delivery_none", "nl") in page,
    ) == (
        True,
        True,
    )


async def test_a_stopped_app_is_called_stopped_not_quiet(web: TestClient, repo: Repo) -> None:
    await running(repo, checked_ago=HEARTBEAT_STALE_S * 10)
    await repo.state.set("heartbeat_at", str(int(time.time()) - HEARTBEAT_STALE_S * 10))

    assert t("web.status.market_down", "nl") in text_of(web.get("/status").text)


async def test_a_refused_search_shows_its_site_slowed_down(web: TestClient, repo: Repo) -> None:
    search_id = await running(repo)
    await repo.searches.record_failure(
        search_id,
        kind="blocked",
        error="403",
        backoff_until=int(time.time()) + 60,
        at=int(time.time()),
    )

    page = text_of(web.get("/status").text)

    assert t("web.status.site_slowed", "nl") in page
    assert t("web.status.market_slowed", "nl") in page


async def test_the_numbers_count_the_finds_of_the_period(web: TestClient, repo: Repo) -> None:
    await running(repo)

    page = web.get("/status?days=30").text

    assert 'value="30" selected' in page
    assert '<b class="num">1</b>' in page


async def test_the_request_budget_is_shown(web: TestClient, repo: Repo) -> None:
    await running(repo)

    assert "per seconde" in web.get("/status").text


# --- Check now ----------------------------------------------------------------------------


class Diagnosing(MarketFake):
    """The fake client, with an answer for "Check now"."""

    def __init__(self, answer: Diagnosis) -> None:
        super().__init__()
        self.answer = answer
        self.asked: list[SiteKey] = []

    async def diagnose(self, site: SiteKey) -> Diagnosis:
        self.asked.append(site)
        return self.answer.model_copy(update={"site": site})


def diagnosis(**fields: object) -> Diagnosis:
    values: dict[str, object] = {
        "site": "nl",
        "reachable": True,
        "search_ok": True,
        "http_status": 200,
        "message": "Marktplaats answers.",
        "elapsed_ms": 120,
    }
    values.update(fields)
    return Diagnosis.model_validate(values)


def test_check_now_says_in_words_that_it_works(make_web: Callable[..., TestClient]) -> None:
    client = Diagnosing(diagnosis())
    web = make_web(client=client)

    answer = web.post("/api/diagnose", headers=JSON).json()

    assert answer["ok"] is True
    assert answer["message"] == t("web.status.diagnose_ok", "nl", site="marktplaats.nl", ms=120)
    assert client.asked == ["nl"]


async def test_check_now_asks_the_site_the_searches_use(
    make_web: Callable[..., TestClient], repo: Repo
) -> None:
    client = Diagnosing(diagnosis())
    await add_search(repo, "Velo", spec=SearchSpec(site="be-fr", query="velo"))

    make_web(client=client).post("/api/diagnose", headers=JSON)

    assert client.asked == ["be-fr"]


def test_check_now_explains_a_refusal(make_web: Callable[..., TestClient]) -> None:
    web = make_web(
        client=Diagnosing(diagnosis(search_ok=False, http_status=403, problem="blocked"))
    )

    answer = web.post("/api/diagnose", data={"site": "nl"}, headers=JSON)

    assert (answer.status_code, answer.json()["message"]) == (
        502,
        t("web.status.diagnose_blocked", "nl", site="marktplaats.nl"),
    )


def test_check_now_without_the_app_running_says_so(make_web: Callable[..., TestClient]) -> None:
    web = make_web(client=None)

    answer = web.post("/api/diagnose", headers=JSON)

    assert (answer.status_code, answer.json()["message"]) == (
        503,
        t("web.status.diagnose_unavailable", "nl"),
    )


# --- For programs --------------------------------------------------------------------------


def test_the_health_check_names_the_app(web: TestClient) -> None:
    answer = web.get("/healthz")

    assert answer.json()["app"] == "marktplaats-monitor"


async def test_the_health_check_is_503_while_nothing_runs(web: TestClient, repo: Repo) -> None:
    await add_search(repo)

    assert web.get("/healthz").status_code == 503


async def test_api_health_gives_every_search_and_the_version(web: TestClient, repo: Repo) -> None:
    await running(repo)

    health = web.get("/api/health").json()

    assert ([s["name"] for s in health["searches"]], "version" in health) == (["Racefiets"], True)
