"""The AI as the engine and the dashboard see it: ask, and get a verdict or nothing.

The engine sends an alert first and asks for the verdict after, so a verdict that never
comes must cost nothing but the AI line. `AiService.judge` therefore never raises: an
unreachable provider, a wrong key, a timeout, a spent budget or a reply we cannot read all
become None plus one log line saying which.

It also keeps the costs down: the cache answers repeats for free, at most four judgements
run at once (one for a local model or a CLI, which cannot do more anyway), and today's
budget is checked before each call. Every answer's cost is booked as it arrives
(`_Metered`), including answers that end in an error: a reply off the schema is asked
again, and both were paid for.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from datetime import date

import httpx
from pydantic import BaseModel, ConfigDict

from marktplaats_monitor.ai import prompts
from marktplaats_monitor.ai.budget import Budget, BudgetExceededError, SpendStore, local_today
from marktplaats_monitor.ai.cache import MemoryVerdictStore, VerdictStore, cache_key
from marktplaats_monitor.ai.config import AiConfig
from marktplaats_monitor.ai.judge import SearchPlan, Verdict, judge_with, offer_with, plan_with
from marktplaats_monitor.ai.providers import (
    AiError,
    Answer,
    ChatProvider,
    ErrorCode,
    Prompt,
    Provider,
    make_provider,
)
from marktplaats_monitor.log import get_logger
from marktplaats_monitor.marktplaats.models import Listing, ListingDetail, SiteKey

log = get_logger(__name__)

# Research C: four parallel calls keep a burst of new listings moving without tripping
# provider rate limits.
CONCURRENCY = 4


class ConnectionResult(BaseModel):
    """The dashboard's "Test" button result; the web layer turns `code` into words."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    code: ErrorCode | None
    model: str
    ms: int | None = None
    cost_usd: float | None = None
    detail: str = ""


class _Metered:
    """A provider that books the cost of every answer on the budget as it arrives.

    Wraps the provider rather than counting in each caller, because `judge.ask` may pay
    for several answers to give one result, or none: per call is the only place every
    paid answer passes.
    """

    def __init__(self, provider: Provider, budget: Budget) -> None:
        self._provider = provider
        self._budget = budget
        self.slow = provider.slow

    async def complete(self, prompt: Prompt) -> Answer:
        try:
            answer = await self._provider.complete(prompt)
        except AiError as exc:
            await self._budget.record(exc.cost_usd)
            raise
        await self._budget.record(answer.cost_usd)
        return answer


class AiService:
    """One AI connection with its cache, budget and concurrency limit."""

    def __init__(
        self,
        cfg: AiConfig,
        http: httpx.AsyncClient,
        *,
        language: str = "nl",
        store: VerdictStore | None = None,
        spend: SpendStore | None = None,
        today: Callable[[], date] = local_today,
    ) -> None:
        self.cfg = cfg
        self.language = language
        self._provider = make_provider(cfg, http)
        self._store: VerdictStore = store or MemoryVerdictStore()
        self.budget = Budget(cfg.daily_budget_usd, spend, today=today)
        self._metered = _Metered(self._provider, self.budget)
        self._today = today
        self._slots = asyncio.Semaphore(1 if self._provider.slow else CONCURRENCY)
        self._budget_warned_on: date | None = None

    @property
    def slow(self) -> bool:
        """A local model or a CLI: the dashboard steers these away from gate mode."""
        return self._provider.slow

    async def judge(
        self,
        listing: Listing,
        detail: ListingDetail | None,
        wish: str,
        *,
        photos: bool,
        language: str | None = None,
    ) -> Verdict | None:
        """A verdict for this listing and wish, or None when there is none to be had."""
        try:
            return await self._judge(listing, detail, wish, photos, language or self.language)
        except BudgetExceededError as exc:
            if self._budget_warned_on != self._today():
                self._budget_warned_on = self._today()
                log.warning("ai.budget_reached", spent_usd=exc.spent_usd, limit_usd=exc.limit_usd)
            return None
        except AiError as exc:
            log.warning(
                "ai.failed", item_id=listing.item_id, code=exc.code, detail=exc.detail[:200]
            )
            return None
        except TimeoutError:
            log.warning("ai.failed", item_id=listing.item_id, code="timeout")
            return None
        except Exception:  # A bug here, or in a verdict store, must not stop alerts.
            log.exception("ai.crashed", item_id=listing.item_id)
            return None

    async def _judge(
        self,
        listing: Listing,
        detail: ListingDetail | None,
        wish: str,
        photos: bool,
        language: str,
    ) -> Verdict:
        key = cache_key(listing.dedup_key, wish, self.cfg.model, photos=photos, language=language)
        if (cached := await self._store.get(key)) is not None:
            log.debug("ai.cache_hit", item_id=listing.item_id)
            return cached
        async with self._slots:
            await self.budget.check()
            async with asyncio.timeout(self.cfg.timeout_s):
                verdict = await judge_with(
                    self._metered, listing, detail, wish, language=language, with_photos=photos
                )
        await self._store.put(key, verdict)
        log.info(
            "ai.judged",
            item_id=listing.item_id,
            decision=verdict.decision,
            model=verdict.model,
            ms=verdict.ms,
            cost_usd=verdict.cost_usd,
            photos=photos,
        )
        return verdict

    async def plan_search(
        self,
        wish: str,
        *,
        site: SiteKey,
        categories: Mapping[str, Sequence[str]] | None = None,
        language: str | None = None,
    ) -> SearchPlan:
        """The search editor's "describe what you want" button. Raises AiError.

        Unlike `judge` this raises: the user pressed a button and should hear why it failed.
        """
        await self.budget.check()
        try:
            async with asyncio.timeout(self.cfg.timeout_s):
                plan = await plan_with(
                    self._metered,
                    wish,
                    language=language or self.language,
                    site=site,
                    categories=categories,
                )
        except TimeoutError as exc:
            raise AiError("timeout") from exc
        log.info("ai.planned", model=plan.model, ms=plan.ms, cost_usd=plan.cost_usd)
        return plan

    async def draft_offer(
        self,
        listing: Listing,
        wish: str,
        *,
        detail: ListingDetail | None = None,
        language: str | None = None,
    ) -> str:
        """The "draft a message" button: text the user copies. Raises AiError."""
        await self.budget.check()
        message, _ = await offer_with(
            self._metered, listing, wish, language=language or self.language, detail=detail
        )
        return message

    async def test_connection(self) -> ConnectionResult:
        """One tiny structured call, to show the user the connection works before saving."""
        prompt = Prompt(
            system=prompts.PING_SYSTEM,
            user="Is this connection working?",
            schema=prompts.PING_SCHEMA,
            schema_name="connection_check",
            max_tokens=200,
        )
        try:
            async with asyncio.timeout(self.cfg.timeout_s):
                answer = await self._metered.complete(prompt)
        except AiError as exc:
            return ConnectionResult(
                ok=False, code=exc.code, model=self.cfg.model, detail=exc.detail[:200]
            )
        except TimeoutError:
            return ConnectionResult(ok=False, code="timeout", model=self.cfg.model)
        log.info("ai.connection_tested", model=answer.model, ms=answer.ms)
        return ConnectionResult(
            ok=True, code=None, model=answer.model, ms=answer.ms, cost_usd=answer.cost_usd
        )

    async def list_models(self) -> list[str]:
        """The models the endpoint offers, for the model picker. Raises AiError.

        The CLIs have no list to ask for: they offer the configured model, if any.
        """
        if isinstance(self._provider, ChatProvider):
            return await self._provider.list_models()
        return [self.cfg.model] if self.cfg.model else []
