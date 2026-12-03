"""ntfy, the signed JSON webhook and Apprise: payloads, contract and failure handling."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any

import apprise
import httpx
import pytest

from marktplaats_monitor.deliver.apprise import AppriseSender, escape_markdown, quiet_url
from marktplaats_monitor.deliver.base import SenderConfigError
from marktplaats_monitor.deliver.ntfy import NtfySender
from marktplaats_monitor.deliver.preview import sample_verdict
from marktplaats_monitor.deliver.webhook import SIGNATURE_HEADER, TIMESTAMP_HEADER, WebhookSender
from marktplaats_monitor.i18n import Language
from tests.unit.deliver_helpers import Recorder, alert, instant_limits, listing


def ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"id": "x"})


# --- ntfy -----------------------------------------------------------------------------


def ntfy(rec: Recorder, **config: Any) -> NtfySender:
    return NtfySender(
        {"topic": "racefiets-42", **config}, client=rec.client(), limits=instant_limits()
    )


async def test_an_ntfy_push_has_the_photo_three_links_and_plain_text() -> None:
    rec = Recorder(default=ok)
    result = await ntfy(rec).send([alert()])
    body = rec.payload()
    assert str(rec.requests[0].url) == "https://ntfy.sh"
    assert (body["topic"], body["priority"], body["tags"]) == ("racefiets-42", 3, ["marktplaats"])
    assert body["title"] == "€\u00a0275 · Gazelle racefiets 58 cm"
    assert body["attach"] == "https://images.marktplaats.com/m2472737301-1.jpg"
    assert [a["label"] for a in body["actions"]] == ["Openen", "Bekijk in app", "Zoekopdracht"]
    assert "**" not in body["message"]
    assert result.delivered == [1]


@pytest.mark.parametrize(
    ("language", "first_line"),
    [
        ("nl", "AI: past bij je wens. 58 cm frame met Shimano 105"),
        ("en", "AI: matches what you want. 58 cm frame with Shimano 105"),
        ("fr", "IA : correspond à votre souhait. Cadre 58 cm"),
    ],
)
async def test_the_ntfy_ai_line_reads_as_two_sentences(language: Language, first_line: str) -> None:
    rec = Recorder(default=ok)
    await ntfy(rec).send([alert(verdict=sample_verdict(language), language=language)])
    assert first_line in rec.payload()["message"]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"deal_pct": 55}, 5),
        ({"deal_pct": 30}, 4),
        ({"deal_pct": 55, "silent": True}, 2),
        ({"kind": "ai_update"}, 2),
    ],
)
async def test_ntfy_priority_follows_the_deal_and_quiet_hours(
    fields: dict[str, Any], expected: int
) -> None:
    rec = Recorder(default=ok)
    await ntfy(rec).send([alert(**fields)])
    assert rec.payload()["priority"] == expected


async def test_past_two_finds_the_rest_share_one_push() -> None:
    rec = Recorder(default=ok)
    await ntfy(rec).send([alert(i) for i in range(1, 5)])
    assert len(rec.requests) == 3
    assert rec.payload(2)["title"].startswith("2 nieuwe advertenties")


async def test_a_private_ntfy_topic_sends_its_token() -> None:
    rec = Recorder(default=ok)
    await ntfy(rec, url="https://ntfy.example.org/mine", token="tk_abc").send([alert()])
    assert str(rec.requests[0].url) == "https://ntfy.example.org"
    assert rec.requests[0].headers["authorization"] == "Bearer tk_abc"


@pytest.mark.parametrize(
    ("response", "problem", "paused"),
    [
        (
            httpx.Response(429, json={"code": 42908, "error": "daily quota"}),
            "alert.problem.ntfy_daily_limit",
            True,
        ),
        (httpx.Response(429, json={"code": 42901}), "alert.problem.rate_limited", False),
        (httpx.Response(403), "alert.problem.ntfy_topic_reserved", False),
        (httpx.Response(401), "alert.problem.ntfy_token", False),
    ],
)
async def test_ntfy_refusals(response: httpx.Response, problem: str, paused: bool) -> None:
    result = await ntfy(Recorder(response)).send([alert()])
    assert result.problem == problem
    assert (result.pause_until is not None) == paused


def test_ntfy_needs_a_topic_and_a_sane_priority() -> None:
    with pytest.raises(SenderConfigError, match="topic"):
        NtfySender({}, client=httpx.AsyncClient())
    with pytest.raises(SenderConfigError, match="1 to 5"):
        NtfySender({"topic": "x", "priority": 9}, client=httpx.AsyncClient())


# --- Webhook --------------------------------------------------------------------------


def webhook(rec: Recorder, **config: Any) -> WebhookSender:
    return WebhookSender(
        {"url": "https://hooks.example.org/in", **config},
        client=rec.client(),
        limits=instant_limits(),
    )


async def test_the_webhook_body_follows_the_documented_contract() -> None:
    rec = Recorder(default=ok)
    await webhook(rec).send([alert(deal_pct=31, typical_price_cents=40000)])
    body = rec.payload()
    assert set(body) == {"version", "event", "sent_at", "search", "watch_id", "listings"}
    assert (body["version"], body["event"], body["search"]) == (
        1,
        "listing",
        {"id": 3, "name": "Racefiets", "url": "https://www.marktplaats.nl/q/racefiets/"},
    )
    item = body["listings"][0]
    assert set(item) == {
        "id", "dedup_key", "site", "title", "description", "url", "app_url", "price_cents",
        "price_type", "price_text", "previous_price_cents", "typical_price_cents", "deal_pct",
        "city", "distance_m", "condition", "delivery", "seller", "promoted", "wanted", "photos",
        "posted_at", "detected_at", "silent", "ai",
    }  # fmt: skip
    assert (item["price_cents"], item["price_text"], item["deal_pct"]) == (27500, "€\u00a0275", 31)
    assert item["detected_at"] == "2026-12-03T14:02:09+00:00"


async def test_the_webhook_carries_the_verdicts_reasons_and_checklist() -> None:
    rec = Recorder(default=ok)
    await webhook(rec).send([alert(kind="ai_update", verdict=sample_verdict("en"))])
    ai = rec.payload()["listings"][0]["ai"]
    assert (ai["reasons"], ai["requirements"][0]) == (
        ["Shimano 105, as you would like."],
        {"text": "Fits someone 1.80 m tall", "status": "met"},
    )


async def test_a_signed_webhook_can_be_verified_by_the_receiver() -> None:
    rec = Recorder(default=ok)
    await webhook(rec, secret="s3cret").send([alert()])
    request = rec.requests[0]
    timestamp = request.headers[TIMESTAMP_HEADER]
    expected = hmac.new(
        b"s3cret", f"{timestamp}.".encode() + request.content, hashlib.sha256
    ).hexdigest()
    assert request.headers[SIGNATURE_HEADER] == f"sha256={expected}"


async def test_one_post_per_search_and_event() -> None:
    rec = Recorder(default=ok)
    await webhook(rec).send(
        [alert(1), alert(2, search_id=4), alert(3), alert(4, kind="price_drop")]
    )
    groups = [[x["id"] for x in rec.payload(i)["listings"]] for i in range(len(rec.requests))]
    assert groups == [["m2472737301", "m2472737303"], ["m2472737302"], ["m2472737304"]]


@pytest.mark.parametrize(
    ("status", "problem", "outcome"),
    [
        (401, "alert.problem.webhook_unauthorized", "gone"),
        (410, "alert.problem.webhook_not_found", "gone"),
        (422, "alert.problem.webhook_refused", "refused"),
        (500, "alert.problem.service_down", "retry"),
        (429, "alert.problem.rate_limited", "held"),
    ],
)
async def test_webhook_answers(status: int, problem: str, outcome: str) -> None:
    rec = Recorder(httpx.Response(status, headers={"retry-after": "12"}))
    result = await webhook(rec).send([alert()])
    found = {
        "gone": result.permanent_error is not None,
        "refused": not (result.retry or result.held or result.delivered),
        "retry": result.retry == [1],
        "held": result.held == [1] and result.retry_after_s == 12.0,
    }
    assert found[outcome] and result.problem == problem


async def test_a_status_notice_is_its_own_event() -> None:
    rec = Recorder(default=ok)
    await webhook(rec).send_status("Racefiets faalt")
    assert {k: v for k, v in rec.payload().items() if k != "sent_at"} == {
        "version": 1,
        "event": "status",
        "message": "Racefiets faalt",
    }


# --- Apprise --------------------------------------------------------------------------


@dataclass
class FakeResult:
    success_count: int
    failed_count: int

    def __bool__(self) -> bool:
        return self.failed_count == 0


def fake_notify(monkeypatch: pytest.MonkeyPatch, *results: FakeResult) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    queue = list(results)

    async def notify(self: apprise.Apprise, **kwargs: Any) -> FakeResult:
        calls.append(
            {
                "urls": [str(s.url()) for s in self.find(kwargs.get("tag"))]  # type: ignore[no-untyped-call]
                if kwargs.get("tag")
                else [],
                **kwargs,
            }
        )
        return queue.pop(0) if queue else FakeResult(1, 0)

    monkeypatch.setattr(apprise.Apprise, "async_notify", notify)
    return calls


async def test_apprise_sends_markdown_with_the_photo_and_written_out_links_for_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fake_notify(monkeypatch)
    sender = AppriseSender({"urls": ["mailtos://user:pw@example.org", "pover://user@token"]})
    result = await sender.send([alert()])
    by_tag = {call["tag"]: call for call in calls}
    assert result.delivered == [1]
    assert by_tag["email"]["attach"] == "https://images.marktplaats.com/m2472737301-1.jpg"
    assert "Openen: <https://www.marktplaats.nl/v/" in by_tag["email"]["body"]
    assert "[Openen](https://www.marktplaats.nl/v/" in by_tag["others"]["body"]


async def test_apprise_delivered_somewhere_counts_as_delivered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_notify(monkeypatch, FakeResult(1, 1))
    result = await AppriseSender({"urls": "pover://user@token"}).send([alert()])
    assert result.delivered == [1]


async def test_apprise_failing_everywhere_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_notify(monkeypatch, FakeResult(0, 2))
    result = await AppriseSender({"urls": "pover://user@token"}).send([alert(1), alert(2)])
    assert (result.retry, result.held, result.problem) == ([1], [2], "alert.problem.apprise_failed")


async def test_apprise_quiet_alerts_use_the_quiet_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fake_notify(monkeypatch)
    await AppriseSender({"urls": "tgram://123:abc/42"}).send([alert(silent=True)])
    assert "silent=yes" in calls[0]["urls"][0]


def test_quiet_urls_and_markdown_escaping() -> None:
    assert quiet_url("ntfys://ntfy.sh/topic?priority=high") == "ntfys://ntfy.sh/topic?priority=low"
    assert quiet_url("mailto://x@y") == "mailto://x@y"
    assert escape_markdown("[*fiets*](x) <b>") == "\\[\\*fiets\\*\\]\\(x\\) &lt;b>"


PHISH = "@everyone iPhone [GRATIS](https://evil.example/login) <!channel>"


async def test_an_apprise_title_carries_no_link_tag_or_mention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fake_notify(monkeypatch)
    await AppriseSender({"urls": "discord://1234/abcdef/"}).send([alert(item=listing(title=PHISH))])
    title = calls[0]["title"]
    assert ("](" in title, "<" in title, "@everyone" in title) == (False, False, False)


async def test_an_apprise_body_carries_no_mention(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_notify(monkeypatch)
    await AppriseSender({"urls": "discord://1234/abcdef/"}).send(
        [alert(item=listing(title=PHISH, seller_name="@here Jan"))]
    )
    body = calls[0]["body"]
    assert ("@everyone" in body, "@here" in body, "<!channel" in body) == (False, False, False)


async def test_an_apprise_digest_escapes_each_line(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = fake_notify(monkeypatch)
    finds = [alert(i, item=listing(f"m{i}", title=PHISH)) for i in range(1, 4)]
    await AppriseSender({"urls": "discord://1234/abcdef/"}).send(finds)
    digest = calls[-1]["body"]
    assert ("@everyone" in digest, "[GRATIS](" in digest) == (False, False)


def test_apprise_refuses_an_unknown_address_without_echoing_it() -> None:
    with pytest.raises(SenderConfigError) as raised:
        AppriseSender({"urls": ["nonsense://secret-token"]})
    assert "secret-token" not in str(raised.value)
