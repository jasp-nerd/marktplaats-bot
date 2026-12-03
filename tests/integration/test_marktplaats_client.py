"""The client against recorded Marktplaats responses, through a scripted transport."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from marktplaats_monitor.marktplaats.canary import check_site
from marktplaats_monitor.marktplaats.client import MarktplaatsClient
from marktplaats_monitor.marktplaats.errors import (
    ApiChangedError,
    BlockedError,
    InvalidSearchError,
    MalformedResponseError,
    NetworkError,
    RateLimitedError,
)
from marktplaats_monitor.marktplaats.transport import Method, Params, Response, TransportError
from marktplaats_monitor.marktplaats.urls import SearchSpec

FIXTURES = Path(__file__).parent.parent / "fixtures" / "marktplaats"
FIETS = SearchSpec(query="fiets")


def recorded(name: str, url: str = "https://www.marktplaats.nl/") -> Response:
    """A response recorded from the live site, as the transport would return it."""
    payload = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body = payload["body"]
    return Response(
        status_code=payload["status"],
        text=body if isinstance(body, str) else json.dumps(body),
        headers=payload["headers"],
        url=url,
    )


def answer(
    status: int, body: Any = "", url: str = "https://www.marktplaats.nl/", **headers: str
) -> Response:
    text = body if isinstance(body, str) else json.dumps(body)
    return Response(status_code=status, text=text, headers=headers, url=url)


def search_page(ids: list[str], total: int) -> Response:
    """A search answer with the given ids, each a copy of a real recorded row."""
    template = json.loads((FIXTURES / "search_nl_since.json").read_text(encoding="utf-8"))["body"]
    row = template["listings"][0]
    return answer(200, {"listings": [dict(row, itemId=i) for i in ids], "totalResultCount": total})


class ScriptedTransport:
    """Answers with whatever the test lined up, and records every request it was sent."""

    def __init__(self, *responses: Response | Exception) -> None:
        self.responses: list[Response | Exception] = list(responses)
        self.requests: list[dict[str, Any]] = []

    async def request(
        self,
        method: Method,
        url: str,
        *,
        headers: dict[str, str],
        params: Params | None = None,
        follow_redirects: bool = False,
    ) -> Response:
        self.requests.append(
            {
                "method": method,
                "url": url,
                "headers": headers,
                "params": params or [],
                "follow": follow_redirects,
            }
        )
        if not self.responses:
            raise AssertionError(f"unexpected request to {url}")
        next_answer = self.responses.pop(0)
        if isinstance(next_answer, Exception):
            raise next_answer
        return next_answer

    async def aclose(self) -> None:
        return None


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def client_for(transport: ScriptedTransport, clock: FakeClock | None = None) -> MarktplaatsClient:
    return MarktplaatsClient(transport, requests_per_s=1000, clock=clock or FakeClock())


# Searching


async def test_search_reads_a_recorded_page() -> None:
    page = await client_for(ScriptedTransport(recorded("search_nl_since"))).search(
        FIETS, since_ms=1
    )
    assert (len(page.listings), page.total, page.skipped) == (5, 10, 0)


@pytest.mark.parametrize(
    ("site", "fixture", "host", "language"),
    [
        ("nl", "search_nl_since", "www.marktplaats.nl", "nl-NL"),
        ("be-nl", "search_be_nl_since", "www.2dehands.be", "nl-BE"),
        ("be-fr", "search_be_fr_since", "www.2ememain.be", "fr-BE"),
    ],
)
async def test_each_site_is_searched_on_its_own_host_in_its_language(
    site: Any, fixture: str, host: str, language: str
) -> None:
    transport = ScriptedTransport(recorded(fixture))
    page = await client_for(transport).search(
        SearchSpec(site=site, l1_category_id=2600), since_ms=1
    )
    sent = transport.requests[0]
    assert (
        sent["url"],
        sent["headers"]["Accept-Language"].split(",")[0],
        page.listings[0].site,
    ) == (
        f"https://{host}/lrp/api/search",
        language,
        site,
    )


async def test_search_sends_the_time_window() -> None:
    transport = ScriptedTransport(recorded("search_nl_since"))
    await client_for(transport).search(FIETS, since_ms=1_796_250_000_000, offset=30)
    params = transport.requests[0]["params"]
    assert ("attributesByKey[]", "offeredSince:1796250000000") in params and (
        "offset",
        "30",
    ) in params


async def test_an_unreadable_row_costs_that_row_not_the_page() -> None:
    template = json.loads((FIXTURES / "search_nl_since.json").read_text(encoding="utf-8"))["body"]
    rows = [*template["listings"][:2], {"title": "no id"}, "not even a row"]
    transport = ScriptedTransport(answer(200, {"listings": rows, "totalResultCount": 4}))
    page = await client_for(transport).search(FIETS, since_ms=None)
    assert (len(page.listings), page.skipped) == (2, 2)


async def test_no_results_is_an_empty_page() -> None:
    transport = ScriptedTransport(answer(200, {"listings": [], "totalResultCount": 0}))
    page = await client_for(transport).search(FIETS, since_ms=1)
    assert (page.listings, page.total) == ((), 0)


# What each kind of refusal becomes


async def test_204_is_a_permanent_invalid_search() -> None:
    with pytest.raises(InvalidSearchError) as caught:
        await client_for(ScriptedTransport(recorded("search_204"))).search(
            SearchSpec(), since_ms=None
        )
    assert caught.value.reason == "no_words_or_category"


async def test_400_is_a_permanent_invalid_search() -> None:
    with pytest.raises(InvalidSearchError) as caught:
        await client_for(ScriptedTransport(recorded("search_400"))).search(FIETS, since_ms=None)
    assert (caught.value.reason, caught.value.status_code) == ("refused", 400)


async def test_404_on_search_means_the_api_moved() -> None:
    with pytest.raises(ApiChangedError):
        await client_for(ScriptedTransport(answer(404))).search(FIETS, since_ms=None)


async def test_server_error_is_a_network_error() -> None:
    with pytest.raises(NetworkError) as caught:
        await client_for(ScriptedTransport(answer(503))).search(FIETS, since_ms=None)
    assert caught.value.status_code == 503


async def test_connection_failure_is_a_network_error_without_status() -> None:
    transport = ScriptedTransport(TransportError("connection reset"))
    with pytest.raises(NetworkError) as caught:
        await client_for(transport).search(FIETS, since_ms=None)
    assert caught.value.status_code is None


@pytest.mark.parametrize(
    "response",
    [
        answer(200, "<html>challenge</html>"),
        answer(200, [1, 2]),
        answer(200, {"listings": "none", "totalResultCount": 1}),
        answer(200, {"listings": []}),
    ],
)
async def test_a_200_that_is_not_a_search_answer_is_malformed(response: Response) -> None:
    with pytest.raises(MalformedResponseError):
        await client_for(ScriptedTransport(response)).search(FIETS, since_ms=None)


async def test_403_pauses_the_host_for_15_seconds() -> None:
    clock = FakeClock()
    transport = ScriptedTransport(answer(403))
    client = client_for(transport, clock)
    with pytest.raises(BlockedError) as caught:
        await client.search(FIETS, since_ms=None)
    assert caught.value.retry_after == 15


async def test_during_the_pause_nothing_is_sent() -> None:
    clock = FakeClock()
    transport = ScriptedTransport(answer(403))
    client = client_for(transport, clock)
    with pytest.raises(BlockedError):
        await client.search(FIETS, since_ms=None)
    clock.now += 10
    with pytest.raises(BlockedError) as caught:
        await client.search(FIETS, since_ms=None)
    assert (len(transport.requests), caught.value.retry_after) == (1, 5)


async def test_repeated_refusals_double_the_pause() -> None:
    clock = FakeClock()
    transport = ScriptedTransport(answer(403), answer(403), answer(403))
    client = client_for(transport, clock)
    pauses = []
    for _ in range(3):
        with pytest.raises(BlockedError) as caught:
            await client.search(FIETS, since_ms=None)
        pauses.append(caught.value.retry_after)
        clock.now += caught.value.retry_after or 0
    assert pauses == [15, 30, 60]


async def test_an_answer_after_a_pause_resets_the_backoff() -> None:
    clock = FakeClock()
    transport = ScriptedTransport(answer(403), recorded("search_nl_since"), answer(403))
    client = client_for(transport, clock)
    with pytest.raises(BlockedError):
        await client.search(FIETS, since_ms=None)
    clock.now += 15
    await client.search(FIETS, since_ms=None)
    with pytest.raises(BlockedError) as caught:
        await client.search(FIETS, since_ms=None)
    assert caught.value.retry_after == 15


async def test_a_pause_is_per_host() -> None:
    transport = ScriptedTransport(answer(403), recorded("search_be_nl_since"))
    client = client_for(transport)
    with pytest.raises(BlockedError):
        await client.search(FIETS, since_ms=None)
    page = await client.search(SearchSpec(site="be-nl", query="fiets"), since_ms=None)
    assert page.listings


async def test_429_uses_the_wait_marktplaats_asks_for() -> None:
    transport = ScriptedTransport(answer(429, **{"retry-after": "120"}))
    with pytest.raises(RateLimitedError) as caught:
        await client_for(transport).search(FIETS, since_ms=None)
    assert caught.value.retry_after == 120


async def test_429_without_a_wait_backs_off_like_a_block() -> None:
    with pytest.raises(RateLimitedError) as caught:
        await client_for(ScriptedTransport(answer(429))).search(FIETS, since_ms=None)
    assert caught.value.retry_after == 15


async def test_requests_to_one_host_are_spaced_out() -> None:
    transport = ScriptedTransport(*(recorded("search_nl_since") for _ in range(3)))
    client = MarktplaatsClient(transport, requests_per_s=10)
    started = time.monotonic()
    for _ in range(3):
        await client.search(FIETS, since_ms=None)
    assert time.monotonic() - started >= 0.19


# Listings and sellers


async def test_listing_is_read_from_the_app_endpoint() -> None:
    transport = ScriptedTransport(recorded("vip_nl"))
    detail = await client_for(transport).listing("nl", "m2472874605")
    sent = transport.requests[0]
    assert (sent["method"], sent["url"], detail.posted_at is not None) == (
        "POST",
        "https://app.marktplaats.nl/app/vip/v4/item/m2472874605",
        True,
    )


async def test_belgian_listing_asks_for_its_language() -> None:
    transport = ScriptedTransport(recorded("vip_be_fr"))
    await client_for(transport).listing("be-fr", "m2472874663")
    sent = transport.requests[0]
    assert (sent["url"], sent["headers"]["ecg-locale"]) == (
        "https://app.2dehands.be/app/vip/v4/item/m2472874663",
        "fr-BE",
    )


async def test_removed_listing_is_gone_not_an_error() -> None:
    detail = await client_for(ScriptedTransport(recorded("vip_404"))).listing("nl", "m1")
    assert detail.status == "gone"


async def test_seller_combines_the_profile_with_their_listings() -> None:
    transport = ScriptedTransport(recorded("seller_profile"), recorded("search_seller"))
    profile = await client_for(transport).seller("nl", 55607488)
    assert profile is not None
    assert (profile.name, profile.review_count, transport.requests[1]["params"][0]) == (
        "Makfiets",
        3,
        ("sellerIds[]", "55607488"),
    )


async def test_seller_listings_stop_at_a_short_page() -> None:
    transport = ScriptedTransport(
        search_page([f"m{i:09d}" for i in range(30)], 35),
        search_page([f"m{i:09d}" for i in range(30, 35)], 35),
    )
    listings = await client_for(transport).seller_listings("nl", 1)
    assert (len(listings), [r["params"][-1] for r in transport.requests]) == (
        35,
        [("offset", "0"), ("offset", "30")],
    )


async def test_seller_listings_stop_after_three_pages() -> None:
    pages = [search_page([f"m{p}{i:08d}" for i in range(30)], 500) for p in range(3)]
    transport = ScriptedTransport(*pages)
    listings = await client_for(transport).seller_listings("nl", 1)
    assert (len(listings), len(transport.requests)) == (90, 3)


async def test_facets_for_the_search_editor() -> None:
    facets = await client_for(ScriptedTransport(recorded("search_nl"))).facets(FIETS)
    assert "condition" in {f.key for f in facets}


# Reading a pasted link


async def test_resolving_a_link_picks_up_the_servers_defaults() -> None:
    html = (FIXTURES / "page_cars.html").read_text(encoding="utf-8")
    transport = ScriptedTransport(answer(200, html))
    spec = await client_for(transport).resolve_search_url(
        "https://www.marktplaats.nl/l/auto-s/volkswagen/f/benzine/473/#q:golf"
    )
    assert (spec.attributes_by_id, spec.query, transport.requests[0]["url"]) == (
        (473, 10882),
        "golf",
        "https://www.marktplaats.nl/l/auto-s/volkswagen/f/benzine/473/",
    )


async def test_a_short_link_to_a_listing_is_refused_after_one_request() -> None:
    transport = ScriptedTransport(
        answer(200, "<html></html>", url="https://www.marktplaats.nl/v/x/y/m2472874605-fiets")
    )
    with pytest.raises(InvalidSearchError) as caught:
        await client_for(transport).resolve_search_url("https://link.marktplaats.nl/m2472874605")
    assert (caught.value.reason, len(transport.requests)) == ("listing_link", 1)


async def test_a_short_link_to_a_search_is_expanded_and_read() -> None:
    html = (FIXTURES / "page_cars.html").read_text(encoding="utf-8")
    expanded = "https://www.marktplaats.nl/l/auto-s/volkswagen/f/benzine/473/"
    transport = ScriptedTransport(answer(200, html, url=expanded), answer(200, html, url=expanded))
    spec = await client_for(transport).resolve_search_url(
        "https://link.marktplaats.nl/s/abc#q:polo"
    )
    assert (spec.query, transport.requests[1]["url"]) == ("polo", expanded)


async def test_a_page_marktplaats_does_not_know_is_not_a_search() -> None:
    transport = ScriptedTransport(answer(404, "<html>404</html>"))
    with pytest.raises(InvalidSearchError):
        await client_for(transport).resolve_search_url("https://www.marktplaats.nl/l/auto-s/")


# Diagnosis


async def test_diagnosis_when_all_is_well() -> None:
    diagnosis = await client_for(ScriptedTransport(recorded("search_nl_since"))).diagnose("nl")
    assert (diagnosis.reachable, diagnosis.search_ok, diagnosis.problem) == (True, True, None)


@pytest.mark.parametrize(
    ("response", "reachable", "problem"),
    [
        (answer(403), True, "blocked"),
        (answer(429), True, "rate_limited"),
        (answer(200, "<html>challenge</html>"), False, "api_changed"),
        (answer(404), True, "api_changed"),
        (TransportError("no route to host"), False, "offline"),
        (answer(502), True, "unexpected"),
    ],
)
async def test_diagnosis_names_the_problem(
    response: Response | Exception, reachable: bool, problem: str
) -> None:
    diagnosis = await client_for(ScriptedTransport(response)).diagnose("be-fr")
    assert (diagnosis.search_ok, diagnosis.reachable, diagnosis.problem) == (
        False,
        reachable,
        problem,
    )


# The weekly canary, against recorded answers


async def test_canary_passes_on_answers_shaped_like_today() -> None:
    transport = ScriptedTransport(
        recorded("search_nl_since"), recorded("search_nl"), recorded("vip_nl")
    )
    problems = await check_site(client_for(transport), "nl", gap_s=0)
    # The recorded listing was placed long before "the last hour" of the test run.
    assert [p for p in problems if "outside the offeredSince window" not in p] == []


async def test_canary_notices_when_the_time_window_stops_narrowing() -> None:
    transport = ScriptedTransport(recorded("search_nl"), recorded("search_nl"), recorded("vip_nl"))
    problems = await check_site(client_for(transport), "nl", gap_s=0)
    assert any("offeredSince no longer narrows" in p for p in problems)


async def test_canary_notices_rows_without_photos() -> None:
    template = json.loads((FIXTURES / "search_nl_since.json").read_text(encoding="utf-8"))["body"]
    rows = [dict(r, pictures=[], imageUrls=[]) for r in template["listings"]]
    windowed = answer(200, {"listings": rows, "totalResultCount": 5})
    transport = ScriptedTransport(windowed, recorded("search_nl"), recorded("vip_nl"))
    problems = await check_site(client_for(transport), "nl", gap_s=0)
    assert "no listing has photos any more" in problems
