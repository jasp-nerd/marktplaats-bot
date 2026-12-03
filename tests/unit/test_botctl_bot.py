"""The bot's whole conversation, against an in-memory backend and a recorded Bot API."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from marktplaats_monitor.botctl.backend import (
    Access,
    AddedSearch,
    AiRequest,
    AiStatus,
    ChatInfo,
    PlanProblem,
    SearchIdea,
    SearchSummary,
    StatusReport,
    WatchResult,
)
from marktplaats_monitor.botctl.bot import TelegramBot, describe, done_markup, with_max_price
from marktplaats_monitor.deliver import actions
from marktplaats_monitor.deliver.render import view
from marktplaats_monitor.deliver.telegram import TelegramApi, TelegramError, keyboard
from marktplaats_monitor.marktplaats.errors import InvalidSearchError
from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec
from tests.unit.deliver_helpers import NOW, TOKEN, Recorder, alert, telegram_error

KEY = actions.callback_key(TOKEN)
OWNER, MEMBER, STRANGER = 7, 8, 9
PRIVATE = {"id": 100, "type": "private"}
GROUP = {"id": -200, "type": "supergroup", "title": "Fietsen"}
SEARCH_LINK = "https://www.marktplaats.nl/q/racefiets/#PriceCentsTo:40000"


@dataclass
class FakeBackend:
    """The app as the bot sees it, recording every call."""

    paired: dict[int, int] = field(default_factory=lambda: {100: OWNER, -200: OWNER})
    codes: set[str] = field(default_factory=lambda: {"ABC123"})
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    saved_postcode: str | None = None
    searches: list[SearchSummary] = field(
        default_factory=lambda: [
            SearchSummary(3, "Racefiets", "nl", "ok", finds_today=2),
            SearchSummary(5, "Bakfiets <cargo>", "nl", "failing", problem="Marktplaats weigert"),
        ]
    )
    refuse_link: str | None = None
    ai: AiRequest = "queued"
    plan: SearchIdea | PlanProblem = field(
        default_factory=lambda: SearchIdea(
            SearchSpec(site="nl", query="racefiets", ranges=("PriceCents:null:30000",)),
            "Racefiets voor 1,80 m, tot € 300, geen damesfiets.",
        )
    )

    async def chat_access(self, chat_id: int, user_id: int | None) -> Access:
        owner = self.paired.get(chat_id)
        if owner is None:
            return "none"
        return "owner" if user_id == owner else "member"

    async def claim_pairing(self, code: str, chat: ChatInfo) -> bool:
        self.calls.append(("pair", code, chat))
        if code not in self.codes:
            return False
        self.codes.discard(code)
        self.paired[chat.chat_id] = chat.user_id or 0
        return True

    async def chat_moved(self, old: int, new: int) -> None:
        self.calls.append(("moved", old, new))

    async def resolve_search(self, url: str) -> SearchSpec:
        if self.refuse_link:
            raise InvalidSearchError("no", reason=self.refuse_link)
        return SearchSpec(site="nl", query="racefiets", ranges=("PriceCents:null:40000",))

    async def count_matches(self, spec: SearchSpec) -> int | None:
        return 37 if spec.distance_m is None else 12

    async def add_search(
        self, spec: SearchSpec, *, name: str, chat_id: int, wish: str | None = None
    ) -> AddedSearch:
        self.calls.append(("add", spec, name, chat_id, wish))
        return AddedSearch(11, name)

    async def plan_search(
        self, description: str, *, chat_id: int, language: str
    ) -> SearchIdea | PlanProblem:
        self.calls.append(("plan", description, chat_id, language))
        return self.plan

    async def list_searches(self, chat_id: int) -> list[SearchSummary]:
        return self.searches

    async def set_paused(self, ids: Sequence[int] | None, *, paused: bool) -> list[SearchSummary]:
        self.calls.append(("paused", None if ids is None else list(ids), paused))
        return [s for s in self.searches if ids is None or s.id in ids]

    async def hide_listing(self, dedup_key: str) -> bool:
        self.calls.append(("hide", dedup_key))
        return True

    async def block_seller(self, market: str, seller_id: int) -> str | None:
        self.calls.append(("block", market, seller_id))
        return "Sanne"

    async def watch_listing(self, site: SiteKey, item_id: str, *, chat_id: int) -> WatchResult:
        self.calls.append(("watch", site, item_id, chat_id))
        return "added"

    async def mute_search(self, search_id: int, until: int) -> str | None:
        self.calls.append(("mute_search", search_id, until))
        return "Racefiets"

    async def mute_chat(self, chat_id: int, until: int | None) -> None:
        self.calls.append(("mute_chat", chat_id, until))

    async def request_ai_verdict(
        self, dedup_key: str, *, search_id: int | None, chat_id: int
    ) -> AiRequest:
        self.calls.append(("ai", dedup_key, search_id, chat_id))
        return self.ai

    async def ai_status(self) -> AiStatus:
        return AiStatus(True, "on_request", "openai/gpt-5-mini", 0.04, 0.5)

    async def status(self, chat_id: int) -> StatusReport:
        return StatusReport(True, tuple(self.searches), NOW - 4, 2, muted_until=NOW + 1800)

    async def postcode(self, chat_id: int) -> str | None:
        return self.saved_postcode

    async def set_postcode(self, chat_id: int, postcode: str) -> None:
        self.saved_postcode = postcode

    async def dashboard_url(self) -> str | None:
        return "http://192.168.1.20:8080"


class Harness:
    def __init__(self, backend: FakeBackend | None = None, *responses: httpx.Response) -> None:
        self.backend = backend or FakeBackend()
        self.api = Recorder(*responses)
        self.bot = TelegramBot(
            TelegramApi(TOKEN, self.api.client()),
            self.backend,
            callback_key=KEY,
            tz=ZoneInfo("Europe/Amsterdam"),
            clock=lambda: NOW,
        )
        self._update = 0

    async def say(
        self, text: str, *, chat: dict[str, Any] = PRIVATE, user: int = OWNER, lang: str = "nl"
    ) -> None:
        self._update += 1
        message = {
            "message_id": 500 + self._update,
            "chat": chat,
            "from": {"id": user, "language_code": lang},
            "text": text,
        }
        await self.bot.handle({"update_id": self._update, "message": message})

    async def press(
        self,
        data: str,
        *,
        chat: dict[str, Any] = PRIVATE,
        user: int = OWNER,
        markup: dict[str, Any] | None = None,
    ) -> None:
        self._update += 1
        message: dict[str, Any] = {"message_id": 77, "chat": chat}
        if markup is not None:
            message["reply_markup"] = markup
        query = {
            "id": f"q{self._update}",
            "from": {"id": user, "language_code": "nl"},
            "message": message,
            "data": data,
        }
        await self.bot.handle({"update_id": self._update, "callback_query": query})

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [self.api.payload(i) for i, m in enumerate(self.api.methods()) if m == method]

    def last_text(self) -> str:
        return str(self.sent()[-1]["text"])

    def toasts(self) -> list[str | None]:
        return [p.get("text") for p in self.sent("answerCallbackQuery")]

    def buttons(self, index: int = -1) -> list[list[dict[str, Any]]]:
        return self.sent()[index]["reply_markup"]["inline_keyboard"]  # type: ignore[no-any-return]


def data_of(rows: list[list[dict[str, Any]]], label: str) -> str:
    return str(next(b["callback_data"] for row in rows for b in row if b["text"].endswith(label)))


# --- Setup and pairing ----------------------------------------------------------------


async def test_setup_sets_the_menu_in_every_language() -> None:
    harness = Harness(
        None, httpx.Response(200, json={"ok": True, "result": {"username": "MijnBot"}})
    )
    await harness.bot.setup()
    menus = harness.sent("setMyCommands")
    assert [m.get("language_code") for m in menus] == ["nl", "en", "fr", None]
    assert menus[0]["commands"][0] == {"command": "lijst", "description": "Je zoekopdrachten"}


async def test_start_with_the_code_pairs_the_chat_and_its_owner() -> None:
    harness = Harness(FakeBackend(paired={}))
    await harness.say(
        "/start ABC123", chat={"id": 300, "type": "private", "first_name": "Jas"}, user=31
    )
    assert harness.backend.calls == [("pair", "ABC123", ChatInfo(300, "private", "Jas", 31, None))]
    assert harness.last_text().startswith("Gekoppeld.")


async def test_an_expired_code_says_how_to_get_a_new_one() -> None:
    harness = Harness(FakeBackend(paired={}))
    await harness.say("/start OLD", chat={"id": 300, "type": "private"}, user=31)
    assert "verlopen" in harness.last_text()


async def test_strangers_get_no_answer_at_all() -> None:
    harness = Harness()
    await harness.say("/lijst", chat={"id": 999, "type": "private"}, user=STRANGER)
    await harness.say(SEARCH_LINK, chat={"id": 999, "type": "private"}, user=STRANGER)
    assert harness.api.requests == []


async def test_a_group_that_became_a_supergroup_moves_its_destinations() -> None:
    harness = Harness()
    await harness.bot.handle(
        {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "chat": {"id": -5, "type": "group"},
                "migrate_to_chat_id": -1009,
            },
        }
    )
    assert harness.backend.calls == [("moved", -5, -1009)]


async def test_a_channel_pairs_silently() -> None:
    harness = Harness(FakeBackend(paired={}))
    post = {
        "message_id": 1,
        "chat": {"id": -1003, "type": "channel", "title": "Deals"},
        "text": "/start ABC123",
    }
    await harness.bot.handle({"update_id": 1, "channel_post": post})
    assert harness.backend.paired == {-1003: 0} and harness.api.requests == []


# --- Commands -------------------------------------------------------------------------


async def test_list_shows_numbers_names_and_state_escaped() -> None:
    harness = Harness()
    await harness.say("/lijst")
    assert harness.last_text().splitlines()[:3] == [
        "<b>Je zoekopdrachten</b>",
        "<b>3</b> · Racefiets · <i>loopt</i> · 2 vandaag",
        "<b>5</b> · Bakfiets &lt;cargo&gt; · <i>werkt niet</i>",
    ]


async def test_commands_answer_in_the_senders_language() -> None:
    harness = Harness()
    await harness.say("/liste", lang="fr")
    assert harness.last_text().startswith("<b>Vos recherches</b>")


async def test_pause_and_resume_by_number_or_all() -> None:
    harness = Harness()
    await harness.say("/pauze 3")
    await harness.say("/hervat alles")
    assert harness.backend.calls == [("paused", [3], True), ("paused", None, False)]
    assert harness.sent()[0]["text"] == "Gepauzeerd: “Racefiets”."


async def test_pause_without_a_number_explains_how() -> None:
    harness = Harness()
    await harness.say("/pauze")
    assert harness.last_text().startswith("Welke?")


async def test_in_a_group_members_may_look_but_not_change() -> None:
    harness = Harness()
    await harness.say("/lijst", chat=GROUP, user=MEMBER)
    await harness.say("/pauze 3", chat=GROUP, user=MEMBER)
    await harness.say(SEARCH_LINK, chat=GROUP, user=MEMBER)
    texts = [p["text"] for p in harness.sent()]
    assert texts[0].startswith("<b>Je zoekopdrachten</b>")
    assert texts[1:] == ["Alleen wie deze chat heeft gekoppeld kan dit aanpassen."] * 2
    assert harness.backend.calls == []


async def test_mute_for_two_hours_says_until_when() -> None:
    harness = Harness()
    await harness.say("/stil 2u")
    assert harness.backend.calls == [("mute_chat", 100, NOW + 7200)]
    assert harness.last_text().startswith("Stil tot 17:02.")


async def test_mute_off() -> None:
    harness = Harness()
    await harness.say("/stil uit")
    assert harness.backend.calls == [("mute_chat", 100, None)]


async def test_postcode_is_checked_and_saved() -> None:
    harness = Harness()
    await harness.say("/postcode 1012 ab")
    await harness.say("/postcode banaan")
    assert harness.backend.saved_postcode == "1012AB"
    assert harness.sent()[1]["text"].startswith("Dat is geen postcode.")


async def test_status_reads_plainly() -> None:
    harness = Harness()
    await harness.say("/status")
    assert harness.last_text().splitlines() == [
        "<b>marktplaats-monitor draait.</b>",
        "Laatst gecontroleerd: 4 s geleden.",
        "2 zoekopdrachten, 1 met een probleem.",
        "Bakfiets &lt;cargo&gt;: Marktplaats weigert",
        "2 meldingen wachten om verstuurd te worden.",
        "Deze chat is stil tot 15:32.",
    ]


async def test_ai_status_shows_mode_model_and_spend() -> None:
    harness = Harness()
    await harness.say("/ai")
    assert harness.last_text().splitlines()[1:] == [
        "Model: openai/gpt-5-mini",
        "Vandaag: $0.04 van maximaal $0.50",
    ]


async def test_plain_text_gets_a_hint_in_private_and_silence_in_a_group() -> None:
    harness = Harness()
    await harness.say("hallo")
    await harness.say("hallo", chat=GROUP)
    assert len(harness.sent()) == 1 and harness.last_text().startswith("Stuur me een link")


# --- Pasting a search -----------------------------------------------------------------


async def test_a_pasted_search_is_proposed_with_radius_and_price_buttons() -> None:
    harness = Harness()
    await harness.say(f"Kijk deze: {SEARCH_LINK}")
    assert harness.last_text().splitlines()[:3] == [
        "<b>racefiets</b>",
        "Marktplaats · tot €\u00a0400 · heel Nederland",
        "37 te koop op dit moment.",
    ]
    rows = harness.buttons()
    assert [b["text"] for b in rows[0]] == ["5 km", "10 km", "25 km", "50 km", "\u2022 Heel NL"]
    assert [b["text"] for row in rows[1:] for b in row] == ["Max prijs", "Volgen", "Annuleren"]
    assert all(len(b["callback_data"].encode()) <= 64 for row in rows for b in row)


async def test_choosing_a_radius_needs_a_postcode_first() -> None:
    harness = Harness()
    await harness.say(SEARCH_LINK)
    await harness.press(data_of(harness.buttons(), "10 km"))
    assert harness.toasts() == ["Stuur eerst je postcode, zoals /postcode 1012AB."]


async def test_a_radius_updates_the_proposal_in_place_and_follow_adds_it() -> None:
    harness = Harness(FakeBackend(saved_postcode="1012AB"))
    await harness.say(SEARCH_LINK)
    proposal = harness.buttons()
    await harness.press(data_of(proposal, "25 km"))
    [edit] = harness.sent("editMessageText")
    assert "binnen 25 km van 1012AB" in edit["text"] and "12 te koop" in edit["text"]
    assert edit["reply_markup"]["inline_keyboard"][0][2]["text"] == "\u2022 25 km"
    await harness.press(data_of(proposal, "Volgen"))
    [added] = [c for c in harness.backend.calls if c[0] == "add"]
    assert added[1].postcode == "1012AB" and added[1].distance_m == 25000
    assert harness.sent("editMessageText")[-1]["text"].startswith(
        "Je volgt nu <b>racefiets</b> (nummer 11)"
    )


async def test_a_max_price_is_asked_and_the_proposal_shown_again() -> None:
    harness = Harness()
    await harness.say(SEARCH_LINK)
    proposal = harness.buttons()
    await harness.press(data_of(proposal, "Max prijs"))
    assert harness.sent()[-1]["reply_markup"] == {"force_reply": True, "selective": True}
    await harness.say("€ 250")
    assert "tot €\u00a0250" in harness.last_text()
    assert harness.sent("editMessageReplyMarkup")[0]["reply_markup"] == {"inline_keyboard": []}


async def test_only_who_asked_for_a_max_price_can_answer_in_a_group() -> None:
    harness = Harness()
    await harness.say(SEARCH_LINK, chat=GROUP)
    await harness.press(data_of(harness.buttons(), "Max prijs"), chat=GROUP)
    asked = len(harness.sent())

    await harness.say("€ 1", chat=GROUP, user=MEMBER)

    assert len(harness.sent()) == asked


async def test_cancel_and_an_expired_proposal() -> None:
    harness = Harness()
    await harness.say(SEARCH_LINK)
    cancel = data_of(harness.buttons(), "Annuleren")
    await harness.press(cancel)
    await harness.press(cancel)
    assert [p["text"] for p in harness.sent("editMessageText")] == [
        "Oké, niet gevolgd.",
        "Dat voorstel is verlopen. Stuur de link opnieuw.",
    ]
    assert not [c for c in harness.backend.calls if c[0] == "add"]


async def test_a_link_marktplaats_refuses_says_why() -> None:
    harness = Harness(FakeBackend(refuse_link="no_words_or_category"))
    await harness.say("https://www.marktplaats.nl/l/")
    assert harness.last_text().startswith("Die zoekopdracht heeft geen zoekwoorden")


# --- Describing a search ---------------------------------------------------------------


async def test_a_described_search_is_proposed_with_its_wish() -> None:
    harness = Harness()

    await harness.say("/zoek racefiets voor 1,80 m, max 300 euro, geen damesfiets")

    assert harness.last_text().splitlines()[:4] == [
        "<b>racefiets</b>",
        "Marktplaats · tot €\u00a0300 · heel Nederland",
        "37 te koop op dit moment.",
        "AI-oordeel op elke vondst, voor: "
        "<i>Racefiets voor 1,80 m, tot € 300, geen damesfiets.</i>",
    ]


async def test_the_description_goes_to_the_ai_as_typed() -> None:
    harness = Harness()

    await harness.say("/find road bike up to 300 euros", lang="en")

    assert ("plan", "road bike up to 300 euros", 100, "en") in harness.backend.calls


async def test_a_described_search_is_followed_with_its_wish() -> None:
    harness = Harness()
    await harness.say("/zoek racefiets tot 300 euro")

    await harness.press(data_of(harness.buttons(), "Volgen"))

    [added] = [c for c in harness.backend.calls if c[0] == "add"]
    assert added[4] == "Racefiets voor 1,80 m, tot € 300, geen damesfiets."


async def test_a_described_search_is_not_followed_without_volgen() -> None:
    harness = Harness()

    await harness.say("/zoek racefiets tot 300 euro")

    assert not [c for c in harness.backend.calls if c[0] == "add"]


async def test_describe_without_words_explains_how() -> None:
    harness = Harness()

    await harness.say("/zoek")

    assert harness.last_text().startswith("Beschrijf wat je zoekt na /zoek")


async def test_describe_without_ai_says_where_to_turn_it_on() -> None:
    harness = Harness(FakeBackend(plan="not_configured"))

    await harness.say("/zoek racefiets")

    assert harness.last_text() == (
        "Daarvoor is AI nodig. Zet het aan in het dashboard, bij Instellingen, AI-oordeel."
        "\nhttp://192.168.1.20:8080"
    )


@pytest.mark.parametrize(
    ("problem", "start"),
    [
        ("budget_reached", "Het daglimiet voor AI is bereikt."),
        ("failed", "De AI gaf geen antwoord."),
        ("nothing", "Daar kon de AI geen zoekopdracht van maken."),
    ],
)
async def test_describe_says_plainly_when_there_is_no_proposal(
    problem: PlanProblem, start: str
) -> None:
    harness = Harness(FakeBackend(plan=problem))

    await harness.say("/zoek iets")

    assert harness.last_text().startswith(start)


async def test_only_the_owner_can_describe_a_search_in_a_group() -> None:
    harness = Harness()

    await harness.say("/zoek racefiets", chat=GROUP, user=MEMBER)

    assert not [c for c in harness.backend.calls if c[0] == "plan"]


async def test_a_pasted_listing_is_offered_to_watch() -> None:
    harness = Harness()
    await harness.say("https://www.marktplaats.nl/v/fietsen/racefietsen/m2472737334-gazelle")
    await harness.press(data_of(harness.buttons(), "Volg prijs"))
    assert ("watch", "nl", "m2472737334", 100) in harness.backend.calls


def test_with_max_price_keeps_the_lower_bound_and_other_ranges() -> None:
    spec = SearchSpec(ranges=("PriceCents:5000:40000", "constructionYear:2000:null"))
    assert with_max_price(spec, 25000).ranges == (
        "PriceCents:5000:25000",
        "constructionYear:2000:null",
    )
    assert with_max_price(SearchSpec(ranges=("PriceCents:null:1",)), None).ranges == ()
    assert (
        describe(SearchSpec(site="be-fr", ranges=("PriceCents:5000:40000",)), "fr")
        == "2ememain · 50\u00a0€ à 400\u00a0€ · toute la Belgique"
    )


# --- Alert buttons --------------------------------------------------------------------


def alert_buttons() -> list[list[dict[str, Any]]]:
    return keyboard(view(alert(item=None, ai_offered=True)), KEY)["inline_keyboard"]  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("label", "call", "toast", "done"),
    [
        (
            "Verbergen",
            ("hide", "nl:m2472737301"),
            "Verborgen. Je krijgt hier geen melding meer over.",
            "Verborgen",
        ),
        (
            "Blokkeer verkoper",
            ("block", "nl", 27087285),
            "Sanne is geblokkeerd in al je zoekopdrachten.",
            "Geblokkeerd",
        ),
        (
            "Volg prijs",
            ("watch", "nl", "m2472737301", 100),
            "Je hoort het als de prijs zakt, als hij gereserveerd wordt of als hij weg is.",
            "Volg je",
        ),
        (
            "AI-oordeel",
            ("ai", "nl:m2472737301", 3, 100),
            "AI-oordeel komt eraan. Het verschijnt in deze melding.",
            "AI-oordeel volgt",
        ),
        (
            "Stil 1 uur",
            ("mute_search", 3, NOW + 3600),
            "“Racefiets” is stil tot 16:02.",
            "Stil tot 16:02",
        ),
    ],
)
async def test_each_alert_button_does_its_job_and_says_so(
    label: str, call: tuple[Any, ...], toast: str, done: str
) -> None:
    harness = Harness()
    markup = {"inline_keyboard": alert_buttons()}
    pressed = data_of(markup["inline_keyboard"], label)
    await harness.press(pressed, markup=markup)
    assert harness.backend.calls == [call]
    assert harness.toasts() == [toast]
    [edit] = harness.sent("editMessageReplyMarkup")
    labels = [b for row in edit["reply_markup"]["inline_keyboard"] for b in row]
    assert {"text": done, "callback_data": actions.DONE} in labels


async def test_a_pressed_button_does_nothing_twice() -> None:
    harness = Harness()
    await harness.press(actions.DONE)
    assert harness.toasts() == ["Al gedaan."] and harness.backend.calls == []


async def test_forged_buttons_and_other_peoples_presses_change_nothing() -> None:
    harness = Harness()
    forged = actions.encode(actions.callback_key("1:other"), actions.BLOCK, "nl", 1)
    await harness.press(forged)
    await harness.press(data_of(alert_buttons(), "Verbergen"), chat=GROUP, user=MEMBER)
    assert harness.toasts() == [
        "Deze knop is verouderd en doet niets meer.",
        "Alleen wie deze chat heeft gekoppeld kan dit aanpassen.",
    ]
    assert harness.backend.calls == []


async def test_asking_the_ai_without_a_key_explains_and_keeps_the_button() -> None:
    harness = Harness(FakeBackend(ai="not_configured"))
    markup = {"inline_keyboard": alert_buttons()}
    await harness.press(data_of(markup["inline_keyboard"], "AI-oordeel"), markup=markup)
    assert harness.toasts() == ["Het AI-oordeel staat uit. Zet het aan in het dashboard."]
    assert harness.sent("editMessageReplyMarkup") == []


def test_done_markup_only_changes_the_pressed_button() -> None:
    rows = alert_buttons()
    pressed = data_of(rows, "Verbergen")
    changed = done_markup({"inline_keyboard": rows}, pressed, "Verborgen")["inline_keyboard"]
    assert (
        sum(
            a != b
            for old, new in zip(rows, changed, strict=True)
            for a, b in zip(old, new, strict=True)
        )
        == 1
    )


# --- Robustness -----------------------------------------------------------------------


async def test_a_failing_reply_never_stops_the_bot() -> None:
    harness = Harness(None, telegram_error(400, "Bad Request: chat not found"))
    await harness.say("/lijst")
    await harness.say("/lijst")
    assert len(harness.sent()) == 2


async def test_run_stops_on_a_revoked_token() -> None:
    harness = Harness(
        None,
        httpx.Response(200, json={"ok": True, "result": {"username": "b"}}),
        *[httpx.Response(200, json={"ok": True, "result": True})] * 4,
        telegram_error(401, "Unauthorized"),
    )
    with pytest.raises(TelegramError):
        await harness.bot.run(asyncio.Event())


async def test_run_handles_updates_until_stopped() -> None:
    stop = asyncio.Event()
    harness = Harness()
    polls = 0

    def answer(request: httpx.Request) -> httpx.Response:
        nonlocal polls
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getUpdates":
            polls += 1
            if polls > 1:
                stop.set()
                return httpx.Response(200, json={"ok": True, "result": []})
            update = {
                "update_id": 41,
                "message": {
                    "message_id": 1,
                    "chat": PRIVATE,
                    "from": {"id": OWNER},
                    "text": "/help",
                },
            }
            return httpx.Response(200, json={"ok": True, "result": [update]})
        return httpx.Response(200, json={"ok": True, "result": {"username": "b", "message_id": 2}})

    harness.api._default = answer
    await harness.bot.run(stop)
    assert harness.last_text().startswith("Dit kan ik:")
    assert harness.api.payload(len(harness.api.requests) - 1)["offset"] == 42
