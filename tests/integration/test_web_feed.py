"""Vondsten: the feed, the actions on one find, the live stream, Volgen, and the downloads."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from marktplaats_monitor.ai.judge import Requirement, Verdict
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.i18n import t
from marktplaats_monitor.marktplaats.models import Listing
from marktplaats_monitor.web import security
from marktplaats_monitor.web.routes import finds
from tests.conftest import LOCAL_CLIENT
from tests.fakes import listing
from tests.integration.web_kit import BASE, add_search, text_of

JSON = {"Accept": "application/json"}


async def found(repo: Repo, search_id: int, *items: Listing, at: int | None = None) -> None:
    """What a check of the search would store for these new listings."""
    search = await repo.searches.get(search_id)
    assert search is not None
    await repo.listings.record_check(
        search,
        [Decision(item, "sent") for item in items],
        at=at or int(time.time()),
        window_from_ms=None,
    )


async def seeded(repo: Repo, *items: Listing) -> int:
    search_id = await add_search(repo)
    await found(repo, search_id, *(items or (listing("m1", title="Gazelle Tour"),)))
    return search_id


def hidden_chip_shown(page: str) -> bool:
    """The Hidden chip is always in the page, so hiding a find can show it; is it showing?"""
    chip = re.search(r"<button[^>]*data-hidden-chip[^>]*>", page)
    return chip is not None and " hidden>" not in chip.group(0)


def mark(web: TestClient, key: str, value: str) -> Any:
    return web.post(f"/api/items/{key}/mark", json={"mark": value}, headers=JSON)


# --- The page ------------------------------------------------------------------------------


def test_a_fresh_install_opens_the_setup(web: TestClient) -> None:
    answer = web.get("/", follow_redirects=False)

    assert (answer.status_code, answer.headers["location"]) == (303, "/welcome")


async def test_after_setup_an_empty_feed_is_shown_not_the_setup(
    web: TestClient, repo: Repo
) -> None:
    await repo.settings.update(onboarded=True)

    assert web.get("/", follow_redirects=False).status_code == 200


async def test_finds_show_on_the_page_with_their_search(web: TestClient, repo: Repo) -> None:
    await seeded(repo, listing("m1", title="Gazelle Tour"), listing("m2", title="Batavus Fiets"))

    page = text_of(web.get("/").text)

    assert ("Gazelle Tour" in page, "Batavus Fiets" in page, "Racefiets" in page) == (
        True,
        True,
        True,
    )


async def judged(repo: Repo) -> int:
    """A find whose search has a wish, and the AI's verdict on it with a checklist."""
    search_id = await add_search(repo, ai_wish="Racefiets maat 56, max 300", ai_mode="annotate")
    await found(repo, search_id, listing("m1", title="Gazelle Tour"))
    search = await repo.searches.get(search_id)
    assert search is not None and search.wish_hash is not None
    verdict = Verdict(
        decision="maybe",
        summary="Mooie fiets, maat onbekend.",
        reasons=("De prijs past.",),
        requirements=(
            Requirement(text="Framemaat 56", status="unknown"),
            Requirement(text="Maximaal € 300", status="met"),
            Requirement(text="Geen damesfiets", status="met"),
        ),
        fair_price_low_cents=20000,
        fair_price_high_cents=30000,
        price_label="good",
        red_flags=("Nieuw account",),
        ask_seller="Welke framemaat is het?",
        model="test-model",
        cost_usd=None,
        ms=900,
    )
    await repo.ai.record(
        search_id, "nl:m1", wish_hash=search.wish_hash, model=verdict.model,
        decision=verdict.decision, verdict=verdict.model_dump(mode="json"), cost_usd=None,
    )  # fmt: skip
    return search_id


async def test_a_verdict_says_how_many_requirements_the_find_meets(
    web: TestClient, repo: Repo
) -> None:
    await judged(repo)

    page = text_of(web.get("/").text)

    assert "Waarom? 2 van 3 eisen" in page


async def test_a_verdicts_checklist_reasons_and_question_are_on_the_feed(
    web: TestClient, repo: Repo
) -> None:
    await judged(repo)

    page = text_of(web.get("/").text)

    assert [
        "Framemaat 56 Staat er niet bij" in page,
        "De prijs past." in page,
        "Let op: Nieuw account" in page,
        "Vraag de verkoper: Welke framemaat is het?" in page,
    ] == [True, True, True, True]


