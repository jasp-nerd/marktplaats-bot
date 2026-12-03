"""Describe what you want, get a search: the model's names become a search's fields."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from marktplaats_monitor.ai import planner
from marktplaats_monitor.ai.judge import SearchPlan
from marktplaats_monitor.ai.providers import AiError
from marktplaats_monitor.ai.service import AiService
from marktplaats_monitor.marktplaats.urls import SearchSpec
from tests.unit.test_ai_fakes import Endpoint, chat_reply, openrouter

BIKES, RACING = 445, 464


def plan(**fields: Any) -> SearchPlan:
    values: dict[str, Any] = {
        "query": "racefiets",
        "synonyms": (),
        "l1_category": None,
        "l2_category": None,
        "price_min_cents": None,
        "price_max_cents": None,
        "exclude_words": (),
        "requirements": (),
        "refined_wish": "Een racefiets",
        "model": "m",
        "cost_usd": None,
        "ms": 1,
    }
    return SearchPlan(**(values | fields))


def test_category_names_become_ids() -> None:
    found = plan(l1_category="Fietsen en Brommers", l2_category="Fietsen | Racefietsen")

    assert planner.category_ids(found, "nl") == (BIKES, RACING)


def test_a_category_name_is_matched_whatever_its_case_or_prefix() -> None:
    found = plan(l1_category="fietsen en brommers", l2_category="racefietsen")

    assert planner.category_ids(found, "nl") == (BIKES, RACING)


def test_a_subcategory_alone_finds_its_main_category() -> None:
    assert planner.category_ids(plan(l2_category="Fietsen | Racefietsen"), "nl") == (
        BIKES,
        RACING,
    )


def test_a_category_the_site_does_not_have_is_left_out() -> None:
    found = plan(l1_category="Sport en Fitness op wielen", l2_category="Wielrenfietsen")

    assert planner.category_ids(found, "nl") == (None, None)


def test_a_wrong_subcategory_keeps_the_main_category() -> None:
    found = plan(l1_category="Fietsen en Brommers", l2_category="Ligfietsen op maat")

    assert planner.category_ids(found, "nl") == (BIKES, None)


def test_the_plan_becomes_a_search_with_its_wish() -> None:
    found = plan(
        l1_category="Fietsen en Brommers",
        price_max_cents=30000,
        exclude_words=("dames",),
        refined_wish="Racefiets, framemaat 56, max 300 euro.",
    )

    search = planner.to_search(found, "nl")

    assert (search.spec, search.max_price_cents, search.exclude_words, search.wish) == (
        SearchSpec(site="nl", query="racefiets", l1_category_id=BIKES),
        30000,
        ("dames",),
        "Racefiets, framemaat 56, max 300 euro.",
    )


def test_the_price_goes_into_the_request_as_a_link_would_have_it() -> None:
    search = planner.to_search(plan(price_min_cents=5000, price_max_cents=30000), "nl")

    assert search.with_price().ranges == ("PriceCents:5000:30000",)


def test_no_price_leaves_the_request_alone() -> None:
    search = planner.to_search(plan(), "nl")

    assert search.with_price() == search.spec


def test_the_whole_category_tree_is_offered_to_a_hosted_model() -> None:
    names = planner.category_names("nl", compact=False)

    assert "Fietsen | Racefietsen" in names["Fietsen en Brommers"]


def test_a_local_model_gets_only_the_main_categories() -> None:
    names = planner.category_names("nl", compact=True)

    assert (len(names) > 20, names["Fietsen en Brommers"]) == (True, [])


async def test_suggest_asks_with_the_sites_categories_and_maps_the_answer() -> None:
    answer = {
        "query": "racefiets",
        "l1_category": "Fietsen en Brommers",
        "l2_category": "Fietsen | Racefietsen",
        "price_max_eur": 300,
        "refined_wish": "Racefiets tot 300 euro",
    }
    endpoint = Endpoint(chat_reply(answer, cost=0.004))
    async with endpoint.client() as http:
        search = await planner.suggest(
            AiService(openrouter(), http), "racefiets tot 300", site="nl", language="nl"
        )
    prompt = endpoint.bodies()[0]["messages"][0]["content"]
    assert ("Fietsen | Racefietsen" in prompt, search.spec.l2_category_ids, search.cost_usd) == (
        True,
        (RACING,),
        0.004,
    )


async def test_a_plan_that_takes_too_long_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        del request
        await asyncio.sleep(1)
        return chat_reply({"query": "x"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as http:
        service = AiService(openrouter(timeout_s=0.05), http)
        with pytest.raises(AiError) as caught:
            await planner.suggest(service, "iets", site="nl", language="nl")
    assert caught.value.code == "timeout"


async def test_a_plan_over_todays_budget_is_refused() -> None:
    async with Endpoint().client() as http:
        service = AiService(openrouter(daily_budget_usd=0.0), http)
        with pytest.raises(AiError) as caught:
            await planner.suggest(service, "iets", site="nl", language="nl")
    assert caught.value.code == "budget"
