"""Everything the Telegram bot needs from the rest of the app, and nothing more.

The bot is a remote control: it reads what someone typed or pressed, asks the app to do it,
and words the answer. Keeping the app behind this one Protocol means the bot's whole
conversation is tested against a small in-memory fake, and the app's side (database,
engine, AI) is wired in one place. Two implementations exist: the app's and the tests'.

Ids are the app's: search ids are what `/lijst` shows and `/pauze 3` takes. Chat and user
ids are Telegram's. Money is cents, times unix seconds.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from marktplaats_monitor.marktplaats.models import SiteKey
from marktplaats_monitor.marktplaats.urls import SearchSpec

# Who is asking: a chat nobody paired gets no answers at all (anyone can find a bot by
# name); in a paired group everyone may look, only the person who paired it may change.
Access = Literal["none", "member", "owner"]

SearchState = Literal["ok", "waiting", "failing", "paused", "muted"]
WatchResult = Literal["added", "exists", "unknown"]
AiRequest = Literal["queued", "done", "not_configured", "budget_reached", "unknown_listing"]
AiMode = Literal["off", "on_request", "every_match"]
# Why `/zoek` has no proposal: no AI connected, today's AI budget spent, the model failed
# or answered without words or a category.
PlanProblem = Literal["not_configured", "budget_reached", "failed", "nothing"]


@dataclass(frozen=True, slots=True)
class ChatInfo:
    """The chat a pairing code arrived in, and who sent it (the chat's owner from then on)."""

    chat_id: int
    chat_type: Literal["private", "group", "supergroup", "channel"]
    title: str | None
    user_id: int | None
    thread_id: int | None = None


@dataclass(frozen=True, slots=True)
class SearchSummary:
    id: int
    name: str
    site: SiteKey
    state: SearchState
    finds_today: int = 0
    # Why it is failing, in the user's words, when it is.
    problem: str | None = None


@dataclass(frozen=True, slots=True)
class AddedSearch:
    id: int
    name: str
    # Set when the same search already existed: nothing new was made.
    duplicate: bool = False


@dataclass(frozen=True, slots=True)
class SearchIdea:
    """A search the AI proposes for a description: the request (price included) and the
    wish the AI then judges each find against."""

    spec: SearchSpec
    wish: str


@dataclass(frozen=True, slots=True)
class AiStatus:
    configured: bool
    mode: AiMode = "off"
    model: str | None = None
    spent_today_usd: float = 0.0
    daily_cap_usd: float | None = None


@dataclass(frozen=True, slots=True)
class StatusReport:
    running: bool
    searches: tuple[SearchSummary, ...]
    # Last time any search heard back from Marktplaats.
    last_check_at: int | None
    queued_alerts: int
    # This chat's own mute, if any.
    muted_until: int | None = None


class BotBackend(Protocol):
    """What the bot asks of the app. Every method may be called from any paired chat."""

    async def chat_access(self, chat_id: int, user_id: int | None) -> Access: ...

    async def claim_pairing(self, code: str, chat: ChatInfo) -> bool:
        """Bind the waiting destination with this code to `chat`; False if expired or unknown."""
        ...

    async def chat_moved(self, old: int, new: int) -> None:
        """The group became a supergroup with a new id: move its destinations along."""
        ...

    async def resolve_search(self, url: str) -> SearchSpec:
        """A pasted search link as a search, expanding share links and the site's own
        defaults. Raises `InvalidSearchError` with a `reason` for anything else."""
        ...

    async def count_matches(self, spec: SearchSpec) -> int | None:
        """How many listings the search finds right now ("37 te koop"), or None if unknown."""
        ...

    async def add_search(
        self, spec: SearchSpec, *, name: str, chat_id: int, wish: str | None = None
    ) -> AddedSearch:
        """Start following a search, with its alerts going to this chat. With a wish, the
        AI adds its verdict to every find."""
        ...

    async def plan_search(
        self, description: str, *, chat_id: int, language: str
    ) -> SearchIdea | PlanProblem:
        """Ask the AI for a search that finds what `description` says, on the site this
        chat's postcode is in. Nothing is saved: the bot proposes it."""
        ...

    async def list_searches(self, chat_id: int) -> list[SearchSummary]: ...

    async def set_paused(self, ids: Sequence[int] | None, *, paused: bool) -> list[SearchSummary]:
        """Pause or resume these searches (None: every search). Returns the ones changed."""
        ...

    async def hide_listing(self, dedup_key: str) -> bool:
        """Hide from the feed and never alert on it again. False if it is unknown."""
        ...

    async def block_seller(self, market: str, seller_id: int) -> str | None:
        """Block in every search. Returns the seller's name when known."""
        ...

    async def watch_listing(self, site: SiteKey, item_id: str, *, chat_id: int) -> WatchResult:
        """Follow price drops, reservation and sale, with alerts going to this chat."""
        ...

    async def mute_search(self, search_id: int, until: int) -> str | None:
        """No alerts from this search until then. Returns its name, None if it is gone."""
        ...

    async def mute_chat(self, chat_id: int, until: int | None) -> None:
        """No sound for alerts in this chat until then (None ends it): quiet, not dropped."""
        ...

    async def request_ai_verdict(
        self, dedup_key: str, *, search_id: int | None, chat_id: int
    ) -> AiRequest:
        """Ask for a verdict; it arrives as an edit of the alert, like an automatic one."""
        ...

    async def ai_status(self) -> AiStatus: ...

    async def status(self, chat_id: int) -> StatusReport: ...

    async def postcode(self, chat_id: int) -> str | None:
        """The postcode pasted searches use for a radius, if this chat set one."""
        ...

    async def set_postcode(self, chat_id: int, postcode: str) -> None: ...

    async def dashboard_url(self) -> str | None:
        """The dashboard address, when it can be opened from a phone."""
        ...