async def test_the_search_page_shows_the_verdicts_checklist_too(
    web: TestClient, repo: Repo
) -> None:
    search_id = await judged(repo)

    page = text_of(web.get(f"/searches/{search_id}").text)

    assert "Framemaat 56" in page


async def test_a_find_is_new_only_on_the_first_visit(web: TestClient, repo: Repo) -> None:
    await seeded(repo)

    first, second = web.get("/").text, web.get("/").text

    assert ("is-fresh" in first, "is-fresh" in second) == (True, False)


async def test_searching_the_finds_keeps_only_matches(web: TestClient, repo: Repo) -> None:
    await seeded(repo, listing("m1", title="Gazelle Tour"), listing("m2", title="Batavus Fiets"))

    page = text_of(web.get("/?q=batavus").text)

    assert ("Batavus Fiets" in page, "Gazelle Tour" in page) == (True, False)


async def test_a_price_filter_with_letters_says_so_and_stays_off(
    web: TestClient, repo: Repo
) -> None:
    await seeded(repo, listing("m1", title="Gazelle Tour", price_cents=50_000))

    page = text_of(web.get("/?max=veel").text)

    assert (t("web.feed.price_bad", "nl") in page, "Gazelle Tour" in page) == (True, True)


async def test_a_price_filter_keeps_finds_within_it(web: TestClient, repo: Repo) -> None:
    await seeded(
        repo,
        listing("m1", title="Gazelle Tour", price_cents=50_000),
        listing("m2", title="Batavus Fiets", price_cents=9_000),
    )

    page = text_of(web.get("/?max=100").text)

    assert ("Batavus Fiets" in page, "Gazelle Tour" in page) == (True, False)


async def test_cheapest_first_puts_the_cheapest_first(web: TestClient, repo: Repo) -> None:
    await seeded(
        repo,
        listing("m1", title="Gazelle Tour", price_cents=50_000),
        listing("m2", title="Batavus Fiets", price_cents=9_000),
    )

    page = text_of(web.get("/?sort=cheap").text)

    assert page.index("Batavus Fiets") < page.index("Gazelle Tour")


async def test_deal_labels_can_be_switched_off_for_the_whole_dashboard(
    web: TestClient, repo: Repo
) -> None:
    search = await repo.searches.get(await add_search(repo))
    assert search is not None
    cheap = Decision(listing("m1", price_cents=5_000), "sent", typical_price_cents=10_000)
    await repo.listings.record_check(search, [cheap], at=int(time.time()), window_from_ms=None)
    shown = "data-deal" in web.get("/").text

    web.post("/settings", data={"deal_badges": "off"}, headers=JSON)

    assert (shown, "data-deal" in web.get("/").text) == (True, False)


async def test_deals_only_keeps_the_deals(web: TestClient, repo: Repo) -> None:
    search = await repo.searches.get(await add_search(repo))
    assert search is not None
    await repo.listings.record_check(
        search,
        [
            Decision(
                listing("m1", title="Koopje", price_cents=5_000), "sent", typical_price_cents=10_000
            ),
            Decision(
                listing("m2", title="Duur", price_cents=20_000), "sent", typical_price_cents=10_000
            ),
        ],
        at=int(time.time()),
        window_from_ms=None,
    )

    page = text_of(web.get("/?show=deals").text)

    assert ("Koopje" in page, "Duur" in page) == (True, False)


async def test_older_finds_page_backwards(
    web: TestClient, repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(finds, "PAGE_SIZE", 2)
    await seeded(repo, *(listing(f"m{i}", title=f"Fiets nummer {i}") for i in range(1, 6)))
    page = web.get("/").text
    cursor = page.split('data-older="', 1)[1].split('"', 1)[0]

    older = web.get(f"/api/finds?before={cursor}", headers=JSON).json()

    assert (older["html"].count("<article"), older["more"] is not None) == (2, True)


async def test_the_hidden_chip_appears_once_something_is_hidden(
    web: TestClient, repo: Repo
) -> None:
    await seeded(repo, listing("m1"), listing("m2"))
    before = hidden_chip_shown(web.get("/").text)

    mark(web, "nl:m1", "hidden")

    assert (before, hidden_chip_shown(web.get("/").text)) == (False, True)


async def test_hiding_the_only_find_keeps_the_toolbar(web: TestClient, repo: Repo) -> None:
    """With nothing visible, the page must not fall back to "nothing found yet"."""
    await seeded(repo)

    mark(web, "nl:m1", "hidden")
    page = text_of(web.get("/").text)

    assert (t("web.feed.empty_title", "nl") in page, t("web.feed.show_hidden", "nl") in page) == (
        False,
        True,
    )


async def test_with_every_search_paused_finds_do_not_promise_new_ones(
    web: TestClient, repo: Repo
) -> None:
    search_id = await add_search(repo)
    await repo.searches.set_paused(search_id, True)

    page = text_of(web.get("/").text)

    assert t("web.feed.empty_paused", "nl") in page


def test_no_page_uses_a_date_format_windows_refuses() -> None:
    """strftime's "%-d" is glibc's; on Windows it raises, and the page answers 500."""
    web = Path(finds.__file__).parents[1]
    offenders = [
        f"{path.relative_to(web)}:{number}"
        for path in web.rglob("*")
        if path.suffix in {".py", ".html"}
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"%-[A-Za-z]", line)
    ]

    assert offenders == []


