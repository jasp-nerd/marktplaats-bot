"""What we send to Telegram, and how it steps down when Telegram cannot take it."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
import structlog

from tests.unit.sending import Recorder, bare, fast_bucket, notification, telegram_length
from marktplaats_monitor.db.models import PendingNotification
from marktplaats_monitor.deliver.base import SenderConfigError
from marktplaats_monitor.deliver.labels import MINUS
from marktplaats_monitor.deliver.preview import SAMPLE_PHOTOS, sample_notification
from marktplaats_monitor.deliver.telegram import TelegramSender

OK = httpx.Response(200, json={"ok": True})


def sender(
    recorder: Recorder, *, dashboard_url: str | None = None, **config: Any
) -> TelegramSender:
    return TelegramSender(
        {"chat_id": "123", **config},
        bot_token="t",
        dashboard_url=dashboard_url,
        client=recorder.client(),
        bucket=fast_bucket(),
    )


def bad_request(description: str) -> httpx.Response:
    return httpx.Response(400, json={"ok": False, "error_code": 400, "description": description})


# --- The photo card -----------------------------------------------------------------


async def test_a_listing_is_sent_as_a_photo_with_a_caption() -> None:
    recorder = Recorder()

    result = await sender(recorder).send([notification(1)])

    assert result.delivered == [1]
    assert recorder.method() == "sendPhoto"
    assert recorder.payload()["photo"] == "https://images.vinted.net/1-0.jpeg"


async def test_the_caption_leads_with_the_total_price() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1)])

    assert recorder.payload()["caption"].startswith("<b>£16.45</b>")


async def test_the_caption_shows_a_deal_badge() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1, typical_price=Decimal("25.00"))])

    assert f"<i>Good deal {MINUS}34%</i>" in recorder.payload()["caption"]


async def test_the_first_line_is_total_badge_margin_and_title() -> None:
    recorder = Recorder()

    await sender(recorder).send(
        [notification(1, typical_price=Decimal("25.00"), margin=Decimal("9.40"))]
    )

    assert recorder.payload()["caption"].splitlines()[0] == (
        f"<b>£16.45</b> · <i>Good deal {MINUS}34%</i> · <i>margin ~+£9</i> · "
        '<a href="https://www.vinted.co.uk/items/1">Item 1</a>'
    )


async def test_a_time_vinted_never_gave_is_called_found() -> None:
    recorder = Recorder()

    await sender(recorder).send([bare(1)])

    assert 'trouvé <tg-time unix="1760000100"' in recorder.payload()["caption"]


async def test_the_listing_time_is_relative_and_rendered_by_the_app() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1)])

    assert '<tg-time unix="1760000000" format="r">' in recorder.payload()["caption"]


async def test_a_price_drop_strikes_through_the_old_price() -> None:
    recorder = Recorder()

    await sender(recorder).send(
        [notification(1, kind="price_drop", previous_price=Decimal("25.00"))]
    )

    caption = recorder.payload()["caption"]
    assert caption.startswith("<b>Price drop</b>") and "<s>£25.00</s>" in caption


async def test_open_is_green_with_message_beside_it() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1)])

    first_row = recorder.payload()["reply_markup"]["inline_keyboard"][0]
    assert [(b["text"], b.get("style")) for b in first_row] == [
        ("Open on Vinted", "success"),
        ("Message seller", None),
    ]


async def test_a_public_dashboard_adds_a_button() -> None:
    recorder = Recorder()

    await sender(recorder, dashboard_url="https://bot.example.net").send([notification(1)])

    second_row = recorder.payload()["reply_markup"]["inline_keyboard"][1]
    assert second_row[0]["url"] == "https://bot.example.net/searches/1"


async def test_every_button_is_an_https_link() -> None:
    recorder = Recorder()

    await sender(recorder, dashboard_url="https://bot.example.net").send([bare(1)])

    rows = recorder.payload()["reply_markup"]["inline_keyboard"]
    links = [button["url"] for row in rows for button in row if "callback_data" not in button]
    assert all(link.startswith("https://") for link in links)


async def test_without_a_reachable_dashboard_ebay_sold_prices_take_its_place() -> None:
    recorder = Recorder()

    await sender(recorder, dashboard_url="http://127.0.0.1:8090").send([notification(1)])

    second_row = recorder.payload()["reply_markup"]["inline_keyboard"][1]
    assert second_row[0]["url"] == (
        "https://www.ebay.co.uk/sch/i.html?_nkw=Item+1&LH_Sold=1&LH_Complete=1"
    )


async def test_the_photo_search_gets_its_own_row_when_the_dashboard_has_a_place() -> None:
    recorder = Recorder()

    await sender(recorder, dashboard_url="https://bot.example.net").send([notification(1)])

    rows = recorder.payload()["reply_markup"]["inline_keyboard"]
    assert [b["text"] for b in rows[1]] == ["Dashboard", "eBay sold"]
    assert [b["text"] for b in rows[2]] == ["Photo search"]


async def test_the_photo_search_sends_lens_the_listing_photo() -> None:
    recorder = Recorder()

    await sender(recorder).send([bare(1)])

    second_row = recorder.payload()["reply_markup"]["inline_keyboard"][1]
    assert second_row[1]["url"] == (
        "https://lens.google.com/uploadbyurl?url=https%3A%2F%2Fimages.vinted.net%2F1.jpeg"
    )


async def test_the_last_row_holds_the_actions_the_bot_answers() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1, seller_login="jo")])

    last_row = recorder.payload()["reply_markup"]["inline_keyboard"][-1]
    assert [(b["text"], b["callback_data"]) for b in last_row] == [
        ("Block seller", "a:b:12345678:co.uk:jo"),
        ("Mute 1 h", "a:m:1:co.uk"),
        ("Hide", "a:h:1:co.uk"),
    ]


async def test_a_login_too_long_for_the_button_is_left_out() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1, seller_login="x" * 60)])

    block = recorder.payload()["reply_markup"]["inline_keyboard"][-1][0]
    assert block["callback_data"] == "a:b:12345678:co.uk"


async def test_a_sold_listing_has_no_actions() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1, kind="sold")])

    rows = recorder.payload()["reply_markup"]["inline_keyboard"]
    assert not any("callback_data" in button for row in rows for button in row)


@pytest.mark.parametrize(
    "title",
    [
        "Nike Air Max 90 (2023) — 100% authentic!",
        "T-shirt <script>alert(1)</script>",
        "Vintage & rare • size M",
        "@everyone <b>bold</b> #hashtag",
    ],
)
async def test_hostile_titles_are_escaped(title: str) -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1, title=title, seller_login="<i>me</i>")])

    caption = recorder.payload()["caption"]
    assert "<script>" not in caption and "<i>me</i>" not in caption


async def test_a_caption_never_exceeds_telegram_s_limit() -> None:
    recorder = Recorder()
    huge = "é" * 500

    await sender(recorder).send(
        [
            notification(
                1,
                title=huge,
                brand=huge,
                size=huge,
                condition=huge,
                seller_login=huge,
                query_name=huge,
                typical_price=Decimal("90"),
            )
        ]
    )

    assert telegram_length(recorder.payload()["caption"]) <= 1024


async def test_a_bare_listing_still_gets_a_photo_card() -> None:
    recorder = Recorder()

    await sender(recorder).send([bare(1)])

    assert recorder.payload()["caption"].splitlines()[0] == (
        '<b>15,00 €</b> · <a href="https://www.vinted.fr/items/1-slug">Item 1</a>'
    )


async def test_a_listing_without_a_photo_goes_as_text() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1, photo_url=None, photo_urls=())])

    assert recorder.method() == "sendMessage"


# --- Options --------------------------------------------------------------------------


async def test_a_silent_destination_never_buzzes() -> None:
    recorder = Recorder()

    await sender(recorder, silent=True).send([notification(1)])

    assert recorder.payload()["disable_notification"] is True


async def test_a_quiet_hours_listing_arrives_silently() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1, silent=True)])

    assert recorder.payload()["disable_notification"] is True


async def test_a_normal_listing_is_not_silenced() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(1)])

    assert "disable_notification" not in recorder.payload()


@pytest.mark.parametrize("key", ["message_thread_id", "thread_id"])
async def test_forum_topics_are_supported(key: str) -> None:
    recorder = Recorder()

    await sender(recorder, chat_id="-100123", **{key: "42"}).send([notification(1)])

    assert recorder.payload()["message_thread_id"] == "42"


UPGRADED = httpx.Response(
    400,
    json={
        "ok": False,
        "error_code": 400,
        "description": "Bad Request: group chat was upgraded to a supergroup chat",
        "parameters": {"migrate_to_chat_id": -1009876},
    },
)


async def test_a_group_that_became_a_supergroup_still_gets_the_alert() -> None:
    recorder = Recorder(UPGRADED)

    result = await sender(recorder, chat_id="-555").send([notification(1)])

    assert (result.delivered, recorder.payload(1)["chat_id"]) == ([1], "-1009876")


async def test_a_group_that_became_a_supergroup_is_followed_from_then_on() -> None:
    recorder = Recorder(UPGRADED)
    telegram = sender(recorder, chat_id="-555")

    await telegram.send([notification(1)])
    await telegram.send([notification(2)])

    assert recorder.payload(2)["chat_id"] == "-1009876"


async def test_the_move_is_reported_so_it_can_be_kept() -> None:
    moves: list[tuple[str, str]] = []

    async def moved(old: str, new: str) -> None:
        moves.append((old, new))

    recorder = Recorder(UPGRADED)
    telegram = TelegramSender(
        {"chat_id": "-555"},
        bot_token="t",
        client=recorder.client(),
        bucket=fast_bucket(),
        on_chat_moved=moved,
    )

    await telegram.send([notification(1)])

    assert moves == [("-555", "-1009876")]


async def test_the_test_alert_has_photos_for_the_gallery() -> None:
    """With one photo, "Send a test" on an All photos place showed nothing to swipe."""
    recorder = Recorder()

    await sender(recorder, style="gallery").send([sample_notification(deal=True)])

    assert recorder.method() == "sendRichMessage"
    sent = json.dumps(recorder.payload())
    assert all(photo in sent for photo in SAMPLE_PHOTOS)


async def test_an_unknown_style_is_a_configuration_error() -> None:
    with pytest.raises(SenderConfigError):
        sender(Recorder(), style="carousel")


async def test_compact_style_uses_the_photo_as_a_link_preview() -> None:
    recorder = Recorder()

    await sender(recorder, style="compact").send([notification(1)])

    assert recorder.payload()["link_preview_options"]["url"] == "https://images.vinted.net/1-0.jpeg"


# --- Gallery and its fallbacks ----------------------------------------------------------


async def test_gallery_style_sends_a_rich_message_with_a_slideshow() -> None:
    recorder = Recorder()

    await sender(recorder, style="gallery").send([notification(1)])

    assert recorder.method() == "sendRichMessage"
    assert recorder.payload()["rich_message"]["html"].startswith("<tg-slideshow><img ")


class ListingPages:
    """Stands in for reading listings' pages: every photo, or nothing when it fails."""

    def __init__(self, photos: tuple[str, ...] = ()) -> None:
        self.photos = photos
        self.read: list[int] = []

    async def __call__(self, notification: PendingNotification) -> tuple[str, ...]:
        self.read.append(notification.item.item_id)
        return self.photos


