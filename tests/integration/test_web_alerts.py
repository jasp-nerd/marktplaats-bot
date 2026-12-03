"""Meldingen: adding a place, testing it, its switches, quiet for a while, what could not
be sent, and setting up Telegram from the page with no settings file and no restart.

Every outgoing request (Discord, Telegram) goes to the `outgoing` mock, so these run
offline. Secrets are made up here and checked never to come back into a page or a log.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from marktplaats_monitor import managed
from marktplaats_monitor.botctl import claim_pairing
from marktplaats_monitor.botctl.backend import ChatInfo
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.web.routes.alerts import morning_label, quiet_end
from tests.fakes import listing
from tests.integration.web_kit import Outgoing, add_search, text_of

GOOD = "123456789:" + "A" * 35
REFUSED = "987654321:" + "R" * 35
HOOK = "https://discord.com/api/webhooks/123456/secret-hook-token-x9Zq"
JSON = {"Accept": "application/json"}


@pytest.fixture(autouse=True)
async def _english(repo: Repo) -> None:
    await repo.settings.update(language="en")


def _no_env() -> Settings:
    return Settings(_env_file=None)  # type: ignore[call-arg]


def _telegram_knows(outgoing: Outgoing) -> None:
    """Telegram's getMe: a bot for the good token, 401 for the refused one."""
    outgoing.answer(f"/bot{GOOD}/getMe", 200, {"ok": True, "result": {"username": "rein_bot"}})
    outgoing.answer(f"/bot{REFUSED}/getMe", 401, {"ok": False, "description": "Unauthorized"})


async def _discord(repo: Repo, name: str = "Discord") -> int:
    return await repo.destinations.add(kind="discord", name=name, config={"url": HOOK})


# --- The page -------------------------------------------------------------------------


def test_with_no_place_the_page_says_how_to_add_one(web: TestClient) -> None:
    assert "No place for alerts yet" in text_of(web.get("/alerts").text)


async def test_a_place_shows_its_webhook_only_masked(web: TestClient, repo: Repo) -> None:
    await _discord(repo)

    page = web.get("/alerts").text

    assert ("webhook ...x9Zq" in page, "secret-hook-token" in page) == (True, False)


async def test_a_place_says_which_searches_send_to_it(web: TestClient, repo: Repo) -> None:
    await _discord(repo)
    await add_search(repo, "Racefiets")

    assert "Every search" in text_of(web.get("/alerts").text)