def test_every_icon_the_pages_use_is_in_the_sprite() -> None:
    web = Path(finds.__file__).parents[1]
    sprite = (web / "templates" / "partials" / "icons.svg").read_text()
    have = set(re.findall(r'id="i-([a-z0-9-]+)"', sprite))
    used: set[str] = set()
    for path in [*(web / "templates").rglob("*.html"), *(web / "static" / "js").rglob("*.js")]:
        text = path.read_text()
        used |= set(re.findall(r'icon\("([a-z0-9-]+)"', text))
        used |= set(re.findall(r"#i-([a-z0-9-]+)", text))

    assert sorted(used - have) == []


async def test_a_crash_inside_the_page_shows_the_error_page(
    web: TestClient, repo: Repo, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seeded(repo)

    async def broken(*_: Any, **__: Any) -> dict[int, int]:
        raise RuntimeError("boom")

    monkeypatch.setattr(finds, "finds_today", broken)
    calm = TestClient(web.app, base_url=BASE, client=LOCAL_CLIENT, raise_server_exceptions=False)
    page = calm.get("/")

    assert (page.status_code, t("web.problem.crashed_title", "nl") in text_of(page.text)) == (
        500,
        True,
    )


# --- Actions on one find -------------------------------------------------------------------


async def test_saving_a_find_shows_it_under_saved(web: TestClient, repo: Repo) -> None:
    await seeded(repo, listing("m1", title="Gazelle Tour"), listing("m2", title="Batavus Fiets"))

    assert mark(web, "nl:m1", "saved").json()["ok"] is True
    saved = text_of(web.get("/?show=saved").text)

    assert ("Gazelle Tour" in saved, "Batavus Fiets" in saved) == (True, False)


async def test_unsaving_takes_it_off_saved(web: TestClient, repo: Repo) -> None:
    await seeded(repo)
    mark(web, "nl:m1", "saved")

    mark(web, "nl:m1", "unsaved")

    assert "Gazelle Tour" not in text_of(web.get("/?show=saved").text)


async def test_hiding_a_find_takes_it_off_the_feed_and_back(web: TestClient, repo: Repo) -> None:
    await seeded(repo)

    mark(web, "nl:m1", "hidden")
    hidden = "Gazelle Tour" in text_of(web.get("/").text)
    listed = "Gazelle Tour" in text_of(web.get("/?show=hidden").text)
    mark(web, "nl:m1", "shown")

    assert (hidden, listed, "Gazelle Tour" in text_of(web.get("/").text)) == (False, True, True)


async def test_a_full_feed_holds_its_empty_card_and_hidden_chip_ready_for_the_last_hide(
    web: TestClient, repo: Repo
) -> None:
    await seeded(repo)

    page = web.get("/").text
    card = re.search(r"<div[^>]*data-feed-empty[^>]*>(.*?)</div>", page, flags=re.S)
    chip = re.search(r"<button[^>]*data-hidden-chip[^>]*>", page)

    assert card is not None and chip is not None
    assert " hidden" in card.group(0).split(">")[0] and " hidden" in chip.group(0)
    assert t("web.feed.all_hidden_title", "nl") in card.group(1)


async def test_a_mark_on_a_missing_listing_is_a_404(web: TestClient, repo: Repo) -> None:
    await seeded(repo)

    assert mark(web, "nl:m404", "saved").status_code == 404


async def test_an_unknown_mark_is_refused(web: TestClient, repo: Repo) -> None:
    await seeded(repo)

    assert mark(web, "nl:m1", "burnt").status_code == 400


async def test_blocking_a_seller_takes_their_finds_off_the_feed(
    web: TestClient, repo: Repo
) -> None:
    await seeded(
        repo,
        listing("m1", title="Gazelle Tour", seller_id=7, seller_name="Piet"),
        listing("m2", title="Batavus Fiets", seller_id=8),
    )

    answer = web.post("/api/items/nl:m1/block-seller", headers=JSON)

    page = text_of(web.get("/").text)
    assert answer.json()["ok"] is True
    assert ("Gazelle Tour" in page, "Batavus Fiets" in page) == (False, True)
    assert ("nl", 7) in await repo.sellers.blocked()


async def test_watching_a_find_adds_a_listing_watch(web: TestClient, repo: Repo) -> None:
    await seeded(repo)

    web.post("/api/items/nl:m1/watch", headers=JSON)

    [watch] = await repo.watches.all()
    assert (watch.kind, watch.target_id, watch.label) == ("listing", "m1", "Gazelle Tour")


async def test_watching_twice_says_so(web: TestClient, repo: Repo) -> None:
    await seeded(repo)
    web.post("/api/items/nl:m1/watch", headers=JSON)

    again = web.post("/api/items/nl:m1/watch", headers=JSON)

    assert (again.status_code, again.json()["message"]) == (409, t("web.watch.already", "nl"))


async def test_following_a_seller_adds_a_seller_watch(web: TestClient, repo: Repo) -> None:
    await seeded(repo, listing("m1", seller_id=42, seller_name="Anna"))

    web.post("/api/items/nl:m1/follow-seller", headers=JSON)

    [watch] = await repo.watches.all()
    assert (watch.kind, watch.target_id, watch.label) == ("seller", "42", "Anna")


async def test_following_a_seller_names_them_in_the_reply(web: TestClient, repo: Repo) -> None:
    await seeded(repo, listing("m1", seller_id=42, seller_name="Anna"))

    answer = web.post("/api/items/nl:m1/follow-seller", headers=JSON).json()

    assert answer["message"].startswith("Je volgt nu Anna.")


async def test_asking_the_ai_without_one_says_how(web: TestClient, repo: Repo) -> None:
    await seeded(repo)

    answer = web.post("/api/items/nl:m1/ai", headers=JSON).json()

    assert answer == {"ok": False, "message": t("web.feed.ai_off", "nl")}


async def test_hiding_the_support_card_is_remembered(web: TestClient, repo: Repo) -> None:
    await repo.settings.update(onboarded=True)

    answer = web.post("/support/hide", follow_redirects=False)

    assert (answer.status_code, await repo.state.get("support_opted_out")) == (303, "1")


# --- The live stream ------------------------------------------------------------------------


@pytest.fixture
def short_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream that ends by itself, so the test client can read all of it."""
    monkeypatch.setattr(finds, "LIVE_MAX_S", 0.3)
    monkeypatch.setattr(finds, "LIVE_POLL_S", 0.05)


def events(body: str) -> list[dict[str, Any]]:
    return [
        json.loads(line.removeprefix("data: "))
        for line in body.splitlines()
        if line.startswith("data: ")
    ]


@pytest.mark.usefixtures("short_streams")
async def test_the_live_stream_sends_new_finds(web: TestClient, repo: Repo) -> None:
    await seeded(repo, listing("m1", title="Gazelle Tour"), listing("m2", title="Batavus Fiets"))

    body = web.get("/api/live?after=0").text

    sent = events(body)
    assert [e["id"] for e in sent] == ["nl:m1", "nl:m2"]
    assert "Batavus Fiets" in sent[1]["html"]
    assert "event: find" in body


@pytest.mark.usefixtures("short_streams")
async def test_the_live_stream_resumes_from_the_last_event(web: TestClient, repo: Repo) -> None:
    await seeded(repo, listing("m1"), listing("m2"))
    first = events(web.get("/api/live?after=0").text)[0]["seq"]

    rest = events(web.get("/api/live", headers={"Last-Event-ID": str(first)}).text)

    assert [e["id"] for e in rest] == ["nl:m2"]


@pytest.mark.usefixtures("short_streams")
async def test_the_live_stream_leaves_out_blocked_sellers(web: TestClient, repo: Repo) -> None:
    await repo.sellers.block("nl", 7)
    await seeded(repo, listing("m1", seller_id=7), listing("m2", seller_id=8))

    assert [e["id"] for e in events(web.get("/api/live?after=0").text)] == ["nl:m2"]


# --- Volgen -------------------------------------------------------------------------------


async def test_a_pasted_listing_link_is_watched(web: TestClient, repo: Repo) -> None:
    answer = web.post(
        "/watchlist",
        data={"url": "https://www.marktplaats.nl/v/fietsen/m2087654321-gazelle"},
        follow_redirects=False,
    )

    [watch] = await repo.watches.all()
    assert answer.status_code == 303
    assert (watch.kind, watch.site, watch.target_id) == ("listing", "nl", "m2087654321")


async def test_a_pasted_seller_link_follows_the_seller(web: TestClient, repo: Repo) -> None:
    web.post("/watchlist", data={"url": "https://www.2dehands.be/u/jan/12345/"})

    [watch] = await repo.watches.all()
    assert (watch.kind, watch.site, watch.target_id) == ("seller", "be-nl", "12345")


async def test_a_pasted_link_to_a_find_is_named_after_its_title(
    web: TestClient, repo: Repo
) -> None:
    await seeded(repo, listing("m2087654321", title="Gazelle Tour"))

    web.post(
        "/watchlist",
        data={"url": "https://www.marktplaats.nl/v/fietsen/racefietsen/m2087654321-gazelle"},
    )

    assert [w.label for w in await repo.watches.all()] == ["Gazelle Tour"]


async def test_a_link_to_another_site_is_refused_in_words(web: TestClient, repo: Repo) -> None:
    answer = web.post("/watchlist", data={"url": "https://www.ebay.nl/itm/123"})

    assert answer.status_code == 400
    assert t("web.watch.link_other_site", "nl") in text_of(answer.text)
    assert await repo.watches.all() == []


async def test_a_search_link_is_not_a_watch(web: TestClient, repo: Repo) -> None:
    answer = web.post("/watchlist", data={"url": "https://www.marktplaats.nl/q/racefiets/"})

    assert t("web.watch.link_unknown", "nl") in text_of(answer.text)


async def test_the_watchlist_lists_what_is_followed(web: TestClient, repo: Repo) -> None:
    await repo.watches.add(kind="listing", site="nl", target_id="m1", label="Gazelle Tour")
    await repo.watches.add(kind="seller", site="nl", target_id="42", label="Anna")

    listings = text_of(web.get("/watchlist").text)
    sellers = text_of(web.get("/watchlist?tab=sellers").text)

    assert ("Gazelle Tour" in listings, "Anna" in sellers) == (True, True)


async def test_the_watchlist_says_since_which_day_in_lowercase(web: TestClient, repo: Repo) -> None:
    """ "gevolgd sinds 3 dec 2026", not "gevolgd sinds Vandaag 10:50" mid-sentence."""
    await repo.watches.add(kind="listing", site="nl", target_id="m1", label="Gazelle Tour")

    page = text_of(web.get("/watchlist").text)
    since = re.search(r"gevolgd sinds (\S+ \S+ \S+)", page)

    assert since is not None and re.fullmatch(r"\d{1,2} \w+ \d{4}", since.group(1))


async def test_stop_following_removes_the_watch(web: TestClient, repo: Repo) -> None:
    watch_id = await repo.watches.add(kind="listing", site="nl", target_id="m1", label="Tour")

    web.post(f"/watchlist/{watch_id}/delete")

    assert await repo.watches.all() == []


# --- Downloads and feeds ----------------------------------------------------------------------


async def test_finds_download_as_csv_and_json(web: TestClient, repo: Repo) -> None:
    await seeded(repo)

    csv_file = web.get("/export.csv")
    json_file = web.get("/export.json")

    assert "Gazelle Tour" in csv_file.text
    assert "attachment" in csv_file.headers["content-disposition"]
    assert json_file.headers["content-type"].startswith("application/json")


async def test_a_search_has_an_rss_feed(web: TestClient, repo: Repo) -> None:
    search_id = await seeded(repo)

    feed = web.get(f"/rss/{search_id}.xml")

    assert (feed.headers["content-type"], "<title>Gazelle Tour</title>" in feed.text) == (
        "application/rss+xml",
        True,
    )


async def test_a_locked_dashboards_feed_needs_its_key(
    make_web: Callable[..., TestClient], repo: Repo
) -> None:
    search_id = await seeded(repo)
    stranger = make_web(web_auth_token=SecretStr("a-long-password"), signed_in=False)
    key = await security.feed_key(repo)

    without, with_key = (
        stranger.get(f"/rss/{search_id}.xml"),
        stranger.get(f"/rss/{search_id}.xml?key={key}"),
    )

    assert (without.status_code, with_key.status_code) == (401, 200)
