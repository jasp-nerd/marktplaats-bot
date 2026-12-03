"""The setup wizard: six steps from a fresh install to the first search watching.

The answers live on the server between steps (never in hidden fields), so these drive it
the way a browser does: one TestClient keeps the draft cookie from step to step.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from marktplaats_monitor import managed
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.telemetry import service as telemetry
from marktplaats_monitor.web import ai_forms
from tests.integration.web_kit import Outgoing, add_search, text_of

HOOK = "https://discord.com/api/webhooks/123456/secret-hook-token-x9Zq"
LINK = "https://www.marktplaats.nl/q/racefiets/#PriceCentsTo:30000"
GOOD = "123456789:" + "A" * 35
JSON = {"Accept": "application/json"}


@pytest.fixture(autouse=True)
async def _english(repo: Repo) -> None:
    await repo.settings.update(language="en")


@pytest.fixture(autouse=True)
def _nothing_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    """No Codex, Ollama or LM Studio here, whatever this computer has."""

    async def none(context: Any) -> dict[str, Any]:
        del context
        return {"codex": False, "ollama": None, "lmstudio": None}

    monkeypatch.setattr(ai_forms, "detected", none)


def _discord(web: TestClient) -> Any:
    return web.post("/welcome/alerts", data={"kind": "discord", "discord_url": HOOK})


def _link(web: TestClient, url: str = LINK) -> Any:
    return web.post("/welcome/search", data={"mode": "link", "url": url})


# --- The pages --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/welcome", "/welcome/alerts", "/welcome/search", "/welcome/ai", "/welcome/test"]
)
def test_every_step_opens(web: TestClient, path: str) -> None:
    assert web.get(path).status_code == 200


def test_the_last_step_opens(web: TestClient) -> None:
    assert "You're all set" in text_of(web.get("/welcome/ready").text).replace("&#39;", "'")


async def test_a_language_picked_in_the_footer_sticks(web: TestClient, repo: Repo) -> None:
    web.get("/welcome?lang=fr")

    assert (await repo.settings.get()).language == "fr"


def test_hello_goes_on_to_the_alerts(web: TestClient) -> None:
    answer = web.post("/welcome", follow_redirects=False)

    assert answer.headers["location"] == "/welcome/alerts"


# --- 2. Where alerts go -----------------------------------------------------------------


def test_continuing_without_a_choice_asks_for_one(web: TestClient) -> None:
    answer = web.post("/welcome/alerts", data={})

    assert (answer.status_code, "Pick where you want your alerts" in answer.text) == (400, True)


async def test_a_webhook_makes_the_place(web: TestClient, repo: Repo) -> None:
    answer = _discord(web)

    [place] = await repo.destinations.all()
    assert (answer.url.path, place.config) == ("/welcome/search", {"url": HOOK})


async def test_a_bad_webhook_is_refused_under_its_field(web: TestClient, repo: Repo) -> None:
    answer = web.post("/welcome/alerts", data={"kind": "discord", "discord_url": "nope"})

    assert (answer.status_code, await repo.destinations.all()) == (400, [])
    assert 'aria-describedby="err-discord_url"' in answer.text


def test_going_back_shows_the_webhook_as_saved_never_the_link(web: TestClient) -> None:
    _discord(web)

    page = web.get("/welcome/alerts").text

    assert ("Saved. Paste a new one to replace it." in page, "secret-hook" in page) == (
        True,
        False,
    )


async def test_the_same_choice_again_keeps_the_place(web: TestClient, repo: Repo) -> None:
    _discord(web)

    web.post("/welcome/alerts", data={"kind": "discord", "discord_url": ""})

    assert len(await repo.destinations.all()) == 1


async def test_choosing_again_replaces_the_place_it_made(web: TestClient, repo: Repo) -> None:
    _discord(web)
    web.get("/welcome/alerts")
    topic = await repo.state.get("ntfy_topic_offered") or ""

    web.post("/welcome/alerts", data={"kind": "ntfy", "ntfy_topic": topic})

    assert [d.kind for d in await repo.destinations.all()] == ["ntfy"]


async def test_choosing_again_leaves_other_places_alone(web: TestClient, repo: Repo) -> None:
    mine = await repo.destinations.add(kind="discord", name="Mine", config={"url": HOOK})
    _discord(web)

    web.post("/welcome/alerts", data={"kind": "skip"})

    assert [d.id for d in await repo.destinations.all()] == [mine]


def test_the_ntfy_topic_stays_the_same_on_reload(web: TestClient) -> None:
    first = web.get("/welcome/alerts").text

    assert web.get("/welcome/alerts").text.count("mm-") == first.count("mm-") > 0


async def test_browser_only_makes_no_place(web: TestClient, repo: Repo) -> None:
    answer = web.post("/welcome/alerts", data={"kind": "skip"})

    assert (answer.url.path, await repo.destinations.all()) == ("/welcome/search", [])


def test_telegram_without_a_connected_chat_says_so(web: TestClient) -> None:
    answer = web.post("/welcome/alerts", data={"kind": "telegram"})

    assert "Connect your chat first" in answer.text


async def test_a_token_posted_without_the_page_script_is_kept_and_never_shown(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    outgoing.answer(f"/bot{GOOD}/getMe", 200, {"ok": True, "result": {"username": "rein_bot"}})

    page = web.post("/welcome/alerts", data={"kind": "telegram", "telegram_token": GOOD}).text

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert await managed.telegram_token(settings, repo) == GOOD
    assert ("@rein_bot" in page, GOOD.split(":")[1] in page) == (True, False)


# --- 3. The first search ----------------------------------------------------------------


async def test_a_link_makes_the_first_search(web: TestClient, repo: Repo) -> None:
    answer = _link(web)

    [search] = await repo.searches.all()
    assert (answer.url.path, search.spec.query) == ("/welcome/ai", "racefiets")


async def test_the_first_search_sends_to_the_place_from_step_two(
    web: TestClient, repo: Repo
) -> None:
    other = await repo.destinations.add(kind="discord", name="Other", config={"url": HOOK})
    _discord(web)
    _link(web)

    [search] = await repo.searches.all()
    routed = await repo.destinations.routed("search", search.id)
    assert other not in routed and len(routed) == 1


async def test_choosing_another_place_afterwards_moves_the_search(
    web: TestClient, repo: Repo
) -> None:
    _discord(web)
    _link(web)
    web.get("/welcome/alerts")
    topic = await repo.state.get("ntfy_topic_offered") or ""

    web.post("/welcome/alerts", data={"kind": "ntfy", "ntfy_topic": topic})

    [search] = await repo.searches.all()
    [place] = await repo.destinations.all()
    assert await repo.destinations.routed("search", search.id) == [place.id]


async def test_words_make_a_search_near_a_postcode_under_a_price(
    web: TestClient, repo: Repo
) -> None:
    web.post(
        "/welcome/search",
        data={
            "mode": "words",
            "query": "bakfiets",
            "postcode": "1012 ab",
            "distance_km": "10",
            "max_price": "450",
            "site": "nl",
        },
    )

    [search] = await repo.searches.all()
    assert (
        search.spec.query,
        search.spec.postcode,
        search.spec.distance_m,
        search.filters.max_price_cents,
    ) == ("bakfiets", "1012AB", 10_000, 45_000)


def test_words_need_words(web: TestClient) -> None:
    answer = web.post("/welcome/search", data={"mode": "words", "query": ""})

    assert (answer.status_code, 'aria-describedby="err-query"' in answer.text) == (400, True)


def test_a_postcode_that_is_not_one_is_refused(web: TestClient) -> None:
    answer = web.post(
        "/welcome/search", data={"mode": "words", "query": "fiets", "postcode": "Utrecht"}
    )

    assert (answer.status_code, 'aria-describedby="err-postcode"' in answer.text) == (400, True)


def test_a_link_that_is_not_marktplaats_is_refused(web: TestClient) -> None:
    answer = _link(web, "https://example.org/whatever")

    assert (answer.status_code, 'aria-describedby="err-url"' in answer.text) == (400, True)


def test_a_typed_search_is_shown_again_after_a_mistake(web: TestClient) -> None:
    answer = web.post(
        "/welcome/search", data={"mode": "words", "query": "bakfiets", "postcode": "x"}
    )

    assert 'value="bakfiets"' in answer.text


async def test_going_back_and_changing_the_search_changes_it(web: TestClient, repo: Repo) -> None:
    _link(web)

    _link(web, "https://www.marktplaats.nl/q/bakfiets/")

    assert [s.spec.query for s in await repo.searches.all()] == ["bakfiets"]


async def test_a_search_that_already_exists_is_used(web: TestClient, repo: Repo) -> None:
    _link(web)
    web.post("/welcome/skip")
    again = make_fresh_browser(web)

    _link(again)

    assert len(await repo.searches.all()) == 1


def make_fresh_browser(web: TestClient) -> TestClient:
    web.cookies.clear()
    return web


def test_a_new_search_wakes_the_scheduler(web: TestClient) -> None:
    _link(web)

    assert web.app.state.ctx.searches_changed.is_set()  # type: ignore[attr-defined]


# --- 4. AI ------------------------------------------------------------------------------


def test_skipping_ai_saves_nothing(web: TestClient) -> None:
    answer = web.post("/welcome/ai", data={"skip": "1", "preset": "key", "api_key": "x"})

    assert answer.url.path == "/welcome/test"


async def test_continuing_with_nothing_connected_just_goes_on(web: TestClient, repo: Repo) -> None:
    answer = web.post("/welcome/ai", data={"preset": "openrouter"})

    assert answer.url.path == "/welcome/test"


async def test_a_pasted_key_connects_the_ai(web: TestClient, repo: Repo) -> None:
    web.post(
        "/welcome/ai", data={"preset": "key", "key_preset": "openai", "api_key": "sk-test-1234"}
    )

    hub = web.app.state.ctx.ai  # type: ignore[attr-defined]
    cfg = await hub.config()
    assert (hub.preset, cfg.api_key.get_secret_value()) == ("openai", "sk-test-1234")


def test_a_key_choice_without_a_key_asks_for_it(web: TestClient) -> None:
    answer = web.post("/welcome/ai", data={"preset": "key", "key_preset": "openai"})

    assert (answer.status_code, "Paste your API key." in answer.text) == (400, True)


def test_a_refused_choice_never_writes_the_key_back(web: TestClient) -> None:
    answer = web.post(
        "/welcome/ai", data={"preset": "key", "key_preset": "nope", "api_key": "sk-secret-777"}
    )

    assert (answer.status_code, "sk-secret-777" in answer.text) == (400, False)


async def test_a_wish_goes_on_the_first_search_and_the_ai_reads_along(
    web: TestClient, repo: Repo
) -> None:
    _link(web)

    web.post(
        "/welcome/ai",
        data={
            "preset": "key",
            "key_preset": "openai",
            "api_key": "sk-test-1234",
            "wish": "58 cm frame, Shimano",
        },
    )

    [search] = await repo.searches.all()
    assert (search.ai_wish, search.ai_mode) == ("58 cm frame, Shimano", "annotate")


async def test_a_wish_without_ai_is_kept_for_later(web: TestClient, repo: Repo) -> None:
    _link(web)

    web.post("/welcome/ai", data={"preset": "openrouter", "wish": "Only blue ones"})

    [search] = await repo.searches.all()
    assert (search.ai_wish, search.ai_mode) == ("Only blue ones", "off")


# --- 5. A test alert --------------------------------------------------------------------


def test_without_a_place_the_test_step_says_finds_stay_in_the_browser(web: TestClient) -> None:
    assert "Finds in the browser only" in web.get("/welcome/test").text


def test_sending_a_test_without_a_place_says_so(web: TestClient) -> None:
    answer = web.post("/welcome/test/send", headers=JSON)

    assert (answer.status_code, answer.json()["ok"]) == (400, False)


def test_a_test_goes_to_the_place_from_step_two(web: TestClient, outgoing: Outgoing) -> None:
    _discord(web)

    answer = web.post("/welcome/test/send", headers=JSON)

    assert answer.json()["ok"] is True
    assert any(str(r.url).startswith(HOOK) for r in outgoing.requests)


def test_after_a_test_the_step_asks_whether_it_arrived(web: TestClient) -> None:
    _discord(web)
    web.post("/welcome/test/send", headers=JSON)

    page = web.get("/welcome/test").text

    assert "data-test-ask>" in page


def test_a_failed_test_names_the_problem(web: TestClient, outgoing: Outgoing) -> None:
    _discord(web)
    outgoing.answer("discord.com", 404, {"message": "Unknown Webhook", "code": 10015})

    answer = web.post("/welcome/test/send", headers=JSON)

    assert (answer.json()["ok"], bool(answer.json()["message"])) == (False, True)


# --- 6. Ready ---------------------------------------------------------------------------


def test_ready_sums_up_what_was_set_up(web: TestClient) -> None:
    _discord(web)
    _link(web)

    page = text_of(web.get("/welcome/ready").text)

    assert "Racefiets" in page and "Discord" in page


def test_the_last_step_never_says_none(web: TestClient) -> None:
    page = web.get("/welcome/ready")

    assert (page.status_code, "None" in text_of(page.text)) == (200, False)


def test_setup_never_asks_for_support(web: TestClient) -> None:
    assert "ko-fi.com" not in web.get("/welcome/ready").text


async def test_finishing_marks_setup_done_and_opens_the_finds(web: TestClient, repo: Repo) -> None:
    answer = web.post("/welcome/finish", data={}, follow_redirects=False)

    assert (answer.headers["location"], (await repo.settings.get()).onboarded) == ("/", True)


async def test_finishing_keeps_the_telemetry_switch_as_set(web: TestClient, repo: Repo) -> None:
    web.post("/welcome/finish", data={}, follow_redirects=False)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert await telemetry.switched_on(settings, repo) is False


async def test_finishing_forgets_the_answers(web: TestClient, repo: Repo) -> None:
    _discord(web)
    web.post("/welcome/finish", data={"telemetry": "on"}, follow_redirects=False)

    assert web.app.state.ctx.drafts == {}  # type: ignore[attr-defined]


async def test_skipping_setup_opens_the_dashboard(web: TestClient, repo: Repo) -> None:
    answer = web.post("/welcome/skip", follow_redirects=False)

    assert (answer.headers["location"], (await repo.settings.get()).onboarded) == ("/", True)


async def test_a_search_made_elsewhere_is_not_touched(
    make_web: Callable[..., TestClient], repo: Repo
) -> None:
    mine = await add_search(repo, "Bakfiets")
    web = make_web()

    _discord(web)

    assert await repo.destinations.chosen("search", mine) == []
