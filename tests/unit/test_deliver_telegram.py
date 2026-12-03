"""Telegram alerts: the requests sent, how edits land, and what each refusal means."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest

from marktplaats_monitor.ai.judge import Verdict
from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.base import SenderConfigError
from marktplaats_monitor.deliver.render import view
from marktplaats_monitor.deliver.telegram import (
    MAX_CAPTION_CHARS,
    TelegramApi,
    TelegramError,
    TelegramSender,
    caption,
    classify,
    keyboard,
    parse_ref,
)
from tests.unit.deliver_helpers import (
    TOKEN,
    Recorder,
    alert,
    instant_limits,
    listing,
    telegram_error,
    telegram_length,
)

KEY = actions.callback_key(TOKEN)


def sender(recorder: Recorder, **config: Any) -> TelegramSender:
    return TelegramSender(
        {"chat_id": "42", **config},
        api=TelegramApi(TOKEN, recorder.client()),
        callback_key=KEY,
        limits=instant_limits(),
    )


def verdict() -> Verdict:
    return Verdict.model_validate(
        {
            "decision": "alert",
            "summary": "Frame 58 cm en net onderhouden.",
            "reasons": (),
            "requirements": (),
            "fair_price_low_cents": 30000,
            "fair_price_high_cents": 40000,
            "price_label": "good",
            "red_flags": (),
            "ask_seller": None,
            "model": "test",
            "cost_usd": None,
            "ms": 10,
        }
    )


# --- One listing ----------------------------------------------------------------------


async def test_a_listing_goes_out_as_a_photo_with_caption_and_buttons() -> None:
    recorder = Recorder()
    result = await sender(recorder).send([alert(ai_offered=True)])
    body = recorder.payload()
    assert recorder.methods() == ["sendPhoto"]
    assert body["photo"] == "https://images.marktplaats.com/m2472737301-1.jpg"
    assert body["parse_mode"] == "HTML"
    assert body["caption"].splitlines()[:2] == [
        "<b>€\u00a0275</b>",
        '<a href="https://www.marktplaats.nl/v/fietsen/racefietsen/m2472737301-gazelle">'
        "Gazelle racefiets 58 cm</a>",
    ]
    assert [[b["text"] for b in row] for row in body["reply_markup"]["inline_keyboard"]] == [
        ["Openen", "Bekijk in app"],
        ["AI-oordeel", "Volg prijs"],
        ["Verbergen", "Blokkeer verkoper", "Stil 1 uur"],
    ]
    assert result.refs == {1: "tg:42:1:p"}


def test_every_button_fits_telegrams_64_bytes_and_is_signed() -> None:
    long_ids = listing("m" + "9" * 11, seller_id=2_147_483_647)
    markup = keyboard(view(alert(item=long_ids, search_id=2_147_483_647, ai_offered=True)), KEY)
    data = [
        b["callback_data"] for row in markup["inline_keyboard"] for b in row if "callback_data" in b
    ]
    assert len(data) == 5
    assert all(len(d.encode()) <= 64 and actions.decode(KEY, d) is not None for d in data)


def test_a_listing_no_longer_for_sale_keeps_only_the_links() -> None:
    markup = keyboard(view(alert(kind="gone")), KEY)
    assert [[b["text"] for b in row] for row in markup["inline_keyboard"]] == [
        ["Openen", "Bekijk in app"]
    ]


def test_a_long_verdict_shrinks_until_the_caption_fits() -> None:
    rendered = replace(view(alert(verdict=verdict())), condition="y" * 400, seller="z" * 400)
    text = caption(rendered)
    assert telegram_length(text) <= MAX_CAPTION_CHARS
    assert "€\u00a0275" in text and "Gazelle racefiets" in text


async def test_silent_destinations_and_silent_alerts_do_not_buzz() -> None:
    recorder = Recorder()
    await sender(recorder, silent=True).send([alert()])
    await sender(recorder).send([alert(2, silent=True)])
    await sender(recorder).send([alert(3)])
    assert [recorder.payload(i).get("disable_notification") for i in range(3)] == [True, True, None]


async def test_a_forum_topic_is_addressed_by_its_thread() -> None:
    recorder = Recorder()
    await sender(recorder, thread_id=7).send([alert()])
    assert recorder.payload()["message_thread_id"] == "7"


async def test_the_gallery_style_sends_an_album_with_the_links_in_the_caption() -> None:
    recorder = Recorder(
        default=lambda _: httpx.Response(
            200,
            json={
                "ok": True,
                "result": [{"message_id": 9, "chat": {"id": 42}}, {"message_id": 10}],
            },
        )
    )
    result = await sender(recorder, style="gallery").send([alert()])
    media = recorder.payload()["media"]
    assert recorder.methods() == ["sendMediaGroup"]
    assert len(media) == 2 and "reply_markup" not in recorder.payload()
    assert ">Openen</a> · <a" in media[0]["caption"]
    assert result.refs == {1: "tg:42:9:g"}


async def test_the_text_style_shows_the_photo_as_a_large_preview() -> None:
    recorder = Recorder()
    await sender(recorder, style="text").send([alert()])
    body = recorder.payload()
    assert recorder.methods() == ["sendMessage"]
    assert body["link_preview_options"] == {
        "url": "https://images.marktplaats.com/m2472737301-1.jpg",
        "prefer_large_media": True,
        "show_above_text": True,
    }


async def test_a_photo_telegram_cannot_fetch_still_sends_the_alert_as_text() -> None:
    recorder = Recorder(
        telegram_error(400, "Bad Request: wrong file identifier/HTTP URL specified")
    )
    result = await sender(recorder).send([alert()])
    assert recorder.methods() == ["sendPhoto", "sendMessage"]
    assert (result.delivered, result.refs) == ([1], {1: "tg:42:2:t"})


def test_unknown_style_is_a_config_error() -> None:
    with pytest.raises(SenderConfigError, match="photo, gallery or text"):
        sender(Recorder(), style="carousel")


# --- Bundling -------------------------------------------------------------------------


async def test_a_busy_round_folds_the_rest_into_one_digest() -> None:
    recorder = Recorder()
    result = await sender(recorder, chat_id="-100").send([alert(i) for i in range(1, 6)])
    assert recorder.methods() == ["sendPhoto"] * 3 + ["sendMessage"]
    digest = recorder.payload(3)
    assert digest["text"].startswith("<b>2 nieuwe advertenties</b>")
    assert digest["reply_markup"]["inline_keyboard"][0][0]["text"] == "Zoekopdracht"
    assert result.refs[4] == result.refs[5] == "tg:42:4:d"


async def test_one_message_per_round_when_asked() -> None:
    recorder = Recorder()
    await sender(recorder, bundle="round").send([alert(1), alert(2)])
    assert recorder.methods() == ["sendMessage"]


# --- Edits ----------------------------------------------------------------------------


async def test_the_ai_verdict_edits_the_photo_caption_in_place() -> None:
    recorder = Recorder()
    result = await sender(recorder).send(
        [alert(kind="ai_update", verdict=verdict(), edit_ref="tg:42:77:p")]
    )
    body = recorder.payload()
    assert recorder.methods() == ["editMessageCaption"]
    assert (body["chat_id"], body["message_id"]) == ("42", 77)
    assert "<b>AI: past bij je wens.</b>" in body["caption"]
    assert result.refs == {1: "tg:42:77:p"}


async def test_an_unchanged_edit_counts_as_delivered() -> None:
    recorder = Recorder(telegram_error(400, "Bad Request: message is not modified"))
    result = await sender(recorder).send([alert(kind="ai_update", edit_ref="tg:42:77:t")])
    assert recorder.methods() == ["editMessageText"]
    assert (result.delivered, result.refs) == ([1], {1: "tg:42:77:t"})


async def test_an_edit_that_cannot_land_becomes_a_quiet_reply() -> None:
    recorder = Recorder(telegram_error(400, "Bad Request: message to edit not found"))
    result = await sender(recorder).send([alert(kind="reserved", edit_ref="tg:42:77:p")])
    reply = recorder.payload(1)
    assert recorder.methods() == ["editMessageCaption", "sendPhoto"]
    assert reply["reply_parameters"] == {"message_id": 77, "allow_sending_without_reply": True}
    assert reply["disable_notification"] is True
    assert result.delivered == [1]


async def test_a_listing_in_a_digest_gets_its_update_as_a_reply() -> None:
    recorder = Recorder()
    await sender(recorder).send([alert(kind="ai_update", verdict=verdict(), edit_ref="tg:42:77:d")])
    assert recorder.methods() == ["sendPhoto"]
    assert recorder.payload()["reply_parameters"]["message_id"] == 77


def test_refs_round_trip() -> None:
    assert parse_ref("tg:-1001:5:g") == ("-1001", 5, "g")
    assert parse_ref("dc:123") is None


# --- Failures -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "description", "kind", "problem"),
    [
        (403, "Forbidden: bot was blocked by the user", "gone", "alert.problem.telegram_blocked"),
        (400, "Bad Request: chat not found", "gone", "alert.problem.telegram_chat_not_found"),
        (
            403,
            "Forbidden: bot was kicked from the group chat",
            "gone",
            "alert.problem.telegram_kicked",
        ),
        (400, "Bad Request: message thread not found", "gone", "alert.problem.telegram_topic_gone"),
        (
            400,
            "Bad Request: not enough rights to send photos",
            "gone",
            "alert.problem.telegram_no_rights",
        ),
        (401, "Unauthorized", "gone", "alert.problem.telegram_token"),
        (404, "Not Found", "gone", "alert.problem.telegram_token"),
        (403, "Forbidden: something new", "gone", "alert.problem.telegram_forbidden"),
        (400, "Bad Request: can't parse entities", "refused", "alert.problem.refused"),
        (502, "Bad Gateway", "transient", "alert.problem.service_down"),
    ],
)
def test_each_refusal_says_what_to_do(
    status: int, description: str, kind: str, problem: str
) -> None:
    outcome = classify(TelegramError("sendPhoto", status, description))
    assert (outcome.kind, outcome.problem) == (kind, problem)


async def test_being_throttled_holds_the_batch_without_spending_a_try() -> None:
    recorder = Recorder(telegram_error(429, "Too Many Requests: retry after 7", retry_after=7))
    result = await sender(recorder).send([alert(1), alert(2)])
    assert (result.held, result.retry, result.retry_after_s) == ([1, 2], [], 7.0)


async def test_network_trouble_is_retried() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("slow", request=request)

    result = await sender(Recorder(default=fail)).send([alert()])
    assert (result.retry, result.problem) == ([1], "alert.problem.unreachable")


async def test_a_group_that_became_a_supergroup_is_followed() -> None:
    moved: list[tuple[str, str]] = []

    async def on_moved(old: str, new: str) -> None:
        moved.append((old, new))

    recorder = Recorder(
        telegram_error(
            400,
            "Bad Request: group chat was upgraded to a supergroup chat",
            migrate_to_chat_id=-1009,
        )
    )
    telegram = TelegramSender(
        {"chat_id": "-5"},
        api=TelegramApi(TOKEN, recorder.client()),
        callback_key=KEY,
        limits=instant_limits(),
        on_chat_moved=on_moved,
    )
    result = await telegram.send([alert()])
    assert recorder.payload(1)["chat_id"] == "-1009"
    assert (moved, telegram.chat_id, result.delivered) == ([("-5", "-1009")], "-1009", [1])


async def test_the_token_never_appears_in_an_error() -> None:
    recorder = Recorder(httpx.Response(502, text="<html>bad gateway</html>"))
    result = await sender(recorder).send([alert()])
    assert result.error is not None and "test-token" not in result.error


async def test_two_destinations_on_one_group_share_its_allowance() -> None:
    limits = instant_limits()
    recorder = Recorder()
    first = TelegramSender(
        {"chat_id": "-100", "thread_id": 1},
        api=TelegramApi(TOKEN, recorder.client()),
        callback_key=KEY,
        limits=limits,
    )
    second = TelegramSender(
        {"chat_id": "-100", "thread_id": 2},
        api=TelegramApi(TOKEN, recorder.client()),
        callback_key=KEY,
        limits=limits,
    )
    await first.send([alert(1)])
    await second.send([alert(2)])
    assert limits.bucket("telegram:chat:-100", 1.0) is limits.bucket("telegram:chat:-100", 5.0)
    assert len(limits._buckets) == 2


async def test_status_notices_are_plain_text_and_audible() -> None:
    recorder = Recorder()
    result = await sender(recorder, silent=True).send_status("Zoekopdracht <Racefiets> faalt")
    body = recorder.payload()
    assert body["text"] == "<b>marktplaats-monitor</b>\nZoekopdracht &lt;Racefiets&gt; faalt"
    assert result.delivered == []
    assert "disable_notification" not in body
