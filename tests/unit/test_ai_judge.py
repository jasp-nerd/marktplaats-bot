"""Judging a listing, planning a search, drafting an offer: prompts in, checked answers out."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from marktplaats_monitor.ai import prompts
from marktplaats_monitor.ai.judge import Verdict, draft_offer, judge, plan_search
from marktplaats_monitor.ai.providers import AiError
from marktplaats_monitor.marktplaats.models import ListingDetail
from tests.unit.test_ai_fakes import (
    WISH,
    Endpoint,
    chat_reply,
    listing,
    openrouter,
    verdict_content,
)


async def judged(content: dict[str, object], **listing_fields: object) -> tuple[Verdict, Endpoint]:
    endpoint = Endpoint(chat_reply(content))
    async with endpoint.client() as http:
        verdict = await judge(
            listing(**listing_fields),
            None,
            WISH,
            openrouter(),
            language="nl",
            with_photos=False,
            http=http,
        )
    return verdict, endpoint


async def test_a_fitting_listing_becomes_an_alert_with_its_details() -> None:
    endpoint = Endpoint(chat_reply(verdict_content(), cost=0.0006))
    async with endpoint.client() as http:
        verdict = await judge(
            listing(), None, WISH, openrouter(), language="nl", with_photos=False, http=http
        )
    assert (
        verdict.decision,
        verdict.fair_price_low_cents,
        verdict.fair_price_high_cents,
        verdict.price_label,
        verdict.cost_usd,
        verdict.model,
    ) == ("alert", 25000, 40000, "good", 0.0006, "anthropic/claude-haiku-5.5")


async def test_requirements_come_back_as_a_checklist() -> None:
    checks = [
        {"requirement": "Racefiets", "status": "met", "evidence": "x"},
        {"requirement": "Framemaat 55-57", "status": "unknown", "evidence": "niet vermeld"},
    ]
    verdict, _ = await judged(verdict_content(checks=checks, verdict="maybe"))
    assert [(r.text, r.status) for r in verdict.requirements] == [
        ("Racefiets", "met"),
        ("Framemaat 55-57", "unknown"),
    ]


async def test_an_unmet_requirement_overrules_an_alert() -> None:
    checks = [{"requirement": "Framemaat 55-57", "status": "unmet", "evidence": "58 cm"}]
    verdict, _ = await judged(verdict_content(checks=checks, verdict="alert"))
    assert verdict.decision == "skip"


async def test_a_likely_scam_is_never_an_alert() -> None:
    verdict, _ = await judged(verdict_content(scam_risk="high"))
    assert verdict.decision == "maybe"


async def test_a_bait_price_is_never_an_alert() -> None:
    content = verdict_content(fair_price_eur={"low": 900, "high": 1200}, price_verdict="bargain")
    verdict, _ = await judged(content, price_cents=20000)
    assert verdict.decision == "maybe"


async def test_a_low_but_plausible_price_stays_an_alert() -> None:
    content = verdict_content(fair_price_eur={"low": 400, "high": 600}, price_verdict="bargain")
    verdict, _ = await judged(content, price_cents=25000)
    assert verdict.decision == "alert"


async def test_empty_question_and_no_estimate_become_none() -> None:
    verdict, _ = await judged(verdict_content(ask_seller=" ", fair_price_eur=None))
    assert (verdict.ask_seller, verdict.fair_price_low_cents) == (None, None)


async def test_reply_off_schema_is_asked_again_once() -> None:
    endpoint = Endpoint(chat_reply({"verdict": "perhaps"}), chat_reply(verdict_content()))
    async with endpoint.client() as http:
        verdict = await judge(
            listing(), None, WISH, openrouter(), language="nl", with_photos=False, http=http
        )
    assert (verdict.decision, len(endpoint.requests)) == ("alert", 2)


async def test_reply_off_schema_twice_is_bad_output() -> None:
    endpoint = Endpoint(chat_reply({"verdict": "perhaps"}), chat_reply({"verdict": "perhaps"}))
    async with endpoint.client() as http:
        with pytest.raises(AiError) as caught:
            await judge(
                listing(), None, WISH, openrouter(), language="nl", with_photos=False, http=http
            )
    assert caught.value.code == "bad_output"


async def test_prompt_carries_the_wish_and_the_checklist_rule() -> None:
    _, endpoint = await judged(verdict_content())
    system, user = (m["content"] for m in endpoint.bodies()[0]["messages"])
    assert (
        "First fill checks" in system,
        "Any unmet hard requirement" in system,
        WISH in user[0]["text"],
    ) == (True, True, True)


async def test_schema_puts_the_checklist_before_the_verdict() -> None:
    _, endpoint = await judged(verdict_content())
    schema = endpoint.bodies()[0]["response_format"]["json_schema"]["schema"]
    assert list(schema["properties"])[:2] == ["checks", "verdict"]


@pytest.mark.parametrize(
    ("language", "name"), [("nl", "Dutch"), ("en", "English"), ("fr", "French")]
)
def test_answers_are_asked_in_the_users_language(language: str, name: str) -> None:
    assert f"ask_seller in {name}" in prompts.judge_system("nl", language)


def test_belgian_listings_are_judged_for_belgium() -> None:
    assert "2ememain (second-hand marketplace in Belgium)" in prompts.judge_system("be-fr", "fr")


async def test_photos_are_sent_only_when_asked_three_at_358_px() -> None:
    endpoint = Endpoint(chat_reply(verdict_content()))
    async with endpoint.client() as http:
        await judge(listing(), None, WISH, openrouter(), language="nl", with_photos=True, http=http)
    parts = endpoint.bodies()[0]["messages"][1]["content"][1:]
    assert [p["image_url"]["url"].endswith("$_83.jpg") for p in parts] == [True] * 3


async def test_text_only_judging_sends_no_photos() -> None:
    _, endpoint = await judged(verdict_content())
    assert len(endpoint.bodies()[0]["messages"][1]["content"]) == 1


def test_listing_page_details_reach_the_prompt() -> None:
    detail = ListingDetail(
        item_id="m2471830492",
        site="nl",
        description="Volledige omschrijving met alle details",
        seller_since=datetime(2026, 11, 30, tzinfo=UTC),
        bid_count=2,
        highest_bid_cents=21000,
    )
    text = prompts.listing_text(listing(), detail)
    assert (
        "Description: Volledige omschrijving" in text,
        "on the site since 2026-11" in text,
        "2 bids, highest €210" in text,
    ) == (True, True, True)


def test_search_row_description_is_marked_as_cut_off() -> None:
    assert "Description (may be cut off):" in prompts.listing_text(listing(), None)


async def test_plan_search_turns_euros_into_cents_and_keeps_names() -> None:
    plan = {
        "query": "racefiets",
        "synonyms": ["koersfiets", "wielrenfiets"],
        "l1_category": "Fietsen en Brommers",
        "l2_category": "Fietsen | Racefietsen",
        "price_min_eur": None,
        "price_max_eur": 300,
        "exclude_words": ["dames", "kinder"],
        "requirements": ["Framemaat 55-57"],
        "refined_wish": "Een racefiets met framemaat 55-57 tot 300 euro.",
    }
    endpoint = Endpoint(chat_reply(plan))
    async with endpoint.client() as http:
        result = await plan_search(WISH, openrouter(), language="nl", site="nl", http=http)
    assert (result.query, result.price_max_cents, result.l2_category, result.synonyms) == (
        "racefiets",
        30000,
        "Fietsen | Racefietsen",
        ("koersfiets", "wielrenfiets"),
    )


async def test_plan_search_offers_the_real_category_names() -> None:
    plan = {"query": "lego", "refined_wish": "Lego"}
    endpoint = Endpoint(chat_reply(plan))
    categories = {"Speelgoed": ["Duplo en Lego", "Puzzels"]}
    async with endpoint.client() as http:
        await plan_search(
            "lego", openrouter(), language="nl", site="nl", categories=categories, http=http
        )
    assert "- Speelgoed: Duplo en Lego, Puzzels" in endpoint.bodies()[0]["messages"][0]["content"]


async def test_draft_offer_returns_the_message() -> None:
    endpoint = Endpoint(chat_reply({"message": "  Hoi Koen, is de fiets nog beschikbaar?  "}))
    async with endpoint.client() as http:
        message = await draft_offer(listing(), WISH, openrouter(), language="nl", http=http)
    assert message == "Hoi Koen, is de fiets nog beschikbaar?"
