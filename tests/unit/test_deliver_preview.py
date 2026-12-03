"""The sample alert, the dashboard's preview, and what a failed test send tells a person."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from marktplaats_monitor.deliver.base import SenderConfigError
from marktplaats_monitor.deliver.preview import (
    SAMPLE_PHOTO_PATH,
    SAMPLE_SEARCH,
    preview_payload,
    sample_alert,
    send_test,
)
from marktplaats_monitor.deliver.render import view
from marktplaats_monitor.deliver.senders import build_sender
from marktplaats_monitor.i18n import Language, t
from tests.unit.deliver_helpers import (
    NOW,
    TOKEN,
    Recorder,
    cv2_problems,
    instant_limits,
    telegram_error,
)


def test_the_sample_is_a_dutch_racefiets_found_seconds_after_placing() -> None:
    rendered = view(sample_alert("nl", now=NOW))
    assert (rendered.price, rendered.deal_badge, rendered.place, rendered.speed) == (
        "€\u00a0275",
        "31% onder de gebruikelijke prijs",
        "Utrecht · 4,2 km",
        "Gevonden 9 s na plaatsen",
    )
    assert rendered.seller == "Sanne · Particulier · Geverifieerd · 3 jaar actief"


def test_the_samples_links_open_a_real_search_not_a_made_up_listing() -> None:
    rendered = view(sample_alert("en", now=NOW))
    assert rendered.url.startswith("https://www.marktplaats.nl/q/racefiets/")
    assert rendered.app_url == rendered.url


@pytest.mark.parametrize("language", ["nl", "en", "fr"])
def test_the_sample_search_is_the_one_the_setup_shows(language: Language) -> None:
    """The setup's sample says "up to 300", the sample alert's search and link must too."""
    alert = sample_alert(language, now=NOW)
    assert alert.search_name is not None and "300" in alert.search_name
    assert "300" in t("wizard.sample.search", language)
    assert "PriceCents:null:30000" in SAMPLE_SEARCH.ranges


@pytest.mark.parametrize("language", ["nl", "en", "fr"])
def test_the_sample_reads_in_every_language(language: str) -> None:
    alert = sample_alert(language, with_ai=True, now=NOW)  # type: ignore[arg-type]
    assert alert.listing.title == t("alert.sample.title", language)  # type: ignore[arg-type]
    assert view(alert).ai is not None


@pytest.mark.parametrize("kind", ["telegram", "discord", "ntfy", "webhook", "apprise"])
@pytest.mark.parametrize("event", ["listing", "ai_update", "price_drop", "reserved", "gone"])
def test_every_destination_previews_every_event(kind: str, event: str) -> None:
    payloads = preview_payload(kind, kind=event)  # type: ignore[arg-type]
    assert len(payloads) == 1
    if kind == "discord":
        assert cv2_problems(payloads[0]) == []


def test_the_preview_uses_the_bundled_demo_photo() -> None:
    [first] = preview_payload("telegram")
    assert (first["method"], first["params"]["photo"]) == ("sendPhoto", SAMPLE_PHOTO_PATH)


def test_a_preview_of_a_busy_round_shows_the_digest() -> None:
    methods = [p["method"] for p in preview_payload("telegram", count=7)]
    assert methods == ["sendPhoto"] * 5 + ["sendMessage"]


def test_a_preview_never_echoes_an_address_or_secret() -> None:
    config: dict[str, Any] = {
        "url": "https://ntfy.sh/my-private-topic",
        "token": "tk_1",
        "priority": 4,
    }
    [push] = preview_payload("ntfy", config=config)
    assert "my-private-topic" not in str(push) and "tk_1" not in str(push)
    [card] = preview_payload(
        "discord", config={"url": "https://discord.com/api/webhooks/1/s3cr3t", "style": "compact"}
    )
    assert "s3cr3t" not in str(card)


async def test_a_test_send_that_lands_says_so_by_name() -> None:
    rec = Recorder()
    result = await send_test(
        "telegram",
        {"chat_id": "42"},
        name="Mijn telefoon",
        client=rec.client(),
        telegram_token=TOKEN,
        limits=instant_limits(),
    )
    assert (result.ok, result.message) == (True, t("alert.test.sent", "nl", name="Mijn telefoon"))


@pytest.mark.parametrize(
    ("response", "problem"),
    [
        (
            telegram_error(403, "Forbidden: bot was blocked by the user"),
            "alert.problem.telegram_blocked",
        ),
        (
            telegram_error(400, "Bad Request: chat not found"),
            "alert.problem.telegram_chat_not_found",
        ),
        (telegram_error(401, "Unauthorized"), "alert.problem.telegram_token"),
    ],
)
async def test_a_failed_test_send_explains_itself_in_plain_words(
    response: httpx.Response, problem: str
) -> None:
    result = await send_test(
        "telegram",
        {"chat_id": "42"},
        name="x",
        client=Recorder(response).client(),
        telegram_token=TOKEN,
        language="en",
        limits=instant_limits(),
    )
    assert (result.ok, result.problem, result.message) == (False, problem, t(problem, "en"))
    assert result.detail is not None and "Telegram" in result.detail


async def test_an_unpaired_telegram_destination_says_to_pair_first() -> None:
    result = await send_test(
        "telegram", {}, name="x", client=httpx.AsyncClient(), telegram_token=TOKEN
    )
    assert result.problem == "alert.problem.telegram_not_paired"


async def test_a_misconfigured_destination_says_so() -> None:
    result = await send_test(
        "discord",
        {"url": "https://example.org"},
        name="x",
        client=httpx.AsyncClient(),
        telegram_token=None,
    )
    assert (result.ok, result.problem) == (False, "alert.problem.misconfigured")


async def test_a_discord_test_that_is_refused_maps_to_the_webhook_problem() -> None:
    rec = Recorder(httpx.Response(404, json={"code": 10015}))
    result = await send_test(
        "discord",
        {"url": "https://discord.com/api/webhooks/1/x"},
        name="x",
        client=rec.client(),
        telegram_token=None,
        limits=instant_limits(),
    )
    assert result.problem == "alert.problem.discord_webhook_gone"


def test_a_telegram_destination_needs_the_bot_token() -> None:
    with pytest.raises(SenderConfigError, match="bot token"):
        build_sender(
            "telegram",
            {"chat_id": "1"},
            client=httpx.AsyncClient(),
            limits=instant_limits(),
            telegram_token=None,
        )


def test_unknown_destination_kinds_are_refused() -> None:
    with pytest.raises(SenderConfigError, match="unknown"):
        build_sender(
            "pigeon", {}, client=httpx.AsyncClient(), limits=instant_limits(), telegram_token=None
        )
