"""The AI verdict after an alert: from the model or the cache, and never in the way."""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass
from typing import Any

import pytest

from marktplaats_monitor.db import Repo
from marktplaats_monitor.db.models import Decision, Search
from marktplaats_monitor.engine.ai import AiRunner, AiVerdictLike
from marktplaats_monitor.engine.pacing import Pacer
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail
from marktplaats_monitor.marktplaats.urls import SearchSpec
from marktplaats_monitor.rules import SearchDraft
from tests.fakes import FakeClient, listing


@dataclass(frozen=True)
class Verdict:
    decision: str
    model: str = "test-model"
    cost_usd: float | None = 0.001
    summary: str = "Past bij je wens."

    def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
        del mode
        return asdict(self)


class Judge:
    """Answers with what the test lined up, and counts the questions."""

    def __init__(self, answer: AiVerdictLike | Exception | None) -> None:
        self.answer = answer
        self.asked: list[tuple[str, bool]] = []

    async def judge(
        self, listing: Listing, detail: ListingDetail | None, wish: str, *, photos: bool
    ) -> AiVerdictLike | None:
        del detail
        self.asked.append((listing.dedup_key, photos))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Setup:
    def __init__(self, repo: Repo, judge: Judge) -> None:
        self.repo = repo
        self.judge = judge
        self.client = FakeClient()
        self.runner = AiRunner(
            repo=repo, judge=judge, client=self.client, pacer=Pacer(1000.0, 1000.0)
        )

    async def search(self, mode: str, query: str = "fiets", **fields: Any) -> Search:
        draft = SearchDraft(
            name=query,
            source_url=f"https://www.marktplaats.nl/q/{query}/",
            spec=SearchSpec(query=query),
            ai_wish="Een herenfiets met versnellingen",
            ai_mode=mode,  # type: ignore[arg-type]
            **fields,
        )
        found = await self.repo.searches.get(await self.repo.searches.add(draft))
        assert found is not None
        return found

    async def find(self, search: Search, *, gate: bool = False) -> None:
        # Real time: a verdict releases a held alert as of now.
        at = int(time.time())
        decision = Decision(
            listing=listing(1),
            verdict="sent",
            ai_pending=True,
            send_at=at + 8 if gate else None,
        )
        await self.repo.listings.record_check(search, [decision], at=at, window_from_ms=None)

    async def outbox(self) -> list[tuple[str, str]]:
        rows = await self.repo.db.fetch_all("SELECT kind, status FROM outbox ORDER BY id")
        return [(row["kind"], row["status"]) for row in rows]


@pytest.fixture
async def hook(repo: Repo) -> int:
    return await repo.destinations.add(kind="webhook", name="hook", config={"url": "https://e.x/h"})


async def test_a_verdict_follows_the_alert_as_an_update(repo: Repo, hook: int) -> None:
    setup = Setup(repo, Judge(Verdict("alert")))
    search = await setup.search("annotate")
    await setup.find(search)
    [alert] = await repo.outbox.claim(hook, 10)
    await repo.outbox.mark_sent([alert.outbox_id], refs={alert.outbox_id: "msg-1"})

    await setup.runner.handle(search, listing(1), None)

    assert [kind for kind, _ in await setup.outbox()] == ["listing", "ai_update"]


async def test_a_verdict_before_the_alert_went_out_needs_no_update(repo: Repo, hook: int) -> None:
    """The alert is still waiting, so it goes out with the verdict in it."""
    setup = Setup(repo, Judge(Verdict("alert")))
    search = await setup.search("annotate")
    await setup.find(search)

    await setup.runner.handle(search, listing(1), None)

    assert await setup.outbox() == [("listing", "pending")]


async def test_the_same_question_is_asked_once(repo: Repo, hook: int) -> None:
    """Two searches with the same wish share the verdict: the second comes from the cache."""
    setup = Setup(repo, Judge(Verdict("alert")))
    first = await setup.search("annotate")
    second = await setup.search("annotate", "herenfiets")
    await setup.find(first)
    await setup.find(second)

    await setup.runner.handle(first, listing(1), None)
    await setup.runner.handle(second, listing(1), None)

    assert setup.judge.asked == [("nl:m1", False)]


