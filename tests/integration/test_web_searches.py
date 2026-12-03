"""Zoekopdrachten: the list, one search's page, the editor, and the live preview."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from marktplaats_monitor.ai.config import preset as ai_preset
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.marktplaats import taxonomy
from marktplaats_monitor.marktplaats.errors import BlockedError
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.web import preview, security
from tests.fakes import listing
from tests.integration.web_kit import MarketFake, Outgoing, add_search, text_of

LINK = "https://www.marktplaats.nl/q/iphone+15+pro/#PriceCentsFrom:30000|PriceCentsTo:70000"


@pytest.fixture(autouse=True)
def _no_preview_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preview, "MIN_GAP_S", 0.0)


def changed(web: TestClient) -> bool:
    flag: bool = web.app.state.ctx.searches_changed.is_set()  # type: ignore[attr-defined]
    web.app.state.ctx.searches_changed.clear()  # type: ignore[attr-defined]
    return flag


def form(**fields: str | list[str]) -> dict[str, str | list[str]]:
    """The editor's form as a browser posts it: defaults, then the test's own fields."""
    values: dict[str, str | list[str]] = {
        "name": "",
        "url": "",
        "site": "nl",
        "query": "",
        "interval_s": "5",
        "route_all": "1",
        "include_scope": "title",
        "exclude_scope": "title",
        "ai_mode": "off",
    }
    values.update(fields)
    return values


async def with_find(repo: Repo, search_id: int, *, title: str = "Gazelle Tour") -> None:
    search = await repo.searches.get(search_id)
    assert search is not None
    await repo.listings.record_check(
        search,
        [
            Decision(listing("m1", title=title), "sent"),
            Decision(
                listing("m2", title="Fiets van een winkel"),
                "skipped",
                reason="business",
                params={},
            ),
        ],
        at=int(time.time()),
        window_from_ms=None,
    )


# --- The list --------------------------------------------------------------------------


async def test_the_list_shows_each_search_with_its_line(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets", filters={"max_price_cents": 30_000})
    await with_find(repo, search_id)

    page = web.get("/searches")

    assert page.status_code == 200
    words = text_of(page.text)
    assert "Racefiets" in words
    assert "racefiets · tot € 300" in words
    assert "marktplaats.nl" in words
    assert "https://images.marktplaats.com/m1.jpg" in page.text


async def test_the_top_bar_says_everything_is_paused_not_zero_searches(
    web: TestClient, repo: Repo
) -> None:
    search_id = await add_search(repo, "Racefiets")
    await repo.searches.set_paused(search_id, True)

    words = text_of(web.get("/searches").text)

    assert ("Alles staat op pauze" in words, "0 zoekopdrachten" in words) == (True, False)


async def test_a_paused_feed_does_not_promise_new_listings_within_seconds(
    web: TestClient, repo: Repo
) -> None:
    search_id = await add_search(repo, "Racefiets")
    await with_find(repo, search_id)
    await repo.searches.set_paused(search_id, True)

    assert "4 tot 8 seconden" not in text_of(web.get("/").text)


async def test_the_list_names_a_searchs_category(web: TestClient, repo: Repo) -> None:
    spec = SearchSpec(site="nl", l1_category_id=445, l2_category_ids=(464,))
    await add_search(repo, "Fietsen", spec=spec)

    assert "Racefietsen" in text_of(web.get("/searches").text)


async def test_the_list_says_where_a_search_sends(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")
    telegram = await repo.destinations.add(kind="telegram", name="Mijn telefoon", config={})
    await repo.destinations.add(kind="discord", name="Server", config={})
    await repo.destinations.set_routes("search", search_id, [telegram], route_all=False)

    assert "Mijn telefoon" in text_of(web.get("/searches").text)


# --- Creating ----------------------------------------------------------------------------


async def test_a_search_from_words_is_stored_and_wakes_the_scheduler(
    web: TestClient, repo: Repo
) -> None:
    answer = web.post(
        "/searches",
        data=form(query="gazelle tour", max_price_cents="250", exclude_terms="kapot, defect"),
        follow_redirects=False,
    )

    assert answer.status_code == 303
    (search,) = await repo.searches.all()
    assert answer.headers["location"] == f"/searches/{search.id}"
    assert search.name == "Gazelle tour"
    assert search.spec == SearchSpec(site="nl", query="gazelle tour")
    assert search.filters.max_price_cents == 25_000
    assert search.filters.exclude_terms == ("kapot", "defect")
    assert search.source_url.startswith("https://www.marktplaats.nl/q/gazelle")
    assert changed(web)


async def test_a_pasted_link_keeps_everything_it_asks(
    web: TestClient, repo: Repo, market: MarketFake
) -> None:
    answer = web.post("/searches", data=form(url=LINK, name="Telefoon"), follow_redirects=False)

    assert answer.status_code == 303
    (search,) = await repo.searches.all()
    assert search.source_url == LINK
    assert search.spec.query == "iphone 15 pro"
    assert search.spec.ranges == ("PriceCents:30000:70000",)
    assert market.resolved == [LINK]


async def test_a_pasted_link_prefills_the_editor(web: TestClient, market: MarketFake) -> None:
    page = web.get("/searches/new", params={"url": LINK})

    assert page.status_code == 200
    assert 'value="iphone 15 pro"' in page.text
    assert market.resolved == [LINK]


def test_a_category_link_is_named_after_its_subcategory(web: TestClient) -> None:
    link = "https://www.marktplaats.nl/l/fietsen-en-brommers/fietsen-racefietsen/"

    page = web.get("/searches/new", params={"url": link})

    assert 'value="Racefietsen"' in page.text


def test_words_prefill_the_editor(web: TestClient) -> None:
    assert 'value="racefiets"' in web.get("/searches/new", params={"q": "racefiets"}).text


def test_a_link_to_one_listing_is_explained_in_dutch(web: TestClient) -> None:
    page = web.get(
        "/searches/new",
        params={
            "url": "https://www.marktplaats.nl/v/fietsen/fietsen-racefietsen/m2123456789-gazelle"
        },
    )

    assert "niet naar een zoekopdracht" in text_of(page.text)


async def test_a_search_without_words_or_category_is_refused(web: TestClient, repo: Repo) -> None:
    answer = web.post("/searches", data=form())

    assert answer.status_code == 400
    assert "geen zoekwoorden en geen categorie" in text_of(answer.text)
    assert await repo.searches.all() == []
    assert not changed(web)


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"min_price_cents": "500", "max_price_cents": "100"}, "minimumprijs is hoger"),
        ({"max_price_cents": "veel"}, "Dat is geen prijs"),
        ({"postcode": "nergens", "distance_km": "10"}, "geen postcode"),
        ({"regex": "(open"}, "Dat patroon werkt niet"),
        ({"ai_mode": "gate"}, "Beschrijf wat je zoekt"),
        ({"quiet_start": "23:00"}, "begin en een eind"),
    ],
)
async def test_field_problems_come_back_in_dutch(
    web: TestClient, repo: Repo, fields: dict[str, str], says: str
) -> None:
    answer = web.post("/searches", data=form(query="fiets", **fields))

    assert answer.status_code == 400
    assert says in text_of(answer.text)
    assert 'value="fiets"' in answer.text
    assert await repo.searches.all() == []


async def test_the_same_search_twice_names_the_first(web: TestClient, repo: Repo) -> None:
    await add_search(repo, "Racefiets")

    answer = web.post("/searches", data=form(query="racefiets", name="Nog een"))

    assert answer.status_code == 400
    assert "bestaat al: Racefiets" in text_of(answer.text)


async def test_choosing_destinations_needs_at_least_one(web: TestClient, repo: Repo) -> None:
    await repo.destinations.add(kind="telegram", name="Telefoon", config={})

    answer = web.post("/searches", data=form(query="fiets", route_all="0"))

    assert answer.status_code == 400
    assert "minstens één plek" in text_of(answer.text)


async def test_chosen_destinations_are_routed(web: TestClient, repo: Repo) -> None:
    phone = await repo.destinations.add(kind="telegram", name="Telefoon", config={})
    await repo.destinations.add(kind="discord", name="Server", config={})

    web.post("/searches", data=form(query="fiets", route_all="0", dest_ids=[str(phone)]))

    (search,) = await repo.searches.all()
    assert not search.route_all
    assert await repo.destinations.chosen("search", search.id) == [phone]


# --- Editing -----------------------------------------------------------------------------


async def test_editing_keeps_what_the_link_asked(web: TestClient, repo: Repo) -> None:
    web.post("/searches", data=form(url=LINK, name="Telefoon"))
    (search,) = await repo.searches.all()

    page = web.get(f"/searches/{search.id}/edit")
    assert page.status_code == 200
    assert 'value="Telefoon"' in page.text

    answer = web.post(
        f"/searches/{search.id}",
        data=form(
            url=LINK,
            name="Nieuwe telefoon",
            query="iphone 15 pro",
            interval_s="10",
            # The price the link asked for, as the edit page shows it.
            min_price_cents="300",
            max_price_cents="700",
        ),
        follow_redirects=False,
    )

    assert answer.status_code == 303
    saved = await repo.searches.get(search.id)
    assert saved is not None
    assert saved.name == "Nieuwe telefoon"
    assert saved.interval_s == 10
    assert saved.spec == search.spec
    assert saved.source_url == LINK
    assert changed(web)


async def test_the_editor_shows_the_price_a_link_asked_for(web: TestClient, repo: Repo) -> None:
    web.post("/searches", data=form(url=LINK, name="Telefoon"))
    (search,) = await repo.searches.all()

    page = web.get(f"/searches/{search.id}/edit").text

    assert ('value="700"' in page, 'value="300"' in page) == (True, True)


async def test_raising_a_links_maximum_in_the_editor_asks_marktplaats_for_it(
    web: TestClient, repo: Repo
) -> None:
    web.post("/searches", data=form(url=LINK, name="Telefoon"))
    (search,) = await repo.searches.all()

    web.post(
        f"/searches/{search.id}",
        data=form(url=LINK, query="iphone 15 pro", min_price_cents="300", max_price_cents="900"),
    )

    saved = await repo.searches.get(search.id)
    assert saved is not None
    assert saved.spec.ranges == ("PriceCents:30000:90000",)


async def test_editing_the_words_makes_a_new_link(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")
    search = await repo.searches.get(search_id)
    assert search is not None

    web.post(f"/searches/{search_id}", data=form(url=search.source_url, query="koersfiets"))

    saved = await repo.searches.get(search_id)
    assert saved is not None
    assert saved.spec.query == "koersfiets"
    assert "koersfiets" in saved.source_url


async def test_the_editor_offers_the_category_filters(
    web: TestClient, repo: Repo, market: MarketFake
) -> None:
    market.facet_answers = (
        taxonomy.Facet(
            key="brand",
            label="Merk",
            kind="options",
            values=(taxonomy.FacetValue(id=1234, key="gazelle", label="Gazelle", count=17),),
        ),
    )
    search_id = await add_search(
        repo, "Fietsen", spec=SearchSpec(site="nl", query="fiets", l1_category_id=445)
    )

    page = web.get(f"/searches/{search_id}/edit")

    assert "Gazelle" in text_of(page.text)
    assert 'name="facets_shown"' in page.text


def test_a_missing_search_is_not_found(web: TestClient) -> None:
    assert web.get("/searches/999").status_code == 404
    assert web.get("/searches/999/edit").status_code == 404
    assert web.post("/searches/999/delete").status_code == 404


# --- Pause, copy, delete -------------------------------------------------------------------


async def test_the_switch_pauses_and_resumes_with_json(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    answer = web.post(f"/searches/{search_id}/pause", json={"paused": True})

    assert answer.json()["ok"] is True
    assert "gepauzeerd" in answer.json()["message"] or "pauze" in answer.json()["message"]
    search = await repo.searches.get(search_id)
    assert search is not None and search.paused
    assert changed(web)

    web.post(f"/searches/{search_id}/pause", json={"paused": False})
    search = await repo.searches.get(search_id)
    assert search is not None and not search.paused


async def test_the_switch_answers_with_the_rows_new_status(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    answer = web.post(f"/searches/{search_id}/pause", json={"paused": True}).json()

    assert (answer["status"], answer["status_text"]) == ("paused", "Gepauzeerd")


async def test_the_page_pauses_with_a_form(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    answer = web.post(
        f"/searches/{search_id}/pause", data={"paused": "true"}, follow_redirects=False
    )

    assert answer.status_code == 303
    assert answer.headers["location"] == f"/searches/{search_id}"
    search = await repo.searches.get(search_id)
    assert search is not None and search.paused


async def test_duplicating_opens_the_paused_copy(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    answer = web.post(f"/searches/{search_id}/duplicate", follow_redirects=False)

    assert answer.status_code == 303
    copy = next(s for s in await repo.searches.all() if s.id != search_id)
    assert answer.headers["location"] == f"/searches/{copy.id}/edit"
    assert copy.name == "Racefiets (kopie)"
    assert copy.paused
    assert changed(web)


async def test_deleting_removes_the_search(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    answer = web.post(f"/searches/{search_id}/delete", follow_redirects=False)

    assert answer.status_code == 303
    assert answer.headers["location"] == "/searches"
    assert await repo.searches.get(search_id) is None
    assert changed(web)
    assert "Racefiets is verwijderd." in web.get("/searches").text


# --- One search's page ------------------------------------------------------------------


async def test_the_finds_tab_lists_what_was_sent(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")
    await with_find(repo, search_id)

    page = web.get(f"/searches/{search_id}")

    assert page.status_code == 200
    words = text_of(page.text)
    assert "Gazelle Tour" in words
    assert "Fiets van een winkel" not in words


async def test_the_skipped_tab_says_why(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")
    await with_find(repo, search_id)

    words = text_of(web.get(f"/searches/{search_id}", params={"tab": "skipped"}).text)

    assert "Fiets van een winkel" in words
    assert "van een bedrijf" in words


async def test_the_health_tab_tells_the_story(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    words = text_of(web.get(f"/searches/{search_id}", params={"tab": "health"}).text)

    assert "Zoekopdracht aangemaakt" in words


@pytest.mark.parametrize(("choice", "at_least_s"), [("1h", 3500), ("morning", 60)])
async def test_the_page_mutes_a_search_for_a_while(
    web: TestClient, repo: Repo, choice: str, at_least_s: int
) -> None:
    search_id = await add_search(repo, "Racefiets")

    answer = web.post(f"/searches/{search_id}/mute", data={"for": choice}, follow_redirects=False)

    search = await repo.searches.get(search_id)
    assert search is not None and search.muted_until is not None
    assert (answer.status_code, search.muted_until > time.time() + at_least_s) == (303, True)


async def test_a_muted_search_says_until_when_and_can_be_unmuted(
    web: TestClient, repo: Repo
) -> None:
    search_id = await add_search(repo, "Racefiets")
    web.post(f"/searches/{search_id}/mute", data={"for": "1h"})
    assert "Stil tot" in text_of(web.get(f"/searches/{search_id}").text)

    web.post(f"/searches/{search_id}/mute", data={"for": "off"})

    search = await repo.searches.get(search_id)
    assert search is not None and search.muted_until is None


async def test_an_unknown_mute_choice_is_refused(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    assert web.post(f"/searches/{search_id}/mute", data={"for": "forever"}).status_code == 400


async def test_the_health_tab_gives_the_feed_address(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    words = text_of(web.get(f"/searches/{search_id}", params={"tab": "health"}).text)

    assert f"/rss/{search_id}.xml" in words


async def test_with_a_password_the_feed_address_carries_its_key(
    make_web: Callable[..., TestClient], repo: Repo
) -> None:
    search_id = await add_search(repo, "Racefiets")
    signed_in = make_web(web_auth_token=SecretStr("a-long-password"))
    key = await security.feed_key(repo)

    page = signed_in.get(f"/searches/{search_id}", params={"tab": "health"})

    assert f"/rss/{search_id}.xml?key={key}" in page.text


async def test_the_skipped_tab_says_how_much_got_through(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")
    await with_find(repo, search_id)

    words = text_of(web.get(f"/searches/{search_id}", params={"tab": "skipped"}).text)

    assert "50% van de nieuwe advertenties kwam door je filters" in words


# --- The live preview ---------------------------------------------------------------------


def test_a_preview_counts_and_backtests(web: TestClient, market: MarketFake) -> None:
    market.add(
        listing("m1", title="Gazelle Tour", price_cents=20_000),
        listing("m2", title="Gazelle Ultimate", price_cents=90_000),
        listing("m3", title="Gazelle kapot", price_cents=5_000),
    )

    data = web.post(
        "/api/preview",
        data=form(query="gazelle", max_price_cents="500", exclude_terms="kapot"),
    ).json()

    assert data["error"] is None
    assert data["count_text"] == "3 te koop nu"
    # The examples are what the search would send: the dearer and the excluded one are not.
    assert [item["title"] for item in data["items"]] == ["Gazelle Tour"]
    assert data["backtest"] == 1
    assert sorted(data["removed"]) == ["te duur: 1", "uitgesloten woord: 1"]
    (newest, day) = market.searches
    assert newest.since_ms is None
    assert day.since_ms is not None


def test_the_wizard_can_preview_with_json(web: TestClient, market: MarketFake) -> None:
    market.add(listing("m1", price_cents=20_000), listing("m2", price_cents=90_000))

    data = web.post(
        "/api/preview", json={"mode": "words", "query": "fiets", "url": LINK, "max_price": "300"}
    ).json()

    assert data["backtest"] == 1
    assert market.searches[0].spec.query == "fiets"


def test_the_same_preview_is_answered_from_memory(web: TestClient, market: MarketFake) -> None:
    web.post("/api/preview", data=form(query="fiets"))
    web.post("/api/preview", data=form(query="fiets"))

    assert len(market.searches) == 2


def test_a_preview_explains_a_problem(web: TestClient, market: MarketFake) -> None:
    data = web.post("/api/preview", data=form()).json()
    assert "geen zoekwoorden" in data["error"]

    data = web.post("/api/preview", data=form(query="fiets", max_price_cents="veel")).json()
    assert "Dat is geen prijs" in data["error"]

    market.errors.append(BlockedError("no"))
    data = web.post("/api/preview", data=form(query="racefiets")).json()
    assert "Opslaan kan wel" in data["error"]
    assert market.searches  # it did ask


def test_without_marktplaats_the_preview_says_why(make_web: object) -> None:
    web = make_web(client=None)  # type: ignore[operator]

    data = web.post("/api/preview", data=form(query="fiets")).json()

    assert "alleen als de monitor zelf draait" in data["error"]


# --- Categories --------------------------------------------------------------------------


def test_subcategories_come_from_the_taxonomy(web: TestClient) -> None:
    data = web.get("/api/categories/nl/445").json()

    assert data["categories"]
    assert {"id", "name"} == set(data["categories"][0])
    assert web.get("/api/categories/xx/445").status_code == 404


# --- Today's numbers -------------------------------------------------------------------


async def test_the_page_counts_todays_finds(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")
    await with_find(repo, search_id)

    words = text_of(web.get(f"/searches/{search_id}").text)

    assert "1 Vandaag 0 Gisteren 1 Deze week" in words
    weekday = ("ma", "di", "wo", "do", "vr", "za", "zo")[datetime.now(UTC).weekday()]
    assert f"{weekday} " in words


def test_a_busy_day_is_estimated_from_the_page_it_read(web: TestClient, market: MarketFake) -> None:
    """One page holds 30 listings; saying "2 alerts" for a search with 300 a day would lie."""
    market.add(listing("m1", price_cents=20_000), listing("m2", price_cents=90_000))
    market.total = 300

    data = web.post("/api/preview", json={"mode": "words", "query": "fiets", "max_price": "300"})

    assert (data.json()["backtest"], data.json()["backtest_about"]) == (150, True)


# --- A pasted link fills the editor -------------------------------------------------------


def test_a_pasted_link_fills_the_fields_without_saving(web: TestClient) -> None:
    page = web.post("/searches/new/fill", data=form(url=LINK, query="something else", name="Mine"))

    assert (page.status_code, 'value="iphone 15 pro"' in page.text) == (200, True)


def test_filling_from_a_link_says_so(web: TestClient) -> None:
    page = web.post("/searches/new/fill", data=form(url=LINK)).text

    assert 'data-flash="Ingevuld vanuit de link.' in page


def test_filling_from_a_link_puts_its_price_in_the_price_fields(web: TestClient) -> None:
    page = web.post("/searches/new/fill", data=form(url=LINK)).text

    assert ('value="300"' in page, 'value="700"' in page) == (True, True)


async def test_filling_from_a_link_saves_nothing(web: TestClient, repo: Repo) -> None:
    web.post("/searches/new/fill", data=form(url=LINK))

    assert await repo.searches.all() == []


def test_a_link_that_is_not_a_search_says_so_when_filling(web: TestClient) -> None:
    page = web.post("/searches/new/fill", data=form(url="https://example.org/x"))

    assert (page.status_code, "Marktplaats" in text_of(page.text)) == (400, True)


async def test_a_field_changed_after_filling_from_a_link_is_kept(
    web: TestClient, repo: Repo
) -> None:
    web.post(
        "/searches",
        data=form(
            url=LINK,
            filled_from=LINK,
            query="iphone 15",
            min_price_cents="300",
            max_price_cents="700",
        ),
    )

    (search,) = await repo.searches.all()
    assert (search.spec.query, search.spec.ranges) == ("iphone 15", ("PriceCents:30000:70000",))


async def test_a_link_unchanged_since_filling_is_kept_as_the_source(
    web: TestClient, repo: Repo
) -> None:
    web.post(
        "/searches",
        data=form(
            url=LINK,
            filled_from=LINK,
            query="iphone 15 pro",
            min_price_cents="300",
            max_price_cents="700",
        ),
    )

    (search,) = await repo.searches.all()
    assert search.source_url == LINK


async def test_editing_a_search_fills_from_a_new_link(web: TestClient, repo: Repo) -> None:
    search_id = await add_search(repo, "Racefiets")

    page = web.post(f"/searches/{search_id}/fill", data=form(url=LINK, query="racefiets"))

    assert 'value="iphone 15 pro"' in page.text


def test_the_preview_follows_fields_changed_after_filling(
    web: TestClient, market: MarketFake
) -> None:
    web.post("/api/preview", data=form(url=LINK, filled_from=LINK, query="ipad"))

    assert market.searches[0].spec.query == "ipad"


# --- Describe what you want, get a search ---------------------------------------------------

PLAN = {
    "query": "racefiets",
    "synonyms": ["koersfiets"],
    "l1_category": "Fietsen en Brommers",
    "l2_category": "Fietsen | Racefietsen",
    "price_min_eur": None,
    "price_max_eur": 300,
    "exclude_words": ["dames", "kinder"],
    "requirements": ["Framemaat 55 tot 57"],
    "refined_wish": "Racefiets met framemaat 55 tot 57, tot 300 euro, geen damesfiets.",
}
DESCRIPTION = "racefiets voor iemand van 1,80 m, max 300 euro, geen damesfiets"


async def _connect_ai(web: TestClient, **config: object) -> None:
    hub = web.app.state.ctx.ai  # type: ignore[attr-defined]
    cfg = ai_preset("openai").config(api_key="sk-test-made-up-key-0000")  # gitleaks:allow (made up)
    await hub.save(cfg.model_copy(update=config), preset="openai")


def _answer_plan(outgoing: Outgoing, plan: Mapping[str, object]) -> None:
    outgoing.answer(
        "/chat/completions",
        200,
        {
            "model": "gpt-test",
            "choices": [{"message": {"role": "assistant", "content": json.dumps(plan)}}],
            "usage": {"prompt_tokens": 9000, "completion_tokens": 120},
        },
    )


def test_without_ai_the_new_search_page_points_to_the_ai_settings(web: TestClient) -> None:
    page = text_of(web.get("/searches/new").text)

    assert ("Zet AI aan bij Instellingen" in page, "Maak een voorstel" in page) == (True, False)


async def test_with_ai_the_new_search_page_offers_to_describe(web: TestClient) -> None:
    await _connect_ai(web)

    page = text_of(web.get("/searches/new").text)

    assert "Beschrijf wat je zoekt" in page


async def test_editing_a_search_does_not_offer_to_describe(web: TestClient, repo: Repo) -> None:
    await _connect_ai(web)
    search_id = await add_search(repo)

    assert "Beschrijf wat je zoekt" not in text_of(web.get(f"/searches/{search_id}/edit").text)


async def test_a_description_becomes_a_proposal_in_the_editor(
    web: TestClient, outgoing: Outgoing
) -> None:
    await _connect_ai(web)
    _answer_plan(outgoing, PLAN)

    page = web.post("/searches/new/plan", data=form(describe=DESCRIPTION)).text

    assert [
        'value="racefiets"' in page,
        '<option value="445" selected>' in page,
        '<option value="464" selected>' in page,
        'value="300"' in page,
        'value="dames, kinder"' in page,
        "framemaat 55 tot 57, tot 300 euro" in page,
        'value="annotate" checked' in page,
    ] == [True] * 7


async def test_a_proposal_asks_to_be_checked_and_is_not_saved(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    await _connect_ai(web)
    _answer_plan(outgoing, PLAN)

    page = text_of(web.post("/searches/new/plan", data=form(describe=DESCRIPTION)).text)

    assert ("Kijk de velden na" in page, await repo.searches.all()) == (True, [])


async def test_the_model_is_given_the_description_and_the_categories(
    web: TestClient, outgoing: Outgoing
) -> None:
    await _connect_ai(web)
    _answer_plan(outgoing, PLAN)

    web.post("/searches/new/plan", data=form(describe=DESCRIPTION))

    body = json.loads(outgoing.requests[-1].content)
    prompt = json.dumps(body["messages"], ensure_ascii=False)
    assert (DESCRIPTION in prompt, "Fietsen | Racefietsen" in prompt) == (True, True)


async def test_a_proposal_keeps_what_else_was_typed(web: TestClient, outgoing: Outgoing) -> None:
    await _connect_ai(web)
    _answer_plan(outgoing, PLAN)

    page = web.post(
        "/searches/new/plan", data=form(describe=DESCRIPTION, name="Fiets voor Sam")
    ).text

    assert 'value="Fiets voor Sam"' in page


async def test_a_failing_ai_says_why_under_the_description(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    await _connect_ai(web)
    outgoing.answer("/chat/completions", 401, {"error": {"message": "invalid api key"}})

    answer = web.post("/searches/new/plan", data=form(describe=DESCRIPTION))

    assert answer.status_code == 400
    assert "kent deze sleutel niet" in text_of(answer.text)
    assert await repo.searches.all() == []


async def test_a_spent_budget_stops_a_proposal(web: TestClient, outgoing: Outgoing) -> None:
    await _connect_ai(web, daily_budget_usd=0.0)

    answer = web.post("/searches/new/plan", data=form(describe=DESCRIPTION))

    assert ("daglimiet voor AI is bereikt" in text_of(answer.text), outgoing.requests) == (
        True,
        [],
    )


async def test_an_empty_description_asks_for_one(web: TestClient, outgoing: Outgoing) -> None:
    await _connect_ai(web)

    answer = web.post("/searches/new/plan", data=form(describe="  "))

    assert ("Beschrijf eerst wat je zoekt" in text_of(answer.text), outgoing.requests) == (
        True,
        [],
    )


async def test_a_proposal_without_words_or_category_says_so(
    web: TestClient, outgoing: Outgoing
) -> None:
    await _connect_ai(web)
    _answer_plan(outgoing, {"query": "", "refined_wish": "iets moois"})

    answer = web.post("/searches/new/plan", data=form(describe="iets moois"))

    assert "kwam niet tot een zoekopdracht" in text_of(answer.text)


def test_without_ai_a_proposal_is_refused(web: TestClient) -> None:
    answer = web.post("/searches/new/plan", data=form(describe=DESCRIPTION))

    assert (answer.status_code, "nog geen AI ingesteld" in text_of(answer.text)) == (400, True)
