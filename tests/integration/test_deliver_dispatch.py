"""From the outbox to the chat: the dispatcher against a real database and recorded platforms."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from marktplaats_monitor import managed
from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.config import Settings
from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision, Search
from marktplaats_monitor.deliver.dispatcher import RETRY_MAX_S, Dispatcher, retry_delay
from marktplaats_monitor.marktplaats.models import Listing
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from tests.fakes import listing
from tests.unit.deliver_helpers import TOKEN, Recorder, instant_limits, telegram_error

WEBHOOK = "https://discord.com/api/webhooks/123/secret-part"


def verdict(decision: str = "alert") -> dict[str, Any]:
    return Verdict.model_validate(
        {
            "decision": decision,
            "summary": "Frame 58 cm, netjes.",
            "reasons": (),
            "requirements": (),
            "fair_price_low_cents": 9000,
            "fair_price_high_cents": 14000,
            "price_label": "good",
            "red_flags": (),
            "ask_seller": None,
            "model": "test-model",
            "cost_usd": 0.001,
            "ms": 5,
        }
    ).model_dump(mode="json")


async def add_search(repo: Repo, query: str = "racefiets") -> Search:
    search_id = await repo.searches.add(
        SearchDraft(
            name=query.capitalize(),
            source_url=f"https://www.marktplaats.nl/q/{query}/",
            spec=SearchSpec(query=query),
        )
    )
    found = await repo.searches.get(search_id)
    assert found is not None
    return found


async def find(
    repo: Repo, search: Search, *found: Listing, verdict: str = "sent", **fields: Any
) -> None:
    await repo.listings.record_check(
        search,
        [Decision(item, verdict, **fields) for item in found],  # type: ignore[arg-type]
        at=int(time.time()),
        window_from_ms=None,
    )


class Harness:
    def __init__(self, repo: Repo, settings: Settings, recorder: Recorder) -> None:
        self.repo = repo
        self.recorder = recorder
        self.dispatcher = Dispatcher(
            repo=repo,
            settings=settings,
            stop=asyncio.Event(),
            work_available=asyncio.Event(),
            client=recorder.client(),
            limits=instant_limits(),
        )

    async def statuses(self) -> dict[int, str]:
        rows = await self.repo.db.fetch_all("SELECT id FROM outbox ORDER BY id")
        return await self.repo.outbox.statuses([row["id"] for row in rows])

    async def refs(self) -> list[str | None]:
        rows = await self.repo.db.fetch_all("SELECT sent_ref FROM outbox ORDER BY id")
        return [row["sent_ref"] for row in rows]


@pytest.fixture
async def telegram(repo: Repo, settings: Settings) -> Harness:
    await managed.set_telegram_token(repo, TOKEN)
    await repo.destinations.add(kind="telegram", name="Telefoon", config={"chat_id": "42"})
    return Harness(repo, settings, Recorder())


# --- Telegram -----------------------------------------------------------------------------


async def test_a_find_goes_out_and_its_message_id_is_kept(telegram: Harness) -> None:
    search = await add_search(telegram.repo)
    await find(telegram.repo, search, listing(2472737301))

    assert await telegram.dispatcher.drain() == 1

    body = telegram.recorder.payload()
    assert telegram.recorder.methods() == ["sendPhoto"]
    assert "Gazelle fiets m2472737301" in body["caption"]
    app = body["reply_markup"]["inline_keyboard"][0][1]["url"]
    assert app == "https://link.marktplaats.nl/m2472737301"
    assert await telegram.statuses() == {1: "sent"}
    assert await telegram.refs() == ["tg:42:1:p"]


async def test_a_delivery_is_kept_as_the_last_success(telegram: Harness) -> None:
    search = await add_search(telegram.repo)
    await find(telegram.repo, search, listing(2472737301))

    await telegram.dispatcher.drain()

    [place] = await telegram.repo.destinations.all()
    assert place.last_success_at is not None


async def test_the_ai_verdict_edits_the_alert_already_sent(telegram: Harness) -> None:
    repo = telegram.repo
    search = await add_search(repo)
    await find(repo, search, listing("m1"), ai_pending=True)
    await telegram.dispatcher.drain()
    assert "AI-oordeel volgt" in telegram.recorder.payload()["caption"]

    queued = await repo.ai.record(
        search.id,
        "nl:m1",
        wish_hash="w",
        model="test-model",
        decision="alert",
        verdict=verdict(),
        cost_usd=0.001,
    )
    await telegram.dispatcher.drain()

    edit = telegram.recorder.payload(1)
    assert queued == 1
    assert telegram.recorder.methods() == ["sendPhoto", "editMessageCaption"]
    assert (edit["chat_id"], edit["message_id"]) == ("42", 1)
    assert "AI: past bij je wens." in edit["caption"]
    assert "AI-oordeel volgt" not in edit["caption"]


async def test_an_ai_update_waits_until_its_alert_is_out(repo: Repo, settings: Settings) -> None:
    await managed.set_telegram_token(repo, TOKEN)
    await repo.destinations.add(kind="telegram", name="Telefoon", config={"chat_id": "42"})
    harness = Harness(repo, settings, Recorder(telegram_error(502, "Bad Gateway")))
    search = await add_search(repo)
    await find(repo, search, listing("m1"), ai_pending=True)
    await harness.dispatcher.drain()
    await repo.ai.record(
        search.id, "nl:m1", wish_hash="w", model="m", decision="alert", verdict=verdict(),
        cost_usd=None,
    )  # fmt: skip

    assert await repo.outbox.destinations_with_work(at=int(time.time()) + 60) == [1]
    statuses = await harness.statuses()
    assert statuses == {1: "pending"}


async def test_a_destination_that_wants_deals_skips_an_ordinary_find(
    repo: Repo, settings: Settings
) -> None:
    await managed.set_telegram_token(repo, TOKEN)
    await repo.destinations.add(
        kind="telegram", name="Deals", config={"chat_id": "42", "tiers": ["steal", "deal"]}
    )
    harness = Harness(repo, settings, Recorder())
    search = await add_search(repo)
    await find(repo, search, listing("m1"), typical_price_cents=10_500)

    await harness.dispatcher.drain()

    assert harness.recorder.requests == []
    assert await harness.statuses() == {1: "cancelled"}


async def test_a_deal_gets_its_badge(telegram: Harness) -> None:
    search = await add_search(telegram.repo)
    await find(telegram.repo, search, listing("m1"), typical_price_cents=20_000)
    await telegram.dispatcher.drain()
    assert "50% onder de gebruikelijke prijs" in telegram.recorder.payload()["caption"]


async def test_a_chat_that_was_muted_gets_alerts_without_a_sound(
    repo: Repo, settings: Settings
) -> None:
    await managed.set_telegram_token(repo, TOKEN)
    await repo.destinations.add(
        kind="telegram",
        name="Telefoon",
        config={"chat_id": "42", "muted_until": int(time.time()) + 600},
    )
    harness = Harness(repo, settings, Recorder())
    await find(repo, await add_search(repo), listing("m1"))
    await harness.dispatcher.drain()
    assert harness.recorder.payload()["disable_notification"] is True


async def test_a_blocked_bot_switches_the_destination_off_and_says_why(
    repo: Repo, settings: Settings
) -> None:
    await managed.set_telegram_token(repo, TOKEN)
    await repo.destinations.add(kind="telegram", name="Telefoon", config={"chat_id": "42"})
    blocked = telegram_error(403, "Forbidden: bot was blocked by the user")
    harness = Harness(repo, settings, Recorder(blocked))
    await find(repo, await add_search(repo), listing("m1"))

    await harness.dispatcher.drain()

    destination = await repo.destinations.get(1)
    assert destination is not None and not destination.active
    assert destination.deactivated_reason is not None
    assert destination.deactivated_reason.startswith("Je hebt de bot geblokkeerd")


async def failing_telegram(repo: Repo, settings: Settings, *answers: httpx.Response) -> Harness:
    await managed.set_telegram_token(repo, TOKEN)
    await repo.destinations.add(kind="telegram", name="Telefoon", config={"chat_id": "42"})
    return Harness(repo, settings, Recorder(*answers))


async def test_an_outage_of_several_tries_does_not_cost_the_alert(
    repo: Repo, settings: Settings
) -> None:
    """Ten tries in a row fail (a few minutes of retries, at the backoff), then the
    platform is back: the alert still goes out."""
    harness = await failing_telegram(repo, settings, *[telegram_error(502, "Bad Gateway")] * 10)
    await find(repo, await add_search(repo), listing("m1"))
    for _ in range(11):
        await harness.dispatcher.drain()
        await repo.db.execute("UPDATE outbox SET next_attempt_at = 0 WHERE status = 'pending'")

    assert await harness.statuses() == {1: "sent"}


async def test_retries_of_a_failing_platform_back_off(repo: Repo, settings: Settings) -> None:
    harness = await failing_telegram(repo, settings, *[telegram_error(502, "Bad Gateway")] * 4)
    await find(repo, await add_search(repo), listing("m1"))
    waits = []
    for _ in range(4):
        await harness.dispatcher.drain()
        due = await repo.db.fetch_value("SELECT next_attempt_at FROM outbox")
        waits.append(due - time.time())
        await repo.db.execute("UPDATE outbox SET next_attempt_at = 0")

    # Whole seconds in the database: each wait is up to a second short of the backoff.
    assert all(
        backoff - 1.5 < wait <= backoff for wait, backoff in zip(waits, [2, 4, 8, 16], strict=True)
    ), waits


def test_the_backoff_stops_growing_at_a_minute_and_follows_a_platform_wait() -> None:
    assert (retry_delay(20, None), retry_delay(0, 3.0)) == (RETRY_MAX_S, 3.0)


async def test_an_alert_that_keeps_failing_is_given_up_when_it_expires(
    repo: Repo, settings: Settings
) -> None:
    harness = await failing_telegram(repo, settings, telegram_error(502, "Bad Gateway"))
    await find(repo, await add_search(repo), listing("m1"))
    await harness.dispatcher.drain()
    old = int(time.time()) - (settings.outbox_expiry_minutes + 1) * 60
    await repo.db.execute("UPDATE outbox SET created_at = ?, next_attempt_at = 0", (old,))

    await harness.dispatcher.drain()

    assert await harness.statuses() == {1: "failed"}
    assert len(harness.recorder.requests) == 1


async def test_a_telegram_place_nobody_paired_yet_keeps_its_alerts_waiting(
    repo: Repo, settings: Settings
) -> None:
    await managed.set_telegram_token(repo, TOKEN)
    await repo.destinations.add(kind="telegram", name="Telegram", config={"pairing_code": "x"})
    harness = Harness(repo, settings, Recorder())
    await find(repo, await add_search(repo), listing("m1"))
    await harness.dispatcher.drain()
    assert harness.recorder.requests == []
    assert await harness.statuses() == {1: "pending"}


async def test_a_busy_round_becomes_alerts_then_a_digest(telegram: Harness) -> None:
    await find(telegram.repo, await add_search(telegram.repo), *(listing(i) for i in range(1, 8)))
    await telegram.dispatcher.drain()
    assert telegram.recorder.methods() == ["sendPhoto"] * 5 + ["sendMessage"]
    assert set((await telegram.statuses()).values()) == {"sent"}


async def test_a_status_notice_reaches_the_destinations_that_asked(telegram: Harness) -> None:
    await telegram.dispatcher.notify_status("Racefiets werkt niet meer.")
    await telegram.dispatcher.drain()
    assert telegram.recorder.payload()["text"].endswith("Racefiets werkt niet meer.")


async def test_a_morning_summary_names_the_search_and_links_it(telegram: Harness) -> None:
    repo = telegram.repo
    search = await add_search(repo)
    await find(repo, search, listing("m1"), listing("m2"), verdict="quiet")
    assert await repo.listings.queue_summary(search) == 2

    await telegram.dispatcher.drain()

    text = telegram.recorder.payload()["text"]
    assert "Tijdens je stille uren zijn er 2 advertenties bijgekomen voor" in text
    assert "https://www.marktplaats.nl/q/racefiets/" in text
    assert set((await telegram.statuses()).values()) == {"sent"}


async def test_a_catch_up_message_says_the_finds_came_in_while_checks_could_not_run(
    telegram: Harness,
) -> None:
    repo = telegram.repo
    search = await add_search(repo)
    at = int(time.time())
    await repo.listings.record_check(search, [], at=at - 7200, window_from_ms=None)
    seeded = [Decision(listing("m1"), "seeded"), Decision(listing("m2"), "seeded")]
    await repo.listings.record_check(search, seeded, at=at, window_from_ms=None, catch_up_at=at)

    await telegram.dispatcher.drain()

    text = telegram.recorder.payload()["text"]
    assert "Terwijl de monitor niet kon kijken, zijn er 2 advertenties bijgekomen" in text
    assert "https://www.marktplaats.nl/q/racefiets/" in text


async def test_a_price_drop_on_a_watched_listing_shows_the_old_price(
    telegram: Harness,
) -> None:
    repo = telegram.repo
    watch_id = await repo.watches.add(kind="listing", site="nl", target_id="m1", label="Gazelle")
    watch = await repo.watches.get(watch_id)
    assert watch is not None
    await repo.watches.queue_event(
        watch,
        listing("m1", price_cents=8000),
        kind="price_drop",
        payload={"previous_price_cents": 10_000, "drop_pct": 20},
    )
    await telegram.dispatcher.drain()
    caption = telegram.recorder.payload()["caption"]
    assert caption.startswith("<b>Prijs 20% verlaagd</b>\n<b>€\u00a080</b> <s>€\u00a0100</s>")


# --- Discord ------------------------------------------------------------------------------


def discord() -> Recorder:
    recorder: Recorder = Recorder(
        default=lambda request: httpx.Response(
            200,
            json={"id": str(900 + len(recorder.requests)), "channel_id": "55"}
            if request.method == "POST"
            else {"id": "edited"},
        )
    )
    return recorder


async def test_discord_gets_a_card_and_the_verdict_is_patched_in(
    repo: Repo, settings: Settings
) -> None:
    await repo.destinations.add(kind="discord", name="Server", config={"url": WEBHOOK})
    harness = Harness(repo, settings, discord())
    search = await add_search(repo)
    await find(repo, search, listing("m1"), ai_pending=True)
    await harness.dispatcher.drain()
    await repo.ai.record(
        search.id, "nl:m1", wish_hash="w", model="m", decision="maybe", verdict=verdict("maybe"),
        cost_usd=None,
    )  # fmt: skip
    await harness.dispatcher.drain()

    first, edit = harness.recorder.requests
    assert (first.method, edit.method) == ("POST", "PATCH")
    assert edit.url.path == "/api/webhooks/123/secret-part/messages/901"
    assert "twijfelgeval" in edit.content.decode()
    assert await harness.refs() == ["dc:901", "dc:901"]


async def test_a_deleted_webhook_switches_the_destination_off(
    repo: Repo, settings: Settings
) -> None:
    await repo.destinations.add(kind="discord", name="Server", config={"url": WEBHOOK})
    harness = Harness(repo, settings, Recorder(httpx.Response(404, json={"code": 10015})))
    await find(repo, await add_search(repo), listing("m1"))
    await harness.dispatcher.drain()
    destination = await repo.destinations.get(1)
    assert destination is not None and not destination.active