async def test_in_gate_mode_a_skip_drops_the_held_alert(repo: Repo, hook: int) -> None:
    setup = Setup(repo, Judge(Verdict("skip")))
    search = await setup.search("gate")
    await setup.find(search, gate=True)

    await setup.runner.handle(search, listing(1), None)

    assert await repo.outbox.claim(hook, 10, at=int(time.time()) + 60) == []


@pytest.mark.parametrize("answer", [None, RuntimeError("model down")])
async def test_no_verdict_releases_a_held_alert(
    repo: Repo, hook: int, answer: AiVerdictLike | Exception | None
) -> None:
    """A model that fails, or a budget that is spent, must never cost the alert."""
    setup = Setup(repo, Judge(answer))
    search = await setup.search("gate")
    await setup.find(search, gate=True)

    await setup.runner.handle(search, listing(1), None)

    assert len(await repo.outbox.claim(hook, 10, at=int(time.time()))) == 1


async def test_photos_are_read_from_the_listing_page_when_the_search_wants_them(
    repo: Repo, hook: int
) -> None:
    setup = Setup(repo, Judge(Verdict("alert")))
    search = await setup.search("annotate", ai_photos=True)
    await setup.find(search)
    setup.client.details["m1"] = ListingDetail(item_id="m1", site="nl")

    await setup.runner.handle(search, listing(1), None)

    assert (setup.client.detail_reads, setup.judge.asked) == (["m1"], [("nl:m1", True)])


async def test_a_database_error_costs_one_verdict_not_the_workers(repo: Repo, hook: int) -> None:
    """The workers run in the app's task group: one escaping error would stop the app."""
    setup = Setup(repo, Judge(Verdict("alert")))
    search = await setup.search("annotate")
    await setup.find(search)
    stop = asyncio.Event()
    workers = asyncio.create_task(setup.runner.run(stop))
    await repo.db.execute("ALTER TABLE ai_verdicts RENAME TO ai_verdicts_away")
    await setup.runner.submit(search, listing(1), None)
    await asyncio.wait_for(setup.runner.drain(), timeout=5)
    await repo.db.execute("ALTER TABLE ai_verdicts_away RENAME TO ai_verdicts")

    await setup.runner.submit(search, listing(1), None)
    await asyncio.wait_for(setup.runner.drain(), timeout=5)
    stop.set()
    await asyncio.wait_for(workers, timeout=5)

    assert await repo.ai.cached("nl:m1", search.wish_hash or "") is not None


async def test_a_verdict_does_not_release_an_alert_held_for_quiet_hours(
    repo: Repo, hook: int
) -> None:
    setup = Setup(repo, Judge(Verdict("alert")))
    search = await setup.search("gate")
    at = int(time.time())
    morning = at + 3600
    held = Decision(
        listing=listing(1),
        verdict="sent",
        ai_pending=True,
        send_at=morning,
        held_until=morning,
    )
    await repo.listings.record_check(search, [held], at=at, window_from_ms=None)

    await setup.runner.handle(search, listing(1), None)

    assert await repo.db.fetch_value("SELECT next_attempt_at FROM outbox") == morning


async def test_a_verdict_from_the_cache_leaves_the_stored_one_as_it_was(
    repo: Repo, hook: int
) -> None:
    setup = Setup(repo, Judge(Verdict("alert", cost_usd=0.001)))
    first = await setup.search("annotate")
    second = await setup.search("annotate", "herenfiets")
    await setup.find(first)
    await setup.find(second)
    await setup.runner.handle(first, listing(1), None)
    await repo.db.execute("UPDATE ai_verdicts SET created_at = 1")

    await setup.runner.handle(second, listing(1), None)

    row = await repo.db.fetch_one("SELECT cost_usd, created_at FROM ai_verdicts")
    assert row is not None
    assert (row["cost_usd"], row["created_at"]) == (0.001, 1)
