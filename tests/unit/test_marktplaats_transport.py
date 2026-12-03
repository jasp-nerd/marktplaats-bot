from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from marktplaats_monitor.marktplaats.transport import HttpxTransport, MockTransport, TransportError

FIXTURES = Path(__file__).parent.parent / "fixtures" / "marktplaats"


def transport_with(handler: Callable[[httpx.Request], httpx.Response]) -> HttpxTransport:
    transport = HttpxTransport()
    transport._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return transport


async def test_repeated_parameters_all_go_out_in_order() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    transport = transport_with(handler)
    await transport.request(
        "GET",
        "https://www.marktplaats.nl/lrp/api/search",
        headers={},
        params=[("attributesById[]", "31"), ("attributesById[]", "32")],
    )
    assert seen[0].url.params.get_list("attributesById[]") == ["31", "32"]


async def test_post_is_sent_as_post() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(200, json={})

    await transport_with(handler).request(
        "POST", "https://app.marktplaats.nl/app/vip/v4/item/m1", headers={}
    )
    assert methods == ["POST"]


async def test_redirects_are_left_alone_unless_asked() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "link.marktplaats.nl":
            return httpx.Response(302, headers={"location": "https://www.marktplaats.nl/m1"})
        return httpx.Response(200, text="page")

    transport = transport_with(handler)
    held = await transport.request("GET", "https://link.marktplaats.nl/m1", headers={})
    followed = await transport.request(
        "GET", "https://link.marktplaats.nl/m1", headers={}, follow_redirects=True
    )
    assert (held.status_code, followed.url) == (302, "https://www.marktplaats.nl/m1")


async def test_a_timeout_without_a_message_still_says_what_happened() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("", request=request)

    with pytest.raises(TransportError, match="ReadTimeout"):
        await transport_with(handler).request("GET", "https://www.marktplaats.nl/", headers={})


async def test_mock_mode_answers_each_kind_of_request_from_its_own_file(tmp_path: Path) -> None:
    for name in ("search", "listing"):
        source = FIXTURES / ("search_nl_since.json" if name == "search" else "vip_404.json")
        (tmp_path / f"{name}.json").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    mock = MockTransport(tmp_path)
    search = await mock.request("GET", "https://www.marktplaats.nl/lrp/api/search", headers={})
    listing = await mock.request(
        "POST", "https://app.marktplaats.nl/app/vip/v4/item/m1", headers={}
    )
    assert (search.status_code, "listings" in search.json(), listing.status_code) == (
        200,
        True,
        404,
    )


async def test_mock_mode_walks_through_a_list_and_repeats_the_last(tmp_path: Path) -> None:
    (tmp_path / "search.json").write_text(
        json.dumps([{"status": 403}, {"status": 200, "body": {"listings": []}}]), encoding="utf-8"
    )
    mock = MockTransport(tmp_path)
    url = "https://www.marktplaats.nl/lrp/api/search"
    statuses = [(await mock.request("GET", url, headers={})).status_code for _ in range(3)]
    assert statuses == [403, 200, 200]


async def test_mock_mode_without_a_file_is_a_transport_error(tmp_path: Path) -> None:
    with pytest.raises(TransportError):
        await MockTransport(tmp_path).request("GET", "https://www.marktplaats.nl/", headers={})