def all_photos_sender(recorder: Recorder, pages: ListingPages, **config: Any) -> TelegramSender:
    return TelegramSender(
        {"chat_id": "123", **config},
        bot_token="t",
        client=recorder.client(),
        bucket=fast_bucket(),
        all_photos=pages,
    )


def one_photo(item_id: int) -> PendingNotification:
    """A listing as search shows it now: a single photo."""
    cover = f"https://images.vinted.net/{item_id}.jpeg"
    return notification(item_id, photo_url=cover, photo_urls=(cover,))


async def test_all_photos_reads_the_listing_page_for_the_rest() -> None:
    recorder = Recorder()
    pages = ListingPages(tuple(f"https://images.vinted.net/1-{n}.jpeg" for n in range(3)))

    await all_photos_sender(recorder, pages, style="gallery").send([one_photo(1)])

    assert pages.read == [1]
    assert recorder.payload()["rich_message"]["html"].count("<img ") == 3


async def test_all_photos_sends_the_one_photo_when_the_page_cannot_be_read() -> None:
    recorder = Recorder()

    result = await all_photos_sender(recorder, ListingPages(), style="gallery").send([one_photo(1)])

    assert result.delivered == [1]
    assert recorder.payload()["rich_message"]["html"].count("<img ") == 1


async def test_the_one_photo_look_reads_no_listing_pages() -> None:
    pages = ListingPages(("a", "b"))

    await all_photos_sender(Recorder(), pages, style="photo").send([one_photo(1)])

    assert pages.read == []


