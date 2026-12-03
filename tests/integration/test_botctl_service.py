"""The bot over the real database: pairing, the backend behind every command, the token."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import pytest

from marktplaats_monitor import managed
from marktplaats_monitor.ai.config import preset
from marktplaats_monitor.ai.hub import AiHub
from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.botctl import RepoBackend, claim_pairing, create_pairing, keep_running
from marktplaats_monitor.botctl.backend import ChatInfo, SearchIdea
from marktplaats_monitor.botctl.bot import TelegramBot
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision
from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.telegram import TelegramApi
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from tests.fakes import listing
from tests.unit.deliver_helpers import TOKEN, Recorder

OWNER = 7
GROUP = ChatInfo(-200, "supergroup", "Fietsen", OWNER)


async def paired(repo: Repo, chat: ChatInfo = GROUP) -> int:
    _, code = await create_pairing(repo, None)
    destination_id = await claim_pairing(repo, code, chat)
    assert destination_id is not None
    return destination_id


async def search_with_find(repo: Repo) -> int:
    search_id = await repo.searches.add(
        SearchDraft(
            name="Racefiets",
            source_url="https://www.marktplaats.nl/q/racefiets/",
            spec=SearchSpec(query="racefiets"),
        )
    )
    search = await repo.searches.get(search_id)
    assert search is not None
    await repo.listings.record_check(
        search, [Decision(listing("m1"), "sent")], at=int(time.time()), window_from_ms=None
    )
    return search_id


# --- Pairing ------------------------------------------------------------------------------


async def test_pairing_binds_the_chat_names_it_and_drops_the_backlog(repo: Repo) -> None:
    destination_id, code = await create_pairing(repo, None)
    await search_with_find(repo)

    assert await claim_pairing(repo, code, GROUP) == destination_id

    destination = await repo.destinations.get(destination_id)
    assert destination is not None
    assert destination.name == "Fietsen"
    assert destination.config == {
        "chat_id": "-200",
        "chat_type": "supergroup",
        "chat_title": "Fietsen",
        "owner_id": OWNER,
    }
    assert set((await repo.outbox.statuses([1])).values()) == {"cancelled"}


async def test_a_second_link_refreshes_the_waiting_place(repo: Repo) -> None:
    first, old = await create_pairing(repo, None)
    second, new = await create_pairing(repo, None)
    assert first == second and old != new
    assert await claim_pairing(repo, old, GROUP) is None


async def test_an_expired_code_pairs_nothing(repo: Repo) -> None:
    destination_id, code = await create_pairing(repo, None)
    await repo.destinations.merge_config(destination_id, {"created_at": 0})
    assert await claim_pairing(repo, code, GROUP) is None


async def test_owner_members_and_strangers(repo: Repo, settings: Settings) -> None:
    await paired(repo)
    backend = RepoBackend(repo, settings)
    assert [await backend.chat_access(-200, user) for user in (OWNER, 8)] == ["owner", "member"]
    assert await backend.chat_access(-999, OWNER) == "none"


# --- The backend --------------------------------------------------------------------------


async def test_adding_a_search_twice_names_the_first(repo: Repo, settings: Settings) -> None:
    changed = asyncio.Event()
    backend = RepoBackend(repo, settings, searches_changed=changed)
    spec = await backend.resolve_search("https://www.marktplaats.nl/q/racefiets/")

    first = await backend.add_search(spec, name="racefiets", chat_id=-200)
    again = await backend.add_search(spec, name="racefiets", chat_id=-200)

    assert changed.is_set()
    assert (again.id, again.duplicate) == (first.id, True)


async def test_pause_resume_and_list(repo: Repo, settings: Settings) -> None:
    backend = RepoBackend(repo, settings)
    search_id = await search_with_find(repo)
    changed = await backend.set_paused([search_id], paused=True)
    listed = await backend.list_searches(-200)
    assert [s.name for s in changed] == ["Racefiets"]
    assert [(s.id, s.state) for s in listed] == [(search_id, "paused")]
    await backend.set_paused(None, paused=False)
    assert (await backend.list_searches(-200))[0].state == "ok"


async def test_the_list_counts_todays_finds(repo: Repo, settings: Settings) -> None:
    await search_with_find(repo)

    [listed] = await RepoBackend(repo, settings).list_searches(-200)

    assert listed.finds_today == 1


async def test_hide_block_watch_and_mute_from_buttons(repo: Repo, settings: Settings) -> None:
    backend = RepoBackend(repo, settings)
    search_id = await search_with_find(repo)

    assert await backend.hide_listing("nl:m1")
    assert not await backend.hide_listing("nl:m404")
    await backend.block_seller("nl", 1)
    assert await repo.sellers.blocked() == frozenset({("nl", 1)})
    assert await backend.watch_listing("nl", "m1", chat_id=-200) == "added"
    assert await backend.watch_listing("nl", "m1", chat_id=-200) == "exists"
    assert await backend.mute_search(search_id, int(time.time()) + 3600) == "Racefiets"
    assert await backend.mute_search(999, 0) is None


async def test_muting_the_chat_marks_its_destinations(repo: Repo, settings: Settings) -> None:
    destination_id = await paired(repo)
    backend = RepoBackend(repo, settings)
    await backend.mute_chat(-200, 1_900_000_000)
    destination = await repo.destinations.get(destination_id)
    assert destination is not None and destination.config["muted_until"] == 1_900_000_000
    assert (await backend.status(-200)).muted_until == 1_900_000_000


async def test_the_postcode_is_kept_per_chat(repo: Repo, settings: Settings) -> None:
    backend = RepoBackend(repo, settings)
    await backend.set_postcode(-200, "1012AB")
    assert (await backend.postcode(-200), await backend.postcode(5)) == ("1012AB", None)


class FakeHub:
    """Connected AI that always answers the same."""

    service = object()

    async def judge(self, *_: Any, **__: Any) -> Verdict:
        return Verdict.model_validate(
            {
                "decision": "alert",
                "summary": "Past.",
                "reasons": (),
                "requirements": (),
                "fair_price_low_cents": None,
                "fair_price_high_cents": None,
                "price_label": "unknown",
                "red_flags": (),
                "ask_seller": None,
                "model": "fake",
                "cost_usd": None,
                "ms": 1,
            }
        )

    async def config(self) -> None:
        return None


async def test_asking_the_ai_from_an_alert_queues_the_edit(repo: Repo, settings: Settings) -> None:
    await paired(repo)
    work = asyncio.Event()
    backend = RepoBackend(repo, settings, ai=cast(AiHub, FakeHub()), work_available=work)
    search_id = await search_with_find(repo)
    await repo.db.execute("UPDATE outbox SET status = 'sent', sent_ref = 'tg:-200:5:p'")

    assert await backend.request_ai_verdict("nl:m1", search_id=search_id, chat_id=-200) == "queued"
    await asyncio.gather(*backend._ai_jobs)

    rows = await repo.db.fetch_all("SELECT kind, reply_to FROM outbox ORDER BY id")
    assert [(r["kind"], r["reply_to"]) for r in rows][-1] == ("ai_update", 1)
    assert work.is_set()
    assert await backend.request_ai_verdict("nl:m1", search_id=search_id, chat_id=-200) == "done"


async def test_without_ai_the_button_says_how_to_connect_it(repo: Repo, settings: Settings) -> None:
    backend = RepoBackend(repo, settings)
    assert await backend.request_ai_verdict("nl:m1", search_id=1, chat_id=1) == "not_configured"
    assert not (await backend.ai_status()).configured


def _planning_hub(repo: Repo, prompts: list[str]) -> tuple[AiHub, httpx.AsyncClient]:
    """An AI connection whose model proposes a racing bike search, keeping each prompt."""
    plan = {
        "query": "racefiets",
        "l1_category": "Fietsen en Brommers",
        "price_max_eur": 300,
        "refined_wish": "Racefiets tot 300 euro, geen damesfiets.",
    }

    def answer(request: httpx.Request) -> httpx.Response:
        prompts.append(request.content.decode())
        return httpx.Response(
            200,
            json={
                "model": "gpt-test",
                "choices": [{"message": {"role": "assistant", "content": json.dumps(plan)}}],
                "usage": {"prompt_tokens": 9000, "completion_tokens": 80, "cost": 0.002},
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return AiHub(repo, http), http


async def test_a_description_becomes_a_search_idea_with_its_price(
    repo: Repo, settings: Settings
) -> None:
    hub, http = _planning_hub(repo, [])
    async with http:
        await hub.save(preset("openrouter").config(api_key="sk-or-made-up"), preset="openrouter")
        backend = RepoBackend(repo, settings, ai=hub)

        idea = await backend.plan_search("racefiets tot 300", chat_id=-200, language="nl")

    assert isinstance(idea, SearchIdea)
    assert (idea.spec.l1_category_id, idea.spec.ranges, idea.wish) == (
        445,
        ("PriceCents:null:30000",),
        "Racefiets tot 300 euro, geen damesfiets.",
    )


async def test_a_belgian_postcode_plans_on_2dehands(repo: Repo, settings: Settings) -> None:
    prompts: list[str] = []
    hub, http = _planning_hub(repo, prompts)
    async with http:
        await hub.save(preset("openrouter").config(api_key="sk-or-made-up"), preset="openrouter")
        backend = RepoBackend(repo, settings, ai=hub)
        await backend.set_postcode(-200, "9000")

        idea = await backend.plan_search("racefiets", chat_id=-200, language="nl")

    assert isinstance(idea, SearchIdea)
    assert (idea.spec.site, "2dehands" in prompts[0]) == ("be-nl", True)


async def test_describing_without_ai_is_not_configured(repo: Repo, settings: Settings) -> None:
    backend = RepoBackend(repo, settings)

    assert await backend.plan_search("racefiets", chat_id=1, language="nl") == "not_configured"


async def test_a_search_followed_with_a_wish_gets_the_ai_verdict(
    repo: Repo, settings: Settings
) -> None:
    backend = RepoBackend(repo, settings)

    added = await backend.add_search(
        SearchSpec(query="racefiets"), name="racefiets", chat_id=-200, wish="Maat 56"
    )

    search = await repo.searches.get(added.id)
    assert search is not None
    assert (search.ai_wish, search.ai_mode) == ("Maat 56", "annotate")


# --- A whole conversation -----------------------------------------------------------------


async def test_pair_then_paste_a_search_and_follow_it(repo: Repo, settings: Settings) -> None:
    _, code = await create_pairing(repo, None)
    api = Recorder()
    bot = TelegramBot(
        TelegramApi(TOKEN, api.client()),
        RepoBackend(repo, settings),
        callback_key=actions.callback_key(TOKEN),
        tz=ZoneInfo("UTC"),
    )
    chat = {"id": 100, "type": "private", "first_name": "Jas"}
    sender = {"id": OWNER, "language_code": "nl"}

    async def say(text: str) -> None:
        await bot.handle({"update_id": 1, "message": {"chat": chat, "from": sender, "text": text}})

    await say(f"/start {code}")
    await say("https://www.marktplaats.nl/q/racefiets/#PriceCentsTo:40000")
    follow = api.payload(1)["reply_markup"]["inline_keyboard"][1][1]
    await bot.handle(
        {
            "update_id": 2,
            "callback_query": {
                "id": "q",
                "from": sender,
                "message": {"message_id": 2, "chat": chat},
                "data": follow["callback_data"],
            },
        }
    )

    [search] = await repo.searches.all()
    assert api.payload(0)["text"].startswith("Gekoppeld.")
    assert (search.name, search.spec.query, search.spec.ranges) == (
        "racefiets",
        "racefiets",
        ("PriceCents:null:40000",),
    )


# --- The token ----------------------------------------------------------------------------


async def test_the_bot_follows_the_token_as_it_changes(repo: Repo, settings: Settings) -> None:
    stop, changed = asyncio.Event(), asyncio.Event()
    started: list[str] = []

    async def fake_run(token: str, bot_stop: asyncio.Event) -> None:
        started.append(token)
        await bot_stop.wait()

    task = asyncio.create_task(
        keep_running(settings, repo, stop=stop, token_changed=changed, run=fake_run)
    )
    await asyncio.sleep(0.05)
    await managed.set_telegram_token(repo, "1:a")
    changed.set()
    await asyncio.sleep(0.05)
    await managed.set_telegram_token(repo, "2:b")
    changed.set()
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 2)
    assert started == ["1:a", "2:b"]


@pytest.mark.parametrize("status", [401, 404])
async def test_a_refused_token_stops_the_bot(status: int, repo: Repo, settings: Settings) -> None:
    api = Recorder(httpx.Response(status, json={"ok": False, "description": "Unauthorized"}))
    bot = TelegramBot(
        TelegramApi(TOKEN, api.client()), RepoBackend(repo, settings), callback_key=b"k"
    )
    with pytest.raises(Exception, match="Unauthorized"):
        await bot.run(asyncio.Event())
