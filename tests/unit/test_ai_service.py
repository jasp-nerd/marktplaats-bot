"""AiService: cache, daily budget, concurrency, and never raising into the engine."""

from __future__ import annotations

import asyncio
from datetime import date

import httpx
import pytest

from marktplaats_monitor.ai import providers
from marktplaats_monitor.ai.budget import Budget, BudgetExceededError, MemorySpendStore
from marktplaats_monitor.ai.cache import MemoryVerdictStore, cache_key, wish_hash
from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.ai.service import CONCURRENCY, AiService
from tests.unit.test_ai_fakes import (
    WISH,
    Endpoint,
    chat_reply,
    listing,
    openrouter,
    verdict_content,
)


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(providers, "RETRY_BASE_S", 0.0)


async def test_a_repeat_is_answered_from_the_cache() -> None:
    endpoint = Endpoint(chat_reply(verdict_content()))
    async with endpoint.client() as http:
        service = AiService(openrouter(), http)
        first = await service.judge(listing(), None, WISH, photos=False)
        respaced = "  " + WISH.upper().replace(" ", "  ")
        second = await service.judge(listing(), None, respaced, photos=False)
    assert (second, len(endpoint.requests)) == (first, 1)


async def test_photos_or_another_language_are_judged_again() -> None:
    endpoint = Endpoint(*(chat_reply(verdict_content()) for _ in range(3)))
    async with endpoint.client() as http:
        service = AiService(openrouter(), http)
        await service.judge(listing(), None, WISH, photos=False)
        await service.judge(listing(), None, WISH, photos=True)
        await service.judge(listing(), None, WISH, photos=False, language="en")
    assert len(endpoint.requests) == 3


async def test_budget_reached_stops_asking_and_returns_none() -> None:
    endpoint = Endpoint(chat_reply(verdict_content(), cost=0.30))
    async with endpoint.client() as http:
        service = AiService(openrouter(daily_budget_usd=0.25), http)
        first = await service.judge(listing(), None, WISH, photos=False)
        second = await service.judge(listing(item_id="m2"), None, WISH, photos=False)
    assert (first is not None, second, len(endpoint.requests)) == (True, None, 1)


async def test_budget_starts_again_the_next_day() -> None:
    day = date(2026, 12, 3)
    budget = Budget(0.10, MemorySpendStore(), today=lambda: day)
    await budget.record(0.20)
    day = date(2026, 12, 4)
    assert await budget.spent_today() == 0.0


async def test_budget_check_raises_once_spent() -> None:
    budget = Budget(0.10, MemorySpendStore(), today=lambda: date(2026, 12, 3))
    await budget.record(0.10)
    with pytest.raises(BudgetExceededError):
        await budget.check()


async def test_provider_failure_returns_none() -> None:
    endpoint = Endpoint(httpx.Response(401, json={"error": {"message": "bad key"}}))
    async with endpoint.client() as http:
        verdict = await AiService(openrouter(), http).judge(listing(), None, WISH, photos=False)
    assert verdict is None


async def test_a_broken_verdict_store_does_not_reach_the_engine() -> None:
    class BrokenStore:
        async def get(self, key: object) -> Verdict | None:
            raise OSError("database is locked")

        async def put(self, key: object, verdict: Verdict) -> None:
            raise OSError("database is locked")

    async with Endpoint().client() as http:
        service = AiService(openrouter(), http, store=BrokenStore())
        assert await service.judge(listing(), None, WISH, photos=False) is None


async def test_a_slow_answer_times_out_to_none() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return chat_reply(verdict_content())

    transport = httpx.MockTransport(slow)
    async with httpx.AsyncClient(transport=transport) as http:
        service = AiService(openrouter(timeout_s=0.05), http)
        assert await service.judge(listing(), None, WISH, photos=False) is None


async def test_at_most_four_judgements_run_at_once() -> None:
    running = 0
    peak = 0

    async def counting(request: httpx.Request) -> httpx.Response:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return chat_reply(verdict_content())

    async with httpx.AsyncClient(transport=httpx.MockTransport(counting)) as http:
        service = AiService(openrouter(), http)
        await asyncio.gather(
            *(service.judge(listing(item_id=f"m{n}"), None, WISH, photos=False) for n in range(10))
        )
    assert peak == CONCURRENCY


async def test_a_local_model_runs_one_at_a_time() -> None:
    async with Endpoint().client() as http:
        service = AiService(
            openrouter(provider="openai_compatible", base_url="http://localhost:11434/v1"), http
        )
    assert service.slow


async def test_connection_test_reports_model_and_time() -> None:
    endpoint = Endpoint(chat_reply({"ok": True}, cost=0.00002))
    async with endpoint.client() as http:
        result = await AiService(openrouter(), http).test_connection()
    assert (result.ok, result.code, result.model, result.cost_usd) == (
        True,
        None,
        "anthropic/claude-haiku-5.5",
        0.00002,
    )


async def test_connection_test_names_a_wrong_key() -> None:
    endpoint = Endpoint(httpx.Response(401, json={"error": {"message": "No auth"}}))
    async with endpoint.client() as http:
        result = await AiService(openrouter(), http).test_connection()
    assert (result.ok, result.code) == (False, "auth")


async def test_connection_test_names_an_unreachable_server() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    endpoint = Endpoint(*(refused for _ in range(providers.RETRIES + 1)))
    async with endpoint.client() as http:
        result = await AiService(openrouter(), http).test_connection()
    assert result.code == "unreachable"


def test_wish_hash_ignores_case_and_spacing() -> None:
    assert wish_hash("Racefiets  max 300\n") == wish_hash("racefiets max 300")


async def test_memory_store_drops_the_oldest_first() -> None:
    store = MemoryVerdictStore(capacity=2)
    verdict = Verdict(
        decision="maybe",
        summary="s",
        reasons=(),
        requirements=(),
        fair_price_low_cents=None,
        fair_price_high_cents=None,
        price_label="unknown",
        red_flags=(),
        ask_seller=None,
        model="m",
        cost_usd=None,
        ms=1,
    )
    keys = [cache_key(f"nl:m{n}", WISH, "m", photos=False, language="nl") for n in range(3)]
    for key in keys:
        await store.put(key, verdict)
    assert [await store.get(key) is not None for key in keys] == [False, True, True]


async def test_plan_search_counts_against_the_budget() -> None:
    plan = {"query": "racefiets", "refined_wish": "Racefiets"}
    endpoint = Endpoint(chat_reply(plan, cost=0.0003))
    async with endpoint.client() as http:
        service = AiService(openrouter(), http)
        await service.plan_search(WISH, site="nl")
        assert await service.budget.spent_today() == 0.0003


async def test_draft_offer_is_refused_over_budget() -> None:
    async with Endpoint().client() as http:
        service = AiService(openrouter(daily_budget_usd=0.0), http)
        with pytest.raises(BudgetExceededError):
            await service.draft_offer(listing(), WISH)


async def test_answers_that_end_in_an_error_still_count_against_the_budget() -> None:
    """One reply off the schema, then one that is not JSON: no verdict, two paid calls."""
    endpoint = Endpoint(
        chat_reply({"verdict": "alert"}, cost=0.002), chat_reply("not json", cost=0.003)
    )
    async with endpoint.client() as http:
        service = AiService(openrouter(), http)
        verdict = await service.judge(listing(), None, WISH, photos=False)
        assert (verdict, await service.budget.spent_today()) == (None, 0.005)