async def test_a_burst_reads_pages_only_for_the_listings_sent_one_by_one() -> None:
    pages = ListingPages(("a", "b"))

    await all_photos_sender(Recorder(), pages, style="gallery").send(
        [one_photo(i) for i in range(1, 9)]
    )

    assert pages.read == [1, 2, 3, 4, 5], "the other three go in one digest"


async def test_the_gallery_keeps_title_hashtags_as_text() -> None:
    recorder = Recorder()

    await sender(recorder, style="gallery").send([notification(1, title="Top #vintage")])

    assert recorder.payload()["rich_message"]["skip_entity_detection"] is True


async def test_a_refused_rich_message_is_resent_as_a_photo() -> None:
    recorder = Recorder(httpx.Response(404, json={"ok": False, "description": "Not Found"}))

    result = await sender(recorder, style="gallery").send([notification(1)])

    assert result.delivered == [1]
    assert recorder.method(1) == "sendPhoto"


async def test_after_one_refusal_the_gallery_is_not_tried_again() -> None:
    recorder = Recorder(httpx.Response(404, json={"ok": False, "description": "Not Found"}))
    telegram = sender(recorder, style="gallery")
    await telegram.send([notification(1)])

    await telegram.send([notification(2)])

    assert recorder.method(2) == "sendPhoto"


