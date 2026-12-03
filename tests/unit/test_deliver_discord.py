"""Discord alerts: valid Components V2 cards, opt-in pings, edits and what each status means."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from marktplaats_monitor.deliver.base import SenderConfigError
from marktplaats_monitor.deliver.discord import (
    IS_COMPONENTS_V2,
    SUPPRESS_NOTIFICATIONS,
    DiscordSender,
    escape,
    link_text,
    parse_ref,
)
from marktplaats_monitor.deliver.render import DEAL_COLOUR
from tests.unit.deliver_helpers import (
    Recorder,
    alert,
    cv2_problems,
    discord_buttons,
    discord_text,
    instant_limits,
    listing,
)

URL = "https://discord.com/api/webhooks/123/secret-part"


def recorder(*responses: httpx.Response) -> Recorder:
    """Answers like Discord with `?wait=true`: the message made, numbered 901, 902, ..."""
    rec: Recorder = Recorder(
        *responses,
        default=lambda _: httpx.Response(
            200, json={"id": str(900 + len(rec.requests)), "channel_id": "55"}
        ),
    )
    return rec


def sender(rec: Recorder, **config: Any) -> DiscordSender:
    return DiscordSender({"url": URL, **config}, client=rec.client(), limits=instant_limits())


def error(status: int, code: int = 0, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json={"message": "no", "code": code}, headers=headers)


# --- Cards ----------------------------------------------------------------------------


async def test_a_listing_is_one_valid_card_with_link_buttons() -> None:
    rec = recorder()
    result = await sender(rec).send([alert(deal_pct=32, typical_price_cents=40000)])
    body = rec.payload()
    assert cv2_problems(body) == []
    assert rec.requests[0].url.params["wait"] == "true"
    assert body["allowed_mentions"] == {"parse": []}
    assert body["components"][0]["accent_color"] == DEAL_COLOUR
    assert [b["label"] for b in discord_buttons(body)] == [
        "Openen",
        "Bekijk in app",
        "Zoekopdracht",
    ]
    assert "### [Gazelle racefiets 58 cm](https://www.marktplaats.nl/v/" in discord_text(body)
    assert result.refs == {1: "dc:901"}


async def test_the_compact_style_and_every_digest_stay_within_discords_limits() -> None:
    rec = recorder()
    await sender(rec, style="compact").send([alert(1)])
    await sender(rec).send([alert(i) for i in range(1, 13)])
    assert all(cv2_problems(rec.payload(i)) == [] for i in range(len(rec.requests)))


async def test_a_burst_becomes_cards_then_a_digest_with_a_digest_ref() -> None:
    rec = recorder()
    result = await sender(rec).send([alert(i) for i in range(1, 6)])
    assert len(rec.requests) == 4
    assert discord_text(rec.payload(3)).startswith("**2 nieuwe advertenties** · Racefiets")
    assert result.refs[5] == "dc:904:d"


def test_listing_text_cannot_format_ping_or_break_a_link() -> None:
    assert escape("**@everyone** <t:1>") == "\\*\\*@\u200beveryone\\*\\* \\<t\\:1\\>"
    assert link_text("[fiets](x) @here") == "(fiets)(x) \uff20here"


# --- Pings ----------------------------------------------------------------------------


async def test_a_role_is_pinged_for_deals_only_and_only_that_role() -> None:
    rec = recorder()
    discord = sender(rec, mention="<@&77>")
    await discord.send([alert(1, deal_pct=40)])
    await discord.send([alert(2)])
    deal, plain = rec.payload(0), rec.payload(1)
    assert deal["allowed_mentions"] == {"parse": [], "roles": ["77"]}
    assert discord_text(deal).startswith("<@&77> ")
    assert plain["allowed_mentions"] == {"parse": []}
    assert "<@&77>" not in discord_text(plain)


def test_a_mention_that_is_no_mention_is_a_config_error() -> None:
    with pytest.raises(SenderConfigError, match="mention"):
        sender(recorder(), mention="deals")


def test_only_webhook_addresses_are_accepted() -> None:
    with pytest.raises(SenderConfigError, match="webhook address"):
        DiscordSender({"url": "https://example.com/hook"}, client=httpx.AsyncClient())


async def test_silent_alerts_go_out_without_a_notification() -> None:
    rec = recorder()
    await sender(rec).send([alert(silent=True)])
    assert rec.payload()["flags"] == IS_COMPONENTS_V2 | SUPPRESS_NOTIFICATIONS


async def test_a_thread_is_posted_into_by_id() -> None:
    rec = recorder()
    await sender(rec, thread_id=4242).send([alert()])
    assert rec.requests[0].url.params["thread_id"] == "4242"


# --- Edits ----------------------------------------------------------------------------


async def test_an_update_edits_the_card_it_belongs_to() -> None:
    rec = recorder()
    result = await sender(rec).send([alert(kind="reserved", edit_ref="dc:555")])
    request = rec.requests[0]
    assert (request.method, request.url.path) == (
        "PATCH",
        "/api/webhooks/123/secret-part/messages/555",
    )
    assert "wait" not in request.url.params
    assert cv2_problems(rec.payload()) == []
    assert "~~[Gazelle" in discord_text(rec.payload())
    assert result.refs == {1: "dc:555"}


async def test_an_update_for_a_deleted_card_goes_out_as_a_new_quiet_one() -> None:
    rec = recorder(error(404, code=10008))
    result = await sender(rec).send([alert(kind="ai_update", edit_ref="dc:555")])
    assert [r.method for r in rec.requests] == ["PATCH", "POST"]
    assert rec.payload(1)["flags"] & SUPPRESS_NOTIFICATIONS
    assert result.delivered == [1]


async def test_an_update_for_a_digest_line_gets_its_own_card() -> None:
    rec = recorder()
    await sender(rec).send([alert(kind="ai_update", edit_ref="dc:555:d")])
    assert rec.requests[0].method == "POST"


def test_refs_round_trip() -> None:
    assert (parse_ref("dc:9"), parse_ref("dc:9:d"), parse_ref("tg:1:2:p")) == (
        ("9", False),
        ("9", True),
        None,
    )


# --- Failures and limits --------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "kind", "problem"),
    [
        (error(401), "gone", "alert.problem.discord_webhook_invalid"),
        (error(404, code=10015), "gone", "alert.problem.discord_webhook_gone"),
        (error(403), "gone", "alert.problem.discord_forbidden"),
        (error(400, code=50035), "refused", "alert.problem.refused"),
        (error(503), "transient", "alert.problem.service_down"),
    ],
)
async def test_each_status_says_what_to_do(
    response: httpx.Response, kind: str, problem: str
) -> None:
    result = await sender(recorder(response)).send([alert(1), alert(2)])
    outcome = {
        "gone": result.permanent_error is not None,
        "refused": result.held == [2] and not result.retry,
        "transient": result.retry == [1],
    }
    assert outcome[kind]
    assert result.problem == problem


async def test_a_global_rate_limit_stops_every_discord_destination() -> None:
    limits = instant_limits()
    rec = recorder(error(429, headers={"retry-after": "5", "x-ratelimit-scope": "global"}))
    first = DiscordSender({"url": URL}, client=rec.client(), limits=limits)
    other = DiscordSender(
        {"url": "https://discord.com/api/webhooks/456/x"}, client=rec.client(), limits=limits
    )
    result = await first.send([alert(1)])
    assert (result.held, result.pause_all_for_s) == ([1], 5.0)
    blocked = await other.send([alert(2)])
    assert blocked.held == [2] and len(rec.requests) == 1


async def test_the_channel_learnt_from_the_reply_limits_every_webhook_on_it() -> None:
    limits = instant_limits()
    rec = recorder()
    await DiscordSender({"url": URL}, client=rec.client(), limits=limits).send([alert(1), alert(2)])
    assert "discord:channel:55" in limits._buckets
    assert "discord:webhook:123" in limits._buckets


async def test_status_notices_never_ping() -> None:
    rec = recorder()
    await sender(rec, mention="@everyone").send_status("Racefiets faalt")
    assert rec.payload()["allowed_mentions"] == {"parse": []}
    assert cv2_problems(rec.payload()) == []


async def test_the_webhook_secret_never_appears_in_an_error() -> None:
    result = await sender(recorder(error(503))).send([alert()])
    assert result.error is not None and "secret-part" not in result.error


def test_no_listing_breaks_the_card_layout() -> None:
    bare = listing(photo_urls=(), city=None, distance_m=None, seller_name=None)
    assert cv2_problems(sender(recorder()).messages([alert(item=bare)])[0].payload) == []