async def test_a_stopped_place_says_why(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    await repo.destinations.deactivate(hook, "Discord says the webhook was deleted.")

    page = text_of(web.get("/alerts").text)

    assert "Stopped: Discord says the webhook was deleted. Fix it" in page


async def test_a_discord_place_shows_what_an_alert_looks_like(web: TestClient, repo: Repo) -> None:
    await _discord(repo)

    assert 'class="sample sample--discord"' in web.get("/alerts").text


async def test_the_page_tells_telegram_chats_apart(web: TestClient, repo: Repo) -> None:
    for name, config in [
        ("Me", {"chat_id": "42", "chat_type": "private", "chat_title": "Anna"}),
        ("Family", {"chat_id": "-100", "chat_type": "group", "chat_title": "Familie"}),
        (
            "Bikes",
            {
                "chat_id": "-200",
                "chat_type": "supergroup",
                "chat_title": "Fietsers",
                "thread_id": "7",
                "topic_title": "Racefietsen",
            },
        ),
    ]:
        await repo.destinations.add(kind="telegram", name=name, config=config)

    page = text_of(web.get("/alerts").text)

    assert "Private chat: Anna" in page
    assert "Group: Familie" in page
    assert "Group: Fietsers, topic Racefietsen" in page


async def test_a_telegram_chat_still_to_connect_offers_no_test(web: TestClient, repo: Repo) -> None:
    await repo.destinations.add(kind="telegram", name="Telegram", config={"pairing_code": "x"})

    page = web.get("/alerts").text

    assert ("/test" in page, "No chat is connected yet" in page) == (False, True)


async def test_a_paused_place_says_until_when(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    await repo.destinations.pause(hook, until=int(time.time()) + 3600, reason="rate limited")

    assert "Paused until" in text_of(web.get("/alerts").text)


# --- Adding a place ---------------------------------------------------------------------


async def test_a_webhook_link_adds_a_discord_place(web: TestClient, repo: Repo) -> None:
    answer = web.post(
        "/destinations", data={"kind": "discord", "discord_url": HOOK}, follow_redirects=False
    )

    [place] = await repo.destinations.all()
    assert (answer.status_code, place.kind, place.config) == (303, "discord", {"url": HOOK})


def test_the_page_script_is_sent_on_to_the_alerts_page(web: TestClient) -> None:
    answer = web.post("/destinations", data={"kind": "discord", "discord_url": HOOK}, headers=JSON)

    assert (answer.json()["ok"], answer.json()["next"]) == (True, "/alerts")


def test_a_channel_link_is_refused_under_its_field(web: TestClient) -> None:
    answer = web.post(
        "/destinations",
        data={"kind": "discord", "discord_url": "https://discord.com/channels/1/2"},
        headers=JSON,
    )

    assert "Copy Webhook URL" in answer.json()["errors"]["discord_url"]


def test_nothing_picked_asks_to_pick(web: TestClient) -> None:
    answer = web.post("/destinations", data={}, headers=JSON)

    assert (answer.status_code, list(answer.json()["errors"])) == (400, ["kind"])


async def test_an_ntfy_place_uses_the_offered_topic(web: TestClient, repo: Repo) -> None:
    web.get("/alerts")
    topic = await repo.state.get("ntfy_topic_offered") or ""

    web.post("/destinations", data={"kind": "ntfy", "ntfy_topic": topic})

    [place] = await repo.destinations.all()
    assert (topic.startswith("mm-"), place.config) == (True, {"topic": topic})


async def test_a_place_added_here_hears_about_problems(web: TestClient, repo: Repo) -> None:
    web.post("/destinations", data={"kind": "ntfy", "ntfy_topic": "mm-abc"})

    assert len(await repo.destinations.status_destination_ids()) == 1


async def test_a_second_phone_gets_a_topic_of_its_own(web: TestClient, repo: Repo) -> None:
    web.get("/alerts")
    first = await repo.state.get("ntfy_topic_offered") or ""
    web.post("/destinations", data={"kind": "ntfy", "ntfy_topic": first})

    web.get("/alerts")

    assert await repo.state.get("ntfy_topic_offered") != first


# --- One place --------------------------------------------------------------------------


async def test_a_test_goes_to_the_webhook(web: TestClient, repo: Repo, outgoing: Outgoing) -> None:
    hook = await _discord(repo)

    answer = web.post(f"/destinations/{hook}/test", headers=JSON)

    assert answer.json()["ok"] is True
    assert any(str(r.url).startswith(HOOK) for r in outgoing.requests)


async def test_a_failed_test_says_so(web: TestClient, repo: Repo, outgoing: Outgoing) -> None:
    hook = await _discord(repo)
    outgoing.answer("discord.com", 404, {"message": "Unknown Webhook", "code": 10015})

    answer = web.post(f"/destinations/{hook}/test", headers=JSON)

    assert (answer.status_code, answer.json()["ok"], bool(answer.json()["message"])) == (
        400,
        False,
        True,
    )


async def test_a_test_that_arrives_switches_a_stopped_place_back_on(
    web: TestClient, repo: Repo
) -> None:
    hook = await _discord(repo)
    await repo.destinations.deactivate(hook, "it failed")

    web.post(f"/destinations/{hook}/test", headers=JSON)

    place = await repo.destinations.get(hook)
    assert place is not None and place.active


async def test_a_test_that_arrives_counts_as_the_last_success(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)

    web.post(f"/destinations/{hook}/test", headers=JSON)

    assert "Never" not in text_of(web.get("/alerts").text)


async def test_without_a_sound_is_kept_for_every_kind_of_find(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)

    web.post(f"/destinations/{hook}/options", data={"silent": "on"}, headers=JSON)

    place = await repo.destinations.get(hook)
    assert place is not None
    assert (place.config["silent"], len(place.config["silent_tiers"])) == (True, 3)


async def test_switching_the_sound_back_on_forgets_the_tiers(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    web.post(f"/destinations/{hook}/options", data={"silent": "on"}, headers=JSON)

    web.post(f"/destinations/{hook}/options", data={"silent": "off"}, headers=JSON)

    place = await repo.destinations.get(hook)
    assert place is not None and place.config == {"url": HOOK}


async def test_problems_can_be_reported_to_a_place(web: TestClient, repo: Repo) -> None:
    hook = await repo.destinations.add(
        kind="discord", name="D", config={"url": HOOK}, notify_status=False
    )

    web.post(f"/destinations/{hook}/options", data={"notify_status": "on"}, headers=JSON)

    place = await repo.destinations.get(hook)
    assert place is not None and place.notify_status


async def test_a_place_can_be_renamed(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)

    web.post(f"/destinations/{hook}/rename", data={"name": "Familie"}, headers=JSON)

    place = await repo.destinations.get(hook)
    assert place is not None and place.name == "Familie"


async def test_one_search_can_stop_sending_to_a_place(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    other = await _discord(repo, "Other")
    keep = await add_search(repo, "Racefiets")
    drop = await add_search(repo, "Bakfiets")

    web.post(f"/destinations/{hook}/routes", data={"search": str(keep)}, headers=JSON)

    routed = (
        await repo.destinations.routed("search", keep),
        await repo.destinations.routed("search", drop),
    )
    assert routed == ([hook, other], [other])


async def test_removing_a_place_removes_it(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)

    web.post(f"/destinations/{hook}/delete")

    assert await repo.destinations.all() == []


def test_an_unknown_place_is_not_found(web: TestClient) -> None:
    assert web.post("/destinations/999/test", headers=JSON).status_code == 404


# --- Quiet for a while ------------------------------------------------------------------


async def test_quiet_for_an_hour_pauses_every_place(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)

    web.post("/alerts/quiet", data={"for": "1h"})

    place = await repo.destinations.get(hook)
    assert place is not None and place.paused_until is not None
    assert abs(place.paused_until - (time.time() + 3600)) < 60


async def test_quiet_until_the_morning_ends_at_eight(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)

    web.post("/alerts/quiet", data={"for": "morning"})

    place = await repo.destinations.get(hook)
    assert place is not None and place.paused_until is not None
    assert time.gmtime(place.paused_until)[3:6] == (8, 0, 0)  # the tests' zone is UTC


AMSTERDAM = ZoneInfo("Europe/Amsterdam")
NIGHT = int(datetime(2026, 12, 4, 2, 30, tzinfo=AMSTERDAM).timestamp())
EVENING = int(datetime(2026, 12, 3, 21, 0, tzinfo=AMSTERDAM).timestamp())


def test_until_the_morning_in_the_night_ends_this_morning() -> None:
    end = quiet_end("morning", AMSTERDAM, NIGHT)

    assert end == int(datetime(2026, 12, 4, 8, 0, tzinfo=AMSTERDAM).timestamp())


def test_the_morning_button_in_the_night_does_not_say_tomorrow() -> None:
    assert morning_label("en", AMSTERDAM, NIGHT) == "Until 08:00"


def test_the_morning_button_in_the_evening_says_tomorrow() -> None:
    assert morning_label("en", AMSTERDAM, EVENING) == "Until 08:00 tomorrow"


async def test_the_page_says_until_when_it_is_quiet(web: TestClient, repo: Repo) -> None:
    await _discord(repo)
    web.post("/alerts/quiet", data={"for": "morning"})

    assert "No alerts until" in text_of(web.get("/alerts").text)


async def test_ending_the_quiet_sends_again(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    web.post("/alerts/quiet", data={"for": "1h"})

    web.post("/alerts/quiet", data={"for": "off"})

    place = await repo.destinations.get(hook)
    assert place is not None and not place.is_paused(int(time.time()))


async def test_quiet_keeps_a_longer_pause_a_server_asked_for(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    later = int(time.time()) + 86_400
    await repo.destinations.pause(hook, until=later, reason="rate limited")

    web.post("/alerts/quiet", data={"for": "1h"})

    place = await repo.destinations.get(hook)
    assert place is not None and place.paused_until == later


# --- What could not be sent -------------------------------------------------------------


async def test_an_alert_given_up_on_is_listed_with_why(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    search = await repo.searches.get(await add_search(repo, "Fiets"))
    assert search is not None
    at = int(time.time())
    await repo.listings.record_check(
        search, [Decision(listing=listing(7), verdict="sent")], at=at, window_from_ms=None
    )
    [claimed] = await repo.outbox.claim(hook, 10, at=at)
    await repo.outbox.mark_failed([claimed.outbox_id], "Discord refused the message")

    page = text_of(web.get("/alerts").text)

    assert "Gazelle fiets m7" in page and "Discord refused the message" in page


async def test_a_place_says_when_it_last_took_an_alert(web: TestClient, repo: Repo) -> None:
    hook = await _discord(repo)
    await repo.destinations.note_success(hook)

    assert "<dd>Not yet</dd>" not in web.get("/alerts").text


# --- Telegram: the bot's token ----------------------------------------------------------


def _token(client: TestClient, token: str) -> Any:
    return client.post("/destinations/telegram/token", json={"token": token}, headers=JSON)


async def test_a_good_token_is_kept(web: TestClient, repo: Repo, outgoing: Outgoing) -> None:
    _telegram_knows(outgoing)

    _token(web, GOOD)

    assert await managed.telegram_token(_no_env(), repo) == GOOD


def test_saving_names_the_bot_without_its_token(web: TestClient, outgoing: Outgoing) -> None:
    _telegram_knows(outgoing)

    answer = _token(web, GOOD)

    assert (answer.json()["bot"], GOOD.split(":")[1] in answer.text) == ("rein_bot", False)


def test_saving_tells_the_running_bot(
    make_web: Callable[..., TestClient], outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)
    changed = asyncio.Event()
    client = make_web(telegram_token_changed=changed)

    _token(client, GOOD)

    assert changed.is_set()


async def test_a_token_telegram_refuses_is_not_kept(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)

    answer = _token(web, REFUSED)

    assert (answer.status_code, await managed.telegram_token(_no_env(), repo)) == (400, None)
    assert "Copy it again from BotFather" in answer.json()["errors"]["telegram_token"]


def test_something_that_is_not_a_token_is_refused_without_asking_telegram(
    web: TestClient, outgoing: Outgoing
) -> None:
    answer = _token(web, "my bot")

    assert (list(answer.json()["errors"]), outgoing.requests) == (["telegram_token"], [])


def test_botfathers_whole_message_can_be_pasted(web: TestClient, outgoing: Outgoing) -> None:
    _telegram_knows(outgoing)
    message = f"Done! Congratulations on your new bot.\nUse this token:\n{GOOD}\nKeep it secure"

    assert _token(web, message).json()["ok"] is True


async def test_telegram_out_of_reach_keeps_nothing(
    make_web: Callable[..., TestClient], repo: Repo, outgoing: Outgoing
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    outgoing.handler = down  # type: ignore[method-assign]
    client = make_web()

    answer = _token(client, GOOD)

    assert (answer.status_code, await managed.telegram_token(_no_env(), repo)) == (400, None)


def test_the_token_is_never_logged(
    web: TestClient, outgoing: Outgoing, capsys: pytest.CaptureFixture[str]
) -> None:
    _telegram_knows(outgoing)

    _token(web, GOOD)
    _token(web, REFUSED)

    output = capsys.readouterr()
    assert GOOD.split(":")[1] not in output.out + output.err
    assert REFUSED.split(":")[1] not in output.out + output.err


async def test_the_page_shows_the_bot_but_not_its_token(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)
    await managed.set_telegram_token(repo, GOOD)

    page = web.get("/alerts").text

    assert ("@rein_bot" in page, GOOD.split(":")[1] in page) == (True, False)


def test_a_token_from_the_environment_is_changed_there(
    make_web: Callable[..., TestClient], outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)
    client = make_web(telegram_bot_token=SecretStr(GOOD))

    answer = _token(client, GOOD)

    assert "MARKTPLAATS_MONITOR_TELEGRAM_BOT_TOKEN" in answer.json()["message"]


# --- Telegram: connecting a chat --------------------------------------------------------


def test_pairing_needs_a_bot_first(web: TestClient) -> None:
    assert web.post("/destinations/telegram/pair", json={}, headers=JSON).status_code == 400


async def test_pairing_gives_a_link_a_group_link_and_a_command(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)
    _token(web, GOOD)

    started = web.post("/destinations/telegram/pair", json={"id": None}, headers=JSON).json()

    place = await repo.destinations.get(started["id"])
    assert place is not None
    code = place.config["pairing_code"]
    assert (started["link"], started["group_link"], started["command"]) == (
        f"https://t.me/rein_bot?start={code}",
        f"https://t.me/rein_bot?startgroup={code}",
        f"/start@rein_bot {code}",
    )


async def test_the_page_hears_when_a_chat_claims_the_code(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)
    _token(web, GOOD)
    started = web.post("/destinations/telegram/pair", json={}, headers=JSON).json()
    before = web.get(f"/destinations/telegram/pair/{started['id']}").json()
    place = await repo.destinations.get(started["id"])
    assert place is not None
    chat = ChatInfo(chat_id=42, chat_type="private", title="Rein-chat", user_id=42)
    await claim_pairing(repo, place.config["pairing_code"], chat)

    after = web.get(f"/destinations/telegram/pair/{started['id']}").json()

    assert (before["paired"], after["paired"], after["chat"]) == (False, True, "Rein-chat")


async def test_a_connected_chat_is_saved_as_a_place(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)
    _token(web, GOOD)
    started = web.post("/destinations/telegram/pair", json={}, headers=JSON).json()
    place = await repo.destinations.get(started["id"])
    assert place is not None
    chat = ChatInfo(chat_id=42, chat_type="private", title="Rein-chat", user_id=42)
    await claim_pairing(repo, place.config["pairing_code"], chat)

    answer = web.post(
        "/destinations", data={"kind": "telegram", "telegram_id": str(place.id)}, headers=JSON
    )

    assert answer.json()["id"] == place.id


async def test_saving_telegram_before_a_chat_connected_says_so(
    web: TestClient, repo: Repo, outgoing: Outgoing
) -> None:
    _telegram_knows(outgoing)
    _token(web, GOOD)
    started = web.post("/destinations/telegram/pair", json={}, headers=JSON).json()

    answer = web.post(
        "/destinations",
        data={"kind": "telegram", "telegram_id": str(started["id"])},
        headers=JSON,
    )

    assert "Connect your chat first" in answer.json()["errors"]["telegram"]


@pytest.fixture
def refused_from_env(make_web: Callable[..., TestClient], outgoing: Outgoing) -> TestClient:
    """A compose file with a token Telegram does not know: the bot never started."""
    _telegram_knows(outgoing)
    return make_web(telegram_bot_token=SecretStr(REFUSED))


async def test_pairing_with_a_refused_token_says_why_and_makes_nothing(
    refused_from_env: TestClient, repo: Repo
) -> None:
    answer = refused_from_env.post("/destinations/telegram/pair", json={}, headers=JSON)

    assert (answer.status_code, await repo.destinations.all()) == (400, [])
    assert "MARKTPLAATS_MONITOR_TELEGRAM_BOT_TOKEN" in answer.json()["message"]


def test_the_page_says_a_refused_token_cannot_connect_a_chat(
    refused_from_env: TestClient,
) -> None:
    assert "connect a chat. Make a new token" in text_of(refused_from_env.get("/alerts").text)


def test_pairing_still_works_when_telegram_just_cannot_be_reached(
    make_web: Callable[..., TestClient], outgoing: Outgoing
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    outgoing.handler = down  # type: ignore[method-assign]
    client = make_web(telegram_bot_token=SecretStr(GOOD))

    answer = client.post("/destinations/telegram/pair", json={}, headers=JSON)

    assert (answer.status_code, answer.json()["command"].startswith("/start ")) == (200, True)