async def test_a_photo_telegram_cannot_fetch_falls_back_to_a_preview() -> None:
    recorder = Recorder(bad_request("Bad Request: failed to get HTTP URL content"))

    result = await sender(recorder).send([notification(1)])

    assert result.delivered == [1]
    assert recorder.method(1) == "sendMessage"


async def test_a_malformed_caption_is_not_retried_as_text() -> None:
    recorder = Recorder(bad_request("Bad Request: can't parse entities"))

    result = await sender(recorder).send([notification(1)])

    assert (len(recorder.requests), result.delivered, result.retry) == (1, [], [])


async def test_a_photo_that_falls_back_fine_is_not_reported_as_an_error() -> None:
    recorder = Recorder(bad_request("Bad Request: failed to get HTTP URL content"))

    with structlog.testing.capture_logs() as events:
        await sender(recorder).send([notification(1)])

    assert [e["event"] for e in events if e["log_level"] == "error"] == []


async def test_a_refusal_is_reported_with_what_telegram_said() -> None:
    recorder = Recorder(bad_request("Bad Request: can't parse entities"))

    with structlog.testing.capture_logs() as events:
        await sender(recorder).send([notification(1)])

    errors = [e for e in events if e["log_level"] == "error"]
    assert [(e["event"], e["error"]) for e in errors] == [
        ("telegram.rejected_payload", "Bad Request: can't parse entities")
    ]


async def test_listings_after_a_rate_limit_wait_without_spending_a_try() -> None:
    recorder = Recorder(
        httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 3}}),
    )

    result = await sender(recorder).send([notification(1), notification(2)])

    assert (result.retry, result.held) == ([], [1, 2])


# --- Bursts ----------------------------------------------------------------------------


async def test_a_burst_in_a_private_chat_collapses_after_five() -> None:
    recorder = Recorder()

    result = await sender(recorder).send([notification(i) for i in range(1, 9)])

    assert len(result.delivered) == 8
    assert len(recorder.requests) == 6, "five listings, then one digest for the rest"


async def test_a_group_digests_sooner() -> None:
    """Groups get twenty messages a minute, so individual alerts stop at three."""
    recorder = Recorder()

    await sender(recorder, chat_id="-100123").send([notification(i) for i in range(1, 9)])

    assert len(recorder.requests) == 4


async def test_the_digest_is_price_first() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(i) for i in range(1, 9)])

    lines = recorder.payload(5)["text"].splitlines()
    assert lines[0] == "<b>3 new matches</b> · my search"
    assert lines[2].startswith("<b>£16.45</b> · <a href=")


async def test_the_digest_previews_the_best_deal() -> None:
    recorder = Recorder()
    batch = [notification(i) for i in range(1, 7)] + [
        notification(7, typical_price=Decimal("40")),
        notification(8),
    ]

    await sender(recorder).send(batch)

    assert (
        recorder.payload(5)["link_preview_options"]["url"] == "https://images.vinted.net/7-0.jpeg"
    )


async def test_the_digest_fits_one_message() -> None:
    recorder = Recorder()

    await sender(recorder).send([notification(i, title="t" * 500) for i in range(1, 11)])

    assert telegram_length(recorder.payload(5)["text"]) <= 4096


# --- Status and errors -------------------------------------------------------------------


async def test_a_status_notice_is_escaped() -> None:
    recorder = Recorder()

    await sender(recorder).send_status("search <nike> is failing")

    assert "&lt;nike&gt;" in recorder.payload()["text"]


async def test_a_status_notice_is_heard() -> None:
    recorder = Recorder()

    await sender(recorder).send_status("vinted.fr is blocking requests")

    assert "disable_notification" not in recorder.payload()


async def test_a_blocked_bot_stops_being_retried() -> None:
    recorder = Recorder(
        httpx.Response(
            403, json={"ok": False, "description": "Forbidden: bot was blocked by the user"}
        )
    )

    result = await sender(recorder).send([notification(1)])

    assert (result.permanent_error is not None, result.retry) == (True, [])


async def test_telegram_rate_limits_are_honoured_exactly() -> None:
    recorder = Recorder(
        httpx.Response(
            429,
            json={
                "ok": False,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 7},
            },
        )
    )

    result = await sender(recorder).send([notification(1)])

    assert (result.retry_after_s, result.held) == (7.0, [1])


async def test_an_unreadable_reply_is_retried() -> None:
    recorder = Recorder(httpx.Response(502, text="<html>bad gateway</html>"))

    result = await sender(recorder).send([notification(1)])

    assert result.retry == [1]
